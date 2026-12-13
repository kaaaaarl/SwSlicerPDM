"""The window with faked SolidWorks / PDM / Outlook / slicer / sw_edit (pytest-qt, offscreen).

Never touches COM: services are :class:`FakeServices` (derived from the demo services), message
boxes are :class:`FakePrompts`, ``sw_edit`` is a recording fake module.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import types
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QMenu

from swslicer.core import config, outlook
from swslicer.core.config import Settings
from swslicer.core.model import FOLDER, HARDWARE, PART, STEP, STL, Bom, BomNode, ExportedFile, ExportResult
from swslicer.core.paths import ForbiddenOutputError
from swslicer.core.pdm import PdmReader
from swslicer.ui import dialogs, theme
from swslicer.ui.app import main
from swslicer.ui.demo import SOURCE, VAULT, DemoServices, demo_bom
from swslicer.ui.main_window import MainWindow
from swslicer.ui.runner import JobRunner
from swslicer.ui.services import explorer_select_command, similar_candidates
from swslicer.ui.tree_model import COL_CHECK, COL_OF, COL_TREE

from test_outlook_xlsx import FakeOutlook


# --- fakes --------------------------------------------------------------------------------------
class FakePrompts:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.confirm_answer = True
        self.choice_answer: str | None = None
        self.text_answer: str | None = None
        self.file_answer = ""
        self.dir_answer = ""

    def info(self, title, text):
        self.calls.append(("info", title, text))

    def warn(self, title, text):
        self.calls.append(("warn", title, text))

    def error(self, title, text):
        self.calls.append(("error", title, text))

    def confirm(self, title, text, ok="Fortfahren", cancel="Abbrechen"):
        self.calls.append(("confirm", title, text))
        return self.confirm_answer

    def choice(self, title, text, buttons, default=None, details="", icon="question"):
        self.calls.append(("choice", title, text, list(buttons)))
        return self.choice_answer

    def text(self, title, label, default=""):
        self.calls.append(("text", title, label))
        return self.text_answer

    def open_file(self, title, start, filter_):
        self.calls.append(("open_file", title))
        return self.file_answer

    def directory(self, title, start):
        return self.dir_answer

    def kinds(self) -> list[str]:
        return [c[0] for c in self.calls]


@dataclass
class ReplaceResult:
    ok: bool = True
    inserted: list[str] = field(default_factory=list)
    mates_total: int = 0
    mates_transferred: int = 0
    problems: list[str] = field(default_factory=list)


def fake_sw_edit(calls: list, problems: list[str] | None = None) -> types.ModuleType:
    mod = types.ModuleType("fake_sw_edit")

    def open_in_solidworks(sw, path, config=""):
        calls.append(("open", path, config))

    def add_configuration(sw, asm_path, name, log=None):
        calls.append(("add_configuration", asm_path, name))
        return name

    def replace_component(sw, asm_path, component_names, new_path, new_config="", log=None):
        calls.append(("replace", asm_path, list(component_names), new_path))
        return ReplaceResult(ok=True, inserted=["NEU-1"], mates_total=3, mates_transferred=2,
                             problems=list(problems or []))

    def show_component(sw, asm_path, component_name):
        calls.append(("show", asm_path, component_name))

    mod.open_in_solidworks = open_in_solidworks
    mod.add_configuration = add_configuration
    mod.replace_component = replace_component
    mod.show_component = show_component
    return mod


class FakeServices(DemoServices):
    def __init__(self, settings, bom_factory=None, pdm=None, sw_edit=None):
        super().__init__(settings, delay=0.0, pdm_delay=0.0)
        self.bom_factory = bom_factory
        self.pdm = pdm
        self.edit = sw_edit
        self.calls: list[tuple] = []
        self.outlook = FakeOutlook()
        self.candidates: list[str] = []

    def scan(self, path, config, backend):
        self.calls.append(("scan", path, config))
        if self.bom_factory is not None:
            return self.bom_factory(config or "Standard")
        return demo_bom(config or "Standard", self.settings)

    def pdm_reader(self, log):
        return self.pdm(log) if self.pdm is not None else super().pdm_reader(log)

    def export(self, bom, keys, opts, backend, forbidden):
        items = bom.select(keys)
        self.calls.append(("export", sorted(i.name for i in items), opts.formats, opts.out_dir, tuple(forbidden)))
        out = Path(opts.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        res = ExportResult(out_dir=str(out))
        for it in items:
            ef = ExportedFile(item=it)
            if STEP in opts.formats:
                (out / f"{it.name}.step").write_text("step", encoding="utf-8")
                ef.step_file = f"{it.name}.step"
            if STL in opts.formats:
                (out / f"{it.name}.stl").write_text("stl", encoding="utf-8")
                ef.stl_file = f"{it.name}.stl"
            res.files.append(ef)
        return res

    def open_in_slicer(self, result, prefer, backend):
        files = result.files_for(prefer)
        self.calls.append(("slicer", prefer, files))
        return files

    def sw_edit(self):
        return self.edit

    def solidworks(self):
        return object()

    def compose_mail(self, attachments, subject, body):
        self.calls.append(("mail", list(attachments), subject))
        return outlook.compose_mail(attachments, subject, body, dispatch=self.outlook)

    def reveal(self, path):
        self.calls.append(("reveal", path))

    def open_folder(self, path):
        self.calls.append(("open_folder", path))

    def similar_candidates(self, path):
        return list(self.candidates)

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


# --- helpers ------------------------------------------------------------------------------------
@pytest.fixture
def make_win(qtbot, tmp_path):
    def make(settings: Settings | None = None, **kw) -> MainWindow:
        s = settings or Settings(path=tmp_path / "config.json")
        w = MainWindow(s, FakeServices(s, **kw), FakePrompts())
        qtbot.addWidget(w)
        return w
    return make


def wait_idle(win: MainWindow, qtbot) -> None:
    qtbot.waitUntil(lambda: not win.sw_runner.busy and not win.pdm_runner.busy and bool(win.pdm_state), timeout=10000)


def read(win: MainWindow, qtbot, path: str = SOURCE, config: str | None = None) -> None:
    win.pdm_state = ""
    win.set_source(path)
    assert win.read_parts(config)
    wait_idle(win, qtbot)


def find(win: MainWindow, name: str, col: int = 0) -> QModelIndex:
    """Proxy index of the first visible row called ``name``."""
    def search(parent: QModelIndex) -> QModelIndex | None:
        for r in range(win.proxy.rowCount(parent)):
            idx = win.proxy.index(r, 0, parent)
            if win.proxy.item(idx).node.name == name:
                return idx.siblingAtColumn(col)
            hit = search(idx)
            if hit is not None:
                return hit
        return None
    hit = search(QModelIndex())
    assert hit is not None, f"{name} not visible"
    return hit


def visible_names(win: MainWindow) -> list[str]:
    return [it.node.name for it in win.proxy.visible_items()]


def act(menu: QMenu, *path: str):
    """The action at ``path`` (menu titles / action texts; prefix match)."""
    for i, title in enumerate(path):
        for a in menu.actions():
            if a.text().startswith(title):
                if i == len(path) - 1:
                    return a
                menu = a.menu()
                break
        else:
            raise AssertionError(f"{title!r} not in {[a.text() for a in menu.actions()]}")
    raise AssertionError(path)


def checked(win: MainWindow, name: str):
    return win.proxy.data(find(win, name, COL_CHECK), Qt.ItemDataRole.CheckStateRole)


# --- tests --------------------------------------------------------------------------------------
def test_scan_builds_tree_with_folders_assemblies_parts(make_win, qtbot):
    win = make_win()
    assert win.windowTitle().startswith("SolidWorks → Slicer")
    read(win, qtbot)
    m = win.model
    tops = [(c.node.name, c.kind) for c in m.root.children]
    assert tops[:3] == [("Normteile", FOLDER), ("Elektrik", FOLDER), ("BG-123456-789012", "assembly")]
    assert ("Kabelhalter", PART) in tops
    sub = m.root.children[2]
    assert [c.node.name for c in sub.children] == ["ME-223456-789012", "ME-223457-789013", "MK-310011-400022",
                                                     "Halter_Sensor"]
    assert win.config_combo.count() == 2 and win.current_config() == "Standard"
    assert "aktiv" in win.config_combo.itemText(0)
    assert win.settings.recent_files[0] == SOURCE and win.source_combo.count() == 1
    assert win.out_dir().endswith(os.path.join("Export", "BG-100200-300400"))
    # default ticks: the print parts
    assert win.summary_label.text() == "3 von 12 markiert"
    assert checked(win, "Kabelhalter") == Qt.CheckState.Checked
    assert checked(win, "MK-310050-400090") == Qt.CheckState.Unchecked
    # suppressed row: greyed, no checkbox, tooltip
    sup = find(win, "ME-223470-789030", COL_OF["name"])
    assert checked(win, "ME-223470-789030") is None
    assert "unterdrückt" in sup.data(Qt.ItemDataRole.ToolTipRole)
    assert sup.data(Qt.ItemDataRole.ForegroundRole) is not None


def test_pdm_enrichment_fills_columns(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    assert win.pdm_state == "ok" and win.vault_root == VAULT
    win.set_chip("ME")
    backe = find(win, "ME-223456-789012")
    v = lambda key: win.proxy.data(backe.siblingAtColumn(COL_OF[key]))  # noqa: E731
    assert (v("beschreibung"), v("beschreibung2"), v("status"), v("revision")) == (
        "Backe links", "gefräst", "Freigegeben", "B")
    assert v("zeichnung") == "ME-223456-789012.SLDDRW"
    bg = find(win, "BG-123456-789012")
    assert win.proxy.data(bg.siblingAtColumn(COL_OF["ausgecheckt"])) == "M. Berger"
    stale = find(win, "ME-223460-789020", COL_OF["name"])
    assert "Neueste Version holen" in stale.data(Qt.ItemDataRole.ToolTipRole)
    assert "PDM:" in win.pdm_label.text()


def _failing_reader(log):
    def dispatch(_progid):
        raise OSError("Klasse nicht registriert")
    return PdmReader({}, log=log, dispatch=dispatch, init_com=False)


def test_pdm_unavailable_falls_back_to_solidworks_properties(make_win, qtbot):
    win = make_win(pdm=_failing_reader)
    read(win, qtbot)
    assert win.pdm_state == "unavailable"
    win.set_chip("ME")
    backe = find(win, "ME-223456-789012")
    assert win.proxy.data(backe.siblingAtColumn(COL_OF["beschreibung"])) == "Backe links"   # SolidWorks property
    assert win.proxy.data(backe.siblingAtColumn(COL_OF["status"])) == ""
    read(win, qtbot)
    log = win.log_view.toPlainText()
    assert log.count("PDM nicht verfügbar:") == 1 and "zeige SolidWorks-Eigenschaften" in log
    assert win.pdm_label.text() == "PDM: nicht verfügbar"


def test_pdm_disabled_in_config(make_win, qtbot, tmp_path):
    s = Settings(path=tmp_path / "c.json", pdm={"enabled": False})
    win = make_win(s, pdm=lambda log: PdmReader(s.pdm, log=log, init_com=False))
    read(win, qtbot)
    assert win.pdm_state == "unavailable" and "deaktiviert" in win.log_view.toPlainText()


def test_chip_filters_keep_context_and_expand(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    # Alle: everything, folders collapsed
    assert len(visible_names(win)) == len(list(win.model.items()))
    assert not win.tree.isExpanded(find(win, "Normteile"))
    win.set_chip("Druck")
    assert visible_names(win) == ["BG-123456-789012", "Halter_Sensor", "Kabelhalter", "Abdeckung_v2"]
    assert win.tree.isExpanded(find(win, "BG-123456-789012"))
    win.set_chip("Ohne")
    names = visible_names(win)
    assert {"ISO 4762 M4x12", "Normteile", "Kabelhalter", "Halter_Sensor"} <= set(names)
    assert "ME-223456-789012" not in names and "Kabelkanal_Dummy" not in names
    win.set_chip("Dummy")
    assert visible_names(win) == ["Elektrik", "Kabelkanal_Dummy"]
    assert win.tree.isExpanded(find(win, "Elektrik"))
    win.set_chip("ME")
    assert visible_names(win) == ["BG-123456-789012", "ME-223456-789012", "ME-223457-789013",
                                  "ME-223460-789020", "ME-223470-789030"]
    win.set_chip("BG")          # a matching sub-assembly brings its content
    assert visible_names(win) == ["BG-123456-789012", "ME-223456-789012", "ME-223457-789013",
                                  "MK-310011-400022", "Halter_Sensor"]
    win.set_chip("Alle")
    assert not win.tree.isExpanded(find(win, "Elektrik")) and win.chips["Alle"].isChecked()


def test_tristate_checkbox_propagation(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    bg = find(win, "BG-123456-789012", COL_CHECK)
    assert win.proxy.data(bg, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.PartiallyChecked
    assert win.proxy.setData(bg, Qt.CheckState.Checked.value, Qt.ItemDataRole.CheckStateRole)
    win.tree.expandAll()
    for n in ("ME-223456-789012", "MK-310011-400022", "Halter_Sensor"):
        assert checked(win, n) == Qt.CheckState.Checked
    assert win.summary_label.text() == "6 von 12 markiert"
    assert win.proxy.setData(find(win, "Halter_Sensor", COL_CHECK), Qt.CheckState.Unchecked.value,
                             Qt.ItemDataRole.CheckStateRole)
    assert checked(win, "BG-123456-789012") == Qt.CheckState.PartiallyChecked
    elek = find(win, "Elektrik", COL_CHECK)
    win.proxy.setData(elek, Qt.CheckState.Checked.value, Qt.ItemDataRole.CheckStateRole)
    assert checked(win, "EK-410203-510233") == Qt.CheckState.Checked
    assert checked(win, "Elektrik") == Qt.CheckState.Checked
    win.proxy.setData(elek, Qt.CheckState.Unchecked.value, Qt.ItemDataRole.CheckStateRole)
    assert checked(win, "Kabelkanal_Dummy") == Qt.CheckState.Unchecked
    assert win.model.user_changed
    # in a filtered view a folder ticks only the parts in scope
    win.proxy.setData(find(win, "BG-123456-789012", COL_CHECK), Qt.CheckState.Unchecked.value,
                      Qt.ItemDataRole.CheckStateRole)
    win.set_chip("Druck")
    win.proxy.setData(find(win, "BG-123456-789012", COL_CHECK), Qt.CheckState.Checked.value,
                      Qt.ItemDataRole.CheckStateRole)
    keys = {Path(k.split("|")[0]).stem.upper() for k in win.model.checked}
    assert "HALTER_SENSOR" in keys and "ME-223456-789012" not in keys


def test_same_part_in_two_places_shares_the_tick(make_win, qtbot):
    def factory(cfg):
        bom = demo_bom(cfg)
        sub = bom.tree.children[2]
        bom.tree.children.append(BomNode(kind=FOLDER, name="Reserve", children=[
            BomNode(kind=PART, name=sub.children[0].name, path=sub.children[0].path, config="Standard")]))
        return bom
    win = make_win(bom_factory=factory)
    read(win, qtbot)
    win.tree.expandAll()
    reserve = find(win, "Reserve", COL_CHECK)
    win.proxy.setData(reserve, Qt.CheckState.Checked.value, Qt.ItemDataRole.CheckStateRole)
    assert checked(win, "BG-123456-789012") == Qt.CheckState.PartiallyChecked
    sub_idx = find(win, "BG-123456-789012")
    first = win.proxy.index(0, COL_CHECK, sub_idx)
    assert win.proxy.data(first, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked


def test_natural_sort_within_levels(make_win, qtbot):
    def factory(cfg):
        tree = BomNode(kind="assembly", name="BG-1", path=r"C:\x\BG-1.SLDASM", config=cfg, children=[
            BomNode(kind=PART, name="Teil 10", path=r"C:\x\Teil 10.SLDPRT"),
            BomNode(kind=FOLDER, name="Zubehör", children=[
                BomNode(kind=PART, name="b 2", path=r"C:\x\b 2.SLDPRT"),
                BomNode(kind=PART, name="b 11", path=r"C:\x\b 11.SLDPRT"),
                BomNode(kind=PART, name="b 1", path=r"C:\x\b 1.SLDPRT")]),
            BomNode(kind=PART, name="Teil 2", path=r"C:\x\Teil 2.SLDPRT"),
            BomNode(kind=PART, name="Teil 1", path=r"C:\x\Teil 1.SLDPRT"),
        ])
        return Bom(source=r"C:\x\BG-1.SLDASM", tree=tree, config=cfg, active_config=cfg)
    win = make_win(bom_factory=factory)
    read(win, qtbot, r"C:\x\BG-1.SLDASM")
    top = lambda: [win.proxy.item(win.proxy.index(r, 0)).node.name for r in range(win.proxy.rowCount())]  # noqa: E731
    sub = lambda: [win.proxy.item(win.proxy.index(r, 0, find(win, "Zubehör"))).node.name  # noqa: E731
                   for r in range(win.proxy.rowCount(find(win, "Zubehör")))]
    assert top() == ["Teil 10", "Zubehör", "Teil 2", "Teil 1"]           # SolidWorks order
    win._on_header_clicked(COL_OF["name"])
    assert top() == ["Zubehör", "Teil 1", "Teil 2", "Teil 10"] and sub() == ["b 1", "b 2", "b 11"]
    assert win.tree.header().sortIndicatorSection() == COL_OF["name"]
    win._on_header_clicked(COL_OF["name"])
    assert top() == ["Zubehör", "Teil 10", "Teil 2", "Teil 1"] and sub() == ["b 11", "b 2", "b 1"]
    win._on_header_clicked(COL_OF["name"])
    assert top() == ["Teil 10", "Zubehör", "Teil 2", "Teil 1"]           # third click: tree order again
    win._on_header_clicked(COL_TREE)
    assert win._sort is None


def test_column_chooser_hides_shows_and_persists(make_win, qtbot, tmp_path):
    win = make_win()
    assert win.tree.isColumnHidden(COL_OF["pfad"]) and not win.tree.isColumnHidden(COL_OF["material"])
    menu = win.columns_menu()
    act(menu, "Pfad").trigger()
    act(menu, "Material").trigger()
    assert not win.tree.isColumnHidden(COL_OF["pfad"]) and win.tree.isColumnHidden(COL_OF["material"])
    name = act(menu, "Name")
    assert not name.isEnabled() and name.isChecked()
    win.tree.header().resizeSection(COL_OF["pfad"], 333)
    win.close()
    data = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert "pfad" in data["visible_columns"] and "material" not in data["visible_columns"]
    assert data["column_widths"]["pfad"] == 333
    win2 = make_win(config.load(tmp_path / "config.json"))
    assert not win2.tree.isColumnHidden(COL_OF["pfad"]) and win2.tree.isColumnHidden(COL_OF["material"])
    assert win2.tree.header().sectionSize(COL_OF["pfad"]) == 333
    act(win2.columns_menu(), "Standard wiederherstellen").trigger()
    assert win2.tree.isColumnHidden(COL_OF["pfad"]) and not win2.tree.isColumnHidden(COL_OF["material"])


def test_double_click_copies_cell(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    win.show()
    qtbot.waitExposed(win)
    idx = find(win, "Kabelhalter", COL_OF["name"])
    rect = win.tree.visualRect(idx)
    QGuiApplication.clipboard().setText("")
    qtbot.mouseClick(win.tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())   # QTest's double
    qtbot.mouseDClick(win.tree.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())  # click needs a press
    assert QGuiApplication.clipboard().text() == "Kabelhalter"
    assert win.statusBar().currentMessage() == "Kopiert: Kabelhalter"
    win.copy_cell(find(win, "Kabelhalter", COL_OF["material"]))
    assert QGuiApplication.clipboard().text() == "PETG" and win.statusBar().currentMessage() == "Kopiert: PETG"
    win.copy_cell(find(win, "Kabelhalter", COL_OF["ausgecheckt"]))
    assert win.statusBar().currentMessage() == "Kopiert: (leere Zelle)"


def test_context_menu_copy_actions(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    idx = find(win, "Kabelhalter", COL_OF["beschreibung"])
    menu = win.context_menu(idx)
    assert [a.text() for a in menu.actions() if a.text()] == [
        "Öffnen", "Ersetzen", "Kopieren", "Tabelle exportieren…", "PDM-Diagnose…"]
    act(menu, "Kopieren", "Zeile").trigger()
    lines = QGuiApplication.clipboard().text().split("\n")
    assert lines[0].startswith("Name\tKonfiguration\tBeschreibung") and lines[1].startswith("Kabelhalter\tStandard\tKabelhalter")
    assert len(lines) == 2 and "Pfad" not in lines[0]
    act(menu, "Kopieren", "Spalte").trigger()
    col = QGuiApplication.clipboard().text().split("\n")
    assert col[0] == "Beschreibung" and "Kabelhalter" in col and len(col) == 1 + len(visible_names(win))
    act(menu, "Kopieren", "Tabelle", "Alle").trigger()
    assert len(QGuiApplication.clipboard().text().split("\n")) == 1 + len(list(win.model.items()))
    act(menu, "Kopieren", "Tabelle", "Nur markierte").trigger()
    marked = QGuiApplication.clipboard().text().split("\n")
    assert [r.split("\t")[0] for r in marked[1:]] == ["Halter_Sensor", "Kabelhalter", "Abdeckung_v2"]


def test_context_menu_open_and_explorer(make_win, qtbot):
    calls: list = []
    win = make_win(sw_edit=fake_sw_edit(calls))
    read(win, qtbot)
    menu = win.context_menu(find(win, "Kabelhalter", COL_OF["name"]))
    act(menu, "Öffnen", "Im Explorer anzeigen").trigger()
    assert win.services.calls[-1] == ("reveal", rf"{SOURCE.rsplit(chr(92), 1)[0]}\Kabelhalter.SLDPRT")
    act(menu, "Öffnen", "In SolidWorks").trigger()
    qtbot.waitUntil(lambda: not win.sw_runner.busy)
    assert calls == [("open", rf"{SOURCE.rsplit(chr(92), 1)[0]}\Kabelhalter.SLDPRT", "Standard")]
    assert explorer_select_command(r"C:\PDM\a b\x.SLDPRT") == r'explorer /select,"C:\PDM\a b\x.SLDPRT"'
    assert explorer_select_command("C:/PDM/x.SLDPRT") == r'explorer /select,"C:\PDM\x.SLDPRT"'


def test_sw_edit_missing_disables_entries(make_win, qtbot):
    win = make_win()                       # FakeServices.sw_edit() -> None
    read(win, qtbot)
    menu = win.context_menu(find(win, "Kabelhalter"))
    assert not act(menu, "Öffnen", "In SolidWorks").isEnabled()
    assert "sw_edit" in act(menu, "Öffnen", "In SolidWorks").toolTip()
    assert not act(menu, "Ersetzen").isEnabled()
    assert not win.add_config_btn.isEnabled() and "sw_edit" in win.add_config_btn.toolTip()


def test_similar_candidates_scan_folder_and_siblings(tmp_path):
    a, b = tmp_path / "A", tmp_path / "B"
    a.mkdir()
    b.mkdir()
    for f in (a / "ME-223456-789012.SLDPRT", a / "ME-223456-789012_v2.SLDPRT", b / "ME-223456-789099.sldprt",
              b / "x.txt", tmp_path / "top.SLDPRT"):
        f.write_text("x", encoding="utf-8")
    c = similar_candidates(str(a / "ME-223456-789012.SLDPRT"))
    assert {Path(p).name for p in c} == {"ME-223456-789012.SLDPRT", "ME-223456-789012_v2.SLDPRT", "ME-223456-789099.sldprt"}


def test_replace_flow_with_problems_dialog(make_win, qtbot):
    calls: list = []
    win = make_win(sw_edit=fake_sw_edit(calls, problems=["Verknüpfung 'Koinzident3' nicht übertragen"]))
    folder = SOURCE.rsplit("\\", 1)[0]
    win.services.candidates = [rf"{folder}\Kabelhalter_v2.SLDPRT", rf"{folder}\Kabelhalter - Kopie.SLDPRT",
                               rf"{folder}\ganz_anders.SLDPRT", rf"{folder}\Kabelhalter.SLDPRT"]
    read(win, qtbot)
    menu = win.context_menu(find(win, "Kabelhalter"))
    rep = act(menu, "Ersetzen").menu()
    texts = [a.text() for a in rep.actions()]
    assert texts[0] == "Durchsuchen…" and "Ähnliche Teile" in texts
    assert "Kabelhalter_v2.SLDPRT" in texts and "ganz_anders.SLDPRT" not in texts and "Kabelhalter.SLDPRT" not in texts
    win.prompts.choice_answer = "In SolidWorks positionieren"
    scans = win.services.names().count("scan")
    act(rep, "Kabelhalter_v2.SLDPRT").trigger()
    qtbot.waitUntil(lambda: win.services.names().count("scan") > scans and not win.sw_runner.busy, timeout=5000)
    wait_idle(win, qtbot)
    confirm = [c for c in win.prompts.calls if c[0] == "confirm"][-1]
    assert "nichts gespeichert" in confirm[2] and "aktiven" in confirm[2]
    assert calls[0] == ("replace", SOURCE, ["Kabelhalter-1", "Kabelhalter-2", "Kabelhalter-3", "Kabelhalter-4"],
                        rf"{folder}\Kabelhalter_v2.SLDPRT")
    choice = [c for c in win.prompts.calls if c[0] == "choice"][-1]
    assert "Koinzident3" in choice[2] and choice[3] == ["Ignorieren", "In SolidWorks positionieren"]
    assert calls[1] == ("show", SOURCE, "NEU-1")


def test_replace_declined_or_browse(make_win, qtbot):
    calls: list = []
    win = make_win(sw_edit=fake_sw_edit(calls))
    read(win, qtbot)
    win.prompts.confirm_answer = False
    menu = win.context_menu(find(win, "Kabelhalter"))
    win.prompts.file_answer = r"C:\PDM\neu.SLDPRT"
    act(menu, "Ersetzen", "Durchsuchen…").trigger()
    assert calls == [] and "open_file" in win.prompts.kinds()
    win.prompts.confirm_answer = True
    win.pdm_state = ""
    act(menu, "Ersetzen", "Durchsuchen…").trigger()
    qtbot.waitUntil(lambda: bool(calls), timeout=5000)
    wait_idle(win, qtbot)
    assert calls[0][0] == "replace" and calls[0][3] == r"C:\PDM\neu.SLDPRT"
    assert "choice" not in win.prompts.kinds()           # no problems -> no dialog


def test_replace_refused_when_other_configuration_shown(make_win, qtbot):
    calls: list = []
    win = make_win(sw_edit=fake_sw_edit(calls))
    read(win, qtbot, config="Kurzhub")
    assert win.bom.config == "Kurzhub" and win.bom.active_config == "Standard"
    assert not win.replace_part(win.proxy.item(find(win, "MK-310050-400090")), r"C:\PDM\neu.SLDPRT")
    warn = [c for c in win.prompts.calls if c[0] == "warn"][-1]
    assert "Kurzhub" in warn[2] and "Standard" in warn[2] and "AKTIVE" in warn[2]
    assert calls == [] and "confirm" not in win.prompts.kinds()


def test_add_configuration_flow(make_win, qtbot):
    calls: list = []
    win = make_win(sw_edit=fake_sw_edit(calls))
    read(win, qtbot)
    assert win.add_config_btn.isEnabled()
    win.prompts.text_answer = "Standard"
    assert not win.add_configuration()                    # exists already
    win.prompts.text_answer = "Variante B"
    win.prompts.confirm_answer = False
    assert not win.add_configuration() and calls == []
    win.prompts.confirm_answer = True
    scans = win.services.names().count("scan")
    win.pdm_state = ""
    assert win.add_configuration()
    qtbot.waitUntil(lambda: win.services.names().count("scan") > scans, timeout=5000)
    wait_idle(win, qtbot)
    assert calls == [("add_configuration", SOURCE, "Variante B")]
    confirm = [c for c in win.prompts.calls if c[0] == "confirm"][-1]
    assert "nichts gespeichert" in confirm[2] and "Variante B" in confirm[2]
    assert win.services.calls[-1][0] == "scan" and win.services.calls[-1][2] == "Standard"


def test_config_combo_reads_other_configuration(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    win.pdm_state = ""
    win.config_combo.setCurrentIndex(1)
    win._on_config_chosen(1)
    wait_idle(win, qtbot)
    assert win.bom.config == "Kurzhub" and win.services.calls[-1] == ("scan", SOURCE, "Kurzhub")


def test_table_export_visible_marked_and_vault(make_win, qtbot, tmp_path, monkeypatch):
    win = make_win()
    read(win, qtbot)
    path = win.export_table(str(tmp_path / "t"), visible_only=True, marked_only=False)
    assert Path(path).name == "BG-100200-300400_Stückliste.xlsx"
    ws = load_workbook(path).active
    assert [c.value for c in ws[1]] == ["Name", "Konfiguration", "Beschreibung", "Beschreibung 2", "Typ", "Anzahl",
                                        "Material", "Ausgecheckt", "Zeichnung", "Rev.", "Status", "Bemerkung"]
    assert ws.max_row == 1 + len(list(win.model.items()))
    path = win.export_table(str(tmp_path / "t"), visible_only=False, marked_only=True)
    ws = load_workbook(path).active
    assert [c.value for c in ws[1]][-3:] == ["PDM-Nr.", "NAV-Nr.", "Pfad"]
    assert [ws.cell(r, 1).value for r in range(2, ws.max_row + 1)] == ["Halter_Sensor", "Kabelhalter", "Abdeckung_v2"]
    win.vault_root = str(tmp_path / "PDM")
    with pytest.raises(ForbiddenOutputError):
        win.export_table(str(tmp_path / "PDM" / "Projekt"))
    # the dialog: vault folder refused with a message, then a good folder + "Ordner öffnen"

    def fake_exec(dlg, folder, marked):
        dlg.folder.setText(folder)
        dlg.marked_only.setChecked(marked)
        return 1
    monkeypatch.setattr(dialogs.TableExportDialog, "exec",
                        lambda self: fake_exec(self, str(tmp_path / "PDM" / "x"), False))
    assert win.table_export_dialog() == "" and win.prompts.calls[-1][0] == "error"
    assert not (tmp_path / "PDM").exists()
    monkeypatch.setattr(dialogs.TableExportDialog, "exec", lambda self: fake_exec(self, str(tmp_path / "ok"), True))
    win.prompts.choice_answer = "Ordner öffnen"
    path = win.table_export_dialog()
    assert Path(path).is_file() and win.services.calls[-1] == ("open_folder", str(tmp_path / "ok"))


def test_pdm_diagnosis_dialog(make_win, qtbot):
    win = make_win()
    read(win, qtbot)
    win.pdm_diagnosis(win.proxy.item(find(win, "Kabelhalter")))
    qtbot.waitUntil(lambda: hasattr(win, "diagnosis_dialog"), timeout=5000)
    dlg = win.diagnosis_dialog
    assert dlg.table.rowCount() == 8 and dlg.table.item(0, 0).text() in ("Bemerkung", "Beschreibung")
    assert dlg.matched["beschreibung"][0] == "Beschreibung" and dlg.matched["material"][0] == "Werkstoff"
    assert dlg.matched["nav_nummer"][0] == ""
    dlg.copy()
    assert QGuiApplication.clipboard().text().startswith("Variable\tKonfiguration\tWert")
    dlg.close()
    win2 = make_win(pdm=_failing_reader)
    read(win2, qtbot)
    win2.pdm_diagnosis(win2.proxy.item(find(win2, "Kabelhalter")))
    qtbot.waitUntil(lambda: hasattr(win2, "diagnosis_dialog"), timeout=5000)
    assert win2.diagnosis_dialog.table.rowCount() == 0
    win2.diagnosis_dialog.close()


def test_export_uses_checked_parts_regardless_of_category(make_win, qtbot, tmp_path):
    win = make_win()
    read(win, qtbot)
    win.out_edit.setText(str(tmp_path / "out"))
    win._auto_out = False
    keys = {it.key for it in win.model.items() if it.node.name in ("MK-310050-400090", "Kabelhalter")}
    win.model.set_checked_keys(keys)
    assert {i.category for i in win.bom.items if i.key in keys} == {HARDWARE, "print"}
    assert win.export()
    qtbot.waitUntil(lambda: win.last_result is not None, timeout=5000)
    name, items, fmts, out, forbidden = win.services.calls[-1]
    assert name == "export" and items == ["Kabelhalter", "MK-310050-400090"] and fmts == (STEP, STL)
    assert out == str(tmp_path / "out") and VAULT in forbidden
    # nothing checked / vault folder: refused before any job
    win.model.set_checked_keys(set())
    assert not win.export() and win.prompts.calls[-1][2] == "Keine Teile markiert."
    win.model.set_checked_keys(keys)
    win.out_edit.setText(VAULT + r"\Export")
    assert not win.export() and win.prompts.calls[-1][0] == "error"


def test_outlook_and_slicer(make_win, qtbot, tmp_path):
    win = make_win()
    read(win, qtbot)
    win.out_edit.setText(str(tmp_path / "out"))
    win.stl_cb.setChecked(True)
    win.step_cb.setChecked(False)
    win.send_outlook()                                   # exports STEP first (+ STL as selected)
    qtbot.waitUntil(lambda: "mail" in win.services.names() and not win.sw_runner.busy, timeout=5000)
    export = [c for c in win.services.calls if c[0] == "export"][-1]
    assert STEP in export[2]
    mail = win.services.outlook.items[-1]
    assert mail.Subject == "STEP-Dateien: BG-100200-300400" and mail.displayed == 1 and mail.sent == 0
    assert sorted(Path(a).name for a in mail.Attachments.added) == ["Abdeckung_v2.step", "Halter_Sensor.step",
                                                                    "Kabelhalter.step"]
    assert "Kabelhalter.step  (4 Stk.)" in mail.Body
    n_export = win.services.names().count("export")
    win.open_in_slicer()                                 # reuses the export (STL present)
    qtbot.waitUntil(lambda: "slicer" in win.services.names() and not win.sw_runner.busy, timeout=5000)
    assert win.services.names().count("export") == n_export
    assert win.services.calls[-1][1] == STL and len(win.services.calls[-1][2]) == 3
    win.send_outlook()                                   # STEP exists -> no new export
    qtbot.waitUntil(lambda: len(win.services.outlook.items) == 2 and not win.sw_runner.busy, timeout=5000)
    assert win.services.names().count("export") == n_export


def test_state_round_trip(make_win, qtbot, tmp_path):
    cfg = tmp_path / "config.json"
    win = make_win(Settings(path=cfg))
    read(win, qtbot)
    win.out_edit.setText(str(tmp_path / "eigener Ordner"))
    win._auto_out = False
    win.step_cb.setChecked(False)
    win.full_cb.setChecked(True)
    win.set_sort("material", Qt.SortOrder.DescendingOrder)
    win.log_toggle.setChecked(True)
    win.close()
    s = config.load(cfg)
    assert s.out_dir == str(tmp_path / "eigener Ordner") and s.formats == [STL] and s.full_assembly_step
    assert s.sort == {"column": "material", "order": "desc"} and s.window["log_collapsed"] is False
    assert s.last_source == SOURCE and s.recent_files == [SOURCE] and s.window["geometry"]
    win2 = make_win(s)
    assert win2.out_dir() == str(tmp_path / "eigener Ordner") and not win2.step_cb.isChecked()
    assert win2.full_cb.isChecked() and win2._sort == ("material", Qt.SortOrder.DescendingOrder)
    assert win2.log_toggle.isChecked() and win2.log_toggle.text() == "▾ Protokoll"
    assert win2.source_path() == SOURCE


def test_runner_failure_and_cancel(qtbot):
    from swslicer.core.model import Cancelled
    r = JobRunner("t")
    got: list = []

    def boom():
        raise RuntimeError("kaputt")
    assert r.start("x", boom, on_fail=got.append)
    assert not r.start("y", lambda: 1)                   # busy -> refused
    qtbot.waitUntil(lambda: not r.busy)
    assert got == ["kaputt"]

    running = threading.Event()

    def slow():
        running.set()
        while True:
            r.check_cancel()
            time.sleep(0.001)
    assert r.start("z", slow, on_fail=got.append)
    assert r.start("q", lambda: 42, on_done=got.append, queue_if_busy=True)
    assert running.wait(5)
    r.cancel.set()
    qtbot.waitUntil(lambda: not r.busy)
    assert got[1:] == ["abgebrochen", 42]
    r.shutdown()
    with pytest.raises(Cancelled):
        r.cancel.set()
        r.check_cancel()


def test_theme_variants(qapp):
    from PySide6.QtGui import QPalette
    p = theme.apply(qapp, "dunkel")
    assert p.name == "dunkel" and qapp.palette().color(QPalette.ColorRole.Base).name() == theme.DARK_PALETTE.base
    p = theme.apply(qapp, "hell")
    assert p is theme.LIGHT_PALETTE and 'chip="true"' in qapp.styleSheet()
    assert theme.mono_font().styleHint() == theme.mono_font().StyleHint.Monospace


def test_main_screenshot(tmp_path, monkeypatch, qapp):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    png = tmp_path / "shot.png"
    assert main(["--screenshot", str(png), "--quit-after", "500"]) == 0
    assert png.is_file() and png.stat().st_size > 1000
    assert (tmp_path / "Roaming" / "SwSlicerPDM" / "config.json").is_file()


def test_main_selftest(monkeypatch):
    mod = types.ModuleType("swslicer.selftest")
    mod.run = lambda: 0
    monkeypatch.setitem(sys.modules, "swslicer.selftest", mod)
    assert main(["--selftest"]) == 0
    monkeypatch.setitem(sys.modules, "swslicer.selftest", None)     # import fails
    assert main(["--selftest"]) == 2
