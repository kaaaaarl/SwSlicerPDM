"""Editing actions (``core/sw_edit.py``) against a fake SolidWorks: open / show, add a
configuration, replace a component in the ACTIVE configuration only.

The fakes record every API call; the tests assert that nothing is ever saved, closed, deleted,
replaced in all configurations, rebuilt or checked out.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from swslicer.core import sw_edit
from swslicer.core.sw_edit import (
    SW_MATE_ALIGN_ANTI_ALIGNED,
    SW_MATE_COINCIDENT,
    SW_MATE_CONCENTRIC,
    SW_MATE_DISTANCE,
    SW_SPECIFY_CONFIGURATION,
    EditError,
    add_configuration,
    open_in_solidworks,
    replace_component,
    show_component,
)

FORBIDDEN_PREFIXES = ("Save", "Close", "Quit", "ReplaceComponent", "Delete", "EditDelete",
                      "CheckOut", "CheckIn", "UnlockFile", "LockFile", "EditRebuild", "ForceRebuild",
                      "Rebuild")


def forbidden(calls) -> list[str]:
    return sorted({c[0] for c in calls if c[0].startswith(FORBIDDEN_PREFIXES)})


# --- fake SolidWorks ----------------------------------------------------------------------------
class Rec:
    """Unknown API calls are recorded and return None (so a forbidden call is never hidden)."""

    calls: list

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def rec(*a):
            self.calls.append((name, type(self).__name__) + a)
        return rec


class Ref:
    def __init__(self, value=0):
        self.value = value


class Xform:
    def __init__(self, x=0.0, y=0.0, z=0.0, rot=(1, 0, 0, 0, 1, 0, 0, 0, 1)):
        self.ArrayData = tuple(float(v) for v in rot) + (x, y, z, 1.0, 0.0, 0.0, 0.0)


# geometry (plain classes: missing methods raise AttributeError like a COM object)
class Surface:
    def __init__(self, kind, params):
        self.kind = kind
        attr = {"plane": "PlaneParams", "cylinder": "CylinderParams", "cone": "ConeParams",
                "sphere": "SphereParams"}[kind]
        setattr(self, attr, tuple(params))

    def IsPlane(self):
        return self.kind == "plane"

    def IsCylinder(self):
        return self.kind == "cylinder"

    def IsCone(self):
        return self.kind == "cone"

    def IsSphere(self):
        return self.kind == "sphere"


class Face:
    def __init__(self, owner, label, kind, params, sense=True, area=1e-4):
        self.owner, self.label, self.surf, self.sense, self.area = owner, label, Surface(kind, params), sense, area

    def GetSurface(self):
        return self.surf

    def FaceInFaceSense(self):
        return self.sense

    def GetArea(self):
        return self.area

    def Select4(self, append, sd):
        self.owner.asm.select(self, append)
        return True

    def __repr__(self):
        return f"Face({self.owner.Name2}:{self.label})"


class RefFeature:
    def __init__(self, owner, name, typ="RefPlane"):
        self.owner, self.Name, self.typ = owner, name, typ

    def GetTypeName2(self):
        return self.typ

    def Select2(self, append, mark):
        self.owner.asm.select(self, append)
        return True

    def __repr__(self):
        return f"Ref({self.owner.Name2 if isinstance(self.owner, Comp) else 'asm'}:{self.Name})"


class Body:
    def __init__(self, faces):
        self.faces = faces

    def GetFaces(self):
        return tuple(self.faces)

    def GetEdges(self):
        return None

    def GetVertices(self):
        return None


def part_geometry(owner, hole_r=0.003, bottom=(0.0,), with_hole=True):
    """A 40 x 20 x 10 mm block: bottom face(s) normal -Z, top face +Z, hole along Z at x=20 mm."""
    faces = [Face(owner, f"bottom{i}", "plane", (0, 0, 1, 0, 0, z), sense=False) for i, z in enumerate(bottom)]
    faces.append(Face(owner, "top", "plane", (0, 0, 1, 0, 0, 0.01)))
    faces.append(Face(owner, "side", "plane", (1, 0, 0, 0.04, 0, 0)))
    if with_hole:
        faces.append(Face(owner, "hole", "cylinder", (0.02, 0, 0, 0, 0, 1, hole_r), sense=False))
    refs = {n: RefFeature(owner, n) for n in ("Ebene vorne", "Ebene oben", "Ebene rechts")}
    return [Body(faces)], refs


class Comp(Rec):
    def __init__(self, asm, name, path, config="Standard", xform=None, geometry=None, fixed=False):
        self.asm, self.calls, self.Name2, self.path = asm, asm.calls, name, path
        self.ReferencedConfiguration = config
        self.Transform2 = xform or Xform()
        self.supp = {c: False for c in asm.configs}
        self.fixed = fixed
        self.bodies, self.refs = (geometry or part_geometry)(self)

    def face(self, label):
        return next(f for b in self.bodies for f in b.faces if f.label == label)

    def GetPathName(self):
        return self.path

    def IsSuppressed(self):
        return self.supp[self.asm.active]

    def GetSuppression2(self):
        return 0 if self.IsSuppressed() else 2

    def SetSuppression2(self, state):
        self.calls.append(("SetSuppression2", self.Name2, state))
        self.supp[self.asm.active] = state == 0
        return 1

    def IsFixed(self):
        return self.fixed

    def IsEnvelope(self):
        return False

    def IsPatternInstance(self):
        return False

    def GetBodies3(self, _t, _info):
        return tuple(self.bodies)

    def FeatureByName(self, name):
        return self.refs.get(name)

    def GetMates(self):
        return None


class CompView:
    """A component as seen through ``GetConfigurationByName(c).GetRootComponent3``."""

    def __init__(self, comp, cfg):
        self.comp, self.cfg, self.Name2 = comp, cfg, comp.Name2

    def IsSuppressed(self):
        return self.comp.supp[self.cfg]


class Root:
    def __init__(self, children):
        self.children = children

    def GetChildren(self):
        return tuple(self.children) or None


class Cfg(Rec):
    def __init__(self, asm, name):
        self.asm, self.calls, self.Name = asm, asm.calls, name
        self.Description, self.Comment = f"desc {name}", ""
        self.SuppressNewFeatures, self.SuppressNewComponentModels = True, False
        self.HideNewComponentModels, self.ChildComponentDisplayInBOM, self.BOMPartNoSource = False, 1, 1

    def GetRootComponent3(self, _resolve):
        return Root([CompView(c, self.Name) for c in self.asm.comps])


class CfgMgr(Rec):
    def __init__(self, asm):
        self.asm, self.calls = asm, asm.calls

    def AddConfiguration2(self, name, comment, alt, opts, parent, desc, rebuild):
        self.calls.append(("AddConfiguration2", name, comment, alt, opts, parent, desc, rebuild))
        cfg = Cfg(self.asm, name)
        cfg.Comment, cfg.Description = comment, desc
        self.asm.configs[name] = cfg
        for c in self.asm.comps:            # new configuration = copy of the active state
            c.supp[name] = c.supp[self.asm.active]
        if self.asm.activate_new_config:
            self.asm.active = name
        return cfg


class Ext(Rec):
    def __init__(self, asm):
        self.asm, self.calls = asm, asm.calls

    def SelectByID2(self, name, typ, x, y, z, append, mark, callout, opt):
        self.calls.append(("SelectByID2", name, typ, append, mark))
        if typ == "COMPONENT":
            inst, _, doc = name.partition("@")
            comp = next((c for c in self.asm.comps if c.Name2 == inst), None)
            if comp is None or doc != Path(self.asm.path).stem:
                return False
            self.asm.select(comp, append)
            return True
        return False


class SelMgr(Rec):
    def __init__(self, asm):
        self.asm, self.calls = asm, asm.calls

    def CreateSelectData(self):
        class SD:
            Mark = 0
        return SD()


class Mate:
    def __init__(self, typ, entities, align=0, flipped=False):
        self.Type, self.Alignment, self.Flipped = typ, align, flipped
        self.MinimumVariation = self.MaximumVariation = 0.0
        self.entities = entities

    def GetMateEntityCount(self):
        return len(self.entities)

    def MateEntity(self, i):
        comp, ref = self.entities[i]

        class ME:
            ReferenceComponent = comp
            Reference = ref
        return ME()


class Dim:
    def __init__(self, value):
        self.SystemValue = value


class DispDim:
    def __init__(self, value):
        self.value = value

    def GetDimension2(self, _i):
        return Dim(self.value)


class Feature:
    def __init__(self, name, typ, specific=None, subs=(), value=None, suppressed=False):
        self.Name, self.typ, self.specific, self.subs = name, typ, specific, list(subs)
        self.next = self.next_sub = None
        self.value, self.suppressed = value, suppressed
        for a, b in zip(self.subs, self.subs[1:]):
            a.next_sub = b

    def GetTypeName2(self):
        return self.typ

    def GetSpecificFeature2(self):
        return self.specific

    def GetNextFeature(self):
        return self.next

    def GetFirstSubFeature(self):
        return self.subs[0] if self.subs else None

    def GetNextSubFeature(self):
        return self.next_sub

    def IsSuppressed(self):
        return self.suppressed

    def GetFirstDisplayDimension(self):
        return DispDim(self.value) if self.value is not None else None


class Asm(Rec):
    def __init__(self, sw, path, configs=("Standard", "Variante"), visible=True, readonly=False):
        self.sw, self.calls, self.path = sw, sw.calls, path
        self.asm = self
        self.configs = {}
        self.configs.update({c: Cfg(self, c) for c in configs})
        self.active = configs[0]
        self.Visible, self.readonly = visible, readonly
        self.comps: list[Comp] = []
        self.mate_feats: list[Feature] = []
        self.selection: list = []
        self.created_mates: list[dict] = []
        self.ConfigurationManager = CfgMgr(self)
        self.Extension = Ext(self)
        self.SelectionManager = SelMgr(self)
        self.activate_new_config = True
        self.planes = {n: RefFeature(self, n) for n in ("Ebene vorne", "Ebene oben")}
        self.mate_error = 1

    # documents
    def GetPathName(self):
        return self.path

    def GetTitle(self):
        return Path(self.path).name

    def GetType(self):
        return 2

    def IsOpenedReadOnly(self):
        return self.readonly

    def GetActiveConfiguration(self):
        return self.configs[self.active]

    def GetConfigurationNames(self):
        return tuple(self.configs)

    def GetConfigurationByName(self, name):
        return self.configs.get(name)

    def ShowConfiguration2(self, name):
        self.calls.append(("ShowConfiguration2", name))
        self.active = name
        return True

    # components
    def add_comp(self, name, path, **kw) -> Comp:
        c = Comp(self, name, path, **kw)
        self.comps.append(c)
        return c

    def GetComponentByName(self, name):
        return next((c for c in self.comps if c.Name2 == name), None)

    def GetComponents(self, _top):
        return tuple(self.comps)

    def AddComponent5(self, path, opt, newcfg, use, cfg, x, y, z):
        self.calls.append(("AddComponent5", path, opt, cfg, x, y, z))
        stem = Path(path).stem
        n = 1 + sum(1 for c in self.comps if Path(c.path).stem == stem)
        geo = self.sw.library.get(os.path.normcase(path))
        return self.add_comp(f"{stem}-{n}", path, config=cfg or "Standard", xform=Xform(x, y, z), geometry=geo)

    # selection / mates
    def select(self, obj, append):
        if not append:
            self.selection.clear()
        self.selection.append(obj)

    def ClearSelection2(self, _all):
        self.selection.clear()

    def AddMate5(self, typ, align, flip, dist, dhi, dlo, gn, gd, ang, ahi, alo, pos, lock, width, err):
        self.calls.append(("AddMate5", typ, align, flip, dist, ang))
        self.created_mates.append({"type": typ, "align": align, "flip": flip, "dist": dist,
                                   "angle": ang, "entities": list(self.selection)})
        err.value = self.mate_error
        return object() if self.mate_error in (1, 5) else None

    def CompConfigProperties5(self, supp, solving, vis, fd, opt, names, excl):
        names = tuple(getattr(names, "value", names))       # pywin32 VARIANT or list
        self.calls.append(("CompConfigProperties5", supp, opt, names))
        for comp in [o for o in self.selection if isinstance(o, Comp)]:
            if opt == SW_SPECIFY_CONFIGURATION:
                for n in names:
                    comp.supp[n] = supp == 0
        return True

    def FixComponent(self):
        self.calls.append(("FixComponent",))
        for comp in [o for o in self.selection if isinstance(o, Comp)]:
            comp.fixed = True

    def ViewZoomToSelection(self):
        self.calls.append(("ViewZoomToSelection", tuple(self.selection)))

    def FirstFeature(self):
        group = Feature("Verknüpfungen", "MateGroup", subs=self.mate_feats)
        origin = Feature("Ursprung", "OriginProfileFeature")
        origin.next = group
        return origin

    def add_mate(self, name, typ, entities, value=None, align=0, suppressed=False, folder=None):
        f = Feature(name, "Mate", Mate(typ, entities, align), value=value, suppressed=suppressed)
        if folder is not None:
            folder.subs.append(f)
            for a, b in zip(folder.subs, folder.subs[1:]):
                a.next_sub = b
        else:
            if self.mate_feats:
                self.mate_feats[-1].next_sub = f
            self.mate_feats.append(f)
        return f


class Sw(Rec):
    def __init__(self):
        self.calls = []
        self.docs: dict[str, Asm] = {}
        self.library: dict = {}
        self.Visible = False
        self.FrameState = 1
        self.active = None
        self.open_error = 0

    def GetOpenDocumentByName(self, path):
        return self.docs.get(os.path.normcase(path))

    def GetDocuments(self):
        return tuple(self.docs.values()) or None

    def ActivateDoc3(self, name, use_prefs, option, err):
        self.calls.append(("ActivateDoc3", name, option))
        doc = self.docs.get(os.path.normcase(name))
        self.active = doc
        return doc

    def OpenDoc6(self, path, typ, opts, cfg, err, warn):
        self.calls.append(("OpenDoc6", path, typ, opts, cfg))
        if self.open_error:
            err.value = self.open_error
            return None
        doc = Asm(self, path)
        self.docs[os.path.normcase(path)] = doc
        return doc

    def GetDocumentVisible(self, _t):
        return True

    def DocumentVisible(self, visible, t):
        self.calls.append(("DocumentVisible", visible, t))

    def Frame(self):
        return None


# --- scene --------------------------------------------------------------------------------------
@pytest.fixture
def scene(tmp_path: Path):
    """Assembly 'Baugruppe' open in SolidWorks with base-1 and bracket_A-1 (+ 4 mates)."""
    asm_path = tmp_path / "Baugruppe.SLDASM"
    old_path = tmp_path / "bracket_A.SLDPRT"
    new_path = tmp_path / "bracket_B.SLDPRT"
    base_path = tmp_path / "base.SLDPRT"
    for p in (asm_path, old_path, new_path, base_path):
        p.write_text("x", encoding="utf-8")
    sw = Sw()
    asm = Asm(sw, str(asm_path))
    sw.docs[os.path.normcase(str(asm_path))] = asm
    # the new part: same block, the hole is 0.2 mm larger (a "detail")
    sw.library[os.path.normcase(str(new_path))] = lambda owner: part_geometry(owner, hole_r=0.0032)
    base = asm.add_comp("base-1", str(base_path))
    old = asm.add_comp("bracket_A-1", str(old_path), xform=Xform(0.1, 0.05, 0.02))
    asm.add_mate("Deckungsgleich1", SW_MATE_COINCIDENT,
                 [(old, old.face("bottom0")), (base, base.face("top"))], align=SW_MATE_ALIGN_ANTI_ALIGNED)
    asm.add_mate("Konzentrisch1", SW_MATE_CONCENTRIC, [(base, base.face("hole")), (old, old.face("hole"))])
    asm.add_mate("Deckungsgleich2", SW_MATE_COINCIDENT, [(old, old.refs["Ebene vorne"]), (None, asm.planes["Ebene vorne"])])
    asm.add_mate("Abstand1", SW_MATE_DISTANCE, [(old, old.face("side")), (base, base.face("side"))], value=0.005)
    asm.add_mate("Unbeteiligt", SW_MATE_COINCIDENT, [(base, base.face("bottom0")), (None, asm.planes["Ebene oben"])])
    return {"sw": sw, "asm": asm, "asm_path": str(asm_path), "old": old, "base": base,
            "new_path": str(new_path), "old_path": str(old_path)}


# --- finding the assembly -----------------------------------------------------------------------
def test_not_open_raises(scene, tmp_path):
    other = tmp_path / "Andere.SLDASM"
    other.write_text("x")
    with pytest.raises(EditError, match="nicht geöffnet"):
        replace_component(scene["sw"], str(other), ["bracket_A-1"], scene["new_path"])
    with pytest.raises(EditError, match="nicht geöffnet"):
        add_configuration(scene["sw"], str(other), "Neu")


def test_hidden_document_of_the_exporter_does_not_count(scene):
    scene["asm"].Visible = False
    with pytest.raises(EditError, match="nicht geöffnet"):
        add_configuration(scene["sw"], scene["asm_path"], "Neu")


def test_read_only_raises(scene):
    scene["asm"].readonly = True
    with pytest.raises(EditError, match="schreibgeschützt"):
        replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    with pytest.raises(EditError, match="auschecken"):
        add_configuration(scene["sw"], scene["asm_path"], "Neu")
    assert not any(c[0] in ("AddComponent5", "AddConfiguration2") for c in scene["sw"].calls)


# --- add configuration --------------------------------------------------------------------------
def test_add_configuration(scene):
    sw, asm = scene["sw"], scene["asm"]
    asm.comps[0].supp["Standard"] = True
    asm.configs["Standard"].SuppressNewComponentModels = True
    log: list[str] = []
    assert add_configuration(sw, scene["asm_path"], "  Kunde B ", log=log.append) == "Kunde B"
    call = next(c for c in sw.calls if c[0] == "AddConfiguration2")
    assert call[1] == "Kunde B" and call[-1] is False            # rebuild=False
    assert "Standard" in call[2] and call[6] == "desc Standard"
    cfg = asm.configs["Kunde B"]
    assert cfg.SuppressNewComponentModels is True                 # copied from the active one
    assert asm.active == "Kunde B"
    assert asm.comps[0].supp["Kunde B"] is True                   # state of the active configuration
    assert forbidden(sw.calls) == []
    assert not any(c[0] == "ShowConfiguration2" for c in sw.calls)


def test_add_configuration_activates_when_solidworks_did_not(scene):
    scene["asm"].activate_new_config = False
    add_configuration(scene["sw"], scene["asm_path"], "Neu")
    assert scene["asm"].active == "Neu"
    assert ("ShowConfiguration2", "Neu") in scene["sw"].calls


@pytest.mark.parametrize("name, msg", [("", "Namen"), ("   ", "Namen"), ("variante", "bereits"),
                                       ("Standard", "bereits"), ("a@b", "@")])
def test_add_configuration_rejects(scene, name, msg):
    with pytest.raises(EditError, match=msg):
        add_configuration(scene["sw"], scene["asm_path"], name)
    assert not any(c[0] == "AddConfiguration2" for c in scene["sw"].calls)


# --- replace ------------------------------------------------------------------------------------
def entity_labels(mate):
    return [repr(e) for e in mate["entities"]]


def test_replace_transfers_mates_in_active_configuration_only(scene):
    sw, asm, old, base = scene["sw"], scene["asm"], scene["old"], scene["base"]
    log: list[str] = []
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1"], scene["new_path"], log=log.append)
    assert res.ok, res.problems
    assert res.inserted == ["bracket_B-1"]
    assert (res.mates_total, res.mates_transferred) == (4, 4)
    new = asm.GetComponentByName("bracket_B-1")
    # same transform
    assert new.Transform2.ArrayData == old.Transform2.ArrayData
    add = next(c for c in sw.calls if c[0] == "AddComponent5")
    assert add[2] == 0 and add[4:] == (0.1, 0.05, 0.02)
    # mates: mapped by geometry (the larger hole still concentric) and by reference plane name
    by_type = [(m["type"], entity_labels(m)) for m in asm.created_mates]
    assert by_type == [
        (SW_MATE_COINCIDENT, ["Face(bracket_B-1:bottom0)", "Face(base-1:top)"]),
        (SW_MATE_CONCENTRIC, ["Face(base-1:hole)", "Face(bracket_B-1:hole)"]),
        (SW_MATE_COINCIDENT, ["Ref(bracket_B-1:Ebene vorne)", "Ref(asm:Ebene vorne)"]),
        (SW_MATE_DISTANCE, ["Face(bracket_B-1:side)", "Face(base-1:side)"]),
    ]
    assert asm.created_mates[0]["align"] == SW_MATE_ALIGN_ANTI_ALIGNED
    assert asm.created_mates[3]["dist"] == pytest.approx(0.005)
    # configuration scope
    assert old.supp == {"Standard": True, "Variante": False}
    assert new.supp == {"Standard": False, "Variante": True}
    # the other configuration is shown briefly and the active one restored (CompConfigProperties5
    # reported success but changed nothing on a real SolidWorks 2026)
    shows = [c[1] for c in sw.calls if c[0] == "ShowConfiguration2"]
    assert shows == ["Variante", "Standard"]
    assert not any(c[0].startswith("CompConfigProperties") for c in sw.calls)
    assert base.supp == {"Standard": False, "Variante": False}
    assert forbidden(sw.calls) == []
    assert "Nichts gespeichert" in log[-1]


def test_replace_three_configurations(scene):
    asm = scene["asm"]
    for name in ("Kunde B", "Kunde C"):
        asm.configs[name] = Cfg(asm, name)
        for c in asm.comps:
            c.supp[name] = False
    asm.active = "Kunde B"
    res = replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert res.ok, res.problems
    new = asm.GetComponentByName("bracket_B-1")
    assert scene["old"].supp == {"Standard": False, "Variante": False, "Kunde B": True, "Kunde C": False}
    assert new.supp == {"Standard": True, "Variante": True, "Kunde B": False, "Kunde C": True}


def test_ambiguous_face_is_a_problem(scene):
    sw, asm = scene["sw"], scene["asm"]
    # two bottom faces 0.03 mm above / below the old one: both within tolerance, different planes
    sw.library[os.path.normcase(scene["new_path"])] = lambda o: part_geometry(o, bottom=(0.00003, -0.00003))
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert not res.ok
    assert res.inserted == ["bracket_B-1"]
    assert (res.mates_total, res.mates_transferred) == (4, 3)
    assert any("Deckungsgleich1" in p and "nicht eindeutig" in p for p in res.problems)
    new = asm.GetComponentByName("bracket_B-1")
    assert new.Transform2.ArrayData == scene["old"].Transform2.ArrayData   # left in place
    assert scene["old"].supp == {"Standard": True, "Variante": False}       # still active-config only
    assert new.supp == {"Standard": False, "Variante": True}
    assert asm.selection == [new]                                         # highlighted for the user
    assert sw.Visible is True
    assert forbidden(sw.calls) == []


def test_coplanar_faces_are_equivalent_not_ambiguous(scene):
    sw = scene["sw"]
    sw.library[os.path.normcase(scene["new_path"])] = lambda o: part_geometry(o, bottom=(0.0, 0.0))
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert res.ok, res.problems


def test_missing_face_is_a_problem(scene):
    sw = scene["sw"]
    sw.library[os.path.normcase(scene["new_path"])] = lambda o: part_geometry(o, with_hole=False)
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert not res.ok
    assert res.mates_transferred == 3
    assert res.problems == ["Verknüpfung 'Konzentrisch1' (Konzentrisch): passende Fläche am neuen Teil "
                            "nicht gefunden."]
    assert forbidden(sw.calls) == []


def test_moved_face_beyond_tolerance_is_missing(scene):
    sw = scene["sw"]
    sw.library[os.path.normcase(scene["new_path"])] = lambda o: part_geometry(o, bottom=(0.0005,))
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert any("Deckungsgleich1" in p and "nicht gefunden" in p for p in res.problems)


def test_missing_reference_plane_and_unsupported_type(scene):
    sw, asm, old, base = scene["sw"], scene["asm"], scene["old"], scene["base"]

    def geo(o):
        bodies, refs = part_geometry(o)
        refs.pop("Ebene vorne")
        return bodies, refs
    sw.library[os.path.normcase(scene["new_path"])] = geo
    asm.add_mate("Sperren1", 16, [(old, old.face("top")), (base, base.face("top"))])
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert res.mates_total == 5 and res.mates_transferred == 3
    assert "Verknüpfung 'Deckungsgleich2': Referenz 'Ebene vorne' fehlt am neuen Teil." in res.problems
    assert any("Sperren1" in p and "von Hand" in p for p in res.problems)


def test_suppressed_mates_are_ignored_and_folders_walked(scene):
    asm, old, base = scene["asm"], scene["old"], scene["base"]
    asm.mate_feats[1].suppressed = True                 # Konzentrisch1 not active here
    folder = Feature("Ordner1", "FtrFolder")
    asm.mate_feats[-1].next_sub = folder
    asm.mate_feats.append(folder)
    asm.add_mate("Parallel9", 3, [(old, old.face("top")), (base, base.face("top"))], folder=folder)
    res = replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert res.ok, res.problems
    assert (res.mates_total, res.mates_transferred) == (4, 4)


def test_add_mate_error_is_reported(scene):
    scene["asm"].mate_error = 5                          # created, but over-defined
    res = replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert not res.ok and res.mates_transferred == 0
    assert all("überbestimmt" in p for p in res.problems)


def test_replace_two_mated_components(scene):
    """Both sides of a mate replaced: the mate goes between the two new components."""
    sw, asm, old = scene["sw"], scene["asm"], scene["old"]
    other = asm.add_comp("bracket_A-2", scene["old_path"], xform=Xform(0.1, 0.05, 0.03))
    asm.add_mate("Deckungsgleich9", SW_MATE_COINCIDENT, [(old, old.face("top")), (other, other.face("bottom0"))])
    res = replace_component(sw, scene["asm_path"], ["bracket_A-1", "bracket_A-2"], scene["new_path"])
    assert res.ok, res.problems
    assert res.inserted == ["bracket_B-1", "bracket_B-2"]
    assert res.mates_total == 5
    last = asm.created_mates[-1]
    assert entity_labels(last) == ["Face(bracket_B-1:top)", "Face(bracket_B-2:bottom0)"]


def test_fixed_component_stays_fixed(scene):
    scene["old"].fixed = True
    res = replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert res.ok
    assert scene["asm"].GetComponentByName("bracket_B-1").fixed is True


@pytest.mark.parametrize("names, msg", [
    (["sub-1/teil-1"], "Unterbaugruppe 'sub-1'"),
    (["gibtsnicht-1"], "nicht gefunden"),
    ([], "Keine Komponente"),
])
def test_replace_rejects_before_changing_anything(scene, names, msg):
    with pytest.raises(EditError, match=msg):
        replace_component(scene["sw"], scene["asm_path"], names, scene["new_path"])
    assert not any(c[0] in ("AddComponent5", "SetSuppression2", "AddMate5") for c in scene["sw"].calls)


def test_replace_rejects_bad_new_file(scene, tmp_path):
    with pytest.raises(EditError, match="nicht gefunden"):
        replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], str(tmp_path / "fehlt.SLDPRT"))
    with pytest.raises(EditError, match="nur ein Teil"):
        replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["asm_path"])
    with pytest.raises(EditError, match="bereits"):
        replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["old_path"])
    scene["old"].supp["Standard"] = True
    with pytest.raises(EditError, match="unterdrückt"):
        replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])


def test_crash_midway_is_reported_not_raised(scene, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("COM tot")
    monkeypatch.setattr(sw_edit, "_transfer_mate", boom)
    res = replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert not res.ok
    assert res.inserted == ["bracket_B-1"]
    assert any("COM tot" in p for p in res.problems)
    assert any("eingefügt: bracket_B-1" in p and "Nichts gespeichert" in p for p in res.problems)
    assert forbidden(scene["sw"].calls) == []


# --- geometry matching unit tests ----------------------------------------------------------------
def test_best_match_concentric_ignores_radius_but_tangent_does_not():
    G = sw_edit._Geo
    old = G("cylinder", point=(0, 0, 0), dir=(0, 0, 1), radius=0.003)
    cands = [G("cylinder", point=(0, 0, 0.5), dir=(0, 0, -1), radius=0.004)]
    assert sw_edit._best_match(old, cands, SW_MATE_CONCENTRIC)[0] is cands[0]
    assert sw_edit._best_match(old, cands, 4)[1] == "missing"


# --- open / show --------------------------------------------------------------------------------
def test_open_already_open_activates_only(scene):
    sw = scene["sw"]
    open_in_solidworks(sw, scene["asm_path"])
    assert not any(c[0] == "OpenDoc6" for c in sw.calls)
    assert sw.active is scene["asm"]
    assert sw.Visible is True and sw.FrameState == sw_edit.SW_WINDOW_MAXIMIZED


def test_open_not_open_opens_writable_and_visible(scene, tmp_path):
    sw = scene["sw"]
    p = tmp_path / "Zweite.SLDASM"
    p.write_text("x")
    open_in_solidworks(sw, str(p), "Variante")
    op = next(c for c in sw.calls if c[0] == "OpenDoc6")
    assert op[2:] == (2, sw_edit.SW_OPEN_SILENT, "Variante")          # not read-only
    assert not any(c[0] == "DocumentVisible" for c in sw.calls)
    assert sw.active is sw.docs[os.path.normcase(str(p))]
    assert sw.Visible is True


def test_open_errors(scene, tmp_path):
    sw = scene["sw"]
    with pytest.raises(EditError, match="nicht gefunden"):
        open_in_solidworks(sw, str(tmp_path / "fehlt.SLDPRT"))
    p = tmp_path / "kaputt.SLDPRT"
    p.write_text("x")
    sw.open_error = 8192
    with pytest.raises(EditError, match="neueren SolidWorks"):
        open_in_solidworks(sw, str(p))
    scene["asm"].Visible = False
    with pytest.raises(EditError, match="Export"):
        open_in_solidworks(sw, scene["asm_path"])


def test_show_component(scene):
    sw, asm = scene["sw"], scene["asm"]
    show_component(sw, scene["asm_path"], "bracket_A-1")
    sel = next(c for c in sw.calls if c[0] == "SelectByID2")
    assert sel[1:3] == ("bracket_A-1@Baugruppe", "COMPONENT")
    assert asm.selection == [scene["old"]]
    assert any(c[0] == "ViewZoomToSelection" for c in sw.calls)
    assert sw.active is asm and sw.Visible is True
    with pytest.raises(EditError, match="nicht gefunden"):
        show_component(sw, scene["asm_path"], "gibtsnicht-1")
    assert forbidden(sw.calls) == []


def test_select_by_id_name_nested(scene):
    name = sw_edit._select_by_id_name(scene["asm"], scene["sw"], "sub-1/teil-2")
    assert name == "sub-1@Baugruppe/teil-2@sub"


def test_symmetric_mate_is_transferred(scene):
    """Symmetric mates (type 8): entity 0 is the symmetry plane, 1 + 2 the symmetric faces
    (order as SolidWorks 2026 reports it for Rev_actuator's planets)."""
    asm, old = scene["asm"], scene["old"]
    asm.add_mate("Symmetrisch2", 8, [(None, asm.planes["Ebene oben"]),
                                     (old, old.face("top")), (old, old.face("bottom0"))])
    res = replace_component(scene["sw"], scene["asm_path"], ["bracket_A-1"], scene["new_path"])
    assert res.ok, res.problems
    assert (res.mates_total, res.mates_transferred) == (5, 5)
    sym = [m for m in asm.created_mates if m["type"] == 8]
    assert len(sym) == 1 and len(sym[0]["entities"]) == 3
    assert forbidden(scene["sw"].calls) == []
