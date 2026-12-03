from typing import List

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QTabWidget, QVBoxLayout, QWidget

from ...data.models import Track
from qt_ui_kit import InfoLabel, TracksList, accent_button
from qt_ui_kit.tab_system import FeatureContext, TabFeature
from qt_ui_kit.theme import SPACE_MD, SPACE_SM
from .collection_youtube_subtabs import YoutubeLikesSubtab, YoutubeNotFoundSubtab


def _page_layout(parent: QWidget) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)
    layout.setSpacing(SPACE_SM)
    return layout


class CollectionFilteringFeature(TabFeature):
    """Feature tab that provides filtered collection views in subtabs."""

    name = "collection_filtering"

    def __init__(self):
        self._all_tracks: List[Track] = []
        self._minimal_tags_edit: QLineEdit | None = None

    def build_main_tab(self, context: FeatureContext):
        main_frame = QWidget()
        context.notebook.addTab(main_frame, "Collection Filtering")

        self._create_widgets(context, main_frame)
        return main_frame

    def _create_widgets(self, context: FeatureContext, parent: QWidget):
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(0, 0, 0, 0)

        subtabs = QTabWidget()
        layout.addWidget(subtabs)

        tags_tab = QWidget()
        subtabs.addTab(tags_tab, "List tracks with n tags")

        less_played_tab = QWidget()
        subtabs.addTab(less_played_tab, "Order tracks by less played")

        self._youtube_not_found_tab = YoutubeNotFoundSubtab(
            context.root, context.controller
        )
        subtabs.addTab(self._youtube_not_found_tab, "Not found on YouTube")

        self._youtube_likes_tab = YoutubeLikesSubtab(
            context.root, context.controller
        )
        subtabs.addTab(self._youtube_likes_tab, "YouTube likes not in collection")

        self._build_tags_filter_subtab(tags_tab)
        self._build_less_played_subtab(less_played_tab)

        context.controller.register_collection_loaded_callbacks(
            self._on_collection_loaded
        )

    def _build_tags_filter_subtab(self, parent: QWidget) -> None:
        layout = _page_layout(parent)
        layout.addWidget(InfoLabel("Show tracks having at least N tags."))

        controls = QHBoxLayout()
        controls.setSpacing(SPACE_SM)
        controls.addWidget(QLabel("Minimal number of tags:"))
        self._minimal_tags_edit = QLineEdit("1")
        self._minimal_tags_edit.setFixedWidth(self._minimal_tags_edit.fontMetrics().averageCharWidth() * 6 + 24)
        controls.addWidget(self._minimal_tags_edit)
        controls.addWidget(accent_button("Apply", on_click=self._refresh_tags_subtab))
        controls.addStretch(1)
        layout.addLayout(controls)

        self._tags_tracks_list = TracksList(
            columns=[
                ("name", 260),
                ("artist", 200),
                ("album", 160),
                ("genre", 140),
                ("tags_count", 90),
            ],
        )
        layout.addWidget(self._tags_tracks_list, 1)

    def _build_less_played_subtab(self, parent: QWidget) -> None:
        layout = _page_layout(parent)
        layout.addWidget(InfoLabel("Tracks ordered by play count (ascending)."))

        self._less_played_tracks_list = TracksList(
            columns=[
                ("name", 260),
                ("artist", 200),
                ("album", 120),
                ("genre", 100),
                ("play_count", 20),
            ],
        )
        layout.addWidget(self._less_played_tracks_list, 1)

    def _on_collection_loaded(self, tracks: List[Track]) -> None:
        self._all_tracks = list(tracks)
        self._prepare_track_metrics(self._all_tracks)
        self._refresh_tags_subtab()
        self._refresh_less_played_subtab()
        self._youtube_not_found_tab.set_collection(self._all_tracks)
        self._youtube_likes_tab.set_collection(self._all_tracks)

    def _refresh_tags_subtab(self) -> None:
        minimal_tags = self._get_minimal_tags_value()
        filtered = [
            track
            for track in self._all_tracks
            if len(getattr(track, "tags", [])) >= minimal_tags
        ]
        self._tags_tracks_list.set_tracks(filtered)

    def _refresh_less_played_subtab(self) -> None:
        ordered = sorted(
            self._all_tracks,
            key=lambda track: (getattr(track, "play_count", 0), (track.name or "").lower()),
        )
        self._less_played_tracks_list.set_tracks(ordered)

    def _get_minimal_tags_value(self) -> int:
        value = self._minimal_tags_edit.text().strip()
        try:
            return max(0, int(value))
        except ValueError:
            self._minimal_tags_edit.setText("0")
            return 0

    @staticmethod
    def _prepare_track_metrics(tracks: List[Track]) -> None:
        for track in tracks:
            setattr(track, "tags_count", CollectionFilteringFeature._derive_tags_count(track))
            setattr(track, "play_count", CollectionFilteringFeature._derive_play_count(track))

    @staticmethod
    def _derive_tags_count(track: Track) -> int:
        tags = getattr(track, "tags", [])
        if tags is None:
            return 0
        if isinstance(tags, list):
            return len(tags)
        if isinstance(tags, str):
            values = [part.strip() for part in tags.replace(";", ",").split(",") if part.strip()]
            return len(values)
        return 0

    @staticmethod
    def _derive_play_count(track: Track) -> int:
        for attr in ("play_count", "played_count", "plays", "played", "PlayCount"):
            value = getattr(track, attr, None)
            if value is None:
                continue
            try:
                return int(value)
            except (TypeError, ValueError):
                continue
        return 0