from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import List

from PyQt6.QtWidgets import (
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.core.samples_magnifier.audio import (
    normalize_audio_peak,
    read_audiosegment,
    truncate_silence,
    write_audiosegment,
)
from qt_ui_kit import SortableTable, accent_button, call_in_ui, mono_label, title_label
from qt_ui_kit.tab_system import FeatureContext, TabFeature
from qt_ui_kit.theme import SPACE_LG, SPACE_MD, SPACE_SM, SPACE_XS
from src.gui.widgets import BoundValue, ask_directory, ask_open_filenames, bind_label, bind_line_edit
from src.services.audio_metadata_service import copy_mp3_metadata
from src.user_config import settings


class SamplesMagnifierFeature(TabFeature):
    """Feature tab for normalizing/trimming sample files and exporting them."""

    name = "samples_magnifier"

    def __init__(self):
        self.input_path = BoundValue("")
        self.input_files: List[Path] = []
        self.output_dir = BoundValue(str(Path.cwd() / "samples_magnified"))
        self.status_var = BoundValue("Select one or more audio files to start.")

        self.root: QWidget | None = None
        self.tree: SortableTable | None = None
        self.run_btn: QPushButton | None = None
        self._is_running = False

    def build_main_tab(self, context: FeatureContext):
        self.root = context.root

        main_frame = QWidget()
        context.notebook.addTab(main_frame, "Samples Magnifier")
        self._create_widgets(main_frame)
        return main_frame

    def _create_widgets(self, parent: QWidget) -> None:
        wrapper = QVBoxLayout(parent)
        wrapper.setContentsMargins(SPACE_LG, SPACE_LG, SPACE_LG, SPACE_LG)
        wrapper.setSpacing(SPACE_SM)

        wrapper.addWidget(title_label("Samples Magnifier"))

        picker = QGroupBox("Audio and Output")
        picker_grid = QGridLayout(picker)
        picker_grid.setHorizontalSpacing(SPACE_SM)
        picker_grid.setVerticalSpacing(SPACE_XS)
        picker_grid.setColumnStretch(1, 1)
        self._path_row(
            picker_grid,
            "Input audio",
            self.input_path,
            self._pick_input,
            "Choose Files",
            0,
        )
        self._path_row(
            picker_grid,
            "Output folder",
            self.output_dir,
            self._pick_output,
            "Choose Folder",
            1,
        )
        wrapper.addWidget(picker)

        body = QHBoxLayout()
        body.setSpacing(SPACE_MD)

        controls = QGroupBox("Processing")
        controls_layout = QVBoxLayout(controls)
        controls_layout.setSpacing(SPACE_SM)
        controls_layout.addWidget(QLabel(
            "Normalize each file to -1.0 dB peak\n"
            "and trim surrounding silence using configured thresholds."
        ))
        controls_layout.addSpacing(SPACE_XS)

        self.run_btn = accent_button("Process Samples", on_click=self._start_processing)
        controls_layout.addWidget(self.run_btn)

        open_btn = QPushButton("Open Output Folder")
        open_btn.clicked.connect(lambda _checked=False: self._open_output_dir())
        controls_layout.addWidget(open_btn)
        controls_layout.addStretch(1)
        body.addWidget(controls)

        result = QGroupBox("Processing Results")
        result_layout = QVBoxLayout(result)
        self.tree = SortableTable(
            columns=[("Source File", 260), ("Exported File", 280), ("Status", 120)],
            height=20,
        )
        result_layout.addWidget(self.tree)
        body.addWidget(result, 1)
        wrapper.addLayout(body, 1)

        wrapper.addWidget(bind_label(self.status_var, mono_label("")))

    def _path_row(
        self,
        grid: QGridLayout,
        label: str,
        var: BoundValue,
        callback,
        button_text: str,
        row: int,
    ) -> None:
        grid.addWidget(QLabel(label), row, 0)
        entry = bind_line_edit(var, QLineEdit())
        entry.setMinimumWidth(entry.fontMetrics().averageCharWidth() * 60)
        grid.addWidget(entry, row, 1)
        btn = QPushButton(button_text)
        btn.clicked.connect(lambda _checked=False: callback())
        grid.addWidget(btn, row, 2)

    def _pick_input(self) -> None:
        selected = ask_open_filenames(
            self.root,
            title="Select audio files",
            filetypes=[
                ("Audio", "*.mp3 *.wav *.flac *.ogg *.m4a *.aac"),
                ("All files", "*.*"),
            ],
        )
        if selected:
            self.input_files = [Path(path) for path in selected]
            if len(self.input_files) == 1:
                self.input_path.set(str(self.input_files[0]))
            else:
                self.input_path.set(f"{len(self.input_files)} files selected")

    def _pick_output(self) -> None:
        selected = ask_directory(self.root, title="Select output folder")
        if selected:
            self.output_dir.set(selected)

    def _open_output_dir(self) -> None:
        path = Path(self.output_dir.get())
        if path.exists():
            os.startfile(path)
        else:
            QMessageBox.warning(
                self.root,
                "Missing folder",
                "Output folder does not exist yet.",
            )

    def _start_processing(self) -> None:
        if self._is_running:
            return

        output_folder = Path(self.output_dir.get())

        if not self.input_files:
            QMessageBox.critical(
                self.root,
                "Input missing",
                "Please choose one or more valid input audio files.",
            )
            return

        missing = [path for path in self.input_files if not path.exists()]
        if missing:
            QMessageBox.critical(
                self.root,
                "Input missing",
                f"Some selected files are missing.\nFirst missing: {missing[0]}",
            )
            return

        self.status_var.set(f"Processing {len(self.input_files)} file(s)...")
        self._set_running(True)
        worker = threading.Thread(
            target=self._run_processing,
            args=(list(self.input_files), output_folder),
            daemon=True,
        )
        worker.start()

    def _run_processing(self, input_files: List[Path], output_folder: Path) -> None:
        try:
            output_folder.mkdir(parents=True, exist_ok=True)

            processed: list[tuple[str, str, str]] = []
            exported_count = 0
            skipped_count = 0

            for idx, input_file in enumerate(input_files, start=1):
                if self.root is not None:
                    self.status_var.set(f"[{idx}/{len(input_files)}] Processing {input_file.name}...")

                if input_file.suffix.lower() not in settings.AUDIO_FILES_EXTENSIOINS:
                    processed.append((input_file.name, "-", "unsupported"))
                    skipped_count += 1
                    continue

                target_ext = f".{settings.AUDIO_EXPORT_FORMAT.lower()}"
                new_file_name = input_file.stem.split("__")[-1]
                output_file = output_folder / f"{new_file_name}{target_ext}"

                if output_file.exists():
                    processed.append((input_file.name, output_file.name, "skipped (exists)"))
                    skipped_count += 1
                    continue

                audio = read_audiosegment(str(input_file))
                normalized_audio = normalize_audio_peak(audio, target_peak_db=-1.0)
                truncated_audio = truncate_silence(
                    normalized_audio,
                    silence_threshold=settings.TRUNCATE_SILENCE_TRESHOLD,
                    chunk_size=settings.TRUNCATE_SILENCE_CHUNK_SIZE,
                )
                write_audiosegment(
                    audio=truncated_audio,
                    output_path=str(output_file),
                    format=settings.AUDIO_EXPORT_FORMAT,
                    source_path=str(input_file),
                )

                if (
                    input_file.suffix.lower() == ".mp3"
                    and output_file.suffix.lower() == ".mp3"
                ):
                    copy_mp3_metadata(
                        source_path=str(input_file),
                        target_path=str(output_file),
                    )

                processed.append((input_file.name, output_file.name, "exported"))
                exported_count += 1

            if self.root is not None:
                call_in_ui(self._render_results, processed)
                self.status_var.set(
                    f"Done. Exported {exported_count} file(s), skipped {skipped_count}."
                )
                call_in_ui(
                    QMessageBox.information,
                    self.root,
                    "Samples processing complete",
                    (
                        f"Input files: {len(input_files)}\n"
                        f"Exported: {exported_count}\n"
                        f"Skipped: {skipped_count}\n\n"
                        f"Output folder: {output_folder}"
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            if self.root is not None:
                call_in_ui(QMessageBox.critical, self.root, "Samples processing failed", str(exc))
                self.status_var.set(
                    "Processing failed. Check inputs and settings, then retry."
                )
        finally:
            if self.root is not None:
                call_in_ui(self._set_running, False)

    def _set_running(self, is_running: bool) -> None:
        self._is_running = is_running
        if self.run_btn is not None:
            self.run_btn.setEnabled(not is_running)

    def _render_results(self, rows: list[tuple[str, str, str]]) -> None:
        if self.tree is None:
            return
        self.tree.clear()
        for source, exported, status in rows:
            self.tree.insert(values=(source, exported, status))
