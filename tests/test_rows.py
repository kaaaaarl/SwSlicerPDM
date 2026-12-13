"""core/rows.py: merging file name, SolidWorks properties and PDM values; Typ / Druck; natural sort;
plus the work-edition selection (export the ticked parts regardless of category)."""

from __future__ import annotations

import pytest

from swslicer.core import jobs, naming, rows as R
from swslicer.core.classify import parse_name, type_of
from swslicer.core.config import DEFAULT_NAME_PATTERN, Settings
from swslicer.core.model import ASSEMBLY, FOLDER, HARDWARE, PART, PRINT, Bom, BomItem, BomNode, ExportOptions, ExportResult
from swslicer.core.pdm import PdmFileInfo


def part(name: str, props: dict | None = None, **kw) -> BomNode:
    return BomNode(kind=PART, name=name, path=rf"C:\PDM\K\{name}.SLDPRT", config="Standard", props=props or {}, **kw)


def test_pattern_is_unified_and_tolerant():
    assert DEFAULT_NAME_PATTERN == naming.DEFAULT_PATTERN
    assert parse_name("ME_223456_789012 Halter") == {"typ": "ME", "pdm": "223456", "nav": "789012"}
    assert parse_name("me 223456 789012") == {"typ": "ME", "pdm": "223456", "nav": "789012"}
    assert type_of("OK-111111-222222.SLDPRT") == "OK"
    assert parse_name("BG-12345-789012") is None


def test_row_from_file_name_and_sw_properties():
    node = part("ME-223456-789012", {"Beschreibung": "Backe links", "Material": "AlMg4,5Mn", "Revision": "B",
                                     "Bemerkung": "entgratet"}, qty=2)
    row = R.build_row(node, Settings())
    v = row.values
    assert (v["name"], v["config"], v["anzahl"]) == ("ME-223456-789012", "Standard", "2")
    assert (v["typ"], v["pdm_nr"], v["nav_nr"]) == ("ME", "223456", "789012")
    assert (v["beschreibung"], v["material"], v["revision"], v["bemerkung"]) == ("Backe links", "AlMg4,5Mn", "B", "entgratet")
    assert v["pfad"].endswith("ME-223456-789012.SLDPRT")
    assert row.typ == "ME" and not row.druck and not row.pdm


def test_pdm_values_win_and_add_state():
    node = part("ME-223456-789012", {"Beschreibung": "alt (SolidWorks)", "Material": "Stahl"})
    info = PdmFileInfo(in_vault=True, checked_out_by="M. Berger", state="Freigegeben", revision="C",
                       drawing=r"C:\PDM\K\ME-223456-789012.SLDDRW",
                       vars={"beschreibung": "Backe links", "material": "", "notes": "", "beschreibung2": "gefräst"},
                       errors=["Lokale Kopie veraltet/fehlt – in PDM 'Neueste Version holen'"])
    row = R.build_row(node, Settings(), info)
    v = row.values
    assert v["beschreibung"] == "Backe links"           # PDM wins
    assert v["material"] == "Stahl"                     # empty PDM value -> SolidWorks fallback
    assert (v["ausgecheckt"], v["status"], v["revision"]) == ("M. Berger", "Freigegeben", "C")
    assert v["zeichnung"] == "ME-223456-789012.SLDDRW" and v["beschreibung2"] == "gefräst"
    assert row.pdm and any("veraltet" in w for w in row.warnings)


def test_configured_field_names_are_used_for_sw_fallback():
    s = Settings(pdm={"fields": {"beschreibung": ["Bezeichnung"]}})
    row = R.build_row(part("X", {"Bezeichnung": "Konsole", "Beschreibung": "falsch"}), s)
    assert row.values["beschreibung"] == "Konsole"


@pytest.mark.parametrize("name, props, card, typ, druck", [
    ("ME-223456-789012", {"Material": "PLA"}, "", "ME", False),       # recognised type -> never print
    ("Halter", {"Material": "PLA"}, "", None, True),
    ("Halter", {"Material": "PETG-CF"}, "", None, True),
    ("Halter", {}, "", None, True),                                  # empty material -> print
    ("Halter", {"Material": "1.4301"}, "", None, False),
    ("Halter", {"Material": "PLA"}, "mk", "MK", False),              # type from the data card
    ("Motor_dummy", {}, "", "Dummy", False),
    ("XX-123456-654321", {"Material": "PLA"}, "", "XX", True),       # unknown code -> material decides
])
def test_typ_and_druck(name, props, card, typ, druck):
    info = PdmFileInfo(in_vault=True, vars={"typ": card}) if card else None
    row = R.build_row(part(name, props), Settings(), info)
    assert row.typ == typ and row.druck is druck
    assert row.values["typ"] == (typ or "Ohne")


