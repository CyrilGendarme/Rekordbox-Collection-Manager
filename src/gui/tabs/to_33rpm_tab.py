from __future__ import annotations

import atexit
import importlib
import json
import logging
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from uuid import uuid4

import numpy as np
from pydub import AudioSegment
from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.core.samples_magnifier.audio import (
    normalize_audio_peak,
    read_audiosegment,
    truncate_silence,
    write_audiosegment,
)
from src.core.to_33rpm.audio_enhancer.chain import apply_enhancer_chain
from src.core.to_33rpm.io_audio import read_audio, write_audio
from src.core.to_33rpm.processing import ProcessConfig, emulate_45_played_at_33
from src.data import RekordboxDAO, Track
from qt_ui_kit import SortableTable, TracksList, accent_button, call_in_ui, call_later, dim_label
from qt_ui_kit.tab_system import ConfigSubtabFeature, FeatureContext
from qt_ui_kit.theme import SPACE_MD, SPACE_SM, SPACE_XS
from src.gui.widgets import BoundValue, ask_directory, ask_open_filenames, bind_label, bind_line_edit
from src.services.audio_metadata_service import copy_mp3_metadata, write_audio_metadata
from src.user_config import persist_setting, settings

OUTPUT_SUFFIX = ".mp3"
PENDING_33RPM_FILE = Path.cwd() / ".to33rpm_pending_cleanup.json"
logger = logging.getLogger(__name__)

# The seek slider works in milliseconds (QSlider only takes integers).
_SEEK_STEPS_PER_SECOND = 1000


class _CloseWatcher(QObject):
    """Calls `on_close` when the main window receives its close event
    (Qt counterpart of Tk's WM_DELETE_WINDOW protocol handler)."""

    def __init__(self, on_close, parent: QObject) -> None:
        super().__init__(parent)
        self._on_close = on_close

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt API)
        if event.type() == QEvent.Type.Close:
            try:
                self._on_close()
            except Exception:
                logger.exception("Close handler failed")
        return False


def _button(text: str, command) -> QPushButton:
    button = QPushButton(text)
    button.clicked.connect(lambda _checked=False: command())
    return button


@dataclass
class TransformedTrack:
    source_track: Track
    output_path: str
    title: str
    artist: str
    album: str
    year: Optional[int]
    label: str
    genre: str
    tags: list[str]
    status: str = "ready"
    imported_track_id: str = ""
    category: str = ""  # Category from 33rpm collection
    rating: int = 0  # 0-5 stars


@dataclass
class MagnifiedTrack:
    source_track: Optional[Track]
    source_path: str
    output_path: str
    title: str
    artist: str
    status: str = "ready"


class StarRatingWidget(QWidget):
    """Custom widget for displaying and editing star ratings (0-5)."""

    def __init__(self, initial_rating: int = 0):
        super().__init__()
        self.rating = initial_rating
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(2)

        self.star_buttons = []
        for i in range(5):
            btn = QPushButton("★" if i < initial_rating else "☆")
            btn.setMaximumWidth(30)
            btn.clicked.connect(lambda checked=False, star=i: self._set_rating(star + 1))
            self.star_buttons.append(btn)
            self.layout.addWidget(btn)
        self.layout.addStretch()

    def _set_rating(self, stars: int) -> None:
        self.rating = stars
        self._update_display()

    def _update_display(self) -> None:
        for i, btn in enumerate(self.star_buttons):
            btn.setText("★" if i < self.rating else "☆")

    def get_rating(self) -> int:
        return self.rating

    def set_rating(self, rating: int) -> None:
        self.rating = max(0, min(5, rating))
        self._update_display()


class EditTrackMetadataDialog(QDialog):
    """Dialog for editing category and rating for multiple tracks."""

    def __init__(
        self,
        parent: QWidget | None,
        tracks: list[TransformedTrack],
        available_categories: list[str],
    ):
        super().__init__(parent)
        self.setWindowTitle("Edit Category & Rating")
        self.setMinimumWidth(500)
        self.tracks = tracks
        self.available_categories = available_categories

        layout = QVBoxLayout(self)

        # Info label
        track_names = ", ".join(t.title for t in tracks[:3])
        suffix = f" and {len(tracks) - 3} more" if len(tracks) > 3 else ""
        info_label = QLabel(
            f"Editing {len(tracks)} track(s):\n{track_names}{suffix}"
        )
        layout.addWidget(info_label)

        # Category section
        layout.addWidget(QLabel("Category (from 33 RPM collection):"))
        category_layout = QHBoxLayout()
        self.category_combo = QComboBox()
        self.category_combo.addItem("")  # Empty option
        for cat in available_categories:
            self.category_combo.addItem(cat)
        category_layout.addWidget(self.category_combo)
        category_layout.addStretch()
        layout.addLayout(category_layout)

        # Rating section
        layout.addWidget(QLabel("Rating:"))
        rating_layout = QHBoxLayout()
        self.rating_widget = StarRatingWidget()
        rating_layout.addWidget(self.rating_widget)
        rating_layout.addStretch()
        layout.addLayout(rating_layout)

        # Options: apply to all or individually
        layout.addSpacing(10)
        apply_label = QLabel("Apply to all selected tracks:")
        layout.addWidget(apply_label)

        apply_layout = QHBoxLayout()
        self.apply_category_check = QPushButton("Apply Category")
        self.apply_category_check.setCheckable(True)
        self.apply_category_check.setChecked(True)
        apply_layout.addWidget(self.apply_category_check)

        self.apply_rating_check = QPushButton("Apply Rating")
        self.apply_rating_check.setCheckable(True)
        self.apply_rating_check.setChecked(True)
        apply_layout.addWidget(self.apply_rating_check)
        apply_layout.addStretch()
        layout.addLayout(apply_layout)

        # Buttons
        layout.addSpacing(10)
        button_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        button_box.accepted.connect(self._on_accept)
        button_box.rejected.connect(self.reject)
        layout.addWidget(button_box)

    def _on_accept(self) -> None:
        """Apply changes to selected tracks."""
        if self.apply_category_check.isChecked():
            category = self.category_combo.currentText()
            for track in self.tracks:
                track.category = category

        if self.apply_rating_check.isChecked():
            rating = self.rating_widget.get_rating()
            for track in self.tracks:
                track.rating = rating

        self.accept()


