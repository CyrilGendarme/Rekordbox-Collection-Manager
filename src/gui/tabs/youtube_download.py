from __future__ import annotations

import atexit
import json
import os
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from src.core.youtube_download.actions import (
    download_audio_as_mp3,
    extract_year_from_youtube_info,
    fetch_youtube_info,
    remove_playlist_param,
    resolve_downloaded_path,
    save_sidecar_json,
)
from src.services.audio_metadata_service import write_metadata_to_mp3
from src.services import complete_track_metadata
from src.core.to_33rpm.processing import render_33rpm_preview
from src.data import RekordboxDAO
from tk_ui_kit.tab_system import ConfigSubtabFeature, FeatureContext
from tk_ui_kit.widgets import AudioPreviewPlayer, ScrollableFrame
from src.user_config import persist_setting, settings

PENDING_YOUTUBE_DOWNLOADS_FILE = Path.cwd() / ".youtube_download_pending_cleanup.json"


class YoutubeDownloadFeature(ConfigSubtabFeature):
    name = "youtube_download"
    config_tab_title = "YouTube Download"

    def __init__(self):
        self.root: tk.Tk | None = None
        self.controller = None

        self.selected_file = ""
        self.youtube_info: dict = {}

        self.url_var = tk.StringVar()
        configured_download_dir = (settings.YOUTUBE_DOWNLOADS_DIR or "").strip()
        if not configured_download_dir:
            configured_download_dir = str(Path.cwd() / "youtube_downloads")
        self.youtube_dir_var = tk.StringVar(value=configured_download_dir)

        self.file_var = tk.StringVar(value="No file selected")
        self.preview_source_var = tk.StringVar(value="")
        self.video_title_var = tk.StringVar()
        self.track_title_var = tk.StringVar()
        self.artist_var = tk.StringVar()
        self.album_var = tk.StringVar()
        self.year_var = tk.StringVar()
        self.label_var = tk.StringVar()
        self.genre_var = tk.StringVar()
        self.import_original_to_rekordbox_var = tk.BooleanVar(value=True)

        self.available_genres: list[str] = []
        self.available_tags: list[str] = []
        self.tag_vars: dict[str, tk.BooleanVar] = {}
        self.tag_category_frames: dict[str, ttk.Frame] = {}

        self.tags_frame: ttk.LabelFrame | None = None
        self.genre_combobox: ttk.Combobox | None = None
        self.preview_player: AudioPreviewPlayer | None = None

        self._is_busy = False
        self.status_var = tk.StringVar(value="Ready")
        self._cleanup_lock = threading.Lock()
        self._generated_download_paths: set[str] = set()
        self._imported_download_paths: set[str] = set()
        self._cleanup_hook_registered = False
        self._loaded_url = ""
        self._original_download_path = ""
        self._original_download_url = ""

    def build_main_tab(self, context: FeatureContext) -> Optional[ttk.Frame]:
        self.root = context.root
        self.controller = context.controller

        self._register_cleanup_hook()
        self._cleanup_stale_unimported_downloads()

        main_frame = ttk.Frame(context.notebook)
        context.notebook.add(main_frame, text="YouTube Download")

        self._load_rekordbox_taxonomy()
        self._create_widgets(main_frame)
        self._notebook = context.notebook
        self._main_frame = main_frame
        return main_frame

    def open_url(self, url: str) -> bool:
        """Switch to this tab with `url` filled in and load its metadata.

        Returns False when a download/import is in progress.
        """
        if self._is_busy:
            return False
        self.url_var.set(url)
        notebook = getattr(self, "_notebook", None)
        if notebook is not None:
            notebook.select(self._main_frame)
        self.load_youtube_data()
        return True

    def _create_widgets(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        scrollable = ScrollableFrame(parent)
        scrollable.grid(row=0, column=0, sticky="nsew")
        scrollable.get_frame().columnconfigure(0, weight=1)

        wrapper = ttk.Frame(scrollable.get_frame())
        wrapper.grid(row=0, column=0, sticky="nsew")
        wrapper.columnconfigure(1, weight=1)

        ttk.Label(wrapper, text="YouTube URL (required):").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.url_var).grid(
            row=0, column=1, sticky="ew"
        )
        ttk.Button(
            wrapper, text="Load YouTube data", command=self.load_youtube_data
        ).grid(row=0, column=2, sticky="e")

        ttk.Label(wrapper, text="Download folder:").grid(
            row=1, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.youtube_dir_var).grid(
            row=1, column=1, sticky="ew"
        )
        ttk.Button(
            wrapper, text="Choose folder", command=self._choose_youtube_dir
        ).grid(row=1, column=2, sticky="e")

        ttk.Label(wrapper, text="Loaded file:").grid(
            row=2, column=0, sticky="w"
        )
        ttk.Label(wrapper, textvariable=self.file_var, anchor="w").grid(
            row=2, column=1, sticky="ew"
        )
        ttk.Button(wrapper, text="Choose file", command=self.select_file).grid(
            row=2, column=2, sticky="e"
        )

        ttk.Label(wrapper, text="Prelisten source:").grid(
            row=3, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.preview_source_var).grid(
            row=3, column=1, sticky="ew"
        )
        preview_actions = ttk.Frame(wrapper)
        preview_actions.grid(row=3, column=2, sticky="e")
        ttk.Button(
            preview_actions, text="Use loaded", command=self.use_loaded_file_for_preview
        ).pack(side=tk.LEFT)
        ttk.Button(
            preview_actions, text="Choose", command=self.choose_preview_source_file
        ).pack(side=tk.LEFT, padx=(6, 0))

        ttk.Checkbutton(
            wrapper,
            text="Also import original track into Rekordbox collection",
            variable=self.import_original_to_rekordbox_var,
        ).grid(row=4, column=0, columnspan=3, sticky="w", pady=(4, 0))

        ttk.Label(wrapper, text="YouTube title:").grid(
            row=5, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.video_title_var, state="readonly").grid(
            row=5, column=1, columnspan=2, sticky="ew"
        )

        ttk.Label(wrapper, text="Track title:").grid(
            row=6, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.track_title_var).grid(
            row=6, column=1, columnspan=2, sticky="ew"
        )

        ttk.Label(wrapper, text="Artist name:").grid(
            row=7, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.artist_var).grid(
            row=7, column=1, columnspan=2, sticky="ew"
        )

        ttk.Label(wrapper, text="Album name:").grid(
            row=8, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.album_var).grid(
            row=8, column=1, columnspan=2, sticky="ew"
        )

        ttk.Label(wrapper, text="Year:").grid(
            row=9, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.year_var).grid(
            row=9, column=1, columnspan=2, sticky="ew"
        )

        ttk.Label(wrapper, text="Label:").grid(
            row=10, column=0, sticky="w"
        )
        ttk.Entry(wrapper, textvariable=self.label_var).grid(
            row=10, column=1, columnspan=2, sticky="ew"
        )

        ttk.Label(wrapper, text="Genre:").grid(
            row=11, column=0, sticky="w"
        )
        self.genre_combobox = ttk.Combobox(
            wrapper,
            textvariable=self.genre_var,
            values=self.available_genres,
            state="readonly" if self.available_genres else "normal",
        )
        self.genre_combobox.grid(
            row=11, column=1, columnspan=2, sticky="ew"
        )

        self.tags_frame = ttk.LabelFrame(wrapper, text="Tags from Rekordbox")
        self.tags_frame.grid(
            row=12, column=0, columnspan=3, sticky="ew"
        )
        for column in range(5):
            self.tags_frame.columnconfigure(column, weight=1)
        self._build_tag_checkboxes()

        btn_row = ttk.Frame(wrapper)
        btn_row.grid(row=13, column=0, columnspan=3, sticky="ew")
        btn_row.columnconfigure(0, weight=1)
        btn_row.columnconfigure(1, weight=1)
        btn_row.columnconfigure(2, weight=1)
        btn_row.columnconfigure(3, weight=1)
        btn_row.columnconfigure(4, weight=1)

        ttk.Button(
            btn_row,
            text="Validate + Enrich metadata",
            command=self.validate_and_enrich_metadata,
        ).grid(row=0, column=0, sticky="w")

        ttk.Button(btn_row, text="Save metadata", command=self.save_metadata).grid(
            row=0, column=1, sticky="w"
        )

        ttk.Button(btn_row, text="Try 33RPM", command=self.try_33rpm_preview).grid(
            row=0, column=2, sticky="w"
        )

        ttk.Button(
            btn_row,
            text="Add 33RPM to Rekordbox",
            command=self.add_33rpm_to_rekordbox,
        ).grid(row=0, column=3, sticky="w")

        ttk.Button(
            btn_row,
            text="Download + Add to Rekordbox",
            style="Accent.TButton",
            command=self.download_and_add_to_rekordbox,
        ).grid(row=0, column=4, sticky="e")

        self.preview_player = AudioPreviewPlayer(wrapper, title="In-app preview player")
        self.preview_player.frame.grid(row=14, column=0, columnspan=3, sticky="ew", pady=(8, 0))

        help_text = (
            "Flow: 1) Enter one URL  2) Load YouTube data  3) Validate title+artist "
            "4) Enrich metadata  5) Download + Add to Rekordbox"
        )
        ttk.Label(wrapper, text=help_text, anchor="w", style="Dim.TLabel").grid(
            row=15, column=0, columnspan=3, sticky="ew"
        )

        ttk.Label(
            wrapper, textvariable=self.status_var, style="Dim.TLabel", anchor="w"
        ).grid(row=16, column=0, columnspan=3, sticky="ew")

    def _set_busy(self, value: bool, status: str = "") -> None:
        self._is_busy = value
        if status:
            self.status_var.set(status)

    def _load_rekordbox_taxonomy(self) -> None:
        if self.controller is None:
            self.available_genres, self.available_tags = [], []
            return
        self.available_genres, self.available_tags = (
            self.controller.get_rekordbox_taxonomy()
        )

    def _build_tag_checkboxes(self) -> None:
        if self.tags_frame is None:
            return

        for child in self.tags_frame.winfo_children():
            child.destroy()
        self.tag_category_frames = {}
        self.tag_vars = {}

        if not self.available_tags:
            ttk.Label(
                self.tags_frame,
                text="No tags found in Rekordbox collection.",
                anchor="w",
                style="Dim.TLabel",
            ).grid(row=0, column=0, sticky="w")
            return

        category_order = (
            list(self.controller.TAG_CATEGORY_ORDER)
            if self.controller is not None
            else ["Situation", "Set Basis", "Set Build", "Component"]
        )
        other_category = (
            self.controller.OTHER_TAG_CATEGORY
            if self.controller is not None
            else "Other"
        )

        grouped: dict[str, list[str]] = {
            name: [] for name in (category_order + [other_category])
        }
        for tag_name in self.available_tags:
            category = (
                self.controller.category_for_tag(tag_name)
                if self.controller is not None
                else other_category
            )
            grouped[category].append(tag_name)

        categories = list(category_order) + [other_category]

        for index, category in enumerate(categories):
            row = 0
            column = index
            self._create_category_tag_panel(category, row, column)

        for category in categories:
            host = self.tag_category_frames[category]
            for idx, tag_name in enumerate(sorted(grouped[category], key=str.lower)):
                var = tk.BooleanVar(value=False)
                self.tag_vars[tag_name] = var
                ttk.Checkbutton(host, text=tag_name, variable=var).grid(
                    row=idx, column=0, sticky="w"
                )

    def _create_category_tag_panel(self, category: str, row: int, column: int) -> None:
        if self.tags_frame is None:
            return

        wrapper = ttk.Frame(self.tags_frame)
        wrapper.grid(row=row, column=column, sticky="nsew")
        wrapper.columnconfigure(0, weight=1)
        wrapper.rowconfigure(1, weight=1)

        ttk.Label(wrapper, text=category, style="Accent.TLabel").grid(
            row=0, column=0, sticky="w"
        )

        inner = ttk.Frame(wrapper)
        inner.grid(row=1, column=0, sticky="nsew")
        inner.columnconfigure(0, weight=1)

        self.tag_category_frames[category] = inner

    def _choose_youtube_dir(self) -> None:
        path = filedialog.askdirectory(title="Select download folder")
        if path:
            self._apply_youtube_download_dir(path)

    def _apply_youtube_download_dir(self, path: str) -> None:
        cleaned = (path or "").strip()
        if not cleaned:
            return

        self.youtube_dir_var.set(cleaned)
        persist_setting("YOUTUBE_DOWNLOADS_DIR", cleaned)
        self.status_var.set("YouTube downloads folder updated.")

    def _create_config_widgets(self, context: FeatureContext, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)

        wrapper = ttk.LabelFrame(parent, text="YouTube Download Folder", padding=10)
        wrapper.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
        wrapper.columnconfigure(1, weight=1)

        ttk.Label(wrapper, text="Downloads folder:").grid(row=0, column=0, sticky="w")
        ttk.Entry(wrapper, textvariable=self.youtube_dir_var).grid(
            row=0, column=1, sticky="ew", padx=(8, 8)
        )
        ttk.Button(wrapper, text="Choose Folder", command=self._choose_youtube_dir).grid(
            row=0, column=2, sticky="e"
        )

        ttk.Button(
            wrapper,
            text="Apply",
            style="Accent.TButton",
            command=lambda: self._apply_youtube_download_dir(self.youtube_dir_var.get()),
        ).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))

    def _register_cleanup_hook(self) -> None:
        if self._cleanup_hook_registered:
            return

        self._cleanup_hook_registered = True
        atexit.register(self._cleanup_unimported_downloads)

    def _load_pending_cleanup_state(self) -> tuple[set[str], set[str]]:
        if not PENDING_YOUTUBE_DOWNLOADS_FILE.exists():
            return set(), set()

        try:
            payload = json.loads(PENDING_YOUTUBE_DOWNLOADS_FILE.read_text(encoding="utf-8"))
        except Exception:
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

    def _save_pending_cleanup_state(self) -> None:
        with self._cleanup_lock:
            payload = {
                "generated": sorted(self._generated_download_paths),
                "imported": sorted(self._imported_download_paths),
            }

        PENDING_YOUTUBE_DOWNLOADS_FILE.write_text(
            json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
            encoding="utf-8",
        )

    def _cleanup_stale_unimported_downloads(self) -> None:
        generated, imported = self._load_pending_cleanup_state()
        pending = generated - imported
        if not pending:
            return

        for raw_path in sorted(pending):
            try:
                candidate = Path(raw_path)
                if candidate.exists() and candidate.is_file():
                    candidate.unlink()
            except Exception:
                pass

        if PENDING_YOUTUBE_DOWNLOADS_FILE.exists():
            try:
                PENDING_YOUTUBE_DOWNLOADS_FILE.unlink()
            except Exception:
                pass

    def _track_generated_download(self, file_path: str) -> None:
        clean = str(file_path or "").strip()
        if not clean:
            return

        with self._cleanup_lock:
            self._generated_download_paths.add(clean)

        self._save_pending_cleanup_state()

    def _track_imported_download(self, file_path: str) -> None:
        clean = str(file_path or "").strip()
        if not clean:
            return

        with self._cleanup_lock:
            self._imported_download_paths.add(clean)

        self._save_pending_cleanup_state()

    def _cleanup_download_file(self, file_path: str) -> None:
        clean = str(file_path or "").strip()
        if not clean:
            return

        with self._cleanup_lock:
            self._generated_download_paths.discard(clean)
            self._imported_download_paths.discard(clean)

        try:
            candidate = Path(clean)
            if candidate.exists() and candidate.is_file():
                candidate.unlink()
        except Exception:
            pass

        self._save_pending_cleanup_state()

    def _remove_pending_downloads(self) -> None:
        """Delete downloaded files that were not imported into Rekordbox."""
        with self._cleanup_lock:
            pending = self._generated_download_paths - self._imported_download_paths
            self._generated_download_paths -= pending

        for raw_path in sorted(pending):
            try:
                candidate = Path(raw_path)
                if candidate.exists() and candidate.is_file():
                    candidate.unlink()
            except Exception:
                pass

    def _cleanup_unimported_downloads(self) -> None:
        self._remove_pending_downloads()

        if PENDING_YOUTUBE_DOWNLOADS_FILE.exists():
            try:
                PENDING_YOUTUBE_DOWNLOADS_FILE.unlink()
            except Exception:
                pass

    def choose_preview_source_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Select file to prelisten in 33RPM",
            filetypes=[
                ("Audio files", "*.mp3 *.m4a *.aac *.wav *.flac *.ogg *.opus"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.preview_source_var.set(path)
            if self.preview_player is not None:
                self.preview_player.load_audio(path)
            self.status_var.set("Prelisten source selected.")

    def use_loaded_file_for_preview(self) -> None:
        source = self.selected_file.strip()
        if not source:
            self._show_error(
                "Missing file",
                "Choose or download an audio file first, then reuse it for prelisten.",
            )
            return

        self.preview_source_var.set(source)
        if self.preview_player is not None:
            self.preview_player.load_audio(source)
        self.status_var.set("Loaded file selected as prelisten source.")

    def _get_preview_source_path(self) -> str:
        return self.preview_source_var.get().strip() or self.selected_file.strip()

    def _get_cached_original(self, url: str) -> str:
        """Return the already-downloaded original file for this URL, if any."""
        clean_url = remove_playlist_param(url)
        path = self._original_download_path
        if (
            path
            and self._original_download_url == clean_url
            and os.path.exists(path)
        ):
            return path
        return ""

    def _remember_original(self, url: str, path: str) -> None:
        self._original_download_path = path
        self._original_download_url = remove_playlist_param(url)

    def load_youtube_data(self) -> None:
        if self._is_busy:
            return

        url = self.url_var.get().strip()
        if not url:
            self._show_error("Missing URL", "Please provide a YouTube URL.")
            return

        worker = threading.Thread(
            target=self._load_youtube_data_worker,
            args=(url,),
            daemon=True,
        )
        self._set_busy(True, "Loading YouTube metadata...")
        worker.start()

    def _load_youtube_data_worker(self, url: str) -> None:
        try:
            info = fetch_youtube_info(url)

            self.youtube_info = info
            if self.root is not None:
                self.root.after(
                    0,
                    lambda: self._on_youtube_data_loaded(info, url),
                )
        except Exception as exc:
            if self.root is not None:
                self.root.after(0, lambda error=str(exc): self._on_youtube_data_load_failed(error))

    def _on_youtube_data_loaded(self, info: dict, url: str) -> None:
        if url != self._loaded_url:
            self._remove_pending_downloads()
            self._save_pending_cleanup_state()
        self._loaded_url = url

        title = (info.get("track") or info.get("title") or "").strip()
        artist = (info.get("artist") or info.get("uploader") or "").strip()
        album = (info.get("album") or "").strip()

        self.video_title_var.set(info.get("title", ""))
        self.track_title_var.set(title)
        self.artist_var.set(artist)
        self.album_var.set(album)
        self.year_var.set(str(info.get("release_year") or ""))
        self.label_var.set("")

        if self.available_genres and not self.genre_var.get().strip():
            self.genre_var.set(self.available_genres[0])

        # Clear old file references so 33RPM uses the new track, not the previous one
        self.selected_file = ""
        self.file_var.set("No file selected")
        self.preview_source_var.set("")

        self._set_busy(False, "YouTube metadata loaded. You can now download the audio.")

    def _on_youtube_data_load_failed(self, details: str) -> None:
        self._set_busy(False, "Failed to load YouTube metadata.")
        self._show_error("Load failed", f"Could not load YouTube data:\n{details}")

    def validate_and_enrich_metadata(self) -> None:
        if self._is_busy:
            return

        metadata = self._validate_metadata_inputs(require_album=False)
        if metadata is None:
            return

        title, artist, album = metadata
        worker = threading.Thread(
            target=self._validate_and_enrich_worker,
            args=(title, artist, album),
            daemon=True,
        )
        self._set_busy(True, "Enriching metadata...")
        worker.start()

    def _validate_and_enrich_worker(self, title: str, artist: str, album: str) -> None:
        try:
            completion = complete_track_metadata(
                title=title, artist=artist, album=album
            )
            if self.root is not None:
                self.root.after(
                    0, lambda: self._on_validate_and_enrich_done(completion)
                )
        except Exception as exc:
            if self.root is not None:
                self.root.after(
                    0,
                    lambda: self._on_validate_and_enrich_failed(str(exc)),
                )

    def _on_validate_and_enrich_done(self, completion) -> None:
        if completion.album and completion.album != self.album_var.get().strip():
            self.album_var.set(completion.album)
        if not self.year_var.get().strip() and completion.year is not None:
            self.year_var.set(str(completion.year))
        if not self.label_var.get().strip() and completion.label:
            self.label_var.set(completion.label)

        if completion.source:
            self._set_busy(False, f"Metadata enriched from {completion.source}.")
        else:
            self._set_busy(False, "No metadata enrichment found.")
            messagebox.showwarning(
                "No enrichment found",
                "Could not retrieve extra metadata from Discogs/Bandcamp for this query.",
                parent=self.root,
            )

    def _on_validate_and_enrich_failed(self, details: str) -> None:
        self._set_busy(False, "Metadata enrichment failed.")
        self._show_error("Enrichment failed", details)

    def select_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Select audio file",
            filetypes=[
                ("MP3 files", "*.mp3"),
                ("Audio files", "*.mp3 *.m4a *.aac *.wav *.flac"),
                ("All files", "*.*"),
            ],
        )
        if not path:
            return

        self.selected_file = path
        self.file_var.set(path)
        if not self.preview_source_var.get().strip():
            self.preview_source_var.set(path)
        if self.preview_player is not None:
            self.preview_player.load_audio(path)
        self.status_var.set("Local file selected.")

    def try_33rpm_preview(self) -> None:
        if self._is_busy:
            return

        url = self.url_var.get().strip()
        source_path = self._get_cached_original(url) or self._get_preview_source_path()
        if source_path.endswith("_33rpm.wav"):
            source_path = self.selected_file.strip()

        # If no source file exists, we need to download it first
        if not source_path or not os.path.exists(source_path):
            if not url:
                self._show_error(
                    "Missing source file",
                    "No audio file available. Please load YouTube data first.",
                )
                return
            
            # Download audio first, then do 33RPM
            worker = threading.Thread(
                target=self._download_then_33rpm_worker,
                args=(url,),
                daemon=True,
            )
            self._set_busy(True, "Downloading audio for 33RPM preview...")
            worker.start()
            return

        # Audio file exists, proceed with 33RPM rendering
        worker = threading.Thread(
            target=self._try_33rpm_worker,
            args=(source_path,),
            daemon=True,
        )
        self._set_busy(True, "Rendering 33RPM preview...")
        worker.start()

    def _download_then_33rpm_worker(self, url: str) -> None:
        """Download audio and then render 33RPM preview."""
        try:
            youtube_dir = self.youtube_dir_var.get().strip() or str(
                Path.cwd() / "youtube_downloads"
            )
            os.makedirs(youtube_dir, exist_ok=True)
            started_at = time.time()
            clean_url = remove_playlist_param(url)

            # Download the audio file
            downloaded = download_audio_as_mp3(clean_url, youtube_dir)
            downloaded_path = resolve_downloaded_path(
                downloaded_path=downloaded,
                title=(self.track_title_var.get() or self.video_title_var.get() or "").strip(),
                youtube_title=self.video_title_var.get().strip(),
                youtube_dir=youtube_dir,
                started_at=started_at,
            )

            if not os.path.exists(downloaded_path):
                raise RuntimeError("Audio download failed: file not found.")

            # Store the downloaded path for future use
            self.selected_file = downloaded_path
            self.file_var.set(downloaded_path)
            self._remember_original(url, downloaded_path)
            self._track_generated_download(downloaded_path)

            # Now render 33RPM preview
            self.root.after(
                0,
                lambda path=downloaded_path: self._render_33rpm_from_path(path),
            )
        except Exception as exc:
            self.root.after(0, lambda error=str(exc): self._on_33rpm_preview_failed(error))

    def _render_33rpm_from_path(self, source_path: str) -> None:
        """Render 33RPM preview from an already-available audio path."""
        self._set_busy(True, "Rendering 33RPM preview...")
        worker = threading.Thread(
            target=self._try_33rpm_worker,
            args=(source_path,),
            daemon=True,
        )
        worker.start()

    def _try_33rpm_worker(self, source_path: str) -> None:
        try:
            source_file = Path(source_path)
            if not source_file.is_file():
                raise FileNotFoundError(f"Source file not found: {source_path}")

            preview_dir = (
                Path(tempfile.gettempdir())
                / "rekordbox_collection_manager"
                / "youtube_33rpm_preview"
            )
            preview_dir.mkdir(parents=True, exist_ok=True)
            preview_path = preview_dir / f"{source_file.stem}_33rpm.wav"

            render_33rpm_preview(source_file, preview_path)
            self._track_generated_download(str(preview_path))
            self.root.after(0, lambda: self._on_33rpm_preview_ready(preview_path))
        except Exception as exc:
            self.root.after(0, lambda: self._on_33rpm_preview_failed(str(exc)))

    def _on_33rpm_preview_ready(self, preview_path: Path) -> None:
        self._set_busy(False, f"33RPM preview ready: {preview_path}")
        self.preview_source_var.set(str(preview_path))

        if self.preview_player is not None:
            if not self.preview_player.load_audio(preview_path):
                self._show_error(
                    "33RPM preview failed",
                    f"The rendered preview could not be loaded:\n{preview_path}",
                )
                return

            try:
                self.preview_player.play(0.0)
            except Exception as exc:
                self._show_error("33RPM preview failed", str(exc))
                return

        messagebox.showinfo(
            "33RPM preview",
            f"Preview rendered and loaded in player:\n{preview_path}",
            parent=self.root,
        )

    def _on_33rpm_preview_failed(self, details: str) -> None:
        self._set_busy(False, "33RPM preview failed.")
        self._show_error("33RPM preview failed", details)

    def add_33rpm_to_rekordbox(self) -> None:
        """Add the 33RPM preview track to Rekordbox collection."""
        if self._is_busy:
            return

        preview_path = self.preview_source_var.get().strip()
        if not preview_path or not preview_path.endswith("_33rpm.wav"):
            self._show_error(
                "No 33RPM preview",
                "Please render a 33RPM preview first using the 'Try 33RPM' button.",
            )
            return

        if not os.path.exists(preview_path):
            self._show_error(
                "File not found",
                f"The 33RPM preview file was not found:\n{preview_path}",
            )
            return

        # Gather metadata from form
        title = self.track_title_var.get().strip()
        artist = self.artist_var.get().strip()
        album = self.album_var.get().strip()
        year_text = self.year_var.get().strip()
        label_text = self.label_var.get().strip()
        genre_text = "33 rpm"
        selected_tags = self._get_selected_tags()

        if not all([title, artist]):
            self._show_error(
                "Missing metadata",
                "Please provide at least title and artist before adding to Rekordbox.",
            )
            return

        rekordbox_title = f"{title} (33 rpm)"

        # Add 33RPM track to Rekordbox in a worker thread
        worker = threading.Thread(
            target=self._add_33rpm_to_rekordbox_worker,
            args=(preview_path, rekordbox_title, artist, album, year_text, label_text, genre_text, selected_tags),
            daemon=True,
        )
        self._set_busy(True, "Adding 33RPM track to Rekordbox...")
        worker.start()

    def _add_33rpm_to_rekordbox_worker(
        self,
        preview_path: str,
        title: str,
        artist: str,
        album: str,
        year_text: str,
        label_text: str,
        genre_text: str,
        selected_tags: list[str],
    ) -> None:
        try:
            year = self._safe_int(year_text)

            with RekordboxDAO() as dao:
                if dao.find_track_by_title_artist(title, artist):
                    self.root.after(
                        0,
                        lambda: self._on_duplicate_track(title, artist),
                    )
                    return

                track = dao.add_audio_file_as_track(preview_path)
                self._track_imported_download(preview_path)

                dao.set_track_metadata_in_rekordbox(
                    track_id=track.ID,
                    title=title,
                    artist=artist,
                    album=album,
                    label=label_text if label_text else None,
                    year=year,
                    genre=genre_text if genre_text else None,
                    tags=selected_tags,
                )

            self.root.after(
                0,
                lambda: self._on_33rpm_added_successfully(preview_path),
            )
        except Exception as exc:
            self.root.after(0, lambda error=str(exc): self._on_33rpm_add_failed(error))

    def _on_33rpm_added_successfully(self, preview_path: str) -> None:
        self._set_busy(False, "33RPM track added to Rekordbox successfully!")
        messagebox.showinfo(
            "Success",
            f"33RPM track has been added to your Rekordbox collection.\nFile: {preview_path}",
            parent=self.root,
        )

    def _on_33rpm_add_failed(self, details: str) -> None:
        self._set_busy(False, "Failed to add 33RPM track to Rekordbox.")
        self._show_error("Add 33RPM failed", details)

    def save_metadata(self) -> None:
        if not self.selected_file:
            self._show_error("Missing file", "Please choose a local file first.")
            return

        metadata = self._validate_metadata_inputs(require_album=True)
        if metadata is None:
            return

        title, artist, album = metadata
        year_text = self.year_var.get().strip()
        label_text = self.label_var.get().strip()
        genre_text = self.genre_var.get().strip()
        selected_tags = self._get_selected_tags()

        file_ext = Path(self.selected_file).suffix.lower()
        if file_ext != ".mp3":
            metadata_path = f"{self.selected_file}.metadata.json"
            save_sidecar_json(
                path=metadata_path,
                source_url=self.url_var.get().strip(),
                youtube_info=self.youtube_info,
                track_title=title,
                artist=artist,
                album=album,
                year=year_text,
                label=label_text,
                genre=genre_text,
                tags=selected_tags,
            )
            messagebox.showinfo(
                "Saved as JSON",
                "Selected file is not an MP3. Metadata was saved in a sidecar JSON file:\n"
                f"{metadata_path}",
                parent=self.root,
            )
            self.status_var.set("Metadata saved to sidecar JSON.")
            return

        write_metadata_to_mp3(
            self.selected_file,
            title,
            artist,
            album=album,
            year=year_text,
            label=label_text,
            genre=genre_text,
            track_tags=selected_tags,
        )
        self.status_var.set("Metadata saved to MP3 tags.")

    def download_and_add_to_rekordbox(self) -> None:
        if self._is_busy:
            return

        url = self.url_var.get().strip()
        if not url:
            self._show_error("Missing URL", "Please provide a YouTube URL.")
            return

        youtube_dir = self.youtube_dir_var.get().strip()
        if not youtube_dir:
            self._show_error("Missing folder", "Please choose a download folder.")
            return

        metadata = self._validate_metadata_inputs(require_album=False)
        if metadata is None:
            return

        worker = threading.Thread(
            target=self._download_and_add_worker,
            args=(url, youtube_dir, metadata, self.import_original_to_rekordbox_var.get()),
            daemon=True,
        )
        self._set_busy(True, "Downloading and importing track...")
        worker.start()

    def _download_and_add_worker(
        self,
        url: str,
        youtube_dir: str,
        metadata: tuple[str, str, str],
        import_original: bool,
    ) -> None:
        title, artist, album = metadata
        year_text = self.year_var.get().strip()
        label_text = self.label_var.get().strip()
        genre_text = self.genre_var.get().strip()
        selected_tags = self._get_selected_tags()

        clean_url = remove_playlist_param(url)
        os.makedirs(youtube_dir, exist_ok=True)
        started_at = time.time()

        downloaded_path = None

        try:
            if import_original:
                with RekordboxDAO() as dao:
                    if dao.find_track_by_title_artist(title, artist):
                        self.root.after(
                            0,
                            lambda: self._on_duplicate_track(title, artist),
                        )
                        return

            downloaded_path = self._get_cached_original(url)
            if not downloaded_path:
                downloaded = download_audio_as_mp3(clean_url, youtube_dir)
                downloaded_path = resolve_downloaded_path(
                    downloaded_path=downloaded,
                    title=title,
                    youtube_title=self.video_title_var.get().strip(),
                    youtube_dir=youtube_dir,
                    started_at=started_at,
                )
                self._remember_original(url, downloaded_path)

            self._track_generated_download(downloaded_path)

            if not os.path.exists(downloaded_path):
                raise RuntimeError(
                    "Audio download did not return a valid local file path."
                )

            write_metadata_to_mp3(
                downloaded_path,
                title,
                artist,
                album=album,
                year=year_text,
                label=label_text,
                genre=genre_text,
                track_tags=selected_tags,
            )

            year = self._safe_int(year_text) or extract_year_from_youtube_info(
                self.youtube_info
            )

            # IMPORTANT: Mark file as imported NOW (before Rekordbox import attempt).
            # This ensures that if Rekordbox import fails, the local file is NOT deleted on cleanup.
            # The local MP3 is valid and useful independently; Rekordbox import is optional.
            self._track_imported_download(downloaded_path)

            actual_tags = selected_tags
            imported_track_id = ""
            if import_original:
                with RekordboxDAO() as dao:
                    if dao.find_track_by_title_artist(title, artist):
                        self.root.after(
                            0,
                            lambda: self._on_duplicate_track(
                                title, artist, downloaded_path
                            ),
                        )
                        return

                    track = dao.add_audio_file_as_track(downloaded_path)

                    dao.set_track_metadata_in_rekordbox(
                        track_id=track.ID,
                        title=title,
                        artist=artist,
                        album=album,
                        label=label_text,
                        year=year,
                        genre=genre_text,
                        tags=selected_tags,
                    )

                with RekordboxDAO() as dao:
                    actual_tags = dao.get_track_tags(track.ID)
                    imported_track_id = str(track.ID)

            self.root.after(
                0,
                lambda path=downloaded_path, tags=actual_tags, tid=imported_track_id: self._on_download_success(
                    path,
                    tags,
                    tid,
                ),
            )
        except Exception as exc:
            self.root.after(0, lambda error=str(exc): self._on_download_failure(error))

    def _on_download_success(
        self,
        downloaded_path: str,
        actual_tags: list[str],
        imported_track_id: str = "",
    ) -> None:
        self.selected_file = downloaded_path
        self.file_var.set(downloaded_path)
        if not self.preview_source_var.get().strip():
            self.preview_source_var.set(downloaded_path)
        self._set_selected_tags(actual_tags)
        if imported_track_id:
            self._set_busy(False, "Download/import completed successfully.")
        else:
            self._set_busy(False, "Download completed successfully.")

        messagebox.showinfo(
            "Success",
            (
                "Track downloaded successfully.\n"
                f"Local file: {downloaded_path}\n"
                + (
                    "Imported to Rekordbox collection."
                    if imported_track_id
                    else "Original track import to Rekordbox was skipped."
                )
            ),
            parent=self.root,
        )

    def _on_download_failure(self, details: str) -> None:
        self._set_busy(False, "Download/import failed.")
        self._show_error("Download or import failed", details)

    def _on_duplicate_track(
        self, title: str, artist: str, downloaded_path: str | None = None
    ) -> None:
        if downloaded_path:
            self.selected_file = downloaded_path
            self.file_var.set(downloaded_path)
            if not self.preview_source_var.get().strip():
                self.preview_source_var.set(downloaded_path)
        self._set_busy(False, "Track already exists in the Rekordbox collection.")
        messagebox.showwarning(
            "Duplicate track",
            f'"{title}" by {artist} is already in your Rekordbox collection.',
            parent=self.root,
        )

    def _validate_metadata_inputs(
        self, require_album: bool = True
    ) -> Optional[tuple[str, str, str]]:
        title = self.track_title_var.get().strip()
        artist = self.artist_var.get().strip()
        album = self.album_var.get().strip()

        if not title:
            self._show_error("Missing track title", "Track title is required.")
            return None
        if not artist:
            self._show_error("Missing artist", "Artist name is required.")
            return None
        if require_album and not album:
            self._show_error("Missing album", "Album name is required.")
            return None
        return title, artist, album

    def _get_selected_tags(self) -> list[str]:
        return [name for name, var in self.tag_vars.items() if var.get()]

    def _set_selected_tags(self, selected: list[str]) -> None:
        selected_set = set(selected)
        for name, var in self.tag_vars.items():
            var.set(name in selected_set)

    @staticmethod
    def _safe_int(value: str) -> Optional[int]:
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _show_error(self, title: str, message: str) -> None:
        messagebox.showerror(title, message, parent=self.root)
