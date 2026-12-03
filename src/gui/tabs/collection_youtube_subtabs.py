"""Collection Filtering subtabs that cross-check the collection with YouTube."""

from __future__ import annotations

import threading
import webbrowser
from typing import Any, List, Optional
from urllib.parse import quote_plus

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.core.youtube_collection_check import (
    LikedVideo,
    YoutubeAvailabilityCache,
    YoutubeSearchResult,
    check_collection_on_youtube,
    fetch_youtube_likes,
    find_likes_not_in_collection,
)
from src.core.youtube_collection_check.actions import build_search_query
from src.data.models import Track
from qt_ui_kit import InfoLabel, TracksList, accent_button, call_in_ui
from qt_ui_kit.theme import SPACE_MD, SPACE_SM, SPACE_XS
from src.gui.widgets import ask_open_filename
from src.user_config import persist_setting, settings


def _page_layout(parent: QWidget) -> QVBoxLayout:
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)
    layout.setSpacing(SPACE_SM)
    return layout


def _button(text: str, on_click) -> QPushButton:
    button = QPushButton(text)
    button.clicked.connect(lambda _checked=False: on_click())
    return button

COOKIE_BROWSERS = ["firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium", "safari"]


class YoutubeNotFoundSubtab(QWidget):
    """Lists collection tracks with no convincing YouTube search result."""

    def __init__(self, root: QWidget, controller: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self._app_root = root
        self._controller = controller
        self._tracks: List[Track] = []
        self._cache = YoutubeAvailabilityCache()
        self._stop_event: Optional[threading.Event] = None
        self._build()

    def _build(self) -> None:
        layout = _page_layout(self)

        layout.addWidget(InfoLabel(
            "Searches YouTube for each track (artist + title) and lists those with no "
            "matching video. Only unchecked tracks are searched unless 'Recheck all' is ticked."
        ))

        controls = QHBoxLayout()
        controls.setSpacing(SPACE_SM)
        self._start_btn = accent_button("Check collection on YouTube", on_click=self._start)
        controls.addWidget(self._start_btn)
        self._stop_btn = _button("Stop", self._stop)
        self._stop_btn.setEnabled(False)
        controls.addWidget(self._stop_btn)
        self._recheck_check = QCheckBox("Recheck all (ignore cache)")
        controls.addWidget(self._recheck_check)
        controls.addSpacing(SPACE_SM)
        controls.addWidget(_button("Search on YouTube", self._open_search))
        controls.addWidget(_button("Open closest result", self._open_best))
        controls.addWidget(_button("Mark as found", self._mark_found))
        controls.addStretch(1)
        layout.addLayout(controls)

        progress_row = QHBoxLayout()
        progress_row.setSpacing(SPACE_MD)
        self._progress_label = QLabel("Not run yet. Results are cached between runs.")
        progress_row.addWidget(self._progress_label)
        self._progress = QProgressBar()
        self._progress.setTextVisible(False)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        progress_row.addWidget(self._progress, 1)
        layout.addLayout(progress_row)

        self._list = TracksList(
            columns=[
                ("name", 240),
                ("artist", 180),
                ("album", 140),
                ("genre", 100),
                ("yt_score", 70),
                ("yt_best_title", 300),
            ],
            multiselect=True,
        )
        layout.addWidget(self._list, 1)

    # ── Data ────────────────────────────────────────────────────────────

    def set_collection(self, tracks: List[Track]) -> None:
        self._tracks = list(tracks)
        self._refresh_list()

    def _refresh_list(self) -> None:
        not_found: List[Track] = []
        checked = 0
        for track in self._tracks:
            result = self._cache.get(track)
            if result is None:
                continue
            checked += 1
            if not result.found:
                setattr(track, "yt_score", f"{result.score:.2f}")
                setattr(track, "yt_best_title", result.best_title)
                not_found.append(track)
        self._list.set_tracks(not_found)
        if self._stop_event is None:
            self._progress_label.setText(
                f"{checked:,}/{len(self._tracks):,} tracks checked, {len(not_found):,} not found on YouTube."
            )

    # ── Run / stop ──────────────────────────────────────────────────────

    def _start(self) -> None:
        if self._stop_event is not None or not self._tracks:
            return
        self._stop_event = threading.Event()
        self._start_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        threading.Thread(
            target=self._worker,
            args=(list(self._tracks), self._recheck_check.isChecked(), self._stop_event),
            daemon=True,
        ).start()

    def _stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
            self._progress_label.setText("Stopping after the searches in progress...")

    def _worker(self, tracks: List[Track], recheck: bool, stop_event: threading.Event) -> None:
        error = ""
        try:
            check_collection_on_youtube(
                tracks,
                self._cache,
                recheck=recheck,
                threshold=settings.YOUTUBE_MATCH_THRESHOLD,
                stop_event=stop_event,
                on_progress=lambda done, total, *_: call_in_ui(
                    self._on_progress, done, total
                ),
            )
        except Exception as exc:
            error = str(exc)
        call_in_ui(self._on_finished, error)

    def _on_progress(self, done: int, total: int) -> None:
        self._progress.setRange(0, max(total, 1))
        self._progress.setValue(done)
        self._progress_label.setText(f"Searching YouTube: {done:,}/{total:,}")
        if done and done % 25 == 0:
            self._refresh_list()

    def _on_finished(self, error: str) -> None:
        stopped = self._stop_event is not None and self._stop_event.is_set()
        self._stop_event = None
        self._start_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)
        self._refresh_list()
        if error:
            QMessageBox.critical(self._app_root, "YouTube check failed", error)
        elif stopped:
            self._controller.set_status("YouTube check stopped. Progress is saved.")
        else:
            self._controller.set_status("YouTube check finished.")

    # ── Row actions ─────────────────────────────────────────────────────

    def _open_search(self) -> None:
        for track in self._list.get_selected_tracks()[:5]:
            webbrowser.open(
                "https://www.youtube.com/results?search_query=" + quote_plus(build_search_query(track))
            )

    def _open_best(self) -> None:
        for track in self._list.get_selected_tracks()[:5]:
            result = self._cache.get(track)
            if result and result.best_url:
                webbrowser.open(result.best_url)

    def _mark_found(self) -> None:
        """Override a false negative: the track is on YouTube under another name."""
        selected = self._list.get_selected_tracks()
        if not selected:
            return
        for track in selected:
            previous = self._cache.get(track)
            self._cache.put(
                track,
                YoutubeSearchResult(
                    track_id=str(track.id),
                    query=build_search_query(track),
                    found=True,
                    score=previous.score if previous else 0.0,
                    best_title=previous.best_title if previous else "",
                    best_url=previous.best_url if previous else "",
                    manual=True,
                ),
            )
        self._cache.save()
        self._refresh_list()


