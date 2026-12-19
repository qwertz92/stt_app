"""Remember window sizes and table layouts independently of settings."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from .app_paths import benchmark_ui_state_path
from .persistence import (
    atomic_write_json,
    lock_for_path,
    note_unreadable_store,
    quarantine_corrupt_file,
)

_LOGGER = logging.getLogger(__name__)
_COLUMNS_KEY = "result_columns"
_QT_MAX_DIMENSION = 16_777_215


@dataclass(frozen=True)
class WindowSize:
    width: int
    height: int
    maximized: bool


def _is_dimension(value: object) -> bool:
    return type(value) is int and 0 < value <= _QT_MAX_DIMENSION


def _window_size(raw: Any) -> WindowSize | None:
    if isinstance(raw, dict):
        width, height, maximized = (
            raw.get("width"),
            raw.get("height"),
            raw.get("maximized"),
        )
        if _is_dimension(width) and _is_dimension(height) and type(maximized) is bool:
            return WindowSize(width, height, maximized)
    return None


def _column_layout(raw: Any) -> tuple[list[str], dict[int, int], list[int]] | None:
    if not isinstance(raw, dict):
        return None
    identities, widths, order = (
        raw.get("identities"),
        raw.get("widths"),
        raw.get("order"),
    )
    if (
        not isinstance(identities, list)
        or any(not isinstance(identity, str) for identity in identities)
        or not isinstance(widths, dict)
        or not isinstance(order, list)
    ):
        return None
    indices = {str(i): i for i in range(len(identities))}
    if any(
        key not in indices or not _is_dimension(width) for key, width in widths.items()
    ):
        return None
    if order and (
        any(type(index) is not int for index in order)
        or sorted(order) != list(indices.values())
    ):
        return None
    return identities, {indices[key]: width for key, width in widths.items()}, order


class BenchmarkUIStateStore:
    def __init__(
        self, path: Path | None = None, *, column_key: str = _COLUMNS_KEY
    ) -> None:
        self._column_key = column_key
        self.path = path if path is not None else benchmark_ui_state_path()
        self._lock = lock_for_path(self.path)

    def _read(self) -> dict[str, Any] | None:
        """Under the store lock, quarantine only verified damage."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except OSError:
            note_unreadable_store(self.path)
            return None
        except (ValueError, RecursionError):
            data = None
        # Individual windows and columns are independent preferences.
        # Quarantine only if the container itself cannot be read as an object.
        if not isinstance(data, dict):
            _LOGGER.warning("benchmark_ui_state_invalid path=%s", self.path.name)
            return {} if quarantine_corrupt_file(self.path) is not None else None
        return data

    def _write(self, key: str, value: dict[str, Any] | None) -> bool:
        with self._lock:
            data = self._read()
            if data is None:
                return False
            if value == data.get(key):
                return True
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
            try:
                atomic_write_json(self.path, data)
            except OSError:
                _LOGGER.warning(
                    "benchmark_ui_state_write_failed path=%s", self.path.name
                )
                return False
            return True

    def window_size(self, key: str) -> WindowSize | None:
        with self._lock:
            return _window_size((self._read() or {}).get(key))

    def save_window_size(self, key: str, size: WindowSize) -> None:
        self._write(key, asdict(size))

    def columns(self, identities: tuple[str, ...]) -> tuple[dict[int, int], list[int]]:
        with self._lock:
            # A malformed per-table value is ignored independently. A later
            # deliberate change can replace it without losing other layouts.
            saved = _column_layout((self._read() or {}).get(self._column_key))
        if saved is not None and saved[0] == list(identities):
            return saved[1], saved[2]
        return {}, []

    def save_columns(
        self, identities: tuple[str, ...], widths: dict[int, int], order: list[int]
    ) -> bool:
        return self._write(
            self._column_key,
            {
                "identities": list(identities),
                "widths": {str(k): v for k, v in widths.items()},
                "order": order,
            },
        )

    def clear_columns(self) -> bool:
        return self._write(self._column_key, None)


class RememberedBenchmarkWindow(QtWidgets.QDialog):
    """Keep normal size and maximization, and let Qt place the window."""

    def __init__(self, key: str, parent: QtWidgets.QWidget | None) -> None:
        super().__init__(parent)
        self._window_state_key = key
        self._benchmark_ui_state = BenchmarkUIStateStore()
        self._maximized_before_minimize = False

    def restore_remembered_size(self, available: QtCore.QSize | None = None) -> bool:
        saved = self._benchmark_ui_state.window_size(self._window_state_key)
        if saved is None:
            return False
        size = QtCore.QSize(saved.width, saved.height)
        if available is None:
            parent = self.parentWidget()
            screen = parent.screen() if parent is not None else self.screen()
            if screen is None:
                return False
            available = screen.availableSize()
            # Ask Qt for native frame margins so the title bar also fits.
            self.winId()
            frame = self.frameSize() - self.size()
            available -= frame
        if not available.isValid() or size != size.boundedTo(available):
            return False
        # These dialogs set an explicit minimum, which overrides their layout hint.
        if size != size.expandedTo(self.minimumSize()):
            return False
        self.resize(size)
        if saved.maximized:
            self.setWindowState(self.windowState() | QtCore.Qt.WindowMaximized)
        return True

    def show_or_restore(self) -> None:
        if self.isMinimized():
            if self._maximized_before_minimize:
                self.showMaximized()
            else:
                self.showNormal()
        else:
            self.show()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.WindowStateChange and not self.isMinimized():
            self._maximized_before_minimize = self.isMaximized()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        super().hideEvent(event)
        if event.spontaneous():
            return
        maximized = self.isMaximized() or (
            self.isMinimized() and self._maximized_before_minimize
        )
        size = (
            self.normalGeometry().size()
            if maximized or self.isMinimized()
            else self.size()
        )
        if size.isValid() and not size.isEmpty():
            self._benchmark_ui_state.save_window_size(
                self._window_state_key,
                WindowSize(size.width(), size.height(), maximized),
            )
