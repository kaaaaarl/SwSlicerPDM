"""Main window "SolidWorks → Slicer" (layout and behaviour: ``docs/UI_SPEC.md``)."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QModelIndex, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStyle,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from swslicer.core import rows as R
from swslicer.core import table_export
from swslicer.core.config import Settings
from swslicer.core.model import ASSEMBLY, FOLDER, PART, STEP, STL, Bom, ExportOptions, ExportResult
from swslicer.core.naming import similar_files
from swslicer.core.paths import ForbiddenOutputError, default_out_dir, ensure_outside
from swslicer.ui import theme
from swslicer.ui.dialogs import PdmDiagnosisDialog, Prompts, TableExportDialog
from swslicer.ui.runner import CANCELLED, JobRunner
from swslicer.ui.services import CAD_EXTENSIONS, Services
from swslicer.ui.tree_model import (
    COL_CHECK,
    COL_OF,
    COL_TREE,
    DATA_KEYS,
    FIRST_DATA_COL,
    BomProxy,
    BomTreeModel,
    NameDelegate,
    TreeItem,
)

TITLE = "SolidWorks → Slicer"
CAD_FILTER = "SolidWorks-Dateien (*.sldasm *.sldprt *.SLDASM *.SLDPRT);;Baugruppen (*.sldasm *.SLDASM);;Teile (*.sldprt *.SLDPRT)"
NO_SW_EDIT = "SolidWorks-Bearbeitung nicht verfügbar (Modul sw_edit fehlt in dieser Version)"
BUSY = "Bitte warten – SolidWorks arbeitet noch (oder Abbrechen)."
SIMILAR_LIMIT = 10

#: default column widths in average characters
DEFAULT_WIDTH_CH = {"name": 30, "config": 13, "beschreibung": 26, "beschreibung2": 20, "typ": 7, "anzahl": 8,
                    "material": 14, "ausgecheckt": 12, "zeichnung": 20, "revision": 6, "status": 14,
                    "bemerkung": 24, "pdm_nr": 10, "nav_nr": 10, "pfad": 48}


class _LogBridge(QObject):
    message = Signal(str)


class _QtLogHandler(logging.Handler):
    """``logging`` records of the core (any thread) -> the log panel (queued signal)."""

    def __init__(self, bridge: _LogBridge) -> None:
        super().__init__(logging.INFO)
        self.bridge = bridge

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.bridge.message.emit(self.format(record))
        except Exception:
            pass


class MainWindow(QMainWindow):
    closed = Signal()          # after the state was saved and the workers were stopped

    def __init__(self, settings: Settings | None = None, services: Services | None = None,
                 prompts: Prompts | None = None) -> None:
        super().__init__()
        self.settings = settings or Settings()
        self.services = services or Services(self.settings)
        self.prompts = prompts or Prompts(self)
        self.bom: Bom | None = None
        self.config_names: list[str] = []
        self.vault_root: str | None = None
        self.last_result: ExportResult | None = None
        self.last_keys: set[str] = set()
        self.pdm_state = ""                     # "", "ok", "unavailable"
        self._pdm_reported: set[str] = set()
        self._pdm_reader: Any = None            # lives in the PDM worker thread only
        self._gen = 0
        self._auto_out = not bool(self.settings.out_dir)
        self._sort: tuple[str, Qt.SortOrder] | None = None
        self._closed = False

        self.setWindowTitle(TITLE + (" – Demo" if getattr(self.services, "demo", False) else ""))
        self.setMinimumSize(900, 560)
        self.setAcceptDrops(True)

        self.sw_runner = JobRunner("solidworks", self)
        self.pdm_runner = JobRunner("pdm", self)
        for r in (self.sw_runner, self.pdm_runner):
            r.log.connect(self.log)
        self.sw_runner.progress.connect(self._on_progress)
        self.sw_runner.busy_changed.connect(self._on_busy)
        self.pdm_runner.progress.connect(self._on_pdm_progress)
        self.pdm_runner.item.connect(self._on_pdm_item)
        self.pdm_runner.busy_changed.connect(self._on_pdm_busy)

        self._log_bridge = _LogBridge(self)
        self._log_bridge.message.connect(self.log)
        self._log_handler = _QtLogHandler(self._log_bridge)
        self._log_handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger("swslicer").addHandler(self._log_handler)

        self.model = BomTreeModel(self.settings, self)
        self.model.checks_changed = self._update_summary       # type: ignore[method-assign]
        self.proxy = BomProxy(self)
        self.proxy.setSourceModel(self.model)
        self._build_ui()
        self._restore_state()
        self._on_busy(False)
        self._update_summary()

    # ======================================================================= UI construction
    def _build_ui(self) -> None:
        central = QWidget(self)
        lay = QVBoxLayout(central)
        lay.setContentsMargins(theme.SP.margin, theme.SP.margin, theme.SP.margin, theme.SP.s)
        lay.setSpacing(theme.SP.m)
        self.setCentralWidget(central)

        # --- Quelle -----------------------------------------------------------------------
        row = QHBoxLayout()
        lbl = QLabel("Quelle")
        lbl.setMinimumWidth(self.fontMetrics().horizontalAdvance("Konfiguration") + theme.SP.m)
        row.addWidget(lbl)
        self.source_combo = QComboBox()
        self.source_combo.setEditable(True)
        self.source_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.source_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.source_combo.lineEdit().setPlaceholderText("Pfad der Baugruppe (.SLDASM) oder des Teils (.SLDPRT) – "
                                                        "oder Datei hierher ziehen")
        self.source_combo.setToolTip("Zuletzt verwendete Dateien; Enter liest die Teile")
        self.source_combo.lineEdit().returnPressed.connect(self.read_parts)
        row.addWidget(self.source_combo, 1)
        self.browse_btn = QPushButton("Durchsuchen…")
        self.browse_btn.setToolTip("Baugruppe oder Teil wählen")
        self.browse_btn.clicked.connect(self.browse_source)
        row.addWidget(self.browse_btn)
        self.read_btn = QPushButton("Teile lesen")
        self.read_btn.setToolTip("Stückliste aus dem laufenden SolidWorks lesen (F5), danach PDM-Daten ergänzen")
        self.read_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        self.read_btn.clicked.connect(lambda: self.read_parts())
        row.addWidget(self.read_btn)
        lay.addLayout(row)

        # --- Konfiguration ----------------------------------------------------------------
        row = QHBoxLayout()
        lbl2 = QLabel("Konfiguration")
        lbl2.setMinimumWidth(lbl.minimumWidth())
        row.addWidget(lbl2)
        self.config_combo = QComboBox()
        self.config_combo.setMinimumContentsLength(22)
        self.config_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.config_combo.setToolTip("Stückliste dieser Konfiguration lesen – sie wird in SolidWorks NICHT aktiviert")
        self.config_combo.activated.connect(self._on_config_chosen)
        row.addWidget(self.config_combo)
        self.add_config_btn = QPushButton("Konfiguration hinzufügen…")
        self.add_config_btn.clicked.connect(self.add_configuration)
        row.addWidget(self.add_config_btn)
        self.active_label = QLabel("")
        self.active_label.setProperty("muted", True)
        row.addWidget(self.active_label)
        row.addStretch(1)
        lay.addLayout(row)

        # --- Typ chips --------------------------------------------------------------------
        row = QHBoxLayout()
        row.setSpacing(theme.SP.s)
        row.addWidget(QLabel("Typ:"))
        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        self.chips: dict[str, QToolButton] = {}
        tips = {R.ALL: "Alle Zeilen (Ordner zugeklappt)",
                R.DUMMY: "Dummy-Teile (Name enthält einen Dummy-Marker)",
                R.OHNE: "Name passt nicht zu <Typ>-<PDM 6-stellig>-<NAV 6-stellig> und kein Typ auf der Datenkarte",
                R.DRUCK: "Druckteile: kein PDM-Typ und Material ist ein Druckmaterial (PLA, PETG, …) oder leer"}
        for chip in R.chips(self.settings):
            b = QToolButton()
            b.setText(chip)
            b.setCheckable(True)
            b.setProperty("chip", True)
            b.setToolTip(tips.get(chip, f"Teile vom Typ {chip}; Ordner/Baugruppen bleiben als Kontext sichtbar"))
            b.setAutoRaise(False)
            self.chip_group.addButton(b)
            self.chips[chip] = b
            row.addWidget(b)
            b.clicked.connect(self._on_chip_clicked)
        self.chips[R.ALL].setChecked(True)
        row.addStretch(1)
        self.summary_label = QLabel("")
        self.summary_label.setToolTip("Markierte (angehakte) Teile – exportiert wird genau diese Auswahl")
        row.addWidget(self.summary_label)
        lay.addLayout(row)

        # --- tree ---------------------------------------------------------------------------
        self.tree = QTreeView()
        self.tree.setModel(self.proxy)
        self.tree.setTreePosition(COL_TREE)
        self.tree.setIndentation(max(12, self.fontMetrics().height()))
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        self.tree.doubleClicked.connect(self.copy_cell)
        self.tree.setSortingEnabled(False)
        self.tree.setItemDelegateForColumn(COL_OF["name"], NameDelegate(max(12, self.fontMetrics().height()), self.tree))
        hdr = self.tree.header()
        hdr.setSectionsMovable(False)
        hdr.setSectionsClickable(True)
        hdr.setSortIndicatorShown(True)
        hdr.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        hdr.setStretchLastSection(False)
        hdr.setMinimumSectionSize(18)
        hdr.sectionClicked.connect(self._on_header_clicked)
        hdr.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        hdr.customContextMenuRequested.connect(lambda pos: self.columns_menu().exec(hdr.mapToGlobal(pos)))
        check_w = self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth) + 2 * theme.SP.m + 2
        hdr.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        hdr.resizeSection(COL_CHECK, max(check_w, theme.SP.check_col))
        lay.addWidget(self.tree, 1)
        QShortcut(QKeySequence.StandardKey.Copy, self.tree, activated=lambda: self.copy_rows(self.selected_items()))
        QShortcut(QKeySequence(Qt.Key.Key_F5), self, activated=lambda: self.read_parts())

        # --- Ausgabe ------------------------------------------------------------------------
        row = QHBoxLayout()
        row.addWidget(QLabel("Ausgabe"))
        self.out_edit = QLineEdit()
        self.out_edit.setPlaceholderText("Exportordner (nicht im PDM-Tresor)")
        self.out_edit.setToolTip("Exportordner – Standard: Dokumente\\SwSlicerPDM\\Export\\<Baugruppe>")
        self.out_edit.textEdited.connect(self._on_out_edited)
        row.addWidget(self.out_edit, 1)
        self.out_btn = QToolButton()
        self.out_btn.setText("…")
        self.out_btn.setToolTip("Exportordner wählen")
        self.out_btn.clicked.connect(self.browse_out_dir)
        row.addWidget(self.out_btn)
        row.addSpacing(theme.SP.l)
        self.step_cb = QCheckBox("STEP")
        self.step_cb.setToolTip("STEP AP214 je markiertem Teil (Kopie-Export, das Original bleibt unverändert)")
        self.stl_cb = QCheckBox("STL")
        self.stl_cb.setToolTip("STL je markiertem Teil (aus dem STEP vernetzt)")
        self.full_cb = QCheckBox("Gesamt-STEP")
        self.full_cb.setToolTip("Zusätzlich die ganze Baugruppe als ein STEP (nur aktive Konfiguration)")
        for cb in (self.step_cb, self.stl_cb, self.full_cb):
            row.addWidget(cb)
        lay.addLayout(row)

        # --- actions ------------------------------------------------------------------------
        row = QHBoxLayout()
        self.export_btn = QPushButton("Exportieren")
        self.export_btn.setProperty("primary", True)
        self.export_btn.setDefault(True)
        self.export_btn.setToolTip("Markierte Teile als STEP/STL-Kopie + manifest.csv in den Ausgabeordner exportieren")
        self.export_btn.clicked.connect(lambda: self.export())
        self.slicer_btn = QPushButton("Im Slicer öffnen")
        self.slicer_btn.setToolTip("Exportierte Dateien (vorher exportieren, falls nötig) in einem neuen Slicer-Fenster öffnen")
        self.slicer_btn.clicked.connect(self.open_in_slicer)
        self.outlook_btn = QPushButton("Outlook senden")
        self.outlook_btn.setToolTip("STEP der markierten Teile (ggf. vorher exportieren) als Anhang einer neuen "
                                    "Outlook-Mail anzeigen – gesendet wird nur von dir")
        self.outlook_btn.clicked.connect(self.send_outlook)
        for b in (self.export_btn, self.slicer_btn, self.outlook_btn):
            row.addWidget(b)
        self.progress = QProgressBar()
        self.progress.setTextVisible(True)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        self.progress.setFormat("")
        row.addWidget(self.progress, 1)
        self.cancel_btn = QPushButton("Abbrechen")
        self.cancel_btn.setToolTip("Laufenden Vorgang abbrechen")
        self.cancel_btn.clicked.connect(self.cancel)
        self.folder_btn = QPushButton("Ordner öffnen")
        self.folder_btn.setToolTip("Ausgabeordner im Explorer öffnen")
        self.folder_btn.clicked.connect(self.open_out_folder)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.folder_btn)
        lay.addLayout(row)

        # --- Protokoll ----------------------------------------------------------------------
        self.log_toggle = QToolButton()
        self.log_toggle.setCheckable(True)
        self.log_toggle.setProperty("logtoggle", True)
        self.log_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.log_toggle.toggled.connect(self._set_log_visible)
        lay.addWidget(self.log_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setProperty("log", True)
        self.log_view.setFont(theme.mono_font())
        self.log_view.setMaximumBlockCount(5000)
        self.log_view.setFixedHeight(self.fontMetrics().height() * 8)
        self.log_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(self.log_view)

        self.pdm_label = QLabel("PDM: –")
        self.pdm_label.setProperty("muted", True)
        self.statusBar().addPermanentWidget(self.pdm_label)
        self.statusBar().showMessage("Baugruppe wählen und „Teile lesen“ klicken.")

    # ======================================================================= state
    def _restore_state(self) -> None:
        s = self.settings
        self._fill_recent(s.last_source)
        fm = self.fontMetrics()
        widths = s.column_widths if isinstance(s.column_widths, dict) else {}
        for key in DATA_KEYS:
            w = widths.get(key)
            if not isinstance(w, int) or w < 20:
                w = fm.averageCharWidth() * DEFAULT_WIDTH_CH.get(key, 12) + 2 * theme.SP.m
            self.tree.header().resizeSection(COL_OF[key], int(w))
        self._update_tree_column()
        self.visible_keys = self._valid_visible(s.visible_columns)
        self._apply_visible()
        fmts = [f.lower() for f in (s.formats or [])]
        self.step_cb.setChecked(STEP in fmts)
        self.stl_cb.setChecked(STL in fmts)
        self.full_cb.setChecked(bool(s.full_assembly_step))
        self.out_edit.setText(s.out_dir or (default_out_dir(s.last_source, s.output_root_path()) if s.last_source else ""))
        sort = s.sort if isinstance(s.sort, dict) else {}
        if sort.get("column") in DATA_KEYS:
            order = Qt.SortOrder.DescendingOrder if sort.get("order") == "desc" else Qt.SortOrder.AscendingOrder
            self.set_sort(sort["column"], order)
        win = s.window if isinstance(s.window, dict) else {}
        geo = win.get("geometry")
        restored = False
        if isinstance(geo, str) and geo:
            try:
                restored = self.restoreGeometry(QByteArray.fromBase64(geo.encode("ascii")))
            except Exception:
                restored = False
        if not restored:
            self.resize(1320, 820)
        collapsed = win.get("log_collapsed", True)
        self.log_toggle.setChecked(not bool(collapsed))
        self._set_log_visible(not bool(collapsed))

    def save_state(self) -> None:
        s = self.settings
        s.last_source = self.source_path()
        s.out_dir = "" if self._auto_out else self.out_edit.text().strip()
        s.formats = self.formats()
        s.full_assembly_step = self.full_cb.isChecked()
        s.visible_columns = list(self.visible_keys)
        hdr = self.tree.header()
        s.column_widths = {k: hdr.sectionSize(COL_OF[k]) for k in DATA_KEYS if not self.tree.isColumnHidden(COL_OF[k])
                           and hdr.sectionSize(COL_OF[k]) > 0} | {
            k: v for k, v in (s.column_widths or {}).items() if k in DATA_KEYS and self.tree.isColumnHidden(COL_OF[k])}
        s.sort = {"column": self._sort[0], "order": "desc" if self._sort[1] == Qt.SortOrder.DescendingOrder else "asc"} \
            if self._sort else {}
        win = dict(s.window) if isinstance(s.window, dict) else {}
        win["geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
        win["log_collapsed"] = not self.log_toggle.isChecked()
        s.window = win
        if s.path is not None:
            try:
                s.save()
            except OSError as exc:
                self.log(f"Einstellungen nicht gespeichert: {exc}")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if not self._closed:
            self._closed = True
            self.save_state()
            self.shutdown()
        super().closeEvent(event)
        self.closed.emit()

    def shutdown(self) -> None:
        logging.getLogger("swslicer").removeHandler(self._log_handler)
        self.sw_runner.shutdown(2.0)
        self.pdm_runner.shutdown(2.0, final=self._close_reader)

    def _close_reader(self) -> None:
        if self._pdm_reader is not None:
            try:
                self._pdm_reader.close()
            except Exception:
                pass
            self._pdm_reader = None

    # ======================================================================= small helpers
    def log(self, msg: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        for line in str(msg).splitlines() or [""]:
            self.log_view.appendPlainText(f"{stamp}  {line}")

    def status(self, msg: str, ms: int = 6000) -> None:
        self.statusBar().showMessage(msg, ms)

    def _set_log_visible(self, on: bool) -> None:
        self.log_view.setVisible(on)
        self.log_toggle.setText(("▾" if on else "▸") + " Protokoll")
        self.log_toggle.setToolTip("Protokoll ausblenden" if on else "Protokoll einblenden")

    def source_path(self) -> str:
        return self.source_combo.currentText().strip().strip('"')

    def formats(self) -> list[str]:
        return [f for f, cb in ((STEP, self.step_cb), (STL, self.stl_cb)) if cb.isChecked()]

    def out_dir(self) -> str:
        return self.out_edit.text().strip().strip('"')

    def forbidden_roots(self) -> list[str]:
        return self.settings.forbidden_roots(self.vault_root)

    def _fill_recent(self, current: str = "") -> None:
        self.source_combo.blockSignals(True)
        self.source_combo.clear()
        for p in self.settings.recent_files:
            self.source_combo.addItem(p)
        self.source_combo.setEditText(current)
        self.source_combo.blockSignals(False)

    def set_source(self, path: str, read: bool = False) -> None:
        self.source_combo.setEditText(str(path))
        if read:
            self.read_parts()

    def browse_source(self) -> None:
        start = os.path.dirname(self.source_path()) if self.source_path() else ""
        path = self.prompts.open_file("Baugruppe oder Teil wählen", start, CAD_FILTER)
        if path:
            self.set_source(os.path.normpath(path), read=True)

    def browse_out_dir(self) -> None:
        d = self.prompts.directory("Exportordner wählen", self.out_dir())
        if d:
            self.out_edit.setText(os.path.normpath(d))
            self._auto_out = False

    def _on_out_edited(self, _text: str) -> None:
        self._auto_out = not self.out_edit.text().strip()

    def dragEnterEvent(self, e) -> None:  # noqa: N802
        if any(u.toLocalFile().lower().endswith(CAD_EXTENSIONS) for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:  # noqa: N802
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p.lower().endswith(CAD_EXTENSIONS):
                self.set_source(os.path.normpath(p), read=True)
                e.acceptProposedAction()
                return

    # ======================================================================= busy / progress
    def _on_busy(self, busy: bool) -> None:
        for w in (self.read_btn, self.browse_btn, self.export_btn, self.slicer_btn, self.outlook_btn,
                  self.config_combo, self.add_config_btn):
            w.setEnabled(not busy)
        if busy:
            self.progress.setRange(0, 0)
            self.progress.setFormat(self.sw_runner.current or "")
        else:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)
            self.progress.setFormat("")
            self.add_config_btn.setEnabled(self.bom is not None and self.bom.is_assembly)
            sw_edit_ok = self.services.sw_edit() is not None
            if not sw_edit_ok:
                self.add_config_btn.setEnabled(False)
            self.add_config_btn.setToolTip(
                NO_SW_EDIT if not sw_edit_ok else
                "Neue Konfiguration in der in SolidWorks geöffneten Baugruppe anlegen (Kopie der aktiven, wird nicht gespeichert)")
        self._update_cancel()

    def _on_pdm_busy(self, _busy: bool) -> None:
        self._update_cancel()

    def _update_cancel(self) -> None:
        self.cancel_btn.setEnabled(self.sw_runner.busy or self.pdm_runner.busy)

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(min(done, total))
            self.progress.setFormat(f"{done}/{total}  {msg}")

    def _on_pdm_progress(self, done: int, total: int, msg: str) -> None:
        self.pdm_label.setText(f"PDM: {done}/{total}")
        self.pdm_label.setToolTip(msg)

    def cancel(self) -> None:
        if self.sw_runner.busy:
            self.sw_runner.cancel.set()
        if self.pdm_runner.busy:
            self.pdm_runner.cancel.set()
        self.status("Abbruch angefordert …")

    def open_out_folder(self) -> None:
        d = self.out_dir()
        if not d or not os.path.isdir(d):
            self.status(f"Ordner existiert (noch) nicht: {d}")
            return
        self.services.open_folder(d)

    def _sw_job(self, name: str, fn: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
                on_fail: Callable[[str], None] | None = None) -> bool:
        if not self.sw_runner.start(name, fn, on_done, on_fail or (lambda m: self._job_failed(name, m))):
            self.status(BUSY)
            return False
        return True

    def _job_failed(self, name: str, msg: str) -> None:
        if msg == CANCELLED:
            self.log(f"{name}: abgebrochen")
            self.status(f"{name} abgebrochen")
            return
        self.log(f"{name} fehlgeschlagen: {msg}")
        self.status(f"{name} fehlgeschlagen")
        self.prompts.error(f"{name} fehlgeschlagen", msg)

    def _backend(self):
        r = self.sw_runner
        return self.services.backend(r.log.emit, r.progress.emit, r.cancel)

    # ======================================================================= reading
    def read_parts(self, config: str | None = None) -> bool:
        """Read the BOM (in ``config``; default: the one shown / active) from SolidWorks."""
        path = self.source_path()
        if not path:
            self.prompts.info("Teile lesen", "Bitte zuerst eine Baugruppe (.SLDASM) oder ein Teil (.SLDPRT) wählen.")
            return False
        if not path.lower().endswith(CAD_EXTENSIONS):
            self.prompts.warn("Teile lesen", f"Keine SolidWorks-Baugruppe oder -Teil:\n{path}")
            return False
        if not getattr(self.services, "demo", False) and not os.path.isfile(path):
            self.prompts.warn("Teile lesen", f"Datei nicht gefunden:\n{path}")
            return False
        same = self.bom is not None and os.path.normcase(self.bom.source) == os.path.normcase(path)
        if config is None and same and self.bom is not None:
            config = self.bom.config
        self._gen += 1
        gen = self._gen
        prev_checked = set(self.model.checked) if same and self.model.user_changed else None

        def job() -> tuple[Bom, list[str], str]:
            backend = self._backend()
            names, active = self.services.configurations(path, backend)
            if config and config not in names:
                cfg = None
            else:
                cfg = config
            bom = self.services.scan(path, cfg, backend)
            return bom, names, active

        self.log(f"Lese {Path(path).name}" + (f" [{config}]" if config else "") + " …")
        return self._sw_job("Teile lesen", job, lambda res: self._on_scan_done(gen, path, res, prev_checked))

    def _on_scan_done(self, gen: int, path: str, res: tuple[Bom, list[str], str],
                      prev_checked: set[str] | None) -> None:
        if gen != self._gen:
            return
        bom, names, active = res
        self.bom = bom
        self.last_result = None
        self.pdm_state = ""
        self.config_names = list(names)
        self.settings.add_recent(path)
        self._fill_recent(path)
        self._fill_configs(names, bom.config, active or bom.active_config)
        self.model.set_bom(bom, prev_checked)
        if prev_checked is not None:
            self.model.user_changed = True
        self.proxy.invalidate()
        self._apply_chip_view()
        self._reapply_sort()
        self._update_tree_column()
        self._update_summary()
        self._update_chip_tooltips()
        if self._auto_out or not self.out_dir():
            self.out_edit.setText(default_out_dir(bom.source, self.settings.output_root_path()))
            self._auto_out = True
        self._on_busy(False)
        n_items = len(bom.items)
        self.status(f"{n_items} Teile gelesen ({bom.config or 'aktive Konfiguration'}) – PDM-Daten werden ergänzt …")
        for w in bom.warnings:
            self.log("WARNUNG " + w)
        self._start_pdm()

    def _fill_configs(self, names: list[str], current: str, active: str) -> None:
        self.config_combo.blockSignals(True)
        self.config_combo.clear()
        for n in names:
            self.config_combo.addItem(n + ("  (aktiv)" if n == active else ""), n)
        i = self.config_combo.findData(current)
        if i >= 0:
            self.config_combo.setCurrentIndex(i)
        self.config_combo.blockSignals(False)
        self.active_label.setText(f"aktiv in SolidWorks: {active}" if active else "")

    def current_config(self) -> str:
        return str(self.config_combo.currentData() or "")

    def _on_config_chosen(self, _i: int) -> None:
        cfg = self.current_config()
        if self.bom is not None and cfg and cfg != self.bom.config:
            self.read_parts(cfg)

    # ======================================================================= PDM enrichment
    def _reader(self) -> Any:
        """The PDM reader of the PDM worker thread (created there on first use)."""
        if self._pdm_reader is None:
            self._pdm_reader = self.services.pdm_reader(self.pdm_runner.log.emit)
        return self._pdm_reader

    def _start_pdm(self) -> None:
        if self.bom is None:
            return
        gen = self._gen
        files = self.model.files()
        source = self.bom.source
        runner = self.pdm_runner

        def job() -> tuple[str, Any]:
            r = self._reader()
            if getattr(r, "connected", False):
                r.clear_cache()
            else:
                r.reset()
            if not r.connect(source):
                return "unavailable", r.reason or "unbekannter Grund"
            runner.item.emit("root", (gen, r.root))
            n = len(files)
            for i, (p, c) in enumerate(files):
                runner.check_cancel()
                info = r.info(p, c or None)
                runner.item.emit("info", (gen, p, c, info))
                runner.progress.emit(i + 1, n, Path(p).name)
            return "ok", n

        if runner.busy:
            runner.cancel.set()          # the old enrichment stops, this one runs next
        self.pdm_label.setText("PDM: …")
        runner.start("PDM", job, lambda res: self._on_pdm_done(gen, res),
                     lambda msg: self._on_pdm_failed(gen, msg), queue_if_busy=True)

    def _on_pdm_item(self, kind: str, payload: Any) -> None:
        if kind == "root":
            gen, root = payload
            if gen == self._gen:
                self.vault_root = root
        elif kind == "info":
            gen, path, config, info = payload
            if gen == self._gen:
                self.model.update_info(path, config, info)

    def _on_pdm_done(self, gen: int, res: tuple[str, Any]) -> None:
        if gen != self._gen:
            return
        state, detail = res
        self.pdm_state = state
        if state == "unavailable":
            msg = f"PDM nicht verfügbar: {detail}, zeige SolidWorks-Eigenschaften"
            if detail not in self._pdm_reported:
                self._pdm_reported.add(detail)
                self.log(msg)
            self.status(msg, 10000)
            self.pdm_label.setText("PDM: nicht verfügbar")
            self.pdm_label.setToolTip(str(detail))
            return
        self.pdm_label.setText(f"PDM: {detail} Dateien")
        self.pdm_label.setToolTip(f"Tresor: {self.vault_root or '?'}")
        self.status(f"PDM-Daten für {detail} Dateien ergänzt.")
        # PDM values may change Typ / Druck: refresh the filter, the default ticks and the sort
        if not self.model.user_changed:
            self.model.set_checked_keys(self.model.default_checks())
            self.model.user_changed = False
        self.proxy.refilter()
        self._apply_chip_view()
        self._reapply_sort()
        self._update_chip_tooltips()

    def _on_pdm_failed(self, gen: int, msg: str) -> None:
        if gen != self._gen:
            return
        self.pdm_state = "cancelled" if msg == CANCELLED else "error"
        self.pdm_label.setText("PDM: abgebrochen" if msg == CANCELLED else "PDM: Fehler")
        if msg != CANCELLED:
            self.log(f"PDM-Fehler: {msg}")

    # ======================================================================= chips / tree view
    def _on_chip_clicked(self) -> None:
        b = self.chip_group.checkedButton()
        self.set_chip(b.text() if b is not None else R.ALL)

    def set_chip(self, chip: str) -> None:
        if chip in self.chips and not self.chips[chip].isChecked():
            self.chips[chip].setChecked(True)
        self.proxy.set_chip(chip)
        self._apply_chip_view()
        self._update_summary()

    @property
    def chip(self) -> str:
        return self.model.chip

    def _apply_chip_view(self) -> None:
        """"Alle": everything collapsed (folders closed); a type filter: everything expanded."""
        if self.model.chip == R.ALL:
            self.tree.collapseAll()
        else:
            self.tree.expandAll()

    def _update_chip_tooltips(self) -> None:
        items = list(self.model.items())
        for chip, b in self.chips.items():
            if chip == R.ALL:
                continue
            n = sum(1 for it in items if it.row is not None and R.matches(it.row, chip, self.settings))
            base = b.toolTip().split("\n")[0]
            b.setToolTip(f"{base}\n{n} Zeilen")

    def _update_tree_column(self) -> None:
        w = self.tree.indentation() * (self.model.max_depth + 1) + theme.SP.s
        self.tree.header().resizeSection(COL_TREE, max(w, self.tree.indentation() + theme.SP.s))

    def _update_summary(self) -> None:
        n, m = self.model.checked_count()
        self.summary_label.setText(f"{n} von {m} markiert")

    def selected_items(self) -> list[TreeItem]:
        rows = self.tree.selectionModel().selectedRows(0) if self.tree.selectionModel() else []
        out = [self.proxy.item(i) for i in rows]
        return [it for it in out if it is not None]

    # --- sorting --------------------------------------------------------------------------
    def _on_header_clicked(self, section: int) -> None:
        if section == COL_CHECK:
            hdr = self.tree.header()
            self._show_sort_indicator()
            pos = QPoint(hdr.sectionViewportPosition(COL_CHECK), hdr.height())
            self.columns_menu().popup(hdr.mapToGlobal(pos))
            return
        if section == COL_TREE:
            self.set_sort(None)
            return
        key = DATA_KEYS[section - FIRST_DATA_COL]
        if self._sort and self._sort[0] == key:
            if self._sort[1] == Qt.SortOrder.AscendingOrder:
                self.set_sort(key, Qt.SortOrder.DescendingOrder)
            else:
                self.set_sort(None)          # third click: back to the SolidWorks tree order
        else:
            self.set_sort(key, Qt.SortOrder.AscendingOrder)

    def set_sort(self, key: str | None, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._sort = (key, order) if key else None
        self._reapply_sort()

    def _reapply_sort(self) -> None:
        if self._sort:
            self.proxy.sort(COL_OF[self._sort[0]], self._sort[1])
        else:
            self.proxy.sort(-1)
        self._show_sort_indicator()

    def _show_sort_indicator(self) -> None:
        hdr = self.tree.header()
        if self._sort:
            hdr.setSortIndicator(COL_OF[self._sort[0]], self._sort[1])
        else:
            hdr.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)

    # --- columns ---------------------------------------------------------------------------
    @staticmethod
    def _valid_visible(keys: Iterable[str] | None) -> list[str]:
        if not keys:
            return list(R.DEFAULT_VISIBLE)
        out = [k for k in keys if k in DATA_KEYS]
        if "name" not in out:
            out.insert(0, "name")
        return out

    def _apply_visible(self) -> None:
        for k in DATA_KEYS:
            self.tree.setColumnHidden(COL_OF[k], k not in self.visible_keys)

    def set_column_visible(self, key: str, visible: bool) -> None:
        if key == "name":
            return
        keys = [k for k in DATA_KEYS if (k in self.visible_keys or k == key) and not (k == key and not visible)]
        self.visible_keys = keys
        self._apply_visible()
        hdr = self.tree.header()
        if visible and hdr.sectionSize(COL_OF[key]) < 20:
            hdr.resizeSection(COL_OF[key], self.fontMetrics().averageCharWidth() * DEFAULT_WIDTH_CH.get(key, 12))
        self.settings.visible_columns = list(keys)

    def columns_menu(self) -> QMenu:
        menu = QMenu("Spalten…", self)
        menu.setToolTipsVisible(True)
        title = menu.addAction("Sichtbare Spalten")
        title.setEnabled(False)
        for k in DATA_KEYS:
            a = QAction(R.HEADERS[k], menu)
            a.setCheckable(True)
            a.setChecked(k in self.visible_keys)
            a.setData(k)
            if k == "name":
                a.setEnabled(False)
                a.setToolTip("Die Spalte Name ist immer sichtbar")
            a.toggled.connect(lambda on, key=k: self.set_column_visible(key, on))
            menu.addAction(a)
        menu.addSeparator()
        menu.addAction("Standard wiederherstellen", self._reset_columns)
        return menu

    def _reset_columns(self) -> None:
        self.visible_keys = list(R.DEFAULT_VISIBLE)
        self._apply_visible()
        self.settings.visible_columns = list(self.visible_keys)

    # --- copy ------------------------------------------------------------------------------
    def _clip(self, text: str, what: str) -> None:
        QGuiApplication.clipboard().setText(text)
        self.status(f"Kopiert: {what}")

    def copy_cell(self, index: QModelIndex) -> None:
        if not index.isValid() or index.column() < FIRST_DATA_COL:
            return
        v = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        QGuiApplication.clipboard().setText(v)
        self.status(f"Kopiert: {v}" if v else "Kopiert: (leere Zelle)")

    def table_data(self, visible_only: bool = True, marked_only: bool = False,
                   items: Iterable[TreeItem] | None = None) -> tuple[list[str], list[list[str]]]:
        """Flat table (header, rows) of ``items`` (default: all rows of the current filter in view
        order, expanded or not)."""
        keys = [k for k in DATA_KEYS if not visible_only or k in self.visible_keys]
        its = list(items) if items is not None else list(self.proxy.visible_items())
        if marked_only:
            its = [it for it in its if it.key and it.key in self.model.checked]
        return [R.HEADERS[k] for k in keys], [[self.model.value(it, k) for k in keys] for it in its]

    def copy_rows(self, items: list[TreeItem]) -> None:
        if not items:
            return
        h, rows = self.table_data(True, False, items)
        self._clip(R.table_text(h, rows), f"{len(rows)} Zeile(n)")

    def copy_column(self, key: str) -> None:
        its = list(self.proxy.visible_items())
        text = R.table_text([R.HEADERS[key]], [[self.model.value(it, key)] for it in its])
        self._clip(text, f"Spalte {R.HEADERS[key]} ({len(its)} Zeilen)")

    def copy_table(self, marked_only: bool = False) -> None:
        h, rows = self.table_data(True, marked_only)
        self._clip(R.table_text(h, rows), f"Tabelle ({len(rows)} Zeilen)")

    # ======================================================================= context menu
    def _on_context_menu(self, pos: QPoint) -> None:
        index = self.tree.indexAt(pos)
        if not index.isValid():
            return
        menu = self.context_menu(index)
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def context_menu(self, index: QModelIndex) -> QMenu:
        """Menu for the row at the proxy ``index`` (built on demand; tests trigger its actions)."""
        it = self.proxy.item(index)
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        if it is None or it.node is None:
            return menu
        node = it.node
        has_file = bool(node.path)
        sw_edit = self.services.sw_edit()
        col = index.column()
        key = DATA_KEYS[col - FIRST_DATA_COL] if col >= FIRST_DATA_COL else "name"

        m_open = menu.addMenu("Öffnen")
        m_open.setToolTipsVisible(True)
        a = m_open.addAction("In SolidWorks", lambda: self.open_in_solidworks(it))
        a.setEnabled(has_file and sw_edit is not None)
        a.setToolTip(NO_SW_EDIT if sw_edit is None else "Datei in SolidWorks öffnen")
        a = m_open.addAction("Im Explorer anzeigen", lambda: self.reveal(it))
        a.setEnabled(has_file)
        m_open.setEnabled(has_file)
        m_open.menuAction().setEnabled(has_file)

        m_rep = menu.addMenu("Ersetzen")
        m_rep.setToolTipsVisible(True)
        can_replace = (has_file and node.kind in (PART, ASSEMBLY) and sw_edit is not None and self.bom is not None
                       and self.bom.is_assembly and not node.suppressed)
        m_rep.setEnabled(can_replace)
        m_rep.menuAction().setEnabled(can_replace)
        m_rep.menuAction().setToolTip(
            NO_SW_EDIT if sw_edit is None else
            "Ersetzt die Komponente in der AKTIVEN Konfiguration der geöffneten Baugruppe (speichert nie)")
        if can_replace:
            m_rep.addAction("Durchsuchen…", lambda: self.replace_browse(it))
            m_rep.addSection("Ähnliche Teile")
            similar = self.similar_for(node.path)
            for p in similar:
                m_rep.addAction(Path(p).name, lambda p=p: self.replace_part(it, p)).setToolTip(p)
            if not similar:
                m_rep.addAction("(keine gefunden)").setEnabled(False)

        m_copy = menu.addMenu("Kopieren")
        m_copy.addAction("Zeile", lambda: self.copy_rows(self._rows_for(it)))
        m_copy.addAction("Spalte", lambda: self.copy_column(key)).setText(f"Spalte „{R.HEADERS[key]}“")
        m_tab = m_copy.addMenu("Tabelle")
        m_tab.addAction("Alle", lambda: self.copy_table(False))
        m_tab.addAction("Nur markierte", lambda: self.copy_table(True))

        menu.addAction("Tabelle exportieren…", self.table_export_dialog)
        menu.addSeparator()
        a = menu.addAction("PDM-Diagnose…", lambda: self.pdm_diagnosis(it))
        a.setEnabled(has_file)
        a.setToolTip("Alle Datenkarten-Variablen dieser Datei anzeigen")
        return menu

    def _rows_for(self, it: TreeItem) -> list[TreeItem]:
        sel = self.selected_items()
        return sel if it in sel else [it]

    def similar_for(self, path: str) -> list[str]:
        try:
            cands = self.services.similar_candidates(path)
        except Exception as exc:
            self.log(f"Ähnliche Teile: {exc}")
            return []
        cands = [c for c in cands if c.lower().endswith(CAD_EXTENSIONS)]
        return similar_files(path, cands, limit=SIMILAR_LIMIT, pattern=self.settings.name_pattern)

    # --- Öffnen ----------------------------------------------------------------------------
    def reveal(self, it: TreeItem) -> None:
        if it.node is not None and it.node.path:
            self.services.reveal(it.node.path)

    def open_in_solidworks(self, it: TreeItem) -> None:
        mod = self.services.sw_edit()
        if mod is None or it.node is None or not it.node.path:
            self.status(NO_SW_EDIT)
            return
        path, cfg = it.node.path, it.node.config

        def job() -> None:
            mod.open_in_solidworks(self.services.solidworks(), path, cfg)

        self._sw_job("In SolidWorks öffnen", job, lambda _r: self.status(f"In SolidWorks geöffnet: {Path(path).name}"))

    # --- Ersetzen / Konfiguration (edit the OPEN assembly, never save) --------------------------
    def _edit_warning(self, what: str) -> str:
        bom = self.bom
        asm = Path(bom.source).name if bom else "?"
        active = (bom.active_config if bom else "") or "?"
        return (f"{what}\n\nDie in SolidWorks geöffnete Baugruppe „{asm}“ wird geändert – nur in der aktiven "
                f"Konfiguration „{active}“.\n\nEs wird nichts gespeichert und nichts eingecheckt. Wenn du die "
                "Änderung behalten willst, speichere die Baugruppe selbst in SolidWorks.")

    def _active_config_guard(self, title: str) -> bool:
        bom = self.bom
        if bom is None:
            return False
        if bom.active_config and bom.config and bom.config != bom.active_config:
            self.prompts.warn(title, (
                f"Die Tabelle zeigt die Konfiguration „{bom.config}“, in SolidWorks ist aber „{bom.active_config}“ "
                f"aktiv.\n\n{title} wirkt nur auf die AKTIVE Konfiguration. Bitte „{bom.active_config}“ wählen "
                "(oder die Konfiguration in SolidWorks aktivieren und neu lesen).\n\nAbgebrochen – nichts geändert."))
            return False
        return True

    def replace_browse(self, it: TreeItem) -> None:
        if it.node is None:
            return
        path = self.prompts.open_file("Ersetzen durch …", os.path.dirname(it.node.path), CAD_FILTER)
        if path:
            self.replace_part(it, os.path.normpath(path))

    def replace_part(self, it: TreeItem, new_path: str) -> bool:
        mod = self.services.sw_edit()
        if mod is None:
            self.prompts.warn("Ersetzen", NO_SW_EDIT)
            return False
        if self.bom is None or it.node is None or not self.bom.is_assembly:
            return False
        if self.sw_runner.busy:
            self.status(BUSY)
            return False
        if not self._active_config_guard("Ersetzen"):
            return False
        old = Path(it.node.path).name
        if not self.prompts.confirm("Komponente ersetzen", self._edit_warning(
                f"„{old}“ ({len(it.node.instances)} Instanz(en)) durch „{Path(new_path).name}“ ersetzen?\n"
                "Das neue Teil wird an derselben Stelle eingefügt, die Verknüpfungen werden soweit möglich "
                "übertragen, das alte Teil wird in dieser Konfiguration unterdrückt."), ok="Ersetzen"):
            return False
        asm, names = self.bom.source, list(it.node.instances)
        runner = self.sw_runner

        def job() -> Any:
            return mod.replace_component(self.services.solidworks(), asm, names, new_path, "", log=runner.log.emit)

        self.log(f"Ersetze {old} → {Path(new_path).name} ({', '.join(names)})")
        return self._sw_job("Ersetzen", job, lambda res: self._on_replaced(res, asm, names),
                            lambda msg: self._on_edit_failed("Ersetzen", msg))

    def _on_replaced(self, res: Any, asm: str, names: list[str]) -> None:
        mates = f"{getattr(res, 'mates_transferred', 0)}/{getattr(res, 'mates_total', 0)} Verknüpfungen übertragen"
        self.log(f"Ersetzt: {', '.join(getattr(res, 'inserted', []) or []) or '–'} ({mates})")
        problems = list(getattr(res, "problems", []) or [])
        if not getattr(res, "ok", True) and not problems:
            problems = ["SolidWorks meldet einen Fehler beim Ersetzen."]
        if problems:
            target = (list(getattr(res, "inserted", []) or []) or names or [""])[0]
            choice = self.prompts.choice(
                "Ersetzen – bitte prüfen",
                f"Das Ersetzen ist mit Hinweisen abgeschlossen ({mates}):\n\n" + "\n".join(f"• {p}" for p in problems),
                ["Ignorieren", "In SolidWorks positionieren"], default="Ignorieren", icon="warning")
            if choice == "In SolidWorks positionieren" and target:
                mod = self.services.sw_edit()

                def job() -> None:
                    mod.show_component(self.services.solidworks(), asm, target)

                if self._sw_job("Positionieren", job, lambda _r: self._reread_after_edit(),
                                lambda msg: self._on_edit_failed("Positionieren", msg)):
                    return
        self._reread_after_edit()

    def _on_edit_failed(self, what: str, msg: str) -> None:
        self._job_failed(what, msg)
        self._reread_after_edit()

    def _reread_after_edit(self) -> None:
        if self.bom is not None and not self.sw_runner.busy:
            self.read_parts(self.bom.config)

    def add_configuration(self) -> bool:
        mod = self.services.sw_edit()
        if mod is None:
            self.prompts.warn("Konfiguration hinzufügen", NO_SW_EDIT)
            return False
        if self.bom is None or not self.bom.is_assembly:
            self.prompts.info("Konfiguration hinzufügen", "Bitte zuerst die Teile einer Baugruppe lesen.")
            return False
        name = self.prompts.text("Konfiguration hinzufügen", "Name der neuen Konfiguration:")
        if not name:
            return False
        if name in self.config_names:
            self.prompts.warn("Konfiguration hinzufügen", f"Die Konfiguration „{name}“ gibt es schon.")
            return False
        if not self.prompts.confirm("Konfiguration hinzufügen", self._edit_warning(
                f"Neue Konfiguration „{name}“ als Kopie der aktiven Konfiguration anlegen?"), ok="Anlegen"):
            return False
        asm = self.bom.source
        runner = self.sw_runner

        def job() -> str:
            return mod.add_configuration(self.services.solidworks(), asm, name, log=runner.log.emit)

        def done(new_name: Any) -> None:
            self.log(f"Konfiguration angelegt: {new_name or name} (nicht gespeichert)")
            self.status(f"Konfiguration „{new_name or name}“ angelegt – nicht gespeichert")
            self._reread_after_edit()

        return self._sw_job("Konfiguration hinzufügen", job, done,
                            lambda msg: self._on_edit_failed("Konfiguration hinzufügen", msg))

    # --- Tabelle exportieren -----------------------------------------------------------------
    def table_file(self, folder: str) -> str:
        return str(Path(folder) / table_export.file_name(self.bom.source if self.bom else ""))

    def export_table(self, folder: str, visible_only: bool = True, marked_only: bool = False) -> str:
        """Write the xlsx; raises ForbiddenOutputError for a folder inside the vault."""
        headers, rows = self.table_data(visible_only, marked_only)
        return table_export.export_xlsx(rows, headers, self.table_file(folder), self.forbidden_roots())

    def table_export_dialog(self) -> str:
        dlg = TableExportDialog(self.out_dir() or self.settings.output_root_path(), self.prompts, self)
        if not dlg.exec():
            return ""
        folder = dlg.folder.text().strip().strip('"')
        if not folder:
            self.prompts.warn("Tabelle exportieren", "Bitte einen Ordner angeben.")
            return ""
        try:
            path = self.export_table(folder, dlg.visible_only.isChecked(), dlg.marked_only.isChecked())
        except ForbiddenOutputError:
            self.prompts.error("Tabelle exportieren", f"Der Ordner liegt im PDM-Tresor bzw. in einem geschützten "
                               f"Ordner:\n{folder}\n\nBitte einen Ordner außerhalb wählen – es wurde nichts geschrieben.")
            return ""
        except OSError as exc:
            self.prompts.error("Tabelle exportieren", f"Datei konnte nicht geschrieben werden:\n{exc}")
            return ""
        self.log(f"Tabelle exportiert: {path}")
        if self.prompts.choice("Tabelle exportiert", f"Gespeichert:\n{path}", ["Ordner öffnen", "Schließen"],
                               default="Schließen", icon="info") == "Ordner öffnen":
            self.services.open_folder(str(Path(path).parent))
        return path

    # --- PDM-Diagnose ------------------------------------------------------------------------
    def pdm_diagnosis(self, it: TreeItem) -> None:
        if it.node is None or not it.node.path:
            return
        path = it.node.path

        def job() -> tuple[list[tuple[str, str, str]], str]:
            r = self._reader()
            if not r.connect(path):
                return [], r.reason or "unbekannter Grund"
            return list(r.dump_variables(path)), ""

        self.status(f"PDM-Diagnose: {Path(path).name} …")
        self.pdm_runner.start("PDM-Diagnose", job, lambda res: self._show_diagnosis(path, res),
                              lambda msg: self._job_failed("PDM-Diagnose", msg), queue_if_busy=True)

    def _show_diagnosis(self, path: str, res: tuple[list[tuple[str, str, str]], str]) -> None:
        from swslicer.core.pdm import merge_settings
        variables, reason = res
        self.diagnosis_dialog = PdmDiagnosisDialog(path, variables, merge_settings(self.settings.pdm)["fields"],
                                                   reason, self)
        self.diagnosis_dialog.show()

    # ======================================================================= export / slicer / mail
    def export(self, then: Callable[[ExportResult], None] | None = None,
               formats: list[str] | None = None) -> bool:
        if self.bom is None:
            self.prompts.info("Exportieren", "Bitte zuerst „Teile lesen“.")
            return False
        keys = set(self.model.checked)
        if not keys:
            self.prompts.info("Exportieren", "Keine Teile markiert.")
            return False
        fmts = list(formats) if formats is not None else self.formats()
        if not fmts:
            self.prompts.info("Exportieren", "Bitte mindestens ein Format wählen (STEP oder STL).")
            return False
        out = self.out_dir()
        if not out:
            self.prompts.info("Exportieren", "Bitte einen Ausgabeordner angeben.")
            return False
        forbidden = self.forbidden_roots()
        try:
            ensure_outside(out, forbidden)
        except ForbiddenOutputError:
            self.prompts.error("Exportieren", f"Der Ausgabeordner liegt im PDM-Tresor bzw. in einem geschützten "
                               f"Ordner:\n{out}\n\nBitte einen Ordner außerhalb wählen – es wurde nichts geschrieben.")
            return False
        opts = ExportOptions(out, tuple(fmts), self.full_cb.isChecked())
        bom = self.bom

        def job() -> ExportResult:
            return self.services.export(bom, keys, opts, self._backend(), forbidden)

        def done(res: ExportResult) -> None:
            self.last_result, self.last_keys = res, keys
            ok = sum(1 for f in res.files if f.ok)
            bad = [f for f in res.files if not f.ok]
            for f in bad:
                self.log(f"nicht exportiert: {f.item.name}: {'; '.join(f.notes)}")
            for w in res.warnings:
                self.log("WARNUNG " + w)
            if res.cancelled:
                self.status("Export abgebrochen")
                return
            self.status(f"{ok} Teile exportiert nach {res.out_dir}" + (f", {len(bad)} mit Fehlern" if bad else ""))
            self.log(f"Export fertig: {ok} ok, {len(bad)} Fehler → {res.out_dir}")
            if then is not None:
                then(res)

        self.log(f"Exportiere {len(keys)} Teile ({', '.join(f.upper() for f in fmts)}) nach {out} …")
        return self._sw_job("Export", job, done)

    def _reusable(self, fmt: str) -> ExportResult | None:
        r = self.last_result
        if r is None or r.cancelled or self.last_keys != set(self.model.checked):
            return None
        if os.path.normcase(os.path.abspath(r.out_dir)) != os.path.normcase(os.path.abspath(self.out_dir() or ".")):
            return None
        files = r.files_for(fmt)
        exported = {f.item.key for f in r.files if f.ok}
        if not files or exported != self.last_keys or not all(os.path.isfile(f) for f in files):
            return None
        return r

    def open_in_slicer(self) -> None:
        prefer = STL if STL in self.formats() else STEP
        r = self._reusable(prefer)
        if r is not None:
            self._open_slicer(r, prefer)
        else:
            self.export(then=lambda res: self._open_slicer(res, prefer))

    def _open_slicer(self, res: ExportResult, prefer: str) -> None:
        def job() -> list[str]:
            return self.services.open_in_slicer(res, prefer, self._backend())

        self._sw_job("Im Slicer öffnen", job, lambda files: self.status(f"{len(files)} Dateien im Slicer geöffnet"))

    def mail_subject(self) -> str:
        stem = Path(self.bom.source).stem if self.bom else ""
        try:
            return (self.settings.outlook_subject or "STEP-Dateien: {baugruppe}").format(baugruppe=stem)
        except (KeyError, IndexError, ValueError):
            return f"STEP-Dateien: {stem}"

    def mail_body(self, res: ExportResult) -> str:
        if self.settings.outlook_body:
            return self.settings.outlook_body
        stem = Path(self.bom.source).stem if self.bom else ""
        lines = [f"Hallo,", "", f"anbei die STEP-Dateien zu {stem}"
                 + (f" (Konfiguration {self.bom.config})" if self.bom and self.bom.config else "") + ":", ""]
        for f in res.files:
            if f.ok and f.step_file:
                lines.append(f"- {f.step_file}  ({f.item.qty} Stk.)")
        return "\n".join(lines + ["", ""])

    def send_outlook(self) -> None:
        r = self._reusable(STEP)
        if r is not None:
            self._compose(r)
        else:
            fmts = list(dict.fromkeys([*self.formats(), STEP]))
            self.export(then=self._compose, formats=fmts)

    def _compose(self, res: ExportResult) -> None:
        files = res.files_for(STEP)
        if not files:
            self.prompts.warn("Outlook senden", "Es wurden keine STEP-Dateien exportiert.")
            return
        subject, body = self.mail_subject(), self.mail_body(res)

        def job() -> None:
            self.services.compose_mail(files, subject, body)

        self._sw_job("Outlook senden", job,
                     lambda _r: self.status(f"Outlook-Mail mit {len(files)} Anhängen geöffnet – bitte prüfen und selbst senden"))


__all__ = ["MainWindow", "TITLE"]
