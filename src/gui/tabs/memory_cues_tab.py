"""
Tab definitions for the Rekordbox Phrase-to-Memory Cue app.
This module now exposes a pluggable feature object for the generic tab system.
"""

from PyQt6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from src.core.memory_cues import processing
from qt_ui_kit.theme import SPACE_LG, SPACE_XL
from qt_ui_kit.tab_system import ConfigSubtabFeature, FeatureContext


class MemoryCuesFeature(ConfigSubtabFeature):
    name = "memory_cues"
    config_tab_title = "Memory Cues"

    def __init__(self):
        pass
    
    # -----------------------------
    # MEMORY CUES TAB
    # -----------------------------
    def build_main_tab(self, context: FeatureContext):
        main_frame = QWidget()
        context.notebook.addTab(main_frame, "Memory Cues")
        self._create_widgets(context, main_frame)
        return main_frame

    def _create_widgets(self, context: FeatureContext, parent: QWidget):
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(SPACE_XL, SPACE_LG, SPACE_XL, SPACE_LG)
        layout.setSpacing(SPACE_LG)

        actions = (
            (
                "Track per Track",
                lambda: processing.process_track_per_track_gui(message_box_callback=context.controller.show_message_box),
            ),
            (
                "All Tracks",
                lambda: processing.process_all_tracks_gui(message_box_callback=context.controller.show_message_box),
            ),
            (
                "Remove memory cues on tracks with less than two",
                lambda: processing.remove_memory_cues_if_less_than_two(),
            ),
            (
                "Remove '1.1 bars' cues",
                lambda: processing.remove_1_1_bars_cues_from_all_tracks(),
            ),
        )
        for text, command in actions:
            button = QPushButton(text)
            button.clicked.connect(lambda _checked=False, cmd=command: cmd())
            layout.addWidget(button)
        layout.addStretch(1)

    # -----------------------------
    # CONFIG TAB
    # -----------------------------
    def _create_config_widgets(self, context: FeatureContext, parent: QWidget) -> None:
        layout = QVBoxLayout(parent)
        layout.setContentsMargins(SPACE_XL, SPACE_XL, SPACE_XL, SPACE_XL)
        layout.addWidget(QLabel("Configuration settings coming soon..."))
        layout.addStretch(1)
