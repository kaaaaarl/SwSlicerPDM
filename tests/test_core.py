"""Core with a fake SolidWorks / fake slicer: BOM tree + flat list, configurations, custom
properties, copy-only export, the vault guard.

No real SolidWorks or slicer is needed (COM is never touched). The fakes record every API call
so the safety rules (copy-export only, never save / rebuild / activate / close the user's
documents, never switch a configuration, never write properties, preferences restored, source
files untouched, nothing written into the vault) are checked explicitly.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

import pytest

from swslicer.core import jobs, slicer
from swslicer.core.classify import apply_rules
from swslicer.core.config import Settings
from swslicer.core.manifest import COLUMNS, LEGACY_COLUMNS, read_manifest
from swslicer.core.model import ASSEMBLY, FOLDER, HARDWARE, PART, PRINT, STEP, STL, BomItem, ExportOptions
from swslicer.core.paths import ForbiddenOutputError, default_out_dir, ensure_outside, is_inside
from swslicer.core.solidworks import PREF_STEP_AP, SAVEAS_COPY, SAVEAS_SILENT, SolidWorksClient, export_names


def fake_mesher(step: str, stl: str) -> str:
    assert Path(step).exists()
    Path(stl).write_text("solid fake", encoding="utf-8")
    return stl


FORBIDDEN = {
    # saving / rebuilding
    "Save", "Save2", "Save3", "SaveAs", "SaveAs2", "SaveAs4", "SaveSilent", "EditRebuild3", "ForceRebuild3",
    "Rebuild", "ForceRebuild2",
    # switching configurations / activating or closing the user's documents
    "ShowConfiguration", "ShowConfiguration2", "ActivateDoc", "ActivateDoc2", "ActivateDoc3",
    "QuitDoc", "CloseAllDocuments", "SetActiveConfiguration",
    # writing custom properties / material
    "Add", "Add2", "Add3", "Set", "Set2", "Delete", "Delete2", "SetMaterialPropertyName2",
    "AddCustomInfo3", "SetCustomInfo", "DeleteCustomInfo2",
}


# --- fake SolidWorks ----------------------------------------------------------------------------
class Calls(list):
    def names(self) -> set[str]:
        return {c[0] for c in self}


class Rec:
    """Any API call that is not implemented is recorded (and returns None)."""

    calls: Calls

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def rec(*a):
            self.calls.append((name, type(self).__name__) + a)
        return rec


class FakeConfig(Rec):
    def __init__(self, calls, name: str, root=None) -> None:
        self.calls, self.Name, self._root = calls, name, root

    def GetRootComponent3(self, _resolve):
        self.calls.append(("GetRootComponent3", self.Name))
        return self._root


class FakePropMgr(Rec):
    """``CustomPropertyManager``: values are ``{name: (raw, resolved)}``."""

    def __init__(self, calls, values: dict, mode: str = "ref") -> None:
        self.calls, self.values, self.mode = calls, values, mode

    def GetNames(self):
        return tuple(self.values) or None

    def Get6(self, name, cached, val, res, was, link):
        if self.mode == "get5":
            raise AttributeError("Get6")
        raw, resolved = self.values[name]
        if self.mode == "tuple":          # pywin32 returning the out parameters as a tuple
            return (0, raw, resolved, True, False)
        val.value, res.value = raw, resolved
        return 0

    def Get5(self, name, cached, val, res, was):
        raw, resolved = self.values[name]
        val.value, res.value = raw, resolved
        return 0


class FakeExt(Rec):
    def __init__(self, doc) -> None:
        self.doc, self.calls = doc, doc.sw.calls

    def SaveAs3(self, path, version, options, export_data, adv, err, warn):
        self.calls.append(("SaveAs3", self.doc.path, path, options))
        Path(path).write_text(f"copy of {self.doc.path}", encoding="utf-8")
        return True

    def CustomPropertyManager(self, cfg):
        self.calls.append(("CustomPropertyManager", self.doc.path, cfg))
        return FakePropMgr(self.calls, self.doc.props.get(cfg, {}), self.doc.prop_mode)


class FakeDoc(Rec):
    def __init__(self, sw, path: str, config: str = "Standard", bodies: int = 1, root=None, visible=True,
                 configs: dict | None = None, features=None, props: dict | None = None, material: str = "",
                 prop_mode: str = "ref") -> None:
        self.sw, self.calls, self.path, self.bodies = sw, sw.calls, path, bodies
        self.configs = {config: FakeConfig(sw.calls, config, root)}
        for name, r in (configs or {}).items():
            self.configs[name] = FakeConfig(sw.calls, name, r)
        self._active = config
        self.Extension = FakeExt(self)
        self.Visible = visible
        self.dirty = False
        self.features = features
        self.props = props or {}
        self.material = material
        self.prop_mode = prop_mode

    @property
    def _cfg(self):
        return self.configs[self._active]

    def GetPathName(self):
        return self.path

    def GetTitle(self):
        return Path(self.path).stem

    def GetSaveFlag(self):
        return self.dirty

    def GetActiveConfiguration(self):
        return self._cfg

    def GetConfigurationByName(self, name):
        self.calls.append(("GetConfigurationByName", name))
        return self.configs.get(name)

    def GetConfigurationNames(self):
        return tuple(self.configs)

    def GetBodies2(self, _t, _visible):
        return tuple(object() for _ in range(self.bodies))

    def FirstFeature(self):
        if isinstance(self.features, Exception):
            raise self.features
        return self.features

    def GetMaterialPropertyName2(self, config, db):
        self.calls.append(("GetMaterialPropertyName2", self.path, config))
        if hasattr(db, "value"):
            db.value = "SOLIDWORKS Materials"
        return self.material

    def GetNext(self):
        docs = list(self.sw.docs.values())
        i = docs.index(self)
        return docs[i + 1] if i + 1 < len(docs) else None


class FakeFeature(Rec):
    def __init__(self, calls, name, type_name="Reference", specific=None) -> None:
        self.calls, self.Name, self.type_name, self.specific, self.next = calls, name, type_name, specific, None

    def GetTypeName2(self):
        return self.type_name

    def GetSpecificFeature2(self):
        return self.specific

    def GetNextFeature(self):
        return self.next


class FakeFolder(Rec):
    def __init__(self, calls, features) -> None:
        self.calls, self.features = calls, features

    def GetFeatures(self):
        return tuple(self.features) or None


class FakeComp(Rec):
    def __init__(self, name, path, config="Standard", bodies=1, suppressed=False, excluded=False,
                 envelope=False, children=()) -> None:
        self.Name2, self.path, self.ReferencedConfiguration = name, path, config
        self.bodies, self.suppressed, self.ExcludeFromBOM, self.envelope = bodies, suppressed, excluded, envelope
        self.children = list(children)
        self.IsVirtual = False
        self.calls = Calls()          # replaced by FakeSw.adopt
        self.sw = None
        self.features = None

    def GetPathName(self):
        return self.path

    def IsSuppressed(self):
        return self.suppressed

    def IsEnvelope(self):
        return self.envelope

    def GetSuppression2(self):
        return 2

    def GetChildren(self):
        return tuple(self.children) or None

    def GetBodies3(self, _t, _info):
        return tuple(object() for _ in range(self.bodies)) or None

    def GetModelDoc2(self):
        return self.sw.docs.get(os.path.normcase(self.path)) if self.sw else None

    def FirstFeature(self):
        return self.features


class FakeSw(Rec):
    def __init__(self) -> None:
        self.docs: dict[str, FakeDoc] = {}
        self.calls = Calls()
        self.int_prefs = {PREF_STEP_AP: 203, 78: 1, 211: 3}
        self.toggles = {69: False, 70: True}

    def RevisionNumber(self):
        return "34.4.1"

    def GetFirstDocument(self):
        return next(iter(self.docs.values()), None)

    def GetOpenDocumentByName(self, path):
        return self.docs.get(os.path.normcase(path))

    def GetDocumentVisible(self, _t):
        return True

    def DocumentVisible(self, visible, t):
        self.calls.append(("DocumentVisible", visible, t))

    def OpenDoc6(self, path, dtype, opts, cfg, err, warn):
        self.calls.append(("OpenDoc6", path, opts, cfg))
        doc = FakeDoc(self, path, cfg or "Standard", visible=False)
        self.docs[os.path.normcase(path)] = doc
        return doc

    def CloseDoc(self, title):
        self.calls.append(("CloseDoc", title))
        for k, d in list(self.docs.items()):
            if d.GetTitle() == title:
                del self.docs[k]

    def GetUserPreferenceIntegerValue(self, k):
        return self.int_prefs.get(k, 0)

    def SetUserPreferenceIntegerValue(self, k, v):
        self.calls.append(("SetInt", k, v))
        self.int_prefs[k] = v

    def GetUserPreferenceToggle(self, k):
        return self.toggles.get(k, False)

    def SetUserPreferenceToggle(self, k, v):
        self.toggles[k] = v

    def add(self, path, **kw) -> FakeDoc:
        doc = FakeDoc(self, path, **kw)
        self.docs[os.path.normcase(path)] = doc
        return doc

    def adopt(self, comp: FakeComp) -> None:
        """Share the call log with a component tree."""
        comp.calls, comp.sw = self.calls, self
        for c in comp.children:
            self.adopt(c)

    def features(self, *spec):
        """Feature chain from ``spec``: a component (-> "Reference" feature) or
        ``("folder", name, [members...])`` (members: components or nested folder specs)."""
        out = []

        def make(s):
            if isinstance(s, tuple):
                _kind, name, members = s
                inner = [make(m) for m in members]
                return FakeFeature(self.calls, name, "FtrFolder", FakeFolder(self.calls, inner))
            return FakeFeature(self.calls, s.Name2.rsplit("/", 1)[-1], "Reference", s)

        def flat(s):
            out.append(make(s))
            if isinstance(s, tuple):
                for m in s[2]:
                    flat(m)
                out.append(FakeFeature(self.calls, f"___EndTag___{s[1]}", "FtrFolder", FakeFolder(self.calls, [])))

        out.append(FakeFeature(self.calls, "Origin", "OriginProfileFeature"))
        for s in spec:
            flat(s)
        out.append(FakeFeature(self.calls, "Mates", "MateGroup"))
        for a, b in zip(out, out[1:]):
            a.next = b
        return out[0]


def user_doc_closes(sw: FakeSw, opened_by_tool: set[str]) -> list[str]:
    return [c[1] for c in sw.calls if c[0] == "CloseDoc" and c[1] not in opened_by_tool]


@pytest.fixture
def project(tmp_path: Path):
    """Source files on disk + a fake SolidWorks with the assembly open."""
    src = tmp_path / "vault" / "Projekt"
    src.mkdir(parents=True)
    names = ["BG-100001-200001 Halter", "planet", "carrier - planet spacer", "carrier - motorside",
             "ME-100002-200002 Welle", "M3 Hexnut", "sub", "not open part", "Dummy Motor"]
    files = {n: src / (n + (".SLDASM" if n == "sub" else ".SLDPRT")) for n in names}
    files["asm"] = src / "Rev_actuator.SLDASM"
    for f in files.values():
        f.write_bytes(b"SW")
        os.utime(f, (1_700_000_000, 1_700_000_000))
    P = {k: str(v) for k, v in files.items()}
    planets = [FakeComp(f"planet-{i}", P["planet"]) for i in (1, 2, 3)]
    nuts = [FakeComp(f"M3 Hexnut-{i}", P["M3 Hexnut"]) for i in range(6)]
    sub_spacer = lambda n: FakeComp(f"sub-{n}/carrier - planet spacer-1", P["carrier - planet spacer"])  # noqa: E731
    subs = [FakeComp(f"sub-{n}", P["sub"], children=[sub_spacer(n)]) for n in (1, 2)]
    others = [
        FakeComp("carrier - planet spacer-3", P["carrier - planet spacer"]),
        FakeComp("carrier - motorside-1", P["carrier - motorside"]),
        FakeComp("not open part-1", P["not open part"]),
        FakeComp("BG-100001-200001 Halter-1", P["BG-100001-200001 Halter"]),
        FakeComp("ME-100002-200002 Welle-1", P["ME-100002-200002 Welle"]),
        FakeComp("Dummy Motor-1", P["Dummy Motor"]),
    ]
    skipped = [
        FakeComp("planet-sup", P["planet"], suppressed=True),
        FakeComp("planet-excl", P["planet"], excluded=True),
        FakeComp("env-1", P["carrier - motorside"], envelope=True),
    ]
    root = FakeComp("root", P["asm"], children=[*planets, *subs, *others, *nuts, *skipped])
    sw = FakeSw()
    sw.adopt(root)
    # FeatureManager tree: planets in folder "Getriebe", nuts in "Normteile/Muttern", rest at the top
    top = sw.features(*others[:1], ("folder", "Getriebe", planets),
                      ("folder", "Normteile", [("folder", "Muttern", nuts)]), *subs, *others[1:], *skipped)
    for s in subs:
        s.features = sw.features(("folder", "Abstand", s.children))
    sw.add(P["asm"], root=root, features=top, configs={"Lang": FakeComp("root-lang", P["asm"], children=[
        FakeComp("planet-1", P["planet"]), FakeComp("planet-2", P["planet"], config="Lang")])},
        props={"": {"Bezeichnung": ("Aktuator", "Aktuator")}})
    sw.adopt(sw.docs[os.path.normcase(P["asm"])].configs["Lang"]._root)
    mats = {"planet": "PLA", "carrier - planet spacer": "PETG schwarz", "carrier - motorside": "",
            "M3 Hexnut": "Stahl verzinkt", "BG-100001-200001 Halter": "PLA", "ME-100002-200002 Welle": "1.4301",
            "Dummy Motor": ""}
    for n, m in mats.items():
        sw.add(P[n], material=m)
    sw.add(P["sub"])
    mtimes = {p: (os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in P.values()}
    return sw, P, mtimes, tmp_path


def stamps(P: dict[str, str]) -> dict[str, tuple[int, int]]:
    return {p: (os.stat(p).st_mtime_ns, os.stat(p).st_size) for p in P.values()}


# --- BOM: flat list -----------------------------------------------------------------------------
def test_read_bom_counts_and_skips(project):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    by = {i.name: i for i in bom.items}
    assert by["planet"].qty == 3                      # suppressed + excluded instances not counted
    assert by["carrier - planet spacer"].qty == 3     # 2 inside sub-assembly instances + 1 top level
    assert "sub" not in by                            # sub-assemblies are expanded, not listed
    assert by["M3 Hexnut"].qty == 6
    assert len(bom.skipped) == 3 and any(s.startswith("Hüllkörper") for s in bom.skipped)
    assert bom.config == "Standard" and bom.active_config == "Standard"
    assert not bom.warnings
    assert not (sw.calls.names() & FORBIDDEN)


def test_classification_of_items(project):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    apply_rules(bom.items, Settings())
    by = {i.name: i for i in bom.items}
    cats = {n: i.category for n, i in by.items()}
    assert cats == {"planet": PRINT, "carrier - planet spacer": PRINT, "carrier - motorside": PRINT,
                    "not open part": PRINT,                     # no material known -> print
                    "M3 Hexnut": HARDWARE,                      # steel
                    "BG-100001-200001 Halter": HARDWARE,        # PDM type, even in PLA
                    "ME-100002-200002 Welle": HARDWARE, "Dummy Motor": HARDWARE}
    halter = by["BG-100001-200001 Halter"]
    assert (halter.typ, halter.pdm_number, halter.nav_number) == ("BG", "100001", "200001")
    assert by["Dummy Motor"].typ == "Dummy" and by["planet"].typ is None
    assert all(i.include for i in bom.items)                    # include defaults to True for parts
    assert {i.name for i in bom.printable()} == {n for n, c in cats.items() if c == PRINT}
    assert by["planet"].material == "PLA" and "properties not read" in by["not open part"].note_text()


# --- BOM: tree ----------------------------------------------------------------------------------
def test_bom_tree_with_folders(project):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    tree = bom.tree
    assert tree.kind == ASSEMBLY and tree.name == "Rev_actuator"
    assert tree.props == {"Bezeichnung": "Aktuator"}
    top = {c.name: c for c in tree.children}
    # folders first, end-tag folders ignored, only folders that hold components
    assert [c.name for c in tree.children[:2]] == ["Getriebe", "Normteile"]
    assert not any("EndTag" in n.name for n in tree.walk())
    getriebe = top["Getriebe"]
    assert getriebe.kind == FOLDER and len(getriebe.children) == 1
    planet = getriebe.children[0]
    assert (planet.kind, planet.name, planet.qty) == (PART, "planet", 3)   # identical siblings collapsed
    assert planet.props["Material"] == "PLA"
    muttern = top["Normteile"].children[0]
    assert (muttern.kind, muttern.name) == (FOLDER, "Muttern")              # nested folder
    assert muttern.children[0].name == "M3 Hexnut" and muttern.children[0].qty == 6
    # sub-assembly: 2 identical instances -> one node qty 2, its own folder inside
    sub = top["sub"]
    assert (sub.kind, sub.qty) == (ASSEMBLY, 2)
    assert sub.children[0].kind == FOLDER and sub.children[0].name == "Abstand"
    assert sub.children[0].children[0].name == "carrier - planet spacer"
    # top-level parts without folder; skipped components stay in the tree, flagged
    assert top["carrier - planet spacer"].qty == 1 and top["carrier - planet spacer"].kind == PART
    flagged = [n for n in tree.walk() if n.suppressed or n.excluded]
    assert sorted((n.name, n.suppressed, n.excluded) for n in flagged) == [
        ("carrier - motorside", False, True), ("planet", False, True), ("planet", True, False)]
    assert "planet" in top and top["planet"].excluded     # the excluded instance, outside the folder
    # every part node of the tree is in the flat list (when not skipped)
    keys = {i.key for i in bom.items}
    assert {n.key for n in tree.walk() if n.kind == PART and not (n.suppressed or n.excluded)} == keys
    assert tree.to_dict()["children"][0]["name"] == "Getriebe"


def test_folder_walk_failure_falls_back_to_plain_tree(project):
    sw, P, _m, _t = project
    sw.docs[os.path.normcase(P["asm"])].features = RuntimeError("COM error")
    logs: list[str] = []
    bom = SolidWorksClient(sw, log=logs.append).read_bom(P["asm"])
    assert not any(c.kind == FOLDER for c in bom.tree.children)
    assert {c.name for c in bom.tree.children} >= {"planet", "M3 Hexnut", "sub"}
    assert any("einfachen Komponentenbaum" in w for w in bom.warnings) and any("WARNUNG" in m for m in logs)
    assert {i.name: i.qty for i in bom.items}["planet"] == 3   # the flat list is unaffected


def test_read_non_active_configuration_never_switches(project):
    sw, P, _m, _t = project
    asm = sw.docs[os.path.normcase(P["asm"])]
    bom = SolidWorksClient(sw).read_bom(P["asm"], "Lang")
    assert bom.config == "Lang" and bom.active_config == "Standard"
    assert sorted((i.name, i.config, i.qty) for i in bom.items) == [("planet", "Lang", 1), ("planet", "Standard", 1)]
    assert ("GetConfigurationByName", "Lang") in sw.calls
    assert ("GetRootComponent3", "Lang") in sw.calls and ("GetRootComponent3", "Standard") not in sw.calls
    assert asm._active == "Standard"
    switching = {n for n in sw.calls.names() if n.startswith(("ShowConfiguration", "ActivateDoc"))}
    assert not switching and not (sw.calls.names() & FORBIDDEN)
    with pytest.raises(ValueError, match="nicht gefunden"):
        SolidWorksClient(sw).read_bom(P["asm"], "Nope")


def test_list_configurations(project):
    sw, P, _m, _t = project
    assert SolidWorksClient(sw).list_configurations(P["asm"]) == (["Standard", "Lang"], "Standard")


@pytest.mark.parametrize("mode", ["ref", "tuple", "get5"])
def test_custom_properties_are_read_only(project, mode):
    sw, P, _m, _t = project
    sw.add(P["planet"], configs={"Lang": None}, material="PLA", prop_mode=mode, props={
        "": {"Benennung": ("Planet", "Planet"), "Gewicht": ('"SW-Mass@planet.SLDPRT"', "1.23"),
             "Werkstoff": ("x", "x")},
        "Lang": {"Benennung": ("Planet lang", "Planet lang")},
    })
    props = SolidWorksClient(sw).custom_properties(P["planet"], "Lang")
    assert props == {"Benennung": "Planet lang", "Gewicht": "1.23", "Werkstoff": "x", "Material": "PLA"}
    assert ("CustomPropertyManager", P["planet"], "") in sw.calls
    assert ("CustomPropertyManager", P["planet"], "Lang") in sw.calls
    assert not (sw.calls.names() & FORBIDDEN)


def test_custom_material_property_wins_over_sw_material(project):
    sw, P, _m, _t = project
    sw.add(P["planet"], material="ABS", props={"": {"material": ("PETG", "PETG")}})
    props = SolidWorksClient(sw).custom_properties(P["planet"])
    assert props == {"material": "PETG"}
    assert "GetMaterialPropertyName2" not in sw.calls.names()


def test_single_part_bom(project):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["planet"])
    assert [(i.name, i.qty, i.material) for i in bom.items] == [("planet", 1, "PLA")]
    assert bom.tree.kind == PART and not bom.is_assembly


# --- export safety ------------------------------------------------------------------------------
def test_export_is_copy_only_and_restores_preferences(project):
    sw, P, mtimes, tmp = project
    titles_before = {d.GetTitle() for d in sw.docs.values()}
    bom = jobs.scan(P["asm"], jobs.Backend(connect=lambda: sw), Settings())
    out = tmp / "out"
    res = jobs.export(bom, bom.printable(), ExportOptions(str(out), (STEP, STL), True),
                      jobs.Backend(connect=lambda: sw, mesher=fake_mesher), forbidden_roots=[str(tmp / "vault")])
    # every file written through SaveAs3 with Copy | Silent, as STEP only; nothing saved or rebuilt
    saves = [c for c in sw.calls if c[0] == "SaveAs3"]
    assert saves and all(c[3] == SAVEAS_COPY | SAVEAS_SILENT for c in saves)
    assert all(c[2].endswith(".step") and str(out) in c[2] for c in saves)
    assert not (sw.calls.names() & FORBIDDEN)
    # STEP AP 214 during the export, restored afterwards; STL settings never touched
    assert ("SetInt", PREF_STEP_AP, 214) in sw.calls
    assert sw.int_prefs == {PREF_STEP_AP: 203, 78: 1, 211: 3} and sw.toggles == {69: False, 70: True}
    # the part that was not open got opened read-only + invisible and closed again; user docs stay open
    opens = [c for c in sw.calls if c[0] == "OpenDoc6"]
    assert [Path(c[1]).stem for c in opens] == ["not open part"] and opens[0][2] & 2
    assert [c[1] for c in sw.calls if c[0] == "CloseDoc"] == ["not open part"]
    assert user_doc_closes(sw, {"not open part"}) == []
    assert {d.GetTitle() for d in sw.docs.values()} == titles_before
    # files + manifest
    names = {p.name for p in out.iterdir()}
    assert {"planet.step", "planet.stl", "carrier - planet spacer.stl", "Rev_actuator_full.step",
            "manifest.csv"} <= names
    assert "M3 Hexnut.step" not in names and "BG-100001-200001 Halter.step" not in names
    rows = read_manifest(res.manifest)
    assert tuple(rows[0].keys()) == COLUMNS and COLUMNS[:7] == LEGACY_COLUMNS
    by = {Path(r["part_file"]).stem: r for r in rows}
    assert by["planet"]["quantity"] == "3" and by["planet"]["step_file"] == "planet.step"
    assert by["planet"]["material"] == "PLA"
    assert by["M3 Hexnut"]["category"] == HARDWARE and by["M3 Hexnut"]["step_file"] == ""
    assert (by["BG-100001-200001 Halter"]["typ"], by["BG-100001-200001 Halter"]["pdm_number"]) == ("BG", "100001")
    assert rows[-1]["category"] == "reference"
    assert dict(res.stl_jobs())[str(out / "planet.stl")] == 3
    # source files untouched (LastWriteTime + size compared)
    assert stamps(P) == mtimes and res.source_changed == [] and not res.warnings


def test_export_reports_changed_source(project, tmp_path):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    planet = next(i for i in bom.items if i.name == "planet")

    def touching_mesher(step, stl):            # simulates something writing the source meanwhile
        Path(P["planet"]).write_bytes(b"SW changed")
        return fake_mesher(step, stl)

    res = SolidWorksClient(sw, mesher=touching_mesher).export(bom, [planet], ExportOptions(str(tmp_path / "o"), (STL,)))
    assert res.source_changed == [P["planet"]] and "Quelldatei während des Exports geändert" in res.warnings[0]


def test_export_skips_part_with_other_active_configuration(project, tmp_path):
    sw, P, _m, _t = project
    sw.docs[os.path.normcase(P["planet"])].configs["Standard"].Name = "Other"
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    planet = next(i for i in bom.items if i.name == "planet")
    res = SolidWorksClient(sw).export(bom, [planet], ExportOptions(str(tmp_path / "o"), (STEP,)))
    assert not res.files[0].ok and "schaltet sie nie um" in res.files[0].notes[0]
    assert not [c for c in sw.calls if c[0] == "SaveAs3"]
    assert not (sw.calls.names() & FORBIDDEN)


def test_full_assembly_step_skipped_for_non_active_configuration(project, tmp_path):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"], "Lang")
    res = SolidWorksClient(sw).export(bom, [], ExportOptions(str(tmp_path / "o"), (STEP,), True))
    assert res.assembly_step == "" and "schaltet sie nie um" in res.warnings[0]
    assert not [c for c in sw.calls if c[0] == "SaveAs3"]


def test_stl_only_export_keeps_no_step(project, tmp_path):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    planet = next(i for i in bom.items if i.name == "planet")
    res = SolidWorksClient(sw, mesher=fake_mesher).export(bom, [planet], ExportOptions(str(tmp_path / "o"), (STL,)))
    assert res.files[0].stl_file == "planet.stl" and res.files[0].step_file == ""
    assert sorted(p.name for p in (tmp_path / "o").iterdir()) == ["planet.stl"]


def test_export_cancel_restores_preferences(project, tmp_path):
    sw, P, _m, _t = project
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    cancel = threading.Event()
    cancel.set()
    res = SolidWorksClient(sw, cancel=cancel).export(bom, bom.items, ExportOptions(str(tmp_path / "o"), (STEP,)))
    assert res.cancelled and sw.int_prefs[PREF_STEP_AP] == 203


# --- vault guard --------------------------------------------------------------------------------
@pytest.mark.parametrize("sub", ["", "Export", "Projekt/Export/x"])
def test_export_into_vault_raises_and_writes_nothing(project, sub):
    sw, P, mtimes, tmp = project
    vault = tmp / "vault"
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    sw.calls.clear()
    before = sorted(str(p) for p in vault.rglob("*"))
    out = vault / sub if sub else vault
    with pytest.raises(ForbiddenOutputError, match="außerhalb des Tresors"):
        jobs.export(bom, bom.items, ExportOptions(str(out), (STEP,)),
                    jobs.Backend(connect=lambda: sw), forbidden_roots=[str(vault).upper()])
    assert sorted(str(p) for p in vault.rglob("*")) == before
    assert not sw.calls                                   # SolidWorks not even contacted
    assert stamps(P) == mtimes


def test_forbidden_roots_from_settings_and_client(project):
    sw, P, _m, tmp = project
    forbidden = tmp / "Fremd"
    settings = Settings(forbidden_output_roots=[str(forbidden)])
    bom = SolidWorksClient(sw).read_bom(P["asm"])
    roots = settings.forbidden_roots(vault_root=str(tmp / "vault"))
    with pytest.raises(ForbiddenOutputError):
        jobs.export(bom, bom.items, ExportOptions(str(forbidden / "a")), jobs.Backend(connect=lambda: sw),
                    forbidden_roots=roots)
    with pytest.raises(ForbiddenOutputError):               # the client checks too
        SolidWorksClient(sw).export(bom, bom.items, ExportOptions(str(forbidden), forbidden_roots=tuple(roots)))
    assert not forbidden.exists() and not [c for c in sw.calls if c[0] == "SaveAs3"]


def test_paths_guard_and_default_out_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    d = default_out_dir(r"C:\PDM\Vault\Projekt\Rev_actuator.SLDASM")
    assert d == str(tmp_path / "home" / "Documents" / "SwSlicerPDM" / "Export" / "Rev_actuator")
    assert default_out_dir("x/A.SLDASM", str(tmp_path / "out")) == str(tmp_path / "out" / "A")
    assert is_inside(r"C:\PDM\Vault\a\b", r"c:\pdm\vault") and is_inside(r"C:\PDM\Vault", "C:/PDM/Vault/")
    assert not is_inside(r"C:\PDM\Vault2\a", r"C:\PDM\Vault")
    ensure_outside(str(tmp_path / "out"), [None, "", str(tmp_path / "vault")])   # no error
    with pytest.raises(ForbiddenOutputError):
        ensure_outside(str(tmp_path / "vault" / "x"), ["", str(tmp_path / "vault")])


# --- names / slicer / mesh ----------------------------------------------------------------------
def test_export_names_disambiguate():
    a = BomItem(path=r"D:\a\gear.SLDPRT", config="A")
    b = BomItem(path=r"D:\a\gear.SLDPRT", config="B")
    c = BomItem(path=r"D:\b\gear.SLDPRT", config="Standard")
    n = export_names([a, b, c])
    assert n[a.key] == "gear__A" and n[b.key] == "gear__B" and n[c.key] == "gear_2"


def test_open_in_slicer_detached(tmp_path):
    exe = tmp_path / "AnycubicSlicerNext.exe"
    exe.write_bytes(b"")
    f = tmp_path / "planet.stl"
    f.write_bytes(b"solid")
    started = []
    slicer.open_in_slicer([str(f)], str(exe), popen=lambda cmd, **kw: started.append((cmd, kw)))
    (cmd, kw), = started
    assert cmd == [str(exe), str(f)] and kw["creationflags"] & getattr(subprocess, "DETACHED_PROCESS", 0x8)
    assert slicer.find_exe(str(exe)) == str(exe)
    with pytest.raises(FileNotFoundError):
        slicer.open_in_slicer([str(tmp_path / "missing.stl")], str(exe), popen=lambda *a, **k: None)
    assert not hasattr(slicer, "arrange_3mf") and not hasattr(jobs, "arranged_3mf")


def test_open_in_slicer_job(tmp_path):
    from swslicer.core.model import ExportedFile, ExportResult

    exe = tmp_path / "s.exe"
    exe.write_bytes(b"")
    (tmp_path / "planet.step").write_text("x")
    res = ExportResult(str(tmp_path), [ExportedFile(BomItem(path="planet.SLDPRT"), step_file="planet.step")])
    started = []
    files = jobs.open_in_slicer(res, STL, jobs.Backend(popen=lambda cmd, **kw: started.append(cmd), slicer_exe=str(exe)))
    assert files == [str(tmp_path / "planet.step")] and started == [[str(exe), *files]]


def test_backend_from_settings():
    b = jobs.Backend.from_settings(Settings(slicer_exe=r"X:\s.exe", mesh_linear_mm=0.05))
    assert b.slicer_exe == r"X:\s.exe" and b.mesher.keywords == {"linear": 0.05, "angular_deg": 5.0}


def test_manifest_reads_legacy_file(tmp_path):
    p = tmp_path / "manifest.csv"
    p.write_text(",".join(f'"{c}"' for c in LEGACY_COLUMNS) + '\n"a.SLDPRT","","1","print","a.step","",""\n',
                 encoding="utf-8-sig")
    row, = read_manifest(str(p))
    assert row["quantity"] == "1" and row["typ"] == "" and row["material"] == ""


def test_step_to_stl_with_occ(tmp_path):
    occ = pytest.importorskip("OCC.Core.BRepPrimAPI")
    from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from swslicer.core.mesh import step_to_stl

    step = tmp_path / "box.step"
    w = STEPControl_Writer()
    w.Transfer(occ.BRepPrimAPI_MakeBox(10.0, 20.0, 5.0).Shape(), STEPControl_AsIs)
    w.Write(str(step))
    stl = step_to_stl(str(step), str(tmp_path / "box.stl"))
    data = Path(stl).read_bytes()
    n = int.from_bytes(data[80:84], "little")         # binary STL: 80-byte header + count
    assert n == 12 and len(data) == 84 + 50 * n       # a box = 12 triangles
