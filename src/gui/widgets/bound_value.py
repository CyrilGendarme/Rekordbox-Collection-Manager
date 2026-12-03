"""Thread-safe observable value bound to Qt widgets.

The tabs keep form state that worker threads read (paths, metadata fields)
and that several widgets may show (the same folder in a tab and in its
Configuration subtab). `BoundValue` holds that state as a plain Python value:

- `get()` returns the cached value and is safe from any thread;
- `set(value)` updates the value and the bound widgets. From a worker thread
  the whole update is queued with `call_in_ui`, so it keeps its order with the
  other UI callbacks the worker queues.

Bind widgets with `bind_line_edit`, `bind_label`, `bind_checkbox` and
`bind_combobox`: the widget shows the value and edits flow back into it.
"""

from __future__ import annotations

from typing import Any

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QCheckBox, QComboBox, QLabel, QLineEdit

from qt_ui_kit import call_in_ui, is_ui_thread


class BoundValue(QObject):
    """Value holder with a `changed(value)` signal always emitted on the GUI thread."""

    changed = pyqtSignal(object)

    def __init__(self, value: Any = "") -> None:
        super().__init__()
        self._value = value

    def get(self) -> Any:
        return self._value

    def set(self, value: Any) -> None:
        if not is_ui_thread():
            call_in_ui(self.set, value)
            return
        self._value = value
        self.changed.emit(value)

    def _store(self, value: Any) -> None:
        """Update from a bound widget: cache the value and sync the other widgets."""
        if value != self._value:
            self._value = value
            self.changed.emit(value)


def bind_line_edit(value: BoundValue, edit: QLineEdit) -> QLineEdit:
    """Two-way binding between a QLineEdit's text and `value` (a str)."""
    edit.setText(str(value.get()))

    def show(new_value: Any) -> None:
        text = str(new_value)
        if edit.text() != text:
            edit.setText(text)

    value.changed.connect(show)
    edit.textChanged.connect(value._store)
    return edit


def bind_label(value: BoundValue, label: QLabel) -> QLabel:
    """One-way binding: the label shows `value`."""
    label.setText(str(value.get()))
    value.changed.connect(lambda new_value: label.setText(str(new_value)))
    return label


def bind_checkbox(value: BoundValue, checkbox: QCheckBox) -> QCheckBox:
    """Two-way binding between a QCheckBox's checked state and `value` (a bool)."""
    checkbox.setChecked(bool(value.get()))

    def show(new_value: Any) -> None:
        if checkbox.isChecked() != bool(new_value):
            checkbox.setChecked(bool(new_value))

    value.changed.connect(show)
    checkbox.toggled.connect(lambda checked: value._store(bool(checked)))
    return checkbox


def bind_combobox(value: BoundValue, combo: QComboBox) -> QComboBox:
    """Two-way binding between a QComboBox's current text and `value` (a str).

    Works for editable and read-only combo boxes. A value that is not in a
    read-only combo's items leaves it without a current item.
    """

    def show(new_value: Any) -> None:
        text = str(new_value)
        if combo.currentText() == text:
            return
        if combo.isEditable():
            combo.setCurrentText(text)
        else:
            combo.setCurrentIndex(combo.findText(text))

    show(value.get())
    value.changed.connect(show)
    combo.currentTextChanged.connect(value._store)
    return combo
