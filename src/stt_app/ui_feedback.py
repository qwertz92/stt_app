from __future__ import annotations

from collections.abc import Iterable

from PySide6 import QtCore, QtWidgets


def transcript_preview(text: str) -> str:
    """Let Qt elide at the actual width. Bound work for multi-hour dictations."""
    limit = 4096
    text = text.lstrip()
    value = " ".join(text[:limit].split())
    return value + "..." if len(text) > limit else value


# The inlineFieldButton rule must keep a smaller vertical box than the base
# QPushButton rule: buttons matched to an adjacent input via
# _match_field_button_height are fixed to the input's height, and the base
# rule's min-height/padding would otherwise exceed that fixed height and
# render the button taller than its field or clipped at the bottom.
BUTTON_FEEDBACK_STYLESHEET = """
QPushButton {
    min-height: 24px;
    padding: 4px 10px;
    border: 1px solid #aeb8c5;
    border-radius: 4px;
    background-color: #f7f9fc;
}
QPushButton:hover:enabled {
    background-color: #eef5ff;
    border-color: #7ea8e6;
}
QPushButton:pressed:enabled {
    background-color: #dcecff;
    border-color: #1a73e8;
}
QPushButton:disabled {
    color: #777;
    background-color: #f1f3f4;
    border-color: #d5d9df;
}
QPushButton[inlineFieldButton="true"] {
    min-height: 0px;
    padding: 1px 10px;
}
QPushButton[feedbackState="success"] {
    color: #1b5e20;
    background-color: #dff5e0;
    border-color: #89c88f;
}
QPushButton[feedbackState="success"]:hover:enabled {
    background-color: #d7f0d9;
    border-color: #6fb978;
}
QPushButton[feedbackState="success"]:pressed:enabled {
    background-color: #c9eacc;
    border-color: #4f9f59;
}
"""


class EmptyListNotice(QtCore.QObject):
    """A centred note over an empty list or table, gone as soon as it has rows.

    A child label of the view's viewport, so it adds no row, span or layout
    item that the view's own refresh logic would have to know about.
    """

    def __init__(self, view: QtWidgets.QAbstractItemView, text: str) -> None:
        super().__init__(view)
        self._viewport = view.viewport()
        self._label = QtWidgets.QLabel(text, self._viewport)
        self._label.setWordWrap(True)
        self._label.setAlignment(QtCore.Qt.AlignCenter)
        self._label.setStyleSheet("color: #555; background: transparent;")
        self._label.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self._label.hide()
        self._viewport.installEventFilter(self)

    def set_empty(self, empty: bool, *, text: str | None = None) -> None:
        if text is not None:
            self._label.setText(text)
        self._label.setVisible(empty)
        self._place()

    def _place(self) -> None:
        margin = 16
        self._label.setGeometry(
            margin,
            0,
            max(self._viewport.width() - 2 * margin, 0),
            self._viewport.height(),
        )

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if obj is self._viewport and event.type() == QtCore.QEvent.Type.Resize:
            self._place()
        return False


def reserve_button_width_for_texts(
    button: QtWidgets.QPushButton,
    texts: Iterable[str],
) -> None:
    current_text = button.text()
    width = button.minimumWidth()
    button.ensurePolished()
    try:
        for text in texts:
            button.setText(str(text))
            width = max(width, button.sizeHint().width())
    finally:
        button.setText(current_text)
    width = max(width, button.sizeHint().width())
    button.setMinimumWidth(width)


def set_button_feedback_state(
    button: QtWidgets.QPushButton,
    state: str | None,
) -> None:
    value = str(state or "")
    if button.property("feedbackState") == value:
        return
    button.setProperty("feedbackState", value)
    style = button.style()
    style.unpolish(button)
    style.polish(button)
    button.update()


def restore_vertical_scrollbar(
    widget: QtWidgets.QAbstractScrollArea,
    value: int,
) -> None:
    do_items_layout = getattr(widget, "doItemsLayout", None)
    if callable(do_items_layout):
        do_items_layout()
    scroll_bar = widget.verticalScrollBar()
    scroll_bar.setValue(max(0, min(int(value), scroll_bar.maximum())))
