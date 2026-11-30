"""Remember widget state across restarts.

``bind_state("scope", key=widget, ...)`` restores each widget from the saved config and
then writes every later change back. Writes are coalesced, so dragging a slider or
typing does not hit the disk on every event, and ``flush()`` runs when the window
closes.

State lives under ``config.extra["ui"][scope][key]``. Only plain JSON values are kept,
and secrets must never be bound here.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, QTimer
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QLineEdit,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QWidget,
)

from etools.config import get_config, save_config

log = logging.getLogger("etools.ui.persist")

UI_KEY = "ui"
_SAVE_DELAY_MS = 400
_SECRET_WORDS = ("password", "passwd", "secret", "token")


def load_value(scope: str, key: str, default: Any = None) -> Any:
    """One saved value, or *default*."""
    ui = (get_config().extra or {}).get(UI_KEY)
    if not isinstance(ui, dict):
        return default
    section = ui.get(scope)
    if not isinstance(section, dict):
        return default
    return section.get(key, default)


def store_value(scope: str, key: str, value: Any) -> None:
    """Record one value in memory and schedule a disk write."""
    if any(word in key.lower() for word in _SECRET_WORDS):
        return
    cfg = get_config()
    extra = dict(cfg.extra or {})
    ui = dict(extra.get(UI_KEY) or {})
    section = dict(ui.get(scope) or {})
    if section.get(key) == value:
        return
    section[key] = value
    ui[scope] = section
    extra[UI_KEY] = ui
    cfg.extra = extra
    request_save()


def request_save() -> None:
    """Schedule a debounced write after the caller changed ``get_config()`` directly."""
    if QCoreApplication.instance() is None:
        save_config()  # no event loop to run the timer (scripts, some tests)
        return
    _saver().schedule()


class _Saver(QObject):
    """Debounced ``save_config``."""

    def __init__(self) -> None:
        super().__init__()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(_SAVE_DELAY_MS)
        self._timer.timeout.connect(self.flush)
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.flush_pending)

    def flush_pending(self) -> None:
        if self._timer.isActive():
            self.flush()

    def schedule(self) -> None:
        self._timer.start()

    def flush(self) -> None:
        self._timer.stop()
        save_config()


_saver_instance: _Saver | None = None


def _saver() -> _Saver:
    global _saver_instance
    if _saver_instance is None:
        _saver_instance = _Saver()
    return _saver_instance


def flush() -> None:
    """Write the config now (window close), whether or not a debounced save is pending."""
    if _saver_instance is not None:
        _saver_instance._timer.stop()
    save_config()


# -- widget codecs -------------------------------------------------------------------


def _combo_get(box: QComboBox) -> Any:
    if box.isEditable():
        # Typed text that is not a list entry has no item data.
        index = box.findText(box.currentText())
        if index < 0:
            return box.currentText()
    data = box.currentData()
    if isinstance(data, (str, int, float, bool)):
        return data
    return box.currentText()


def _combo_set(box: QComboBox, value: Any) -> None:
    index = box.findData(value)
    if index < 0 and isinstance(value, str):
        index = box.findText(value)
    if index >= 0:
        box.setCurrentIndex(index)
    elif box.isEditable() and isinstance(value, str):
        box.setEditText(value)


def _tabs_set(tabs: QTabWidget, value: Any) -> None:
    if isinstance(value, int) and 0 <= value < tabs.count() and tabs.isTabEnabled(value):
        tabs.setCurrentIndex(value)


def _splitter_set(split: QSplitter, value: Any) -> None:
    if isinstance(value, list) and len(value) == split.count() and sum(value) > 0:
        split.setSizes([int(v) for v in value])


def _codec(widget: QWidget) -> tuple[Callable[[], Any], Callable[[Any], None], tuple] | None:
    """(getter, setter, change-signals) for the widget kinds we persist."""
    if isinstance(widget, QGroupBox):
        if not widget.isCheckable():
            return None
        return widget.isChecked, lambda v: widget.setChecked(bool(v)), (widget.toggled,)
    if isinstance(widget, (QCheckBox, QAbstractButton)):
        if not widget.isCheckable():
            return None
        return widget.isChecked, lambda v: widget.setChecked(bool(v)), (widget.toggled,)
    if isinstance(widget, QComboBox):
        # An editable box also changes when the user types a value that is not in the list.
        signals = (widget.currentIndexChanged,)
        if widget.isEditable():
            signals += (widget.editTextChanged,)
        return lambda: _combo_get(widget), lambda v: _combo_set(widget, v), signals
    if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
        return widget.value, lambda v: widget.setValue(v), (widget.valueChanged,)
    if isinstance(widget, QLineEdit):
        return widget.text, lambda v: widget.setText(str(v)), (widget.textChanged,)
    if isinstance(widget, QSplitter):
        return widget.sizes, lambda v: _splitter_set(widget, v), (widget.splitterMoved,)
    if isinstance(widget, QTabWidget):
        return widget.currentIndex, lambda v: _tabs_set(widget, v), (widget.currentChanged,)
    if isinstance(widget, QAbstractSpinBox):
        return None
    return None


def on_change(callback: Callable[[], None], *widgets: QWidget) -> None:
    """Call *callback* (no arguments) whenever any of *widgets* changes."""
    for widget in widgets:
        codec = _codec(widget)
        if codec is not None:
            for signal in codec[2]:
                signal.connect(lambda *_a: callback())


def bind_state(scope: str, **widgets: QWidget) -> None:
    """Restore and persist *widgets* under *scope*.

    Call it once, after the widgets are fully built and populated. Values that no
    longer fit (a removed combo entry, a different splitter layout) are ignored.
    """
    for key, widget in widgets.items():
        codec = _codec(widget)
        if codec is None:
            log.warning("cannot persist %s.%s (%s)", scope, key, type(widget).__name__)
            continue
        getter, setter, signals = codec
        saved = load_value(scope, key)
        if saved is not None:
            try:
                setter(saved)
            except (TypeError, ValueError, OverflowError):
                log.warning("ignored saved %s.%s=%r", scope, key, saved)

        def _write(*_args: Any, _key=key, _get=getter) -> None:
            try:
                value = _get()
            except RuntimeError:  # widget already deleted
                return
            if isinstance(value, float) and value != value:
                return
            store_value(scope, _key, value)

        for signal in signals:
            signal.connect(_write)
