#!/usr/bin/env python3
"""Unified application entry point.

This file consolidates startup features previously split between `main.py`
and the old root `app.py`.
"""

import logging
import os
import sys
import threading
from typing import Callable
from pathlib import Path

# Shared UI kit lives in the libs/tkinter-ui-kit git submodule. Make it importable
# even when it was not pip-installed (pip install -e libs/tkinter-ui-kit).
_UI_KIT_DIR = Path(__file__).resolve().parent / "libs" / "tkinter-ui-kit"
if _UI_KIT_DIR.is_dir() and str(_UI_KIT_DIR) not in sys.path:
    sys.path.insert(0, str(_UI_KIT_DIR))

from PyQt6.QtWidgets import QApplication, QMessageBox

from qt_ui_kit import apply_theme, call_in_ui
from src.app_controller import AppController
from src.utils import rekordbox_process


def setup_logging() -> None:
    """Configure application logging."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler("your_sets.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def _listen_for_ctrl_c(on_close: Callable[[], None]) -> None:
    """Optional global hotkey listener to force-close the app."""
    try:
        import keyboard  # Imported lazily because this dependency is optional.
    except Exception:
        logging.getLogger(__name__).warning(
            "Global hotkey disabled: package 'keyboard' is not available."
        )
        return

    keyboard.add_hotkey("ctrl+c", on_close)
    keyboard.wait()


def _bootstrap_rekordbox() -> bool:
    """Ensure Rekordbox is running and focused before launching the GUI."""
    if not rekordbox_process.is_rekordbox_running():
        rekordbox_process.launch_rekordbox()
        if not rekordbox_process.wait_for_rekordbox():
            QMessageBox.critical(None, "Error", "Failed to launch Rekordbox.")
            return False

    rekordbox_process.make_rekordbox_fullscreen_on_main_screen()
    rekordbox_process.focus_rekordbox_window()
    return True


def main() -> None:
    """Main application entry point."""
    try:
        setup_logging()
        logger = logging.getLogger(__name__)
        logger.info("Starting application")

        # Enable these features by environment variable when needed.
        enable_hotkey = os.getenv("APP_ENABLE_CTRL_C_HOTKEY", "0") == "1"
        ensure_rekordbox = os.getenv("APP_ENSURE_REKORDBOX", "0") == "1"

        app = QApplication(sys.argv)
        apply_theme(app)

        if ensure_rekordbox and not _bootstrap_rekordbox():
            sys.exit(1)

        controller = AppController.get_instance()

        if enable_hotkey:
            root = controller.window.root
            threading.Thread(
                target=_listen_for_ctrl_c,
                # The hotkey fires on the listener thread: close on the GUI thread.
                args=(lambda: call_in_ui(root.close),),
                daemon=True,
            ).start()

        controller.run()

    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Application terminated by user")
    except Exception as exc:
        logging.getLogger(__name__).exception("Fatal error: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
