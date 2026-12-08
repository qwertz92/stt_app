"""Settings dialog: Hotkeys & Display tab mixin (split from the Transcription
tab).

Hosts the set-once controls -- the four global hotkeys, the overlay corner and
the tray middle-click toggle -- so the Transcription tab holds only what
changes during daily dictation (engine, model, language, mode, insertion) and
fits without scrolling.
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from .config import (
    DEFAULT_CANCEL_HOTKEY,
    DEFAULT_HOTKEY,
    DEFAULT_OVERLAY_CORNER,
    DEFAULT_SHOW_OVERLAY_HOTKEY,
    VALID_OVERLAY_CORNERS,
)
from .overlay_ui import PIN_BUTTON_FLOATING_TEXT, PIN_BUTTON_PINNED_TEXT
from .settings_dialog_helpers import (
    _OVERLAY_CORNER_LABELS,
    _WheelPassthroughComboBox,
    mark_default_choice,
    unlabelled_row_label,
)

# The widest chord a hotkey field has to show: all four modifiers and a
# two-digit function key, in the text the field itself renders.
_WIDEST_HOTKEY_TEXT = QtGui.QKeySequence(
    QtCore.Qt.CTRL
    | QtCore.Qt.ALT
    | QtCore.Qt.SHIFT
    | QtCore.Qt.META
    | QtCore.Qt.Key_F12
).toString(QtGui.QKeySequence.NativeText)
# Room beside that text for the field's frame, text margins and clear button.
_HOTKEY_FIELD_EXTRA_PX = 48


class _HotkeysTabMixin:
    def _build_hotkeys_tab(self) -> None:
        """Build the Hotkeys & Display tab.

        Must run before ``_build_audio_tab``, which applies the shared form
        label column across General, this tab and its own.
        """
        tab, content = self._create_scroll_tab()
        layout = QtWidgets.QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # --- Hotkeys section ---
        hotkey_box, hotkey_form = self._general_form_box("Hotkeys")

        self.hotkey_edit = QtWidgets.QKeySequenceEdit()
        self.hotkey_edit.setMaximumSequenceLength(1)
        if hasattr(self.hotkey_edit, "setClearButtonEnabled"):
            self.hotkey_edit.setClearButtonEnabled(True)
        self.hotkey_hint_label = QtWidgets.QLabel(
            "Starts and stops a recording. Click the field and press the "
            f"combination to record it. Default: {DEFAULT_HOTKEY}."
        )
        # Wrapped like every other hint: unwrapped, its full text width was
        # the page's minimum width.
        self.hotkey_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.hotkey_hint_label)
        hotkey_form.addRow(
            "Recording Hotkey",
            self._field_with_hint(self.hotkey_edit, self.hotkey_hint_label),
        )

        self.cancel_hotkey_edit = QtWidgets.QKeySequenceEdit()
        self.cancel_hotkey_edit.setMaximumSequenceLength(1)
        if hasattr(self.cancel_hotkey_edit, "setClearButtonEnabled"):
            self.cancel_hotkey_edit.setClearButtonEnabled(True)
        self.cancel_hotkey_hint_label = QtWidgets.QLabel(
            "Stops the current recording or transcription (must differ from "
            f"the recording hotkey). Default: {DEFAULT_CANCEL_HOTKEY}."
        )
        self.cancel_hotkey_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.cancel_hotkey_hint_label)
        hotkey_form.addRow(
            "Cancel Hotkey",
            self._field_with_hint(
                self.cancel_hotkey_edit, self.cancel_hotkey_hint_label
            ),
        )

        self.show_overlay_hotkey_edit = QtWidgets.QKeySequenceEdit()
        self.show_overlay_hotkey_edit.setMaximumSequenceLength(1)
        if hasattr(self.show_overlay_hotkey_edit, "setClearButtonEnabled"):
            self.show_overlay_hotkey_edit.setClearButtonEnabled(True)
        self.show_overlay_hotkey_hint_label = QtWidgets.QLabel(
            "Brings the overlay to the front to check the last transcript, "
            "like the tray's Show overlay. Clear the field to disable. "
            f"Default: {DEFAULT_SHOW_OVERLAY_HOTKEY}."
        )
        self.show_overlay_hotkey_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.show_overlay_hotkey_hint_label)
        hotkey_form.addRow(
            "Overlay Hotkey",
            self._field_with_hint(
                self.show_overlay_hotkey_edit,
                self.show_overlay_hotkey_hint_label,
            ),
        )

        self.repaste_hotkey_edit = QtWidgets.QKeySequenceEdit()
        self.repaste_hotkey_edit.setMaximumSequenceLength(1)
        if hasattr(self.repaste_hotkey_edit, "setClearButtonEnabled"):
            self.repaste_hotkey_edit.setClearButtonEnabled(True)
        # `DEFAULT_REPASTE_HOTKEY` is empty: the default is "no hotkey".
        self.repaste_hotkey_hint_label = QtWidgets.QLabel(
            "Pastes the last transcript again into the currently focused "
            "window (also in the tray menu). Leave empty to disable; off by "
            "default."
        )
        self.repaste_hotkey_hint_label.setWordWrap(True)
        self._style_field_hint_label(self.repaste_hotkey_hint_label)
        hotkey_form.addRow(
            "Re-paste Hotkey",
            self._field_with_hint(
                self.repaste_hotkey_edit, self.repaste_hotkey_hint_label
            ),
        )
        layout.addWidget(hotkey_box)

        # --- Display section ---
        display_box, display_form = self._general_form_box("Display")

        self.overlay_corner_combo = _WheelPassthroughComboBox()
        for value in VALID_OVERLAY_CORNERS:
            self.overlay_corner_combo.addItem(
                _OVERLAY_CORNER_LABELS.get(value, value), value
            )
        mark_default_choice(self.overlay_corner_combo, DEFAULT_OVERLAY_CORNER)
        overlay_corner_hint = QtWidgets.QLabel(
            "Choose where the always-on-top recording overlay appears."
        )
        overlay_corner_hint.setWordWrap(True)
        self._style_field_hint_label(overlay_corner_hint)
        display_form.addRow(
            "Overlay Corner",
            self._field_with_hint(self.overlay_corner_combo, overlay_corner_hint),
        )

        self.tray_middle_click_checkbox = QtWidgets.QCheckBox(
            "Middle-click the tray icon to start/stop dictation"
        )
        tray_middle_click_hint = QtWidgets.QLabel(
            "Works like the recording hotkey. Double-click still opens Settings."
        )
        tray_middle_click_hint.setWordWrap(True)
        self._style_field_hint_label(tray_middle_click_hint)
        display_form.addRow(
            unlabelled_row_label(),
            self._field_with_hint(
                self.tray_middle_click_checkbox,
                tray_middle_click_hint,
            ),
        )
        # People look for these two here. They are the overlay's own controls
        # (`overlay_ui.py`) and are saved from there, so Settings has no copy.
        self.display_overlay_note_label = QtWidgets.QLabel(
            "Overlay opacity is the slider in the overlay's footer, and whether "
            f"it stays on top is its {PIN_BUTTON_PINNED_TEXT} / "
            f"{PIN_BUTTON_FLOATING_TEXT} button. Both are saved when you "
            "change them there."
        )
        self.display_overlay_note_label.setWordWrap(True)
        self._style_field_hint_label(self.display_overlay_note_label)
        display_form.addRow(unlabelled_row_label(), self.display_overlay_note_label)
        layout.addWidget(display_box)
        self._fit_hotkey_fields()

        # The shared label column spanning General, this tab and Audio &
        # Recording is applied by _build_audio_tab once all three exist.
        self._hotkeys_forms = (hotkey_form, display_form)
        layout.addStretch(1)
        self.tabs.addTab(tab, "Hotkeys && Display")

    def _fit_hotkey_fields(self) -> None:
        """Make each hotkey field as wide as a hotkey, not as the page.

        One chord stretched across 500 px read as a text field to type into.
        Measured from the field's font, so it grows with the system text
        size, and left-aligned in its row so the hint below keeps the
        full width.
        """
        for edit in (
            self.hotkey_edit,
            self.cancel_hotkey_edit,
            self.show_overlay_hotkey_edit,
            self.repaste_hotkey_edit,
        ):
            width = (
                edit.fontMetrics().horizontalAdvance(_WIDEST_HOTKEY_TEXT)
                + _HOTKEY_FIELD_EXTRA_PX
            )
            edit.setFixedWidth(width)
            wrapper_layout = edit.parentWidget().layout()
            if wrapper_layout is not None:
                wrapper_layout.setAlignment(edit, QtCore.Qt.AlignLeft)
