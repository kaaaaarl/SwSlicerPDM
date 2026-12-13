"""Dialogs: message boxes behind :class:`Prompts` (tests replace it), the table export dialog and
the PDM diagnosis dialog."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from swslicer.core import rows as R
from swslicer.ui.theme import SP, mono_font


class Prompts:
    """All modal questions of the window in one place (tests swap in a scripted fake)."""

    def __init__(self, parent: QWidget | None) -> None:
        self.parent = parent

    def info(self, title: str, text: str) -> None:
        QMessageBox.information(self.parent, title, text)

    def warn(self, title: str, text: str) -> None:
        QMessageBox.warning(self.parent, title, text)

    def error(self, title: str, text: str) -> None:
        QMessageBox.critical(self.parent, title, text)

    def confirm(self, title: str, text: str, ok: str = "Fortfahren", cancel: str = "Abbrechen") -> bool:
        return self.choice(title, text, [ok, cancel], default=cancel, icon="warning") == ok

    def choice(self, title: str, text: str, buttons: Sequence[str], default: str | None = None,
               details: str = "", icon: str = "question") -> str | None:
        """Message box with custom buttons; returns the clicked button text (None = closed)."""
        box = QMessageBox(self.parent)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon({"warning": QMessageBox.Icon.Warning, "info": QMessageBox.Icon.Information}.get(
            icon, QMessageBox.Icon.Question))
        if details:
            box.setDetailedText(details)
        btns = {}
        for i, label in enumerate(buttons):
            role = QMessageBox.ButtonRole.AcceptRole if i == 0 else QMessageBox.ButtonRole.RejectRole
            btns[box.addButton(label, role)] = label
        for b, label in btns.items():
            if label == default:
                box.setDefaultButton(b)
        box.exec()
        return btns.get(box.clickedButton())

    def text(self, title: str, label: str, default: str = "") -> str | None:
        value, ok = QInputDialog.getText(self.parent, title, label, QLineEdit.EchoMode.Normal, default)
        return value.strip() if ok and value.strip() else None

    def open_file(self, title: str, start: str, filter_: str) -> str:
        path, _ = QFileDialog.getOpenFileName(self.parent, title, start, filter_)
        return path

    def directory(self, title: str, start: str) -> str:
        return QFileDialog.getExistingDirectory(self.parent, title, start)


class TableExportDialog(QDialog):
    """☐ Nur sichtbare Spalten, ☐ Nur markierte, Ordner [..] [Öffnen…] → Exportieren."""

    def __init__(self, folder: str, prompts: Prompts, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tabelle exportieren")
        self.prompts = prompts
        lay = QVBoxLayout(self)
        lay.setSpacing(SP.m)
        self.visible_only = QCheckBox("Nur sichtbare Spalten")
        self.visible_only.setChecked(True)
        self.visible_only.setToolTip("Ausgeblendete Spalten (z. B. PDM-Nr., Pfad) nicht exportieren")
        self.marked_only = QCheckBox("Nur markierte")
        self.marked_only.setToolTip("Nur die angehakten Teile exportieren (sonst alle Zeilen des aktuellen Filters)")
        lay.addWidget(self.visible_only)
        lay.addWidget(self.marked_only)
        row = QHBoxLayout()
        row.addWidget(QLabel("Ordner"))
        self.folder = QLineEdit(folder)
        self.folder.setMinimumWidth(320)
        self.folder.setToolTip("Zielordner der Excel-Datei (nicht im PDM-Tresor)")
        row.addWidget(self.folder, 1)
        browse = QPushButton("Öffnen…")
        browse.setToolTip("Ordner wählen")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        lay.addLayout(row)
        bb = QDialogButtonBox()
        self.export_btn = bb.addButton("Exportieren", QDialogButtonBox.ButtonRole.AcceptRole)
        self.export_btn.setDefault(True)
        bb.addButton("Abbrechen", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _browse(self) -> None:
        d = self.prompts.directory("Ordner für die Tabelle wählen", self.folder.text())
        if d:
            self.folder.setText(d)


class PdmDiagnosisDialog(QDialog):
    """Table Variable / Konfiguration / Wert of one file + which configured field names matched."""

    def __init__(self, path: str, variables: list[tuple[str, str, str]], fields: dict[str, list[str]],
                 reason: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("PDM-Diagnose")
        self.resize(720, 520)
        self.variables = variables
        lay = QVBoxLayout(self)
        lay.setSpacing(SP.m)
        head = QLabel(f"<b>{path}</b>")
        head.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        head.setWordWrap(True)
        lay.addWidget(head)
        if reason:
            msg = QLabel(f"PDM nicht verfügbar: {reason}")
            msg.setWordWrap(True)
            lay.addWidget(msg)
        self.table = QTableWidget(len(variables), 3)
        self.table.setHorizontalHeaderLabels(["Variable", "Konfiguration", "Wert"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for r, (name, cfg, value) in enumerate(variables):
            for c, v in enumerate((name, cfg, value)):
                self.table.setItem(r, c, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()
        lay.addWidget(self.table, 1)
        self.matched = match_fields(variables, fields)
        lines = []
        for key, (found, cands) in self.matched.items():
            label = R.HEADERS.get({"notes": "bemerkung", "pdm_nummer": "pdm_nr", "nav_nummer": "nav_nr"}.get(key, key), key)
            if found:
                lines.append(f"✓ {label}: '{found}'")
            else:
                lines.append(f"✗ {label}: keiner von {', '.join(repr(c) for c in cands) or '(abgeschaltet)'}")
        lay.addWidget(QLabel("Konfigurierte Feldnamen (config.json → pdm.fields):"))
        self.summary = QPlainTextEdit("\n".join(lines))
        self.summary.setReadOnly(True)
        self.summary.setFont(mono_font())
        self.summary.setMaximumHeight(150)
        lay.addWidget(self.summary)
        bb = QDialogButtonBox()
        copy = bb.addButton("Kopieren", QDialogButtonBox.ButtonRole.ActionRole)
        copy.setToolTip("Tabelle und Feldzuordnung in die Zwischenablage kopieren")
        copy.clicked.connect(self.copy)
        bb.addButton("Schließen", QDialogButtonBox.ButtonRole.RejectRole)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def text(self) -> str:
        return R.table_text(["Variable", "Konfiguration", "Wert"], [list(v) for v in self.variables]) \
            + "\n\n" + self.summary.toPlainText()

    def copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text())


def match_fields(variables: list[tuple[str, str, str]], fields: dict[str, list[str]]) -> dict[str, tuple[str, list[str]]]:
    """Column key -> (first candidate found among the variable names ("" = none), candidates)."""
    present = {name.lower(): name for name, _c, _v in variables}
    out = {}
    for key, cands in fields.items():
        found = next((present[c.lower()] for c in cands if c.lower() in present), "")
        out[key] = (found, list(cands))
    return out


__all__ = ["PdmDiagnosisDialog", "Prompts", "TableExportDialog", "match_fields"]
