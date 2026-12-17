"""Edit literal corrections without exposing the settings-file syntax."""

from __future__ import annotations

from PySide6 import QtCore, QtWidgets

from .dialog_style import DIALOG_STYLESHEET, make_label_selectable
from .personal_corrections import (
    MAX_RULES,
    format_corrections,
    parse_corrections,
    validate_rule,
)
from .settings_dialog_helpers import _WheelPassthroughComboBox

CORRECTIONS_SCOPE = (
    "Applied to batch results, imports and retranscriptions; not while streaming."
)


class _RuleRow(QtWidgets.QWidget):
    def __init__(self, source: str, replacement: str | None) -> None:
        super().__init__()
        self.source = QtWidgets.QLineEdit(source)
        self.source.setPlaceholderText("Word or phrase")
        self.source.setAccessibleName("Find")
        self.action = _WheelPassthroughComboBox()
        self.action.addItems(["Replace", "Remove"])
        self.action.setAccessibleName("Action")
        self.target = QtWidgets.QLineEdit(replacement or "")
        self.target.setAccessibleName("Replace with")
        self.delete = QtWidgets.QPushButton("Delete rule")
        self.delete.setAutoDefault(False)
        self._replacement = ""
        self.action.currentIndexChanged.connect(self._change_action)
        self._change_action(0)
        if replacement == "":
            self.action.setCurrentIndex(1)

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.source, 1)
        layout.addWidget(self.action)
        layout.addWidget(self.target, 1)
        layout.addWidget(self.delete)

    def _change_action(self, index: int) -> None:
        if index:
            self._replacement = self.target.text()
            self.target.clear()
        elif not self.target.isEnabled():
            self.target.setText(self._replacement)
        self.target.setEnabled(not index)
        self.target.setPlaceholderText("Removed from text" if index else "Replace with")