class To33RpmFeature(ConfigSubtabFeature):
    name = "to_33rpm"
    config_tab_title = "To 33RPM"

    def __init__(self):
        self.root: QWidget | None = None
        self.controller = None

        configured_output_dir = (settings.TO_33RPM_OUTPUT_DIR or "").strip()
        if not configured_output_dir:
            configured_output_dir = str(Path.cwd() / "to_33rpm_outputs")
        self.output_dir_var = BoundValue(configured_output_dir)
        self.status_var = BoundValue(
            "Select tracks, transform to 33 RPM, preview, then import to Rekordbox."
        )

        self.tracks_list: TracksList | None = None
        self.preview_tree: SortableTable | None = None
        self.magnifier_tracks_list: TracksList | None = None
        self.magnifier_files_list: QListWidget | None = None
        self.magnifier_tree: SortableTable | None = None
        self.magnifier_files: list[Path] = []
        self._magnified_tracks: list[MagnifiedTrack] = []

        self.transform_btn: QPushButton | None = None
        self.preview_btn: QPushButton | None = None
        self.stop_preview_btn: QPushButton | None = None
        self.import_btn: QPushButton | None = None
        self.magnify_btn: QPushButton | None = None
        self.magnifier_import_btn: QPushButton | None = None
        self.magnifier_busy = False
        self.player_seek_scale: QSlider | None = None
        self.player_time_var = BoundValue("00:00 / 00:00")

        self._is_busy = False
        self._transformed_tracks: list[TransformedTrack] = []
        self._cleanup_lock = threading.Lock()
        self._generated_output_paths: set[str] = set()
        self._imported_output_paths: set[str] = set()
        self._shutdown_hook_registered = False
        self._player_after_id = None  # QTimer of the running preview clock
        self._is_dragging_seek = False
        self._player_duration_seconds = 0.0
        self._player_current_file = ""
        self._sd = None
        self._player_backend_available = False
        self._player_audio: np.ndarray | None = None
        self._player_sample_rate = 0
        self._player_total_frames = 0
        self._player_frame_pos = 0
        self._player_stream = None
        self._player_state_lock = threading.Lock()
        self._available_categories: list[str] = []
        self._init_preview_player_backend()

    def build_main_tab(self, context: FeatureContext) -> Optional[QWidget]:
        self.root = context.root
        self.controller = context.controller

        self._register_shutdown_hook()
        self._cleanup_stale_unimported_outputs()

        main_frame = QWidget()
        context.notebook.addTab(main_frame, "To 33RPM")

        main_layout = QVBoxLayout(main_frame)
        main_layout.setContentsMargins(0, 0, 0, 0)
        subtabs = QTabWidget()
        main_layout.addWidget(subtabs)
        collection_files_tab = QWidget()
        magnifier_tab = QWidget()
        subtabs.addTab(collection_files_tab, "Collection files")
        subtabs.addTab(magnifier_tab, "Magnify ripped 33 rpm")

        self._create_widgets(collection_files_tab)
        self._create_magnifier_widgets(magnifier_tab)
        if self.controller is not None:
            self.controller.register_collection_loaded_callbacks(
                self._on_collection_loaded
            )
            self._on_collection_loaded(self.controller.get_tracks())

        return main_frame

    def _create_config_widgets(self, context: FeatureContext, parent: QWidget) -> None:
        page = QVBoxLayout(parent)
        page.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)

        wrapper = QGroupBox("To 33RPM Output")
        grid = QGridLayout(wrapper)
        grid.setHorizontalSpacing(SPACE_SM)
        grid.setVerticalSpacing(SPACE_SM)
        grid.setColumnStretch(1, 1)

        grid.addWidget(QLabel("Output folder:"), 0, 0)
        grid.addWidget(bind_line_edit(self.output_dir_var, QLineEdit()), 0, 1)
        grid.addWidget(_button("Choose Folder", self._choose_output_dir), 0, 2)

        grid.addWidget(
            accent_button("Apply", on_click=self._apply_output_dir_config), 1, 0, 1, 3
        )
        page.addWidget(wrapper)
        page.addStretch(1)

    def _create_widgets(self, parent: QWidget) -> None:
        page = QVBoxLayout(parent)
        page.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)
        page.setSpacing(SPACE_SM)

        controls = QGroupBox("Processing")
        controls_layout = QVBoxLayout(controls)
        controls_layout.setSpacing(SPACE_SM)
        controls_layout.addWidget(
            dim_label("Output folder is configured in Configuration > To 33RPM.")
        )
        self.transform_btn = accent_button(
            "Transform Selected to 33 RPM", on_click=self.transform_selected_tracks
        )
        transform_row = QHBoxLayout()
        transform_row.addWidget(self.transform_btn)
        transform_row.addStretch(1)
        controls_layout.addLayout(transform_row)
        page.addWidget(controls)

        page.addWidget(
            dim_label(
                "Step 1: Select tracks from your Rekordbox collection. "
                "Step 2: Transform them. Step 3: Preview transformed tracks. "
                "Step 4: Import selected transformed tracks."
            )
        )

        body = QSplitter(Qt.Orientation.Vertical)
        body.setChildrenCollapsible(False)

        source_frame = QGroupBox("Rekordbox Collection (multiselect)")
        source_layout = QVBoxLayout(source_frame)
        self.tracks_list = TracksList(
            columns=[
                ("name", 300),
                ("artist", 210),
                ("album", 180),
                ("genre", 120),
                ("bpm", 80),
                ("file_path", 360),
            ],
            multiselect=True,
            on_select=self._on_source_track_selected,
        )
        source_layout.addWidget(self.tracks_list)

        transformed_frame = QGroupBox("Transformed Tracks Preview / Import (multiselect)")
        transformed_layout = QVBoxLayout(transformed_frame)
        transformed_layout.setSpacing(SPACE_SM)

        self.preview_tree = SortableTable(
            columns=[
                ("Transformed Title", 260),
                ("Artist", 180),
                ("Album", 160),
                ("Genre", 90),
                ("Category", 120),
                ("Rating", 70),
                ("Output File", 300),
                ("Status", 100),
                ("Imported Track ID", 100),
            ],
            selectmode="extended",
            height=14,
        )
        transformed_layout.addWidget(self.preview_tree, 1)

        actions = QHBoxLayout()
        actions.setSpacing(SPACE_SM)
        self.preview_btn = _button("Play Selected", self.play_selected_preview)
        actions.addWidget(self.preview_btn)
        self.stop_preview_btn = _button("Stop", self.stop_preview)
        actions.addWidget(self.stop_preview_btn)
        edit_btn = _button("Edit Category & Rating", self.edit_selected_metadata)
        actions.addWidget(edit_btn)
        actions.addStretch(1)
        self.import_btn = accent_button(
            "Import Selected to Rekordbox", on_click=self.import_selected_to_rekordbox
        )
        actions.addWidget(self.import_btn)
        transformed_layout.addLayout(actions)

        self.player_seek_scale = QSlider(Qt.Orientation.Horizontal)
        self.player_seek_scale.setRange(0, 100 * _SEEK_STEPS_PER_SECOND)
        self.player_seek_scale.sliderPressed.connect(self._on_seek_press)
        self.player_seek_scale.sliderReleased.connect(self._on_seek_release)
        transformed_layout.addWidget(self.player_seek_scale)

        time_label = bind_label(self.player_time_var, dim_label(""))
        time_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        transformed_layout.addWidget(time_label)

        body.addWidget(source_frame)
        body.addWidget(transformed_frame)
        body.setStretchFactor(0, 3)
        body.setStretchFactor(1, 2)
        page.addWidget(body, 1)

        page.addWidget(bind_label(self.status_var, dim_label("")))

    def _create_magnifier_widgets(self, parent: QWidget) -> None:
        page = QVBoxLayout(parent)
        page.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)
        page.setSpacing(SPACE_SM)

        sources = QSplitter(Qt.Orientation.Horizontal)
        sources.setChildrenCollapsible(False)

        collection_frame = QGroupBox("Rekordbox collection (genre/category matching 33)")
        collection_layout = QVBoxLayout(collection_frame)
        self.magnifier_tracks_list = TracksList(
            columns=[
                ("name", 230),
                ("artist", 170),
                ("genre", 120),
                ("tags", 180),
                ("file_path", 300),
            ],
            multiselect=True,
            tree_height=8,
        )
        collection_layout.addWidget(self.magnifier_tracks_list)
        sources.addWidget(collection_frame)

        local_frame = QGroupBox("Local audio files")
        local_layout = QVBoxLayout(local_frame)
        local_layout.setSpacing(SPACE_SM)
        file_actions = QHBoxLayout()
        file_actions.setSpacing(SPACE_XS)
        file_actions.addWidget(_button("Choose Files", self._choose_magnifier_files))
        file_actions.addWidget(_button("Remove Selected", self._remove_magnifier_files))
        file_actions.addStretch(1)
        local_layout.addLayout(file_actions)
        self.magnifier_files_list = QListWidget()
        self.magnifier_files_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        local_layout.addWidget(self.magnifier_files_list, 1)
        sources.addWidget(local_frame)
        sources.setStretchFactor(0, 3)
        sources.setStretchFactor(1, 2)
        page.addWidget(sources, 1)

        select_actions = QHBoxLayout()
        select_actions.setSpacing(SPACE_MD)
        self.magnify_btn = accent_button("Magnify Selected", on_click=self.magnify_selected)
        select_actions.addWidget(self.magnify_btn)
        select_actions.addWidget(dim_label("Select collection tracks and/or local files above."))
        select_actions.addStretch(1)
        page.addLayout(select_actions)

        results_frame = QGroupBox("Preview and select magnified tracks to import")
        results_layout = QVBoxLayout(results_frame)
        results_layout.setSpacing(SPACE_SM)
        self.magnifier_tree = SortableTable(
            columns=[
                ("Track", 220),
                ("Artist", 160),
                ("Source File", 300),
                ("Magnified File", 300),
                ("Status", 130),
            ],
            selectmode="extended",
            height=7,
        )
        results_layout.addWidget(self.magnifier_tree, 1)

        actions = QHBoxLayout()
        actions.setSpacing(SPACE_SM)
        actions.addWidget(_button("Play Selected", self.play_selected_magnified))
        actions.addWidget(_button("Stop", self.stop_preview))
        actions.addStretch(1)
        self.magnifier_import_btn = _button("Import to Rekordbox", self.import_selected_magnified)
        actions.addWidget(self.magnifier_import_btn)
        results_layout.addLayout(actions)
        page.addWidget(results_frame, 2)

        page.addWidget(bind_label(self.status_var, dim_label("")))

    def _choose_magnifier_files(self) -> None:
        selected = ask_open_filenames(
            self.root,
            title="Select audio files to magnify",
            filetypes=[
                ("Audio", "*.mp3 *.wav *.flac *.ogg *.m4a *.aac"),
                ("All files", "*.*"),
            ],
        )
        for raw_path in selected:
            path = Path(raw_path)
            if path not in self.magnifier_files:
                self.magnifier_files.append(path)
                if self.magnifier_files_list is not None:
                    self.magnifier_files_list.addItem(str(path))

    def _remove_magnifier_files(self) -> None:
        if self.magnifier_files_list is None:
            return
        selected = sorted(
            self.magnifier_files_list.row(item)
            for item in self.magnifier_files_list.selectedItems()
        )
        for index in reversed(selected):
            self.magnifier_files_list.takeItem(index)
            del self.magnifier_files[index]

    @staticmethod
    def _matches_33rpm_category(track: Track) -> bool:
        category_text = " ".join([track.genre or "", *(track.tags or [])])
        return re.search(r"33", category_text, flags=re.IGNORECASE) is not None

    @staticmethod
    def _audio_export_format(source_path: Path) -> str:
        formats = {".aac": "adts", ".m4a": "ipod"}
        return formats.get(source_path.suffix.lower(), source_path.suffix.lstrip("."))

    def _choose_output_dir(self) -> None:
        selected = ask_directory(
            self.root, title="Select output folder for 33 RPM files"
        )
        if selected:
            cleaned = selected.strip()
            self.output_dir_var.set(cleaned)
            persist_setting("TO_33RPM_OUTPUT_DIR", cleaned)

    def _apply_output_dir_config(self) -> None:
        configured = self.output_dir_var.get().strip()
        if not configured:
            self._show_error(
                "Missing output folder",
                "Please choose a valid output folder for To 33RPM.",
            )
            return

        self.output_dir_var.set(configured)
        persist_setting("TO_33RPM_OUTPUT_DIR", configured)
        self.status_var.set("To 33RPM output folder updated.")

    def _on_collection_loaded(self, tracks: list[Track]) -> None:
        if self.tracks_list is not None:
            self.tracks_list.set_tracks(self._filter_source_tracks(tracks))
        if self.magnifier_tracks_list is not None:
            matching_tracks = [
                track for track in tracks if self._matches_33rpm_category(track)
            ]
            self.magnifier_tracks_list.set_tracks(matching_tracks)
            self._extract_33rpm_categories(matching_tracks)

    def _extract_33rpm_categories(self, tracks: list[Track]) -> None:
        """Extract unique categories/genres matching 33rpm pattern from tracks."""
        categories = set()
        for track in tracks:
            if track.genre and re.search(r"33", track.genre, flags=re.IGNORECASE):
                categories.add(track.genre)
            for tag in (track.tags or []):
                if tag and re.search(r"33", tag, flags=re.IGNORECASE):
                    categories.add(tag)
        self._available_categories = sorted(list(categories))

    def magnify_selected(self) -> None:
        if self.magnifier_busy or self._is_busy:
            return

        sources: list[tuple[Optional[Track], Path]] = []
        if self.magnifier_tracks_list is not None:
            selected_tracks = self.magnifier_tracks_list.get_selected_tracks()
            unresolved_tracks = [
                track.display_name
                for track in selected_tracks
                if self._resolve_source_path(track) is None
            ]
            if unresolved_tracks:
                self._show_error(
                    "Collection audio file missing",
                    "Cannot locate the audio file for:\n" + unresolved_tracks[0],
                )
                return
            for track in selected_tracks:
                source_path = self._resolve_source_path(track)
                if source_path is not None:
                    sources.append((track, Path(source_path)))

        sources.extend((None, path) for path in self.magnifier_files)
        if not sources:
            self._show_error(
                "No audio selected",
                "Select a matching collection track or choose one or more local audio files.",
            )
            return

        invalid = [
            str(path)
            for _, path in sources
            if not path.is_file()
            or path.suffix.lower() not in settings.AUDIO_FILES_EXTENSIOINS
        ]
        if invalid:
            self._show_error(
                "Invalid audio file",
                f"Selected input is missing or unsupported:\n{invalid[0]}",
            )
            return

        output_dir_value = self.output_dir_var.get().strip()
        if not output_dir_value:
            self._show_error("Missing output folder", "Please choose an output folder.")
            return
        output_dir = Path(output_dir_value)

        self._set_magnifier_busy(True)
        self.status_var.set(f"Magnifying {len(sources)} selected audio file(s)...")
        threading.Thread(
            target=self._magnify_worker,
            args=(sources, output_dir),
            daemon=True,
        ).start()

    def _magnify_worker(
        self,
        sources: list[tuple[Optional[Track], Path]],
        output_dir: Path,
    ) -> None:
        magnified: list[MagnifiedTrack] = []
        errors: list[str] = []
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            errors.append(f"Cannot create output folder {output_dir}: {exc}")

        if not errors:
            for index, (track, source_path) in enumerate(sources, start=1):
                if self.root is not None:
                    self.status_var.set(f"[{index}/{len(sources)}] Magnifying {source_path.name}...")
                output_path: Path | None = None
                try:
                    audio = read_audiosegment(str(source_path))
                    normalized = normalize_audio_peak(audio, target_peak_db=-1.0)
                    processed = truncate_silence(
                        normalized,
                        silence_threshold=settings.TRUNCATE_SILENCE_TRESHOLD,
                        chunk_size=settings.TRUNCATE_SILENCE_CHUNK_SIZE,
                    )
                    processed = self._enhance_audio_segment(processed)
                    output_path = self._new_magnified_path(output_dir, source_path)
                    write_audiosegment(
                        processed,
                        str(output_path),
                        format=self._audio_export_format(source_path),
                        source_path=str(source_path),
                    )
                    if source_path.suffix.lower() == ".mp3":
                        copy_mp3_metadata(str(source_path), str(output_path))

                    magnified.append(
                        MagnifiedTrack(
                            source_track=track,
                            source_path=str(source_path),
                            output_path=str(output_path),
                            title=track.name if track is not None else source_path.stem,
                            artist=track.artist if track is not None else "",
                        )
                    )
                except Exception as exc:
                    if output_path is not None and output_path.exists():
                        try:
                            output_path.unlink()
                        except OSError as cleanup_exc:
                            errors.append(
                                f"Could not remove incomplete output {output_path}: "
                                f"{cleanup_exc}"
                            )
                    errors.append(f"{source_path}: {exc}")

        if self.root is not None:
            call_in_ui(self._on_magnify_done, magnified, errors)

    @staticmethod
    def _new_magnified_path(output_dir: Path, source_path: Path) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)
        candidate = output_dir / f"{source_path.stem}_magnified{source_path.suffix}"
        index = 1
        while candidate.exists():
            candidate = output_dir / (
                f"{source_path.stem}_magnified_{index}{source_path.suffix}"
            )
            index += 1
        return candidate

    def _on_magnify_done(
        self, magnified: list[MagnifiedTrack], errors: list[str]
    ) -> None:
        self._magnified_tracks.extend(magnified)
        self._render_magnified_rows()
        self._set_magnifier_busy(False)
        self.status_var.set(
            f"Magnification complete. Success: {len(magnified)}, Failed: {len(errors)}."
        )
        if errors:
            details = "\n".join(errors[:10])
            suffix = "\n..." if len(errors) > 10 else ""
            QMessageBox.warning(
                self.root,
                "Some files could not be magnified",
                f"{len(errors)} file(s) failed:\n{details}{suffix}",
            )

    def _set_magnifier_busy(self, busy: bool) -> None:
        self.magnifier_busy = busy
        if self.magnify_btn is not None:
            self.magnify_btn.setEnabled(not busy)
        if self.magnifier_import_btn is not None:
            self.magnifier_import_btn.setEnabled(not busy)
        if self.transform_btn is not None:
            self.transform_btn.setEnabled(not busy)
        if self.import_btn is not None:
            self.import_btn.setEnabled(not busy)

    def _render_magnified_rows(self) -> None:
        if self.magnifier_tree is None:
            return
        self.magnifier_tree.clear()
        for index, item in enumerate(self._magnified_tracks):
            self.magnifier_tree.insert(
                item_id=str(index),
                values=(
                    item.title,
                    item.artist,
                    item.source_path,
                    item.output_path,
                    item.status,
                ),
            )

    def _get_selected_magnified_items(self) -> list[MagnifiedTrack]:
        if self.magnifier_tree is None:
            return []
        selected: list[MagnifiedTrack] = []
        for item_id in self.magnifier_tree.get_selection():
            try:
                index = int(item_id)
            except ValueError:
                continue
            if 0 <= index < len(self._magnified_tracks):
                selected.append(self._magnified_tracks[index])
        return selected

    def play_selected_magnified(self) -> None:
        selected = self._get_selected_magnified_items()
        if not selected:
            self._show_error("No track selected", "Select a magnified track to preview.")
            return
        item = selected[0]
        self._play_preview_file(item.output_path, item.title)

    def import_selected_magnified(self) -> None:
        if self.magnifier_busy or self._is_busy:
            return
        selected = self._get_selected_magnified_items()
        if not selected:
            self._show_error(
                "No magnified tracks selected",
                "Select one or more magnified tracks to import.",
            )
            return

        replacements = [item for item in selected if item.source_track is not None]
        if replacements and QMessageBox.question(
            self.root,
            "Replace collection audio?",
            "The selected collection tracks will have their original audio files "
            "replaced in place. This cannot be undone. Continue?",
        ) != QMessageBox.StandardButton.Yes:
            return

        self._set_magnifier_busy(True)
        self.status_var.set(f"Importing {len(selected)} magnified track(s)...")
        threading.Thread(
            target=self._import_magnified_worker,
            args=(selected,),
            daemon=True,
        ).start()

    def _import_magnified_worker(self, selected: list[MagnifiedTrack]) -> None:
        imported_local = 0
        replaced_collection = 0
        errors: list[str] = []
        for index, item in enumerate(selected, start=1):
            if self.root is not None:
                self.status_var.set(f"[{index}/{len(selected)}] Importing {item.title}...")
            try:
                if item.source_track is None:
                    with RekordboxDAO() as dao:
                        dao.add_audio_file_as_track(item.output_path)
                    self._track_imported_output(item.output_path)
                    item.status = "imported"
                    imported_local += 1
                else:
                    source_path = Path(item.source_path)
                    if not source_path.is_file():
                        raise FileNotFoundError(
                            f"Collection audio file not found: {source_path}"
                        )
                    temp_path = source_path.with_name(
                        f".{source_path.stem}.{uuid4().hex}.tmp{source_path.suffix}"
                    )
                    try:
                        shutil.copy2(item.output_path, temp_path)
                        os.replace(temp_path, source_path)
                    finally:
                        if temp_path.exists():
                            temp_path.unlink()
                    item.status = "replaced"
                    replaced_collection += 1
            except Exception as exc:
                item.status = "import failed"
                errors.append(f"{item.title}: {exc}")

        if self.root is not None:
            call_in_ui(
                self._on_magnified_import_done, imported_local, replaced_collection, errors
            )

    def _on_magnified_import_done(
        self, imported_local: int, replaced_collection: int, errors: list[str]
    ) -> None:
        self._render_magnified_rows()
        self._set_magnifier_busy(False)
        self.status_var.set(
            f"Import complete. Added: {imported_local}, replaced: {replaced_collection}, "
            f"Failed: {len(errors)}."
        )
        if imported_local and self.controller is not None:
            self.controller.refresh_collection()
        if errors:
            details = "\n".join(errors[:10])
            suffix = "\n..." if len(errors) > 10 else ""
            QMessageBox.warning(
                self.root,
                "Some tracks could not be imported",
                f"{len(errors)} track(s) failed:\n{details}{suffix}",
            )
        else:
            QMessageBox.information(
                self.root,
                "Import complete",
                f"Added {imported_local} local file(s) and replaced "
                f"{replaced_collection} collection file(s).",
            )

    @staticmethod
    def _normalize_text(value: str) -> str:
        return re.sub(r"\s+", " ", (value or "").strip()).lower()

    @classmethod
    def _extract_base_title_if_33rpm(cls, title: str) -> Optional[str]:
        raw = (title or "").strip()
        # Accept "(33rpm)" and "(33 rpm)" at end of title (case-insensitive)
        match = re.match(r"^(.*)\(\s*33\s*rpm\s*\)\s*$", raw, flags=re.IGNORECASE)
        if not match:
            return None
        base = match.group(1).strip()
        return base or None

    @classmethod
    def _filter_source_tracks(cls, tracks: list[Track]) -> list[Track]:
        # Build set of base titles that already have a "(33 rpm)" transformed version
        base_titles_with_33: set[str] = set()
        for track in tracks:
            base = cls._extract_base_title_if_33rpm(track.name or "")
            if base:
                base_titles_with_33.add(cls._normalize_text(base))

        filtered: list[Track] = []
        for track in tracks:
            title = track.name or ""
            norm_title = cls._normalize_text(title)
            norm_genre = cls._normalize_text(track.genre or "")

            # 1) Exclude tracks with genre "33 rpm"
            if norm_genre == "33 rpm":
                continue

            # 2) Exclude explicit transformed variants, e.g. "track (33rpm)"
            if cls._extract_base_title_if_33rpm(title):
                continue

            # 3) Exclude original tracks when transformed counterpart exists
            if norm_title in base_titles_with_33:
                continue

            filtered.append(track)

        return filtered

    def _on_source_track_selected(self, _track: Optional[Track]) -> None:
        if self.tracks_list is None:
            return
        selected_count = len(self.tracks_list.get_selected_tracks())
        self.status_var.set(f"Selected {selected_count} source track(s).")

    def _set_busy(self, busy: bool, status: str = "") -> None:
        self._is_busy = busy
        if status:
            self.status_var.set(status)

        for button in (
            self.transform_btn,
            self.preview_btn,
            self.import_btn,
            self.magnify_btn,
            self.magnifier_import_btn,
        ):
            if button is not None:
                button.setEnabled(not busy)
        if self.stop_preview_btn is not None:
            self.stop_preview_btn.setEnabled(True)

    def transform_selected_tracks(self) -> None:
        if self._is_busy or self.magnifier_busy:
            return
        if self.tracks_list is None:
            return

        selected_tracks = self.tracks_list.get_selected_tracks()
        if not selected_tracks:
            self._show_error(
                "No tracks selected", "Please select one or more tracks first."
            )
            return

        output_dir = self.output_dir_var.get().strip()
        if not output_dir:
            self._show_error("Missing output folder", "Please choose an output folder.")
            return

        self._set_busy(
            True, f"Transforming {len(selected_tracks)} track(s) to 33 RPM..."
        )
        worker = threading.Thread(
            target=self._transform_worker,
            args=(selected_tracks, output_dir),
            daemon=True,
        )
        worker.start()

    def _transform_worker(self, tracks: list[Track], output_dir: str) -> None:
        transformed: list[TransformedTrack] = []
        errors: list[str] = []

        os.makedirs(output_dir, exist_ok=True)

        for index, track in enumerate(tracks, start=1):
            source_path = self._resolve_source_path(track)
            if source_path is None:
                errors.append(f"{track.display_name}: missing local file path")
                continue

            if self.root is not None:
                self.status_var.set(f"[{index}/{len(tracks)}] Transforming {track.display_name}...")

            try:
                input_path = Path(source_path)
                audio, meta = read_audio(input_path)
                processed = emulate_45_played_at_33(
                    audio,
                    ProcessConfig(
                        method="polyphase", normalize=True, target_peak_dbfs=-1.0
                    ),
                )
                processed = self._apply_enhancer_chain(processed, meta.sample_rate)

                transformed_title = f"{(track.name or '').strip()} (33 rpm)".strip()
                source_title = (track.name or "").strip()
                source_artist = (track.artist or "").strip()
                source_album = (track.album or "").strip()
                source_year = track.year
                source_label = (track.label or "").strip()
                source_genre = (track.genre or "").strip()

                output_path = self._build_output_path(
                    output_dir=Path(output_dir),
                    base_title=transformed_title,
                    track_id=track.id,
                )
                write_audio(output_path, processed, meta)

                write_audio_metadata(
                    file_path=output_path,
                    title=transformed_title,
                    artist=source_artist,
                    album=source_album,
                    year=source_year,
                    label=source_label,
                    genre="33 rpm",
                    bpm=track.bpm,
                )

                transformed.append(
                    TransformedTrack(
                        source_track=track,
                        output_path=str(output_path),
                        title=transformed_title,
                        artist=source_artist,
                        album=source_album,
                        year=source_year,
                        label=source_label,
                        genre="33 rpm",
                        tags=self._build_transformed_tags(track),
                    )
                )
                self._track_generated_output(str(output_path))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{track.display_name}: {exc}")

        if self.root is not None:
            call_in_ui(self._on_transform_done, transformed, errors)

    @staticmethod
    def _apply_enhancer_chain(audio: np.ndarray, sample_rate: int) -> np.ndarray:
        return apply_enhancer_chain(audio, sample_rate)

    @classmethod
    def _enhance_audio_segment(cls, audio: AudioSegment) -> AudioSegment:
        samples = np.array(audio.get_array_of_samples())
        channels = audio.channels
        if channels > 1:
            samples = samples.reshape((-1, channels))
        scale = float(1 << (8 * audio.sample_width - 1))
        enhanced = cls._apply_enhancer_chain(
            samples.astype(np.float64) / scale,
            audio.frame_rate,
        )
        clipped = np.clip(enhanced, -1.0, 1.0)
        pcm = (clipped * (scale - 1.0)).astype(samples.dtype)
        if channels > 1:
            pcm = pcm.reshape(-1)
        return audio._spawn(pcm.tobytes())

    def _on_transform_done(
        self,
        transformed: list[TransformedTrack],
        errors: list[str],
    ) -> None:
        self._transformed_tracks = transformed
        self._render_transformed_rows()
        self._set_busy(False)

        success_count = len(transformed)
        failed_count = len(errors)
        self.status_var.set(
            f"Transformation completed. Success: {success_count}, Failed: {failed_count}."
        )

        if failed_count > 0:
            details = "\n".join(errors[:10])
            suffix = "\n..." if len(errors) > 10 else ""
            QMessageBox.warning(
                self.root,
                "Some tracks failed",
                f"{failed_count} track(s) failed during transformation:\n{details}{suffix}",
            )

    def _render_transformed_rows(self) -> None:
        if self.preview_tree is None:
            return

        self.preview_tree.clear()

        for idx, item in enumerate(self._transformed_tracks):
            rating_display = "★" * item.rating if item.rating > 0 else "☆☆☆☆☆"
            self.preview_tree.insert(
                item_id=str(idx),
                values=(
                    item.title,
                    item.artist,
                    item.album,
                    item.genre,
                    item.category,
                    rating_display,
                    item.output_path,
                    item.status,
                    item.imported_track_id,
                ),
            )

    def _get_selected_transformed_items(self) -> list[TransformedTrack]:
        if self.preview_tree is None:
            return []

        selected: list[TransformedTrack] = []
        for item_id in self.preview_tree.get_selection():
            try:
                index = int(item_id)
            except ValueError:
                continue
            if 0 <= index < len(self._transformed_tracks):
                selected.append(self._transformed_tracks[index])
        return selected

    def edit_selected_metadata(self) -> None:
        """Open dialog to edit category and rating for selected tracks."""
        selected = self._get_selected_transformed_items()
        if not selected:
            self._show_error(
                "No tracks selected",
                "Please select one or more tracks to edit.",
            )
            return

        dialog = EditTrackMetadataDialog(
            self.root,
            selected,
            self._available_categories,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._render_transformed_rows()
            self.status_var.set(f"Updated {len(selected)} track(s).")

    def play_selected_preview(self) -> None:
        selected = self._get_selected_transformed_items()
        if not selected:
            self._show_error(
                "No transformed track selected",
                "Select one transformed track to preview.",
            )
            return

        candidate = selected[0]
        self._play_preview_file(candidate.output_path, candidate.title)

    def _play_preview_file(self, path: str, title: str) -> None:
        if not os.path.exists(path):
            self._show_error("Missing file", f"Audio file not found:\n{path}")
            return

        self._player_current_file = path
        if not self._load_preview_audio(path):
            self._show_error(
                "Preview failed",
                "Unable to load this file for preview playback.",
            )
            return

        self._set_seek_position(0.0)
        self._update_player_time_label(0.0)

        try:
            self._start_preview_stream(start_seconds=0.0)
            self.status_var.set(f"Previewing: {title}")
            self._start_player_clock()
        except Exception as exc:  # noqa: BLE001
            self._show_error("Preview failed", str(exc))

    def stop_preview(self) -> None:
        self._stop_preview_stream()
        self._stop_player_clock()
        self._player_frame_pos = 0
        self._set_seek_position(0.0)
        self._update_player_time_label(0.0)
        self.status_var.set("Preview stopped.")

    def import_selected_to_rekordbox(self) -> None:
        if self._is_busy or self.magnifier_busy:
            return

        selected = self._get_selected_transformed_items()
        if not selected:
            self._show_error(
                "No transformed tracks selected",
                "Please select one or more transformed tracks to import.",
            )
            return

        self._set_busy(
            True, f"Importing {len(selected)} transformed track(s) to Rekordbox..."
        )
        worker = threading.Thread(
            target=self._import_worker,
            args=(selected,),
            daemon=True,
        )
        worker.start()

    def _import_worker(self, selected: list[TransformedTrack]) -> None:
        imported = 0
        failed: list[str] = []
        warnings: list[str] = []

        for index, item in enumerate(selected, start=1):
            if self.root is not None:
                self.status_var.set(f"[{index}/{len(selected)}] Importing {item.title}...")

            try:
                metadata_warning_for_item = False
                with RekordboxDAO() as dao:
                    added_track = dao.add_audio_file_as_track(item.output_path)
                    added_track_id = str(added_track.ID)
                    try:
                        dao.set_track_metadata_in_rekordbox(
                            track_id=added_track_id,
                            title=item.title,
                            artist=item.artist,
                            album=item.album,
                            label=item.label,
                            year=item.year,
                            genre=item.genre,
                            tags=item.tags,
                        )
                        # Apply category if set (as genre if not already set)
                        if item.category:
                            try:
                                dao.update_info_of_track(
                                    added_track_id,
                                    genre=item.category,
                                )
                            except Exception:
                                pass  # Genre might already be set, that's ok

                        # Apply rating if set
                        if item.rating > 0:
                            try:
                                dao.update_info_of_track(
                                    added_track_id,
                                    rating=item.rating,
                                )
                            except Exception:
                                pass  # Rating update is optional

                    except Exception as metadata_exc:  # noqa: BLE001
                        metadata_warning_for_item = True
                        warnings.append(f"{item.title}: metadata update failed ({metadata_exc})")

                item.imported_track_id = added_track_id
                item.status = (
                    "imported (metadata warning)"
                    if metadata_warning_for_item
                    else "imported"
                )
                self._track_imported_output(item.output_path)
                imported += 1
            except Exception as exc:  # noqa: BLE001
                item.status = "import failed"
                failed.append(f"{item.title}: {exc}")

        if self.root is not None:
            call_in_ui(self._on_import_done, imported, failed, warnings)

    def _on_import_done(self, imported: int, failed: list[str], warnings: list[str]) -> None:
        self._render_transformed_rows()
        self._set_busy(False)

        failed_count = len(failed)
        warning_count = len(warnings)
        self.status_var.set(
            f"Rekordbox import finished. Imported: {imported}, Failed: {failed_count}, Warnings: {warning_count}."
        )

        if self.controller is not None:
            self.controller.refresh_collection()

        if failed_count > 0:
            details = "\n".join(failed[:10])
            suffix = "\n..." if len(failed) > 10 else ""
            QMessageBox.warning(
                self.root,
                "Import partially failed",
                f"{failed_count} import(s) failed:\n{details}{suffix}",
            )
        elif warning_count > 0:
            details = "\n".join(warnings[:10])
            suffix = "\n..." if len(warnings) > 10 else ""
            QMessageBox.warning(
                self.root,
                "Import completed with warnings",
                f"All tracks were added to Rekordbox, but {warning_count} metadata update(s) failed:\n{details}{suffix}",
            )
        else:
            QMessageBox.information(
                self.root,
                "Import complete",
                f"Successfully imported {imported} transformed track(s) to Rekordbox.",
            )

    @staticmethod
    def _resolve_source_path(track: Track) -> Optional[str]:
        candidates = [track.file_path, track.org_folder_path]
        for candidate in candidates:
            if not candidate:
                continue
            path = str(candidate).strip()
            if path and Path(path).is_file():
                return path
        return None

    @staticmethod
    def _sanitize_filename_part(value: str) -> str:
        raw = (value or "").strip()
        if not raw:
            return "track"
        cleaned = re.sub(r'[<>:\\"/\\|?*]+', "_", raw)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
        return cleaned or "track"

    @staticmethod
    def _build_transformed_tags(track: Track) -> list[str]:
        source_tags = {
            str(tag).strip().lower(): str(tag).strip()
            for tag in (track.tags or [])
            if str(tag).strip()
        }

        transformed_tags = ["Not Tagged"]

        if "Vinyl Rip" in source_tags:
            transformed_tags.append("Vinyl Rip")
        if "Copyright Ok" in source_tags:
            transformed_tags.append("Copyright Ok")

        return transformed_tags

    def _build_output_path(
        self, output_dir: Path, base_title: str, track_id: str
    ) -> Path:
        output_dir.mkdir(parents=True, exist_ok=True)

        stem = self._sanitize_filename_part(base_title)
        candidate = output_dir / f"{stem}{OUTPUT_SUFFIX}"
        if not candidate.exists():
            return candidate

        suffix_candidate = output_dir / f"{stem}_{track_id}{OUTPUT_SUFFIX}"
        if not suffix_candidate.exists():
            return suffix_candidate

        idx = 1
        while True:
            indexed = output_dir / f"{stem}_{track_id}_{idx}{OUTPUT_SUFFIX}"
            if not indexed.exists():
                return indexed
            idx += 1

    def _show_error(self, title: str, details: str) -> None:
        QMessageBox.critical(self.root, title, details)

    def _register_shutdown_hook(self) -> None:
        if self._shutdown_hook_registered:
            return
        self._shutdown_hook_registered = True

        atexit.register(self._cleanup_unimported_outputs)

        if self.root is not None:
            self._close_watcher = _CloseWatcher(self._on_app_close, self.root)
            self.root.installEventFilter(self._close_watcher)

    def _on_app_close(self) -> None:
        # Runs on the main window's close event; the window then closes as usual.
        self.stop_preview()
        self._cleanup_unimported_outputs()

    def _load_pending_state(self) -> tuple[set[str], set[str]]:
        if not PENDING_33RPM_FILE.exists():
            return set(), set()

        try:
            payload = json.loads(PENDING_33RPM_FILE.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("Failed to read pending 33rpm cleanup file")
            return set(), set()

        generated = {
            str(path).strip()
            for path in payload.get("generated", [])
            if str(path).strip()
        }
        imported = {
            str(path).strip()
            for path in payload.get("imported", [])
            if str(path).strip()
        }
        return generated, imported

    def _save_pending_state(self) -> None:
        with self._cleanup_lock:
            payload = {
                "generated": sorted(self._generated_output_paths),
                "imported": sorted(self._imported_output_paths),
            }

        PENDING_33RPM_FILE.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )

    def _cleanup_stale_unimported_outputs(self) -> None:
        generated, imported = self._load_pending_state()
        pending = generated - imported
        if not pending:
            return

        for raw_path in sorted(pending):
            try:
                candidate = Path(raw_path)
                if candidate.exists() and candidate.is_file():
                    candidate.unlink()
            except Exception:
                logger.exception("Failed to remove stale 33rpm output: %s", raw_path)

        if PENDING_33RPM_FILE.exists():
            try:
                PENDING_33RPM_FILE.unlink()
            except Exception:
                logger.exception("Failed to delete pending 33rpm cleanup file")

    def _track_generated_output(self, output_path: str) -> None:
        clean = str(output_path or "").strip()
        if not clean:
            return

        with self._cleanup_lock:
            self._generated_output_paths.add(clean)

        self._save_pending_state()

    def _track_imported_output(self, output_path: str) -> None:
        clean = str(output_path or "").strip()
        if not clean:
            return

        with self._cleanup_lock:
            self._imported_output_paths.add(clean)

        self._save_pending_state()

    def _cleanup_unimported_outputs(self) -> None:
        with self._cleanup_lock:
            pending = self._generated_output_paths - self._imported_output_paths

        for raw_path in sorted(pending):
            try:
                candidate = Path(raw_path)
                if candidate.exists() and candidate.is_file():
                    candidate.unlink()
            except Exception:
                logger.exception("Failed to remove unimported 33rpm output: %s", raw_path)

        if PENDING_33RPM_FILE.exists():
            try:
                PENDING_33RPM_FILE.unlink()
            except Exception:
                logger.exception("Failed to delete pending 33rpm cleanup file")

    def _init_preview_player_backend(self) -> None:
        try:
            self._sd = importlib.import_module("sounddevice")
            self._player_backend_available = True
        except Exception:
            self._sd = None
            self._player_backend_available = False
            logger.info("sounddevice backend not available; preview disabled")

    @staticmethod
    def _format_timestamp(seconds: float) -> str:
        safe = max(0, int(round(seconds)))
        mins = safe // 60
        secs = safe % 60
        return f"{mins:02d}:{secs:02d}"

    def _set_seek_position(self, seconds: float) -> None:
        if self.player_seek_scale is None:
            return
        max_seconds = max(1.0, self._player_duration_seconds)
        clamped = max(0.0, min(seconds, max_seconds))
        self.player_seek_scale.blockSignals(True)
        self.player_seek_scale.setMaximum(int(round(max_seconds * _SEEK_STEPS_PER_SECOND)))
        self.player_seek_scale.setValue(int(round(clamped * _SEEK_STEPS_PER_SECOND)))
        self.player_seek_scale.blockSignals(False)

    def _update_player_time_label(self, current_seconds: float) -> None:
        current = self._format_timestamp(current_seconds)
        total = self._format_timestamp(self._player_duration_seconds)
        self.player_time_var.set(f"{current} / {total}")

    def _start_player_clock(self) -> None:
        self._stop_player_clock()
        if self.root is None:
            return

        def tick() -> None:
            if self.root is None:
                return

            with self._player_state_lock:
                if self._player_sample_rate > 0:
                    current = self._player_frame_pos / float(self._player_sample_rate)
                else:
                    current = 0.0

            current = max(0.0, min(current, max(self._player_duration_seconds, 0.0)))

            if not self._is_dragging_seek:
                self._set_seek_position(current)
                self._update_player_time_label(current)

            busy = self._is_preview_stream_active()

            if busy:
                self._player_after_id = call_later(250, tick)
            else:
                self._player_after_id = None

        tick()

    def _stop_player_clock(self) -> None:
        if self.root is not None and self._player_after_id is not None:
            try:
                self._player_after_id.stop()
            except Exception:
                logger.exception("Failed to cancel preview clock")
        self._player_after_id = None

    def _on_seek_press(self) -> None:
        self._is_dragging_seek = True

    def _on_seek_release(self) -> None:
        self._is_dragging_seek = False
        if self.player_seek_scale is None:
            return

        target = self.player_seek_scale.value() / _SEEK_STEPS_PER_SECOND
        self._seek_to(target)

    def _seek_to(self, target_seconds: float) -> None:
        if not self._player_backend_available or self._sd is None:
            self.status_var.set("Preview backend is unavailable. Install sounddevice.")
            return

        if not self._player_current_file:
            return

        if self._player_sample_rate <= 0 or self._player_audio is None:
            return

        try:
            max_seconds = max(0.0, self._player_duration_seconds)
            clamped = max(0.0, min(target_seconds, max_seconds))
            target_frame = int(round(clamped * self._player_sample_rate))
            target_frame = max(0, min(target_frame, self._player_total_frames))

            with self._player_state_lock:
                self._player_frame_pos = target_frame

            self._set_seek_position(clamped)
            self._update_player_time_label(clamped)
            self._start_player_clock()
        except Exception:
            logger.exception("Seek failed")

    def _load_preview_audio(self, file_path: str) -> bool:
        try:
            audio, meta = read_audio(Path(file_path))
        except Exception:
            logger.exception("Failed to read preview audio: %s", file_path)
            return False

        if audio.size == 0:
            return False

        work = np.asarray(audio, dtype=np.float32)
        if work.ndim == 1:
            work = np.expand_dims(work, axis=1)

        self._player_audio = work
        self._player_sample_rate = int(meta.sample_rate)
        self._player_total_frames = int(work.shape[0])
        self._player_duration_seconds = (
            float(self._player_total_frames) / float(self._player_sample_rate)
            if self._player_sample_rate > 0
            else 0.0
        )
        self._player_frame_pos = 0
        return True

    def _audio_stream_callback(self, outdata, frames, _time, _status) -> None:
        if self._player_audio is None:
            outdata.fill(0)
            raise self._sd.CallbackStop()

        with self._player_state_lock:
            start = self._player_frame_pos
            end = min(start + frames, self._player_total_frames)
            chunk = self._player_audio[start:end]
            self._player_frame_pos = end

        outdata.fill(0)
        if len(chunk) > 0:
            outdata[: len(chunk)] = chunk

        if end >= self._player_total_frames:
            raise self._sd.CallbackStop()

    def _start_preview_stream(self, start_seconds: float = 0.0) -> None:
        if not self._player_backend_available or self._sd is None:
            raise RuntimeError("sounddevice is not available for local preview")
        if self._player_audio is None or self._player_sample_rate <= 0:
            raise RuntimeError("No audio loaded for preview")

        self._stop_preview_stream()

        start_frame = int(round(max(0.0, start_seconds) * self._player_sample_rate))
        start_frame = max(0, min(start_frame, self._player_total_frames))
        with self._player_state_lock:
            self._player_frame_pos = start_frame

        channels = int(self._player_audio.shape[1])
        self._player_stream = self._sd.OutputStream(
            samplerate=self._player_sample_rate,
            channels=channels,
            dtype="float32",
            callback=self._audio_stream_callback,
        )
        self._player_stream.start()

    def _stop_preview_stream(self) -> None:
        stream = self._player_stream
        self._player_stream = None
        if stream is None:
            return
        try:
            if stream.active:
                stream.stop()
            stream.close()
        except Exception:
            logger.exception("Failed to stop preview stream")

    def _is_preview_stream_active(self) -> bool:
        stream = self._player_stream
        return bool(stream is not None and stream.active)
