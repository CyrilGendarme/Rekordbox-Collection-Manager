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

from src.core.ripped_records_to_tracks.rtt.pipeline import SplitOutput, split_audio_file
from src.core.ripped_records_to_tracks.rtt.segmentation import SegmentationConfig
from qt_ui_kit import LabeledSlider, SortableTable, accent_button, call_in_ui, mono_label, title_label
from qt_ui_kit.tab_system import FeatureContext, TabFeature
from qt_ui_kit.theme import SPACE_LG, SPACE_MD, SPACE_SM, SPACE_XS
from src.gui.widgets import BoundValue, ask_directory, ask_open_filenames, bind_label, bind_line_edit


class RippedRecordsToTracksFeature(TabFeature):
    """Feature tab for splitting long ripped recordings into individual tracks."""

    name = "ripped_records_to_tracks"

    def __init__(self):
        self.input_path = BoundValue("")
        self.input_files: List[Path] = []
        self.output_dir = BoundValue(str(Path.cwd() / "output_tracks"))
        self.status_var = BoundValue("Select one or more audio files to start.")

        # Slider values (BoundValue: read by the worker thread).
        self.min_track = BoundValue(40.0)
        self.silence_db = BoundValue(-36.0)
        self.silence_min = BoundValue(2.0)
        self.music_low_hz = BoundValue(200.0)
        self.music_high_hz = BoundValue(400.0)
        self.trim_silence_db = BoundValue(-52.0)
        self.input_trim_min_active_s = BoundValue(0.10)

        self.root: QWidget | None = None
        self.tree: SortableTable | None = None
        self.run_btn: QPushButton | None = None
        self._is_running = False

    def build_main_tab(self, context: FeatureContext):
        self.root = context.root

        main_frame = QWidget()
        context.notebook.addTab(main_frame, "Ripped Records")
        self._create_widgets(main_frame)
        return main_frame

    def _create_widgets(self, parent: QWidget) -> None:
        wrapper = QVBoxLayout(parent)
        wrapper.setContentsMargins(SPACE_LG, SPACE_LG, SPACE_LG, SPACE_LG)
        wrapper.setSpacing(SPACE_SM)

        wrapper.addWidget(title_label("Ripped Records to Tracks"))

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

        controls = QGroupBox("Segmentation Rules")
        controls_grid = QGridLayout(controls)
        controls_grid.setHorizontalSpacing(SPACE_MD)
        controls_grid.setVerticalSpacing(SPACE_SM)
        controls_grid.setColumnStretch(1, 1)

        self._slider(controls_grid, "Min track length (s)", self.min_track, 10.0, 240.0, 0)
        self._slider(controls_grid, "Silence threshold (dB)", self.silence_db, -70.0, -10.0, 1)
        self._slider(controls_grid, "Min silence window (s)", self.silence_min, 0.2, 6.0, 2)
        self._slider(controls_grid, "Music low freq (Hz)", self.music_low_hz, 20.0, 1000.0, 3)
        self._slider(controls_grid, "Music high freq (Hz)", self.music_high_hz, 100.0, 5000.0, 4)
        self._slider(
            controls_grid,
            "Trim start/end silence (dB)",
            self.trim_silence_db,
            -80.0,
            -20.0,
            5,
        )
        self._slider(
            controls_grid,
            "Ignore non-silence shorter than (s)",
            self.input_trim_min_active_s,
            0.02,
            0.50,
            6,
        )

        self.run_btn = accent_button("Split Into Tracks", on_click=self._start_split)
        controls_grid.setRowMinimumHeight(7, SPACE_SM)
        controls_grid.addWidget(self.run_btn, 8, 0, 1, 2)

        self.open_btn = QPushButton("Open Output Folder")
        self.open_btn.clicked.connect(lambda _checked=False: self._open_output_dir())
        controls_grid.addWidget(self.open_btn, 9, 0, 1, 2)
        controls_grid.setRowStretch(10, 1)
        controls.setMinimumWidth(560)
        body.addWidget(controls)

        result = QGroupBox("Detected Timeline")
        result_layout = QVBoxLayout(result)
        self.tree = SortableTable(
            columns=[
                ("Source File", 220),
                ("#", 40),
                ("Artist - Track - Album - Record Ref", 360),
                ("Start (s)", 80),
                ("End (s)", 80),
                ("Duration (s)", 90),
            ],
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

    def _slider(
        self,
        grid: QGridLayout,
        label: str,
        var: BoundValue,
        frm: float,
        to: float,
        row: int,
    ) -> None:
        grid.addWidget(QLabel(label), row, 0)
        slider = LabeledSlider(from_=frm, to=to, value=var.get(), command=var.set, label_width=9)
        grid.addWidget(slider, row, 1)

    def _pick_input(self) -> None:
        selected = ask_open_filenames(
            self.root,
            title="Select audio files",
            filetypes=[
                ("Audio", "*.mp3 *.wav *.flac *.ogg *.m4a"),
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

    def _start_split(self) -> None:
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

        self.status_var.set(
            f"Analyzing {len(self.input_files)} file(s)... this can take a while for long recordings."
        )
        self._set_running(True)

        worker = threading.Thread(
            target=self._run_split,
            args=(list(self.input_files), output_folder),
            daemon=True,
        )
        worker.start()

    def _run_split(self, input_files: List[Path], output_folder: Path) -> None:
        try:
            cfg = SegmentationConfig(
                min_track_len_s=float(self.min_track.get()),
                silence_db_threshold=float(self.silence_db.get()),
                silence_min_len_s=float(self.silence_min.get()),
                music_low_hz=float(self.music_low_hz.get()),
                music_high_hz=float(self.music_high_hz.get()),
                trim_silence_db_threshold=float(self.trim_silence_db.get()),
                input_trim_min_active_s=float(self.input_trim_min_active_s.get()),
            )

            results: List[tuple[Path, SplitOutput]] = []
            for idx, input_file in enumerate(input_files, start=1):
                if self.root is not None:
                    self.status_var.set(f"[{idx}/{len(input_files)}] Splitting {input_file.name}...")

                result = split_audio_file(
                    file_path=input_file,
                    output_dir=output_folder,
                    cfg=cfg,
                )
                results.append((input_file, result))

            if not results:
                if self.root is not None:
                    self.status_var.set("No files processed.")
                return

            total_tracks = sum(
                max(0, len(r.segmentation.boundaries_s) - 1) for _, r in results
            )

            if self.root is not None:
                call_in_ui(self._render_results, results)
                self.status_var.set(
                    f"Done. Processed {len(results)} file(s), created {total_tracks} tracks total."
                )
                call_in_ui(
                    QMessageBox.information,
                    self.root,
                    "Split complete",
                    (
                        f"Processed {len(results)} file(s).\n"
                        f"Total tracks exported: {total_tracks}\n\n"
                        f"Output folder: {output_folder}"
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            if self.root is not None:
                call_in_ui(QMessageBox.critical, self.root, "Split failed", str(exc))
                self.status_var.set("Split failed. Adjust parameters and retry.")
        finally:
            if self.root is not None:
                call_in_ui(self._set_running, False)

    def _set_running(self, is_running: bool) -> None:
        self._is_running = is_running
        if self.run_btn is not None:
            self.run_btn.setEnabled(not is_running)

    def _render_results(self, results: List[tuple[Path, SplitOutput]]) -> None:
        if self.tree is None:
            return

        self.tree.clear()

        total_tracks = 0
        for input_file, result in results:
            boundaries = result.segmentation.boundaries_s
            for idx in range(len(boundaries) - 1):
                start_s = boundaries[idx]
                end_s = boundaries[idx + 1]
                meta = result.track_metadata[idx] if idx < len(result.track_metadata) else None
                artist = meta.artist if meta and meta.artist else "?"
                title = meta.title if meta and meta.title else f"Track {idx + 1:02d}"
                album = meta.album if meta and meta.album else "?"
                record_ref = meta.record_ref if meta and meta.record_ref else "?"
                meta_text = f"{artist} - {title} - {album} - {record_ref}"

                self.tree.insert(
                    values=(
                        input_file.name,
                        idx + 1,
                        meta_text,
                        f"{start_s:.2f}",
                        f"{end_s:.2f}",
                        f"{(end_s - start_s):.2f}",
                    ),
                )
                total_tracks += 1

        self.status_var.set(f"Done. Created {total_tracks} tracks.")
