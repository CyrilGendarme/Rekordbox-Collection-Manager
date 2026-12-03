"""Small wrappers over QFileDialog for the tk-style (label, patterns) file types."""

from __future__ import annotations

from typing import Iterable, Optional

from PyQt6.QtWidgets import QFileDialog, QWidget


def name_filter(filetypes: Iterable[tuple[str, str]]) -> str:
    """[("Audio", "*.mp3 *.wav"), ("All files", "*.*")] -> "Audio (*.mp3 *.wav);;All files (*)"."""
    parts = []
    for label, patterns in filetypes:
        patterns = " ".join("*" if p == "*.*" else p for p in patterns.split())
        parts.append(f"{label} ({patterns})")
    return ";;".join(parts)


def ask_open_filename(
    parent: Optional[QWidget], title: str = "", filetypes: Iterable[tuple[str, str]] = ()
) -> str:
    """Path of one existing file, or "" when cancelled."""
    path, _ = QFileDialog.getOpenFileName(parent, title, "", name_filter(filetypes))
    return path


def ask_open_filenames(
    parent: Optional[QWidget], title: str = "", filetypes: Iterable[tuple[str, str]] = ()
) -> list[str]:
    """Paths of existing files, or [] when cancelled."""
    paths, _ = QFileDialog.getOpenFileNames(parent, title, "", name_filter(filetypes))
    return paths


def ask_directory(parent: Optional[QWidget], title: str = "", initial_dir: str = "") -> str:
    """Path of a folder, or "" when cancelled."""
    return QFileDialog.getExistingDirectory(parent, title, initial_dir or "")