class YoutubeLikesSubtab(QWidget):
    """Lists liked YouTube videos that have no matching track in the collection."""

    def __init__(self, root: QWidget, controller: Any, parent: QWidget | None = None):
        super().__init__(parent)
        self._app_root = root
        self._controller = controller
        self._tracks: List[Track] = []
        self._likes: List[LikedVideo] = []
        self._busy = False
        self._build()

    def _build(self) -> None:
        layout = _page_layout(self)

        layout.addWidget(InfoLabel(
            "Fetches your liked videos (needs your YouTube login: cookies are read from the "
            "browser, which must be logged in, or from a cookies.txt file) and lists those "
            "not found in the collection. For YouTube Music likes use ...playlist?list=LM."
        ))

        form = QGridLayout()
        form.setHorizontalSpacing(SPACE_SM)
        form.setVerticalSpacing(SPACE_XS)
        form.setColumnStretch(1, 1)

        form.addWidget(QLabel("Likes playlist URL:"), 0, 0)
        self._playlist_edit = QLineEdit(settings.YOUTUBE_LIKES_PLAYLIST_URL)
        form.addWidget(self._playlist_edit, 0, 1, 1, 2)

        form.addWidget(QLabel("Cookies from browser:"), 1, 0)
        self._browser_combo = QComboBox()
        self._browser_combo.setEditable(True)
        self._browser_combo.addItems(COOKIE_BROWSERS)
        self._browser_combo.setCurrentText(settings.YOUTUBE_COOKIES_BROWSER)
        self._browser_combo.setMinimumWidth(self._browser_combo.fontMetrics().averageCharWidth() * 14 + 40)
        browser_row = QHBoxLayout()
        browser_row.addWidget(self._browser_combo)
        browser_row.addStretch(1)
        form.addLayout(browser_row, 1, 1)

        form.addWidget(QLabel("or cookies.txt file:"), 2, 0)
        self._cookies_file_edit = QLineEdit(settings.YOUTUBE_COOKIES_FILE)
        form.addWidget(self._cookies_file_edit, 2, 1)
        form.addWidget(_button("Browse", self._choose_cookies_file), 2, 2)
        layout.addLayout(form)

        controls = QHBoxLayout()
        controls.setSpacing(SPACE_SM)
        self._fetch_btn = accent_button("Fetch likes", on_click=self._fetch)
        controls.addWidget(self._fetch_btn)
        controls.addWidget(_button("Open on YouTube", self._open_selected))
        controls.addWidget(_button("Send to YouTube Download tab", self._send_to_download_tab))
        controls.addStretch(1)
        layout.addLayout(controls)

        self._summary_label = QLabel("Likes not fetched yet.")
        layout.addWidget(self._summary_label)

        self._list = TracksList(
            columns=[
                ("artist", 180),
                ("name", 260),
                ("channel", 160),
                ("best_match", 260),
                ("match_score", 80),
                ("url", 120),
            ],
            multiselect=True,
        )
        layout.addWidget(self._list, 1)

    # ── Data ────────────────────────────────────────────────────────────

    def set_collection(self, tracks: List[Track]) -> None:
        self._tracks = list(tracks)
        if self._likes:
            self._refresh_list()

    def _refresh_list(self) -> None:
        missing = find_likes_not_in_collection(
            self._likes, self._tracks, threshold=settings.YOUTUBE_MATCH_THRESHOLD
        )
        for like in missing:
            setattr(like, "match_score", f"{like.score:.2f}")
        self._list.set_tracks(missing)
        self._summary_label.setText(
            f"{len(self._likes):,} liked videos, {len(missing):,} not in the collection."
        )

    def _choose_cookies_file(self) -> None:
        path = ask_open_filename(
            self._app_root, filetypes=[("Cookies", "*.txt"), ("All files", "*.*")]
        )
        if path:
            self._cookies_file_edit.setText(path)

    def _fetch(self) -> None:
        if self._busy:
            return
        playlist_url = self._playlist_edit.text().strip()
        browser = self._browser_combo.currentText().strip()
        cookies_file = self._cookies_file_edit.text().strip()
        if not playlist_url:
            QMessageBox.critical(self._app_root, "Missing URL", "Please provide the likes playlist URL.")
            return

        persist_setting("YOUTUBE_LIKES_PLAYLIST_URL", playlist_url)
        persist_setting("YOUTUBE_COOKIES_BROWSER", browser)
        persist_setting("YOUTUBE_COOKIES_FILE", cookies_file)

        self._busy = True
        self._fetch_btn.setEnabled(False)
        self._summary_label.setText("Fetching liked videos...")
        threading.Thread(
            target=self._fetch_worker, args=(playlist_url, browser, cookies_file), daemon=True
        ).start()

    def _fetch_worker(self, playlist_url: str, browser: str, cookies_file: str) -> None:
        try:
            likes = fetch_youtube_likes(playlist_url, cookies_browser=browser, cookies_file=cookies_file)
        except Exception as exc:
            call_in_ui(self._on_fetch_failed, str(exc))
            return
        call_in_ui(self._on_fetched, likes)

    def _on_fetched(self, likes: List[LikedVideo]) -> None:
        self._busy = False
        self._fetch_btn.setEnabled(True)
        self._likes = likes
        self._refresh_list()

    def _on_fetch_failed(self, details: str) -> None:
        self._busy = False
        self._fetch_btn.setEnabled(True)
        self._summary_label.setText("Fetching likes failed.")
        QMessageBox.critical(
            self._app_root,
            "Could not fetch YouTube likes",
            f"{details}\n\nCheck that the browser is logged in to YouTube (and closed, for "
            "Chrome/Edge), or export a cookies.txt file and select it.",
        )

    # ── Row actions ─────────────────────────────────────────────────────

    def _open_selected(self) -> None:
        for like in self._list.get_selected_tracks()[:5]:
            webbrowser.open(like.url)

    def _send_to_download_tab(self) -> None:
        selected = self._list.get_selected_tracks()
        if not selected:
            return
        feature = self._controller.get_feature("youtube_download")
        if feature is None or not feature.open_url(selected[0].url):
            QMessageBox.warning(
                self._app_root,
                "YouTube Download busy",
                "The YouTube Download tab is busy. Try again once it is done.",
            )
