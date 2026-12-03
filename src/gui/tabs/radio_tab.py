from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.core.radio_sync import SyncResult, VpsTarget, sync_to_vps, target_from_settings
from qt_ui_kit import LogView, accent_button, call_in_ui, dim_label
from qt_ui_kit.tab_system import ConfigSubtabFeature, FeatureContext
from qt_ui_kit.theme import SPACE_MD, SPACE_SM, SPACE_XS
from src.gui.widgets import BoundValue, ask_directory, bind_label, bind_line_edit
from src.user_config import persist_setting, settings


class RadioFeature(ConfigSubtabFeature):
    """Push tracks whose genre matches a regex (default "33") to the radio VPS."""

    name = "radio"
    config_tab_title = "Radio"

    # (setting key, label) shown on the main tab
    _FIELDS = (
        ("RADIO_LOCAL_DIR", "Local music folder"),
        ("RADIO_GENRE_REGEX", "Genre regex"),
    )
    # (setting key, label) VPS connection, shown in Configuration > Radio
    _CONFIG_FIELDS = (
        ("RADIO_VPS_HOST", "VPS host"),
        ("RADIO_VPS_USERNAME", "Username"),
        ("RADIO_VPS_PORT", "SSH port"),
        ("RADIO_VPS_REMOTE_DIR", "Remote folder"),
    )

    def __init__(self):
        self.root: QWidget | None = None
        self.vars = {key: BoundValue(str(getattr(settings, key))) for key, _ in self._FIELDS}
        self.config_vars = {
            key: BoundValue(str(getattr(settings, key))) for key, _ in self._CONFIG_FIELDS
        }
        self.config_status_var = BoundValue("")
        self.status_var = BoundValue("Configure the VPS, then push tracks.")
        self.sync_metadata_check: QCheckBox | None = None
        self.log: LogView | None = None
        self._buttons: list[QPushButton] = []

    def build_main_tab(self, context: FeatureContext) -> Optional[QWidget]:
        self.root = context.root
        main_frame = QWidget()
        context.notebook.addTab(main_frame, "Radio")
        self._create_widgets(main_frame)
        return main_frame

    def _create_config_widgets(self, context: FeatureContext, parent: QWidget) -> None:
        page = QVBoxLayout(parent)
        page.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_MD)

        wrapper = QGroupBox("VPS Connection")
        grid = QGridLayout(wrapper)
        grid.setHorizontalSpacing(SPACE_SM)
        grid.setVerticalSpacing(SPACE_XS)
        grid.setColumnStretch(1, 1)

        for row, (key, label) in enumerate(self._CONFIG_FIELDS):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(bind_line_edit(self.config_vars[key], QLineEdit()), row, 1)

        grid.addWidget(
            accent_button("Apply", on_click=self._apply_vps_config),
            len(self._CONFIG_FIELDS), 0, 1, 3,
        )
        grid.addWidget(
            bind_label(self.config_status_var, dim_label("")),
            len(self._CONFIG_FIELDS) + 1, 0, 1, 3,
        )
        page.addWidget(wrapper)
        page.addStretch(1)

    def _apply_vps_config(self) -> None:
        values = {key: var.get().strip() for key, var in self.config_vars.items()}
        if not values["RADIO_VPS_HOST"]:
            QMessageBox.warning(self.root, "Radio", "VPS host is required.")
            return
        if not values["RADIO_VPS_USERNAME"]:
            QMessageBox.warning(self.root, "Radio", "VPS username is required.")
            return
        try:
            port = int(values["RADIO_VPS_PORT"] or 22)
        except ValueError:
            QMessageBox.warning(self.root, "Radio", "SSH port must be a number.")
            return
        values["RADIO_VPS_PORT"] = port
        values["RADIO_VPS_REMOTE_DIR"] = values["RADIO_VPS_REMOTE_DIR"] or "radio_music"

        for key, value in values.items():
            persist_setting(key, value)
            self.config_vars[key].set(str(value))
        self.config_status_var.set("VPS connection saved.")

    def _create_widgets(self, parent: QWidget) -> None:
        page = QVBoxLayout(parent)
        page.setContentsMargins(SPACE_MD, SPACE_MD, SPACE_MD, SPACE_SM)
        page.setSpacing(SPACE_SM)

        form = QGroupBox("Source")
        grid = QGridLayout(form)
        grid.setHorizontalSpacing(SPACE_SM)
        grid.setVerticalSpacing(SPACE_XS)
        grid.setColumnStretch(1, 1)

        for row, (key, label) in enumerate(self._FIELDS):
            grid.addWidget(QLabel(label), row, 0)
            grid.addWidget(bind_line_edit(self.vars[key], QLineEdit()), row, 1)
        choose_btn = QPushButton("Choose Folder")
        choose_btn.clicked.connect(lambda _checked=False: self._choose_local_dir())
        grid.addWidget(choose_btn, 0, 2)
        grid.addWidget(
            dim_label("VPS connection is configured in Configuration > Radio."),
            len(self._FIELDS), 0, 1, 3,
        )
        page.addWidget(form)

        actions = QHBoxLayout()
        actions.setSpacing(SPACE_SM)
        push_btn = accent_button(
            "Push matching tracks to VPS", on_click=lambda: self._start_sync(dry_run=False)
        )
        actions.addWidget(push_btn)
        dry_btn = QPushButton("Dry run (list only)")
        dry_btn.clicked.connect(lambda _checked=False: self._start_sync(dry_run=True))
        actions.addWidget(dry_btn)
        actions.addSpacing(SPACE_SM)
        self.sync_metadata_check = QCheckBox("Update metadata && covers of files already on VPS")
        self.sync_metadata_check.setChecked(True)
        actions.addWidget(self.sync_metadata_check)
        actions.addStretch(1)
        page.addLayout(actions)
        self._buttons = [push_btn, dry_btn]

        log_frame = QGroupBox("Log")
        log_layout = QVBoxLayout(log_frame)
        self.log = LogView(height=20)
        log_layout.addWidget(self.log)
        page.addWidget(log_frame, 1)

        page.addWidget(bind_label(self.status_var, dim_label("")))

    def _choose_local_dir(self) -> None:
        selected = ask_directory(self.root, initial_dir=self.vars["RADIO_LOCAL_DIR"].get())
        if selected:
            self.vars["RADIO_LOCAL_DIR"].set(selected)

    def _append_log(self, message: str) -> None:
        if self.log is None:
            return
        self.log.append(message)
        self.status_var.set(message)

    def _report(self, message: str) -> None:
        """Thread-safe progress callback."""
        call_in_ui(self._append_log, message)

    def _set_running(self, running: bool) -> None:
        for button in self._buttons:
            button.setEnabled(not running)

    def _start_sync(self, dry_run: bool) -> None:
        values = {key: var.get().strip() for key, var in self.vars.items()}
        if not values["RADIO_LOCAL_DIR"]:
            QMessageBox.warning(self.root, "Radio", "Local music folder is required.")
            return
        if not settings.RADIO_VPS_HOST or not settings.RADIO_VPS_USERNAME:
            QMessageBox.warning(
                self.root,
                "Radio", "VPS host and username are not configured (Configuration > Radio, then Apply).",
            )
            return
        password, accepted = QInputDialog.getText(
            self.root,
            "VPS password",
            f"Password for {settings.RADIO_VPS_USERNAME}@{settings.RADIO_VPS_HOST}:",
            QLineEdit.EchoMode.Password,
        )
        if not accepted:
            return
        if not password:
            QMessageBox.warning(self.root, "Radio", "VPS password is required.")
            return
        target = target_from_settings(password)

        for key, value in values.items():
            if str(getattr(settings, key)) != value:
                persist_setting(key, value)

        self._set_running(True)
        threading.Thread(
            target=self._sync_worker,
            args=(
                Path(values["RADIO_LOCAL_DIR"]),
                target,
                values["RADIO_GENRE_REGEX"] or "33",
                dry_run,
                self.sync_metadata_check.isChecked(),
            ),
            daemon=True,
        ).start()

    def _sync_worker(
        self, local_dir: Path, target: VpsTarget, pattern: str, dry_run: bool, sync_metadata: bool
    ) -> None:
        try:
            result = sync_to_vps(
                local_dir,
                target,
                pattern,
                dry_run=dry_run,
                progress=self._report,
                sync_metadata=sync_metadata,
            )
            call_in_ui(self._on_sync_done, result, dry_run)
        except Exception as exc:
            call_in_ui(self._on_sync_failed, str(exc))

    def _on_sync_done(self, result: SyncResult, dry_run: bool) -> None:
        self._set_running(False)
        if dry_run:
            for relative in result.pushed:
                self._append_log(f"would push: {relative}")
            self._append_log(
                f"Dry run: {len(result.pushed)} to push, {result.skipped} already on VPS."
            )
        for relative, error in result.failed:
            self._append_log(f"FAILED: {relative}: {error}")
        for relative, error in result.metadata_failed:
            self._append_log(f"METADATA FAILED: {relative}: {error}")
        for relative, error in result.cover_failed:
            self._append_log(f"COVER FAILED: {relative}: {error}")
        for relative in result.removed:
            if dry_run:
                self._append_log(f"would remove: {relative}")
        for relative, error in result.remove_failed:
            self._append_log(f"REMOVE FAILED: {relative}: {error}")

    def _on_sync_failed(self, error: str) -> None:
        self._set_running(False)
        self._append_log(f"ERROR: {error}")
        QMessageBox.critical(self.root, "Radio", error)
