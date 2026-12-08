from typing import List, Optional, Callable
import logging
import threading
from pathlib import Path

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from qt_ui_kit import InfoLabel, TracksList, accent_button, call_in_ui
from ...data.models import Track
from qt_ui_kit.tab_system import ConfigSubtabFeature, FeatureContext
from qt_ui_kit.theme import SPACE_MD, SPACE_SM, SPACE_XL
from src.gui.widgets import BoundValue, bind_label

from src.core.tracks_info_completer.helpers import standardize_name
from src.core.tracks_info_completer.actions import update_track_rekordbox_metadata
from src.services import (
    complete_track_metadata,
    embed_cover_art,
    has_embedded_cover,
    lookup_track_cover_image,
)


logger = logging.getLogger(__name__)


class TracksInfoCompleterFeature(ConfigSubtabFeature):
    """Tracks info completer feature."""

    name = "tracks_info_completer"
    config_tab_title = "Tracks Info Completer"

    _EDITABLE_COLS = {"name", "artist", "album", "year", "label", "genre", "bpm"}

    def __init__(self):
        self.root: Optional[QWidget] = None
        self.filtered_tracks: List[Track] = []
        self.selected_track: Optional[Track] = None
        self.selected_tracks: List[Track] = []
        self.controller = None
        self.status_var = BoundValue(
            "Select one or more tracks, then complete metadata or validate changes."
        )
        self.complete_btn: Optional[QPushButton] = None
        self._is_completing_tracks_info = False

        self._edited_values: dict = {}
        self._original_values: dict = {}
        self._original_names: dict = {}

        self._file_cover_probe_generation = 0
    # ------------------------------------------------------------------
    # TabFeature API
    # ------------------------------------------------------------------

    def build_main_tab(self, context: FeatureContext):
        self.root = context.root
        self.controller = context.controller
        main_frame = QWidget()
        context.notebook.addTab(main_frame, "Tracks Info Completer")

        self._create_widgets(context, main_frame)

        return main_frame

    def _create_config_widgets(
        self, context: FeatureContext, parent: QWidget
    ) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(SPACE_XL, SPACE_XL, SPACE_XL, SPACE_XL)
        layout.addWidget(QLabel("Tracks configuration settings coming soon..."))
        layout.addStretch(1)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _create_widgets(self, context: FeatureContext, parent: QWidget):
        container = QVBoxLayout(parent)
        container.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)
        container.setSpacing(SPACE_SM)

        container.addWidget(InfoLabel(
            "Browse your library, multi-select tracks, then enrich Album/Year/Label before validating.",
        ))

        # ── TracksList ───────────────────────────────────────────────────
        self.tracks_list = TracksList(
            columns=[
                ("name", 260),
                ("artist", 200),
                ("album", 160),
                ("year", 80),
                ("label", 180),
                ("genre", 140),
                ("bpm", 70),
                ("has_cover", 70),
            ],
            on_select=self._on_track_selected,
            on_filter_changed=self.on_filter_changed,
            on_cell_edited=self._on_cell_edited,
            multiselect=True,
            editable_columns=self._EDITABLE_COLS,
        )
        container.addWidget(self.tracks_list, 1)
        context.controller.register_collection_loaded_callbacks(
            self.tracks_list.set_tracks
        )

        # ── Buttons ──────────────────────────────────────────────────────
        btn_frame = QHBoxLayout()
        btn_frame.setSpacing(SPACE_SM)

        standardize_btn = QPushButton("Standardize")
        standardize_btn.clicked.connect(lambda _checked=False: self._on_standardize())
        btn_frame.addWidget(standardize_btn)

        self.complete_btn = QPushButton("Complete Tracks Info")
        self.complete_btn.clicked.connect(lambda _checked=False: self._on_complete_tracks_info())
        btn_frame.addWidget(self.complete_btn)

        btn_frame.addWidget(accent_button("Validate", on_click=self._on_validate))
        btn_frame.addStretch(1)
        container.addLayout(btn_frame)

        container.addWidget(bind_label(self.status_var, QLabel()))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def on_filter_changed(self, tracks: List[Track]) -> None:
        self.filtered_tracks = list(tracks)
        # Snapshot original names for Standardize.
        # Keep already-known originals so validation remains dirty-aware across
        # search/filter refreshes.
        for track in tracks:
            track_id = str(track.id)
            if track_id not in self._original_names:
                self._original_names[track_id] = track.name or ""
            if track_id not in self._original_values:
                self._original_values[track_id] = {
                    "name": track.name or "",
                    "artist": track.artist or "",
                    "album": track.album or "",
                    "year": track.year if track.year and track.year != 0 else None,
                    "label": track.label or "",
                    "genre": track.genre or "",
                    "bpm": track.bpm,
                }
            self._edited_values.setdefault(
                track_id,
                {
                    "name": track.name or "",
                    "artist": track.artist or "",
                    "album": track.album or "",
                    "year": track.year if track.year and track.year != 0 else None,
                    "label": track.label or "",
                    "genre": track.genre or "",
                    "bpm": track.bpm,
                },
            )

        self._queue_file_cover_probe(tracks)

    def _queue_file_cover_probe(self, tracks: List[Track]) -> None:
        """Check, in the background, whether each track's audio file already
        has an embedded cover. Results are cached on the Track instance."""
        candidates = [t for t in tracks if t.has_file_cover is None and t.file_path]
        to_probe = [t for t in candidates if Path(t.file_path).is_file()]
        missing_count = len(candidates) - len(to_probe)
        if missing_count:
            logger.warning(
                "Skipping cover inspection for %d tracks with missing local audio files",
                missing_count,
            )
        self._file_cover_probe_generation += 1
        if not to_probe:
            return

        generation = self._file_cover_probe_generation
        threading.Thread(
            target=self._file_cover_probe_worker,
            args=(to_probe, generation),
            daemon=True,
        ).start()

    def _file_cover_probe_worker(self, tracks: List[Track], generation: int) -> None:
        for track in tracks:
            if generation != self._file_cover_probe_generation:
                return  # A newer filter/refresh superseded this probe.
            try:
                track.has_file_cover = has_embedded_cover(track.file_path)
            except Exception:
                logger.exception(
                    "Could not check embedded cover for track_id=%s", track.id
                )
                track.has_file_cover = False

        if self.root is not None and generation == self._file_cover_probe_generation:
            call_in_ui(self._refresh_tracks_list_display)

    def _refresh_tracks_list_display(self) -> None:
        if self.tracks_list is not None:
            self.tracks_list.set_tracks(self.tracks_list.get_tracks())

    def _on_track_selected(self, track: Optional[Track]) -> None:
        self.selected_track = track
        self.selected_tracks = self.tracks_list.get_selected_tracks()

    def _get_target_tracks(self) -> List[Track]:
        selected_tracks = self.tracks_list.get_selected_tracks()
        return selected_tracks or list(self.filtered_tracks)

    def _on_cell_edited(self, track: Track, attr: str, value) -> None:
        self._edited_values.setdefault(str(track.id), {}).update({attr: value})
        self.status_var.set(f"Edited {attr} for {track.display_name}.")

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_standardize(self) -> None:
        """Apply standardize_name to every track and refresh the list."""
        target_tracks = self._get_target_tracks()

        if not target_tracks:
            self.status_var.set("No tracks available to standardize.")
            return

        for track in target_tracks:
            original = self._original_names.get(str(track.id)) or track.name or ""
            new_name, new_artist, new_album = standardize_name(original)
            track.name = new_name
            track.artist = new_artist
            track.album = new_album
            self._edited_values.setdefault(str(track.id), {}).update(
                {"name": new_name, "artist": new_artist, "album": new_album}
            )
        self.tracks_list.set_tracks(self.tracks_list.get_tracks())
        self.status_var.set(f"Standardized {len(target_tracks)} track(s).")

    def _on_complete_tracks_info(self) -> None:
        if self._is_completing_tracks_info:
            self.status_var.set("Metadata completion is already running.")
            return

        target_tracks = self._get_target_tracks()

        if not target_tracks:
            self.status_var.set("No tracks available to complete.")
            return

        self._set_tracks_completion_running(
            True,
            f"Completing metadata for {len(target_tracks)} track(s)...",
        )

        worker = threading.Thread(
            target=self._complete_tracks_info_worker,
            args=(list(target_tracks),),
            daemon=True,
        )
        worker.start()

    def _set_tracks_completion_running(self, is_running: bool, status: str = "") -> None:
        self._is_completing_tracks_info = is_running
        if self.complete_btn is not None:
            self.complete_btn.setEnabled(not is_running)
        if status:
            self.status_var.set(status)

    def _complete_track_fields(self, track: Track) -> bool:
        """Fill album/year/label from services; return True when the track changed."""
        completion = complete_track_metadata(
            title=track.name or "",
            artist=track.artist or "",
            album=track.album or "",
        )
        changed = False
        edited = self._edited_values.setdefault(str(track.id), {})

        if completion.album and completion.album != track.album:
            track.album = completion.album
            edited["album"] = completion.album
            changed = True
        if completion.year is not None and completion.year != track.year:
            track.year = completion.year
            edited["year"] = completion.year
            changed = True
        if completion.label and completion.label != track.label:
            track.label = completion.label
            edited["label"] = completion.label
            changed = True
        return changed

    def _embed_online_cover(self, track: Track) -> str:
        """Look up a cover online and embed it straight into the local audio file.

        Returns "embedded", "not_found" or "failed".
        """
        cover = lookup_track_cover_image(
            title=track.name or "",
            artist=track.artist or "",
            album=track.album or "",
        )
        if cover is None:
            return "not_found"
        if embed_cover_art(track.file_path, cover.data) and has_embedded_cover(
            track.file_path
        ):
            track.has_file_cover = True
            logger.info(
                "Cover from %s embedded into %s", cover.source, track.file_path
            )
            return "embedded"
        logger.error("Could not embed cover into %s", track.file_path)
        return "failed"

    def _complete_tracks_info_worker(self, target_tracks: List[Track]) -> None:
        changed_tracks = 0
        failed_tracks = 0
        cover_results: dict = {"embedded": 0, "not_found": 0, "failed": 0}
        unexpected_error = ""

        try:
            for track in target_tracks:
                if not (track.album and track.label and track.year and track.year != 0):
                    try:
                        if self._complete_track_fields(track):
                            changed_tracks += 1
                    except Exception:
                        failed_tracks += 1
                        logger.exception(
                            "Track metadata completion failed for track_id=%s title=%r artist=%r",
                            track.id,
                            track.name,
                            track.artist,
                        )

                if track.has_file_cover is None and track.file_path:
                    try:
                        track.has_file_cover = has_embedded_cover(track.file_path)
                    except Exception:
                        logger.exception(
                            "Could not check embedded cover for track_id=%s", track.id
                        )
                        track.has_file_cover = False

                if track.has_file_cover or not track.file_path:
                    continue  # Already has a cover, or no local file to write to.

                try:
                    cover_results[self._embed_online_cover(track)] += 1
                except Exception:
                    cover_results["failed"] += 1
                    logger.exception("Cover completion failed for track_id=%s", track.id)
        except Exception as exc:
            logger.exception("Unexpected error during tracks metadata completion")
            unexpected_error = str(exc)

        if self.root is not None:
            call_in_ui(
                self._complete_tracks_info_finished,
                changed_tracks=changed_tracks,
                failed_tracks=failed_tracks,
                cover_results=cover_results,
                unexpected_error=unexpected_error,
            )

    def _complete_tracks_info_finished(
        self,
        *,
        changed_tracks: int,
        failed_tracks: int,
        cover_results: dict,
        unexpected_error: str,
    ) -> None:
        self.tracks_list.set_tracks(self.tracks_list.get_tracks())

        if unexpected_error:
            status = (
                f"Metadata completion failed: {unexpected_error}. See logs for details."
            )
        elif failed_tracks:
            status = (
                f"Completed metadata for {changed_tracks} track(s). Failed for {failed_tracks} track(s), see logs."
            )
        else:
            status = f"Completed metadata for {changed_tracks} track(s)."

        if any(cover_results.values()):
            status += (
                f" Covers embedded in audio files: {cover_results['embedded']},"
                f" not found online: {cover_results['not_found']}"
            )
            if cover_results["failed"]:
                status += f", failed: {cover_results['failed']} (see logs)"
            status += "."
        self.status_var.set(status)

        self._set_tracks_completion_running(False)

    def _on_validate(self) -> None:
        """Emit the on_validate callback with (track_id, name, artist, album) tuples."""
        all_tracks = self.tracks_list.get_tracks()
        if not all_tracks:
            self.status_var.set("No tracks available to validate.")
            return

        editable_fields = ("name", "artist", "album", "year", "label", "genre", "bpm")
        updates = []
        for track in all_tracks:
            track_id = str(track.id)
            current_values = {
                "name": track.name or "",
                "artist": track.artist or "",
                "album": track.album or "",
                "year": track.year if track.year and track.year != 0 else None,
                "label": track.label or "",
                "genre": track.genre or "",
                "bpm": track.bpm,
            }

            if any(
                current_values[field]
                != self._original_values.get(track_id, {}).get(field)
                for field in editable_fields
            ):
                updates.append(
                    (
                        track.id,
                        current_values["name"],
                        current_values["artist"],
                        current_values["album"],
                        current_values["year"],
                        current_values["label"],
                        current_values["genre"],
                        current_values["bpm"],
                    )
                )
                self._edited_values[track_id] = dict(current_values)

        if not updates:
            self.status_var.set("No modified tracks to save.")
            return

        update_track_rekordbox_metadata(
            all_tracks,
            updates,
            set_status_callback=self.status_var.set,
        )

        # Mark the submitted rows as clean so a follow-up Validate does not
        # re-send the same values if the view refreshes before the database reloads.
        for track_id, *_rest in updates:
            track_key = str(track_id)
            current_track = next(
                (track for track in all_tracks if str(track.id) == track_key),
                None,
            )
            if current_track is None:
                continue
            snapshot = {
                "name": current_track.name or "",
                "artist": current_track.artist or "",
                "album": current_track.album or "",
                "year": current_track.year if current_track.year and current_track.year != 0 else None,
                "label": current_track.label or "",
                "genre": current_track.genre or "",
                "bpm": current_track.bpm,
            }
            self._original_values[track_key] = snapshot
            self._edited_values[track_key] = dict(snapshot)
        if self.controller is not None:
            self.controller.refresh_collection()
