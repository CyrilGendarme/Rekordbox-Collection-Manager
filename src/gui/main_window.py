import sys
from typing import Callable, Iterable, Optional

from PyQt6.QtWidgets import QApplication, QMessageBox

from qt_ui_kit import AppShell, apply_theme, call_in_ui, is_ui_thread
from qt_ui_kit.tab_system import FeatureContext, TabFeature, build_registered_tabs


class MainWindow:
    """Main application window for Rekordbox Collection Manager.

    `root` is the AppShell (a QMainWindow). `set_status`, `show_info`,
    `show_error` and `show_warning` may be called from any thread.
    """

    def __init__(self, controller):
        app = QApplication.instance()
        if app is None:
            # app.py creates and themes the QApplication; this keeps the window
            # usable when the controller is built on its own.
            app = QApplication(sys.argv)
            apply_theme(app)
        self._app = app
        self.controller = controller

        self.on_load_tracks: Optional[Callable] = None
        self.on_generate_set: Optional[Callable] = None
        self.on_add_link: Optional[Callable] = None
        self.on_delete_link: Optional[Callable] = None
        self._status_callback: Optional[Callable[[str], None]] = None
        self.tracks_tab = None

        self._create_widgets()

    def _create_widgets(self):
        self.shell = AppShell(
            title="Rekordbox Collection Manager", version="v1.0", status="ready."
        )
        self.root = self.shell
        self.root.resize(1280, 820)
        self.root.setMinimumSize(900, 600)
        self.shell.add_header_button("reload library", self.controller.refresh_collection)
        self.notebook = self.shell.notebook

    # ── Public API (called by AppController) ─────────────────────────────

    def register_features(self, features: Iterable[TabFeature], controller=None):
        context = FeatureContext(
            root=self.root, notebook=self.notebook, controller=controller
        )
        build_registered_tabs(context, features)

    def set_status_callback(self, callback: Callable[[str], None]):
        self._status_callback = callback

    def set_status(self, message: str):
        if not is_ui_thread():
            call_in_ui(self.set_status, message)
            return
        self.shell.set_status(message)
        if self._status_callback:
            self._status_callback(message)

    def show_info(self, title: str, message: str):
        self._show(QMessageBox.information, title, message)

    def show_error(self, title: str, message: str):
        self._show(QMessageBox.critical, title, message)

    def show_warning(self, title: str, message: str):
        self._show(QMessageBox.warning, title, message)

    def _show(self, box, title: str, message: str) -> None:
        if not is_ui_thread():
            call_in_ui(box, self.root, title, message)
            return
        box(self.root, title, message)

    def run(self):
        self.root.showMaximized()  # start maximized (was root.state("zoomed"))
        self._app.exec()