def test_folder_and_inactive_rows():
    folder = R.build_row(BomNode(kind=FOLDER, name="Normteile"), Settings())
    assert folder.values["typ"] == "" and folder.values["anzahl"] == "" and not folder.druck
    sup = R.build_row(part("ME-223470-789030", suppressed=True, notes=["suppressed"]), Settings())
    assert sup.inactive and sup.warnings == ["unterdrückt"]


def test_matches_chips():
    s = Settings()
    druck = R.build_row(part("Halter", {"Material": "PLA"}), s)
    me = R.build_row(part("ME-223456-789012"), s)
    dummy = R.build_row(part("Kabel_Dummy"), s)
    asm = R.build_row(BomNode(kind=ASSEMBLY, name="BG-123456-789012", path=r"C:\x\BG-123456-789012.SLDASM"), s)
    folder = R.build_row(BomNode(kind=FOLDER, name="F"), s)
    assert R.matches(druck, R.DRUCK) and R.matches(druck, R.OHNE) and not R.matches(druck, "ME")
    assert R.matches(me, "ME") and not R.matches(me, R.DRUCK) and not R.matches(me, R.OHNE)
    assert R.matches(dummy, R.DUMMY) and not R.matches(dummy, R.DRUCK)
    assert R.matches(asm, "BG") and not R.matches(folder, "BG") and R.matches(folder, R.ALL)
    assert R.chips(s) == ["Alle", "BG", "ME", "MK", "EE", "EK", "OE", "OK", "MN", "Dummy", "Ohne", "Druck"]


def test_natural_key_and_table_text():
    names = ["Teil 10", "teil 2", "Teil 1", "", "Teil 1a"]
    assert sorted(names, key=R.natural_key) == ["Teil 1", "Teil 1a", "teil 2", "Teil 10", ""]
    assert R.table_text(["A", "B"], [["x\ty", "1"], ["z", "2\n3"]]) == "A\tB\nx y\t1\nz\t2 3"


def test_select_exports_checked_items_regardless_of_category(monkeypatch):
    a = BomItem(path=r"C:\a\Halter.SLDPRT", category=PRINT)
    b = BomItem(path=r"C:\a\ME-223456-789012.SLDPRT", category=HARDWARE, include=True)
    c = BomItem(path=r"C:\a\Leer.SLDPRT", category=PRINT, qty=0)
    bom = Bom(source=r"C:\a\x.SLDASM", items=[a, b, c])
    assert bom.select({b.key, c.key}) == [b]                 # hardware exported, qty 0 skipped
    assert (a.include, b.include, c.include) == (False, True, True)
    assert bom.selected() == [b] and bom.printable() == []

    seen = {}

    def fake_export(bom_, items, opts, backend, forbidden_roots=()):
        seen["items"] = items
        return ExportResult(out_dir=opts.out_dir)
    monkeypatch.setattr(jobs, "export", fake_export)
    jobs.export_checked(bom, [b.key], ExportOptions("C:/out"), jobs.Backend(connect=lambda: None))
    assert seen["items"] == [b]
    with pytest.raises(ValueError):
        jobs.export_checked(bom, [], ExportOptions("C:/out"), jobs.Backend(connect=lambda: None))


def test_layout_and_library_parts_are_never_druck():
    s = Settings()
    plain = R.build_row(BomNode(kind=PART, name="Kamerahalter", path=r"D:\3D\Kamerahalter.SLDPRT"), s)
    layout = R.build_row(BomNode(kind=PART, name="Layout", path=r"D:\3D\Layout.SLDPRT",
                                 notes=["no solid body"]), s)
    toolbox = R.build_row(BomNode(kind=PART, name="DIN 912 M3 x 16",
                                  path=r"C:\SOLIDWORKS Data\CopiedParts\DIN 912 M3 x 16.SLDPRT"), s)
    assert plain.druck and not layout.druck and not toolbox.druck
    assert any("Volumenkörper" in w for w in layout.warnings)
    s.non_print_path_markers = []
    assert R.build_row(BomNode(kind=PART, name="x", path=r"C:\SOLIDWORKS Data\x.SLDPRT"), s).druck
