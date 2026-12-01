import tkinter as tk
from tkinter import ttk, messagebox
from typing import Callable, Iterable, Optional

from tk_ui_kit import AppShell, apply_theme
from tk_ui_kit.tab_system import FeatureContext, TabFeature, build_registered_tabs


class MainWindow:
    """Main application window for Rekordbox Collection Manager."""

    def __init__(self, controller):
        self.root = tk.Tk()
        self.root.title("Rekordbox Collection Manager")
        self.root.geometry("1280x820")
        self.root.minsize(900, 600)
        self.root.state("zoomed")  # start maximized on Windows
        self.controller = controller

        apply_theme(self.root)

        self.on_load_tracks: Optional[Callable] = None
        self.on_generate_set: Optional[Callable] = None
        self.on_add_link: Optional[Callable] = None
        self.on_delete_link: Optional[Callable] = None
        self._status_callback: Optional[Callable[[str], None]] = None
        self.tracks_tab = None

        self._create_widgets()

    def _create_widgets(self):
        self.shell = AppShell(
            self.root, title="Rekordbox Collection Manager", version="v1.0", status="ready."
        )
        self.shell.add_header_button("reload library", self.controller.refresh_collection)
        self.notebook = self.shell.notebook

    # ── Public API (called by AppController) ─────────────────────────────

    def register_features(self, features: Iterable[TabFeature], controller=None):
        context = FeatureContext(
            root=self.root, notebook=self.notebook, controller=controller
        )
        build_registered_tabs(context, features)

        # # Keep a stable handle for AppController's track operations.
        # self.tracks_tab = None
        # for feature in features:
        #     main_tab = getattr(feature, "main_tab", None)
        #     if main_tab is not None and hasattr(main_tab, "set_tracks"):
        #         self.tracks_tab = main_tab
        #         break

    def set_status_callback(self, callback: Callable[[str], None]):
        self._status_callback = callback

    def set_status(self, message: str):
        self.shell.set_status(message)
        if self._status_callback:
            self._status_callback(message)

    def show_info(self, title: str, message: str):
        messagebox.showinfo(title, message, parent=self.root)

    def show_error(self, title: str, message: str):
        messagebox.showerror(title, message, parent=self.root)

    def show_warning(self, title: str, message: str):
        messagebox.showwarning(title, message, parent=self.root)

    def run(self):
        self.root.mainloop()