class PersonalCorrectionsDialog(QtWidgets.QDialog):
    def __init__(self, rules: dict[str, str], parent: QtWidgets.QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Personal Corrections")
        self.setWindowFlag(QtCore.Qt.WindowContextHelpButtonHint, False)
        self.setStyleSheet(
            DIALOG_STYLESHEET
            + """
            QLineEdit, QComboBox {
                color: #172033; background: white; border: 1px solid #728096;
                border-radius: 4px; padding: 3px 6px;
            }
            QLineEdit { placeholder-text-color: #53647a; }
            QLineEdit:focus, QComboBox:focus { border-color: #12558a; }
            QLineEdit:disabled { background: #e9edf3; color: #46576a; }
            QPushButton { border-color: #728096; }
            QPushButton:focus { border-color: #12558a; }
        """
        )
        self.resize(690, 425)
        self.setMinimumSize(550, 265)
        self.rules = rules
        self.rows: list[_RuleRow] = []
        layout = QtWidgets.QVBoxLayout(self)
        self.instructions = QtWidgets.QLabel(
            "Enter one word or phrase per row. Match capitalization exactly.\n"
            + CORRECTIONS_SCOPE
        )
        self.instructions.setWordWrap(True)
        layout.addWidget(self.instructions)

        actions = QtWidgets.QHBoxLayout()
        self.add = QtWidgets.QPushButton("Add rule")
        self.add.clicked.connect(lambda: self._add_row())
        self.fillers = QtWidgets.QPushButton("Remove äh and ähm")
        self.fillers.setToolTip(
            "Add removal rules for äh, ähm, Äh and Ähm. Existing rules stay as they are."
        )
        self.fillers.clicked.connect(self._add_fillers)
        for button in (self.add, self.fillers):
            button.setAutoDefault(False)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)

        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        content = QtWidgets.QWidget()
        self._grid = QtWidgets.QVBoxLayout(content)
        self._grid.setContentsMargins(1, 1, 1, 1)
        self._grid.setAlignment(QtCore.Qt.AlignTop)
        self._grid.setSizeConstraint(QtWidgets.QLayout.SetMinAndMaxSize)
        self.scroll.setWidget(content)
        content.setAutoFillBackground(False)
        self.scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(self.scroll, 1)

        self.feedback = QtWidgets.QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(QtCore.Qt.PlainText)
        make_label_selectable(self.feedback)
        layout.addWidget(self.feedback)
        buttons = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        )
        buttons.button(QtWidgets.QDialogButtonBox.Ok).setProperty("primary", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for source, target in rules.items():
            self._add_row(source, target, focus=False)
        if not rules:
            self._add_row()
        first = self.rows[0]
        headings = QtWidgets.QHBoxLayout()
        for caption, field in (
            ("Find", first.source),
            ("Action", first.action),
            ("Replace with", first.target),
            ("", first.delete),
        ):
            label = QtWidgets.QLabel(caption)
            if field in (first.action, first.delete):
                label.setFixedWidth(field.sizeHint().width())
                headings.addWidget(label)
            else:
                headings.addWidget(label, 1)
        self._grid.insertLayout(0, headings)
        first.source.setFocus()

    def _feedback(self, message: str = "") -> None:
        self.feedback.setStyleSheet("color: #a11017;" if message else "")
        self.feedback.setText(
            message or "Choose OK, then Save in Settings to apply your changes."
        )

    def _add_row(
        self, source: str = "", target: str | None = None, *, focus: bool = True
    ) -> None:
        if len(self.rows) >= MAX_RULES:
            self._feedback(
                f"You can have up to {MAX_RULES} rules. Delete a rule to add another."
            )
            return
        row = _RuleRow(source, target)
        row.delete.clicked.connect(lambda: self._delete_row(row))
        self.rows.append(row)
        self._grid.addWidget(row)
        row.ensurePolished()
        height = max(
            control.sizeHint().height()
            for control in (row.source, row.action, row.target, row.delete)
        )
        for control in (row.source, row.action, row.target, row.delete):
            control.setFixedHeight(height)
        self._feedback()
        if focus:
            row.show()
            row.source.setFocus()
            # The viewport learns its new scroll range on the layout event.
            QtCore.QTimer.singleShot(
                0, row, lambda: self.scroll.ensureWidgetVisible(row)
            )

    def _delete_row(self, row: _RuleRow) -> None:
        self.rows.remove(row)
        self._grid.removeWidget(row)
        row.hide()
        row.deleteLater()
        self._feedback()

    def _add_fillers(self) -> None:
        existing = {row.source.text().strip() for row in self.rows}
        missing = [word for word in ("äh", "ähm", "Äh", "Ähm") if word not in existing]
        blanks = [
            row
            for row in self.rows
            if not row.source.text().strip() and not row.target.text().strip()
        ]
        if len(self.rows) - len(blanks) + len(missing) > MAX_RULES:
            self._feedback(f"Adding these rules would exceed the limit of {MAX_RULES}.")
            return
        for row in blanks:
            self._delete_row(row)
        for word in missing:
            self._add_row(word, "")
        if len(missing) < 4:
            self._feedback()
            self.feedback.setText(
                "Existing rules were kept. Choose OK, then Save in Settings."
            )

    def accept(self) -> None:
        rules = {}
        for number, row in enumerate(self.rows, 1):
            source = row.source.text().strip()
            target = row.target.text().strip()
            remove = row.action.currentIndex() == 1
            if not source and not target and not remove:
                continue
            try:
                validate_rule(source, target, remove=remove)
                if source in rules:
                    raise ValueError("This word or phrase already has a rule.")
            except ValueError as exc:
                self._feedback(f"Rule {number}: {exc}")
                self.scroll.ensureWidgetVisible(row)
                (
                    row.target if source and not target and not remove else row.source
                ).setFocus()
                return
            rules[source] = target
        self.rules = rules
        super().accept()

    @classmethod
    def edit(cls, parent: QtWidgets.QWidget, value: str) -> str | None:
        try:
            rules = parse_corrections(value)
        except ValueError as exc:
            warning = QtWidgets.QMessageBox(parent)
            warning.setWindowTitle("Unreadable corrections")
            warning.setText(f"{exc}\nNo rules are active. Start a new list instead?")
            warning.setDetailedText(value)
            warning.setStandardButtons(
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.Cancel
            )
            warning.setDefaultButton(QtWidgets.QMessageBox.Cancel)
            if warning.exec() != QtWidgets.QMessageBox.Yes:
                return None
            rules = {}
        dialog = cls(rules, parent)
        try:
            if dialog.exec() != QtWidgets.QDialog.Accepted:
                return None
            return (
                value
                if dialog.rules == rules and rules
                else format_corrections(dialog.rules)
            )
        finally:
            dialog.deleteLater()
