"""Collection Filtering subtabs that cross-check the collection with YouTube."""

from __future__ import annotations

import threading
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk
from typing import Any, List, Optional
from urllib.parse import quote_plus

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
from tk_ui_kit.widgets import InfoLabel, TracksList
from src.user_config import persist_setting, settings

COOKIE_BROWSERS = ["firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium", "safari"]


class YoutubeNotFoundSubtab(ttk.Frame):
    """Lists collection tracks with no convincing YouTube search result."""

    def __init__(self, parent, root: tk.Tk, controller: Any):
        super().__init__(parent)
        self._app_root = root
        self._controller = controller
        self._tracks: List[Track] = []
        self._cache = YoutubeAvailabilityCache()
        self._stop_event: Optional[threading.Event] = None
        self._recheck_var = tk.BooleanVar(value=False)
        self._progress_var = tk.StringVar(value="Not run yet. Results are cached between runs.")
        self._build()

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)

        InfoLabel(
            self,
            text=(
                "Searches YouTube for each track (artist + title) and lists those with no "
                "matching video. Only unchecked tracks are searched unless 'Recheck all' is ticked."
            ),
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 6))

        controls = ttk.Frame(self)
        controls.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 6))
        self._start_btn = ttk.Button(
            controls, text="Check collection on YouTube",
            command=self._start, style="Accent.TButton",
        )
        self._start_btn.pack(side=tk.LEFT, padx=(0, 8))
        self._stop_btn = ttk.Button(controls, text="Stop", command=self._stop, state=tk.DISABLED)
        self._stop_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Checkbutton(
            controls, text="Recheck all (ignore cache)", variable=self._recheck_var
        ).pack(side=tk.LEFT, padx=(0, 16))
        ttk.Button(controls, text="Search on YouTube", command=self._open_search).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(controls, text="Open closest result", command=self._open_best).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(controls, text="Mark as found", command=self._mark_found).pack(side=tk.LEFT)

        progress_row = ttk.Frame(self)
        progress_row.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 6))
        progress_row.columnconfigure(1, weight=1)
        ttk.Label(progress_row, textvariable=self._progress_var).grid(row=0, column=0, sticky="w")
        self._progress = ttk.Progressbar(progress_row, mode="determinate")
        self._progress.grid(row=0, column=1, sticky="ew", padx=(12, 0))

        self._list = TracksList(
            self,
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
        self._list.grid(row=3, column=0, sticky="nsew", padx=10, pady=(0, 10))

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
            self._progress_var.set(
                f"{checked:,}/{len(self._tracks):,} tracks checked, {len(not_found):,} not found on YouTube."
            )

    # ── Run / stop ──────────────────────────────────────────────────────

    def _start(self) -> None:
        if self._stop_event is not None or not self._tracks:
            return
        self._stop_event = threading.Event()
        self._start_btn.configure(state=tk.DISABLED)
        self._stop_btn.configure(state=tk.NORMAL)
        threading.Thread(
            target=self._worker,
            args=(list(self._tracks), self._recheck_var.get(), self._stop_event),
            daemon=True,
        ).start()

    def _stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
            self._progress_var.set("Stopping after the searches in progress...")

    def _worker(self, tracks: List[Track], recheck: bool, stop_event: threading.Event) -> None:
        error = ""
        try:
            check_collection_on_youtube(
                tracks,
                self._cache,
                recheck=recheck,
                threshold=settings.YOUTUBE_MATCH_THRESHOLD,
                stop_event=stop_event,
                on_progress=lambda done, total, *_: self._app_root.after(
                    0, self._on_progress, done, total
                ),
            )
        except Exception as exc:
            error = str(exc)
        self._app_root.after(0, self._on_finished, error)

    def _on_progress(self, done: int, total: int) -> None:
        self._progress.configure(maximum=max(total, 1), value=done)
        self._progress_var.set(f"Searching YouTube: {done:,}/{total:,}")
        if done and done % 25 == 0:
            self._refresh_list()

    def _on_finished(self, error: str) -> None:
        stopped = self._stop_event is not None and self._stop_event.is_set()
        self._stop_event = None
        self._start_btn.configure(state=tk.NORMAL)
        self._stop_btn.configure(state=tk.DISABLED)
        self._refresh_list()
        if error:
            messagebox.showerror("YouTube check failed", error, parent=self._app_root)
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


class YoutubeLikesSubtab(ttk.Frame):
    """Lists liked YouTube videos that have no matching track in the collection."""

    def __init__(self, parent, root: tk.Tk, controller: Any):
        super().__init__(parent)
        self._app_root = root
        self._controller = controller
        self._tracks: List[Track] = []
        self._likes: List[LikedVideo] = []
        self._busy = False
        self._playlist_var = tk.StringVar(value=settings.YOUTUBE_LIKES_PLAYLIST_URL)
        self._browser_var = tk.StringVar(value=settings.YOUTUBE_COOKIES_BROWSER)
        self._cookies_file_var = tk.StringVar(value=settings.YOUTUBE_COOKIES_FILE)
        self._summary_var = tk.StringVar(value="Likes not fetched yet.")
        self._build()

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(4, weight=1)

        InfoLabel(
            self,
            text=(
                "Fetches your liked videos (needs your YouTube login: cookies are read from the "
                "browser, which must be logged in, or from a cookies.txt file) and lists those "
                "not found in the collection. For YouTube Music likes use ...playlist?list=LM."
            ),
        ).grid(row=0, column=0, sticky="w", padx=10, pady=(10, 6))

        form = ttk.Frame(self)
        form.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 6))
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="Likes playlist URL:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        ttk.Entry(form, textvariable=self._playlist_var).grid(row=0, column=1, columnspan=2, sticky="ew")

        ttk.Label(form, text="Cookies from browser:").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=(4, 0))
        ttk.Combobox(
            form, textvariable=self._browser_var, values=COOKIE_BROWSERS, width=14
        ).grid(row=1, column=1, sticky="w", pady=(4, 0))

        ttk.Label(form, text="or cookies.txt file:").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=(4, 0))
        ttk.Entry(form, textvariable=self._cookies_file_var).grid(row=2, column=1, sticky="ew", pady=(4, 0))
        ttk.Button(form, text="Browse", command=self._choose_cookies_file).grid(
            row=2, column=2, sticky="e", padx=(8, 0), pady=(4, 0)
        )

        controls = ttk.Frame(self)
        controls.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 6))
        self._fetch_btn = ttk.Button(
            controls, text="Fetch likes", command=self._fetch, style="Accent.TButton"
        )
        self._fetch_btn.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(controls, text="Open on YouTube", command=self._open_selected).pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            controls, text="Send to YouTube Download tab", command=self._send_to_download_tab
        ).pack(side=tk.LEFT)

        ttk.Label(self, textvariable=self._summary_var).grid(row=3, column=0, sticky="w", padx=10, pady=(0, 6))

        self._list = TracksList(
            self,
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
        self._list.grid(row=4, column=0, sticky="nsew", padx=10, pady=(0, 10))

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
        self._summary_var.set(
            f"{len(self._likes):,} liked videos, {len(missing):,} not in the collection."
        )

    def _choose_cookies_file(self) -> None:
        path = filedialog.askopenfilename(
            parent=self._app_root, filetypes=[("Cookies", "*.txt"), ("All files", "*.*")]
        )
        if path:
            self._cookies_file_var.set(path)

    def _fetch(self) -> None:
        if self._busy:
            return
        playlist_url = self._playlist_var.get().strip()
        browser = self._browser_var.get().strip()
        cookies_file = self._cookies_file_var.get().strip()
        if not playlist_url:
            messagebox.showerror("Missing URL", "Please provide the likes playlist URL.", parent=self._app_root)
            return

        persist_setting("YOUTUBE_LIKES_PLAYLIST_URL", playlist_url)
        persist_setting("YOUTUBE_COOKIES_BROWSER", browser)
        persist_setting("YOUTUBE_COOKIES_FILE", cookies_file)

        self._busy = True
        self._fetch_btn.configure(state=tk.DISABLED)
        self._summary_var.set("Fetching liked videos...")
        threading.Thread(
            target=self._fetch_worker, args=(playlist_url, browser, cookies_file), daemon=True
        ).start()

    def _fetch_worker(self, playlist_url: str, browser: str, cookies_file: str) -> None:
        try:
            likes = fetch_youtube_likes(playlist_url, cookies_browser=browser, cookies_file=cookies_file)
        except Exception as exc:
            self._app_root.after(0, self._on_fetch_failed, str(exc))
            return
        self._app_root.after(0, self._on_fetched, likes)

    def _on_fetched(self, likes: List[LikedVideo]) -> None:
        self._busy = False
        self._fetch_btn.configure(state=tk.NORMAL)
        self._likes = likes
        self._refresh_list()

    def _on_fetch_failed(self, details: str) -> None:
        self._busy = False
        self._fetch_btn.configure(state=tk.NORMAL)
        self._summary_var.set("Fetching likes failed.")
        messagebox.showerror(
            "Could not fetch YouTube likes",
            f"{details}\n\nCheck that the browser is logged in to YouTube (and closed, for "
            "Chrome/Edge), or export a cookies.txt file and select it.",
            parent=self._app_root,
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
            messagebox.showwarning(
                "YouTube Download busy",
                "The YouTube Download tab is busy. Try again once it is done.",
                parent=self._app_root,
            )
