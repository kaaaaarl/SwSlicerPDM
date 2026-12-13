"""The two EDITING actions on the assembly that is OPEN in SolidWorks (explicitly approved by the
user), plus "open in SolidWorks" / "show component".

Everything else in the tool is read-only. Guarantees of this module (tested in
``tests/test_sw_edit.py``, explained in ``docs/SW_EDIT.md``):

- never save (no ``Save*`` / ``SaveAs*``), never close a document (``CloseDoc`` / ``QuitDoc`` /
  ``CloseAllDocuments``), no PDM call (never check out / in): the user reviews and saves himself;
- the assembly must already be open *visibly* and *writable* in SolidWorks (a hidden read-only
  document opened by the exporter does not count) - otherwise :class:`EditError`;
- :func:`replace_component` changes only the ACTIVE configuration: the old component is suppressed
  in the active configuration only, the new one is suppressed in every other configuration; it
  never deletes a component and never uses ``ReplaceComponents*`` (that acts on all
  configurations);
- no rebuild-and-save: no ``EditRebuild3`` / ``ForceRebuild3`` at all (the mate solver of
  ``AddMate5`` works without one).

API notes: late binding through :mod:`swslicer.core.com` (``call`` for methods, plain attributes
for properties). Enum values marked ``# check`` are from memory and should be verified on the
workstation (see the list in ``docs/SW_EDIT.md``).
"""

from __future__ import annotations

import math
import os
import types
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from swslicer.core import com as _com
from swslicer.core.com import as_list, byref_int, byref_variant, call, null_dispatch, out_values

# --- swconst values ------------------------------------------------------------------------------
# swDocumentTypes_e
SW_DOC_PART = 1
SW_DOC_ASSEMBLY = 2
# swOpenDocOptions_e
SW_OPEN_SILENT = 1                      # (ReadOnly = 2 is deliberately NOT used here)
# swRebuildOnActivation_e (ActivateDoc3)
SW_DONT_REBUILD_ACTIVE_DOC = 1          # swUserDecision = 0, swRebuildActiveDoc = 2
# swComponentSuppressionState_e
SW_COMPONENT_SUPPRESSED = 0
SW_COMPONENT_LIGHTWEIGHT = 1
SW_COMPONENT_FULLY_RESOLVED = 2
SW_COMPONENT_FULLY_LIGHTWEIGHT = 4
# swAddComponentConfigOptions_e (AddComponent5)
SW_ADD_COMP_CURRENT_SELECTED_CONFIG = 0
# swInConfigurationOpts_e (CompConfigProperties5)
SW_THIS_CONFIGURATION = 1
SW_ALL_CONFIGURATIONS = 2
SW_SPECIFY_CONFIGURATION = 3
# swComponentSolvingOption_e
SW_COMPONENT_RIGID = 0
# swBodyType_e
SW_SOLID_BODY = 0
# swMateType_e
SW_MATE_COINCIDENT = 0
SW_MATE_CONCENTRIC = 1
SW_MATE_PERPENDICULAR = 2
SW_MATE_PARALLEL = 3
SW_MATE_TANGENT = 4
SW_MATE_DISTANCE = 5
SW_MATE_ANGLE = 6
SW_MATE_SYMMETRIC = 8                   # entity 0 = symmetry plane, 1 + 2 = the symmetric entities (SW 2026)
# (further types are not transferred: 8 symmetric, 9 cam, 10 gear, 11 width, 15 path,
#  16 lock, 17 screw, 20 coordinate, 21 slot, 22 hinge ... - numbers only used for messages) # check
# swMateAlign_e
SW_MATE_ALIGN_ALIGNED = 0
SW_MATE_ALIGN_ANTI_ALIGNED = 1
SW_MATE_ALIGN_CLOSEST = 2
# swMateWidthOptions_e
SW_MATE_WIDTH_CENTERED = 0              # check
# swAddMateError_e (out parameter of AddMate5)                                              # check
SW_ADD_MATE_ERRORS = {
    0: "unbekannter Fehler",
    1: "",                                 # swAddMateError_NoError
    2: "falscher Verknüpfungstyp",
    3: "falsche Ausrichtung",
    4: "falsche Auswahl",
    5: "Baugruppe überbestimmt",
    6: "falsches Übersetzungsverhältnis",
}
SW_ADD_MATE_NO_ERROR = 1
# swWindowState_e (ISldWorks.FrameState)                                                    # check
SW_WINDOW_MINIMIZED = 1
SW_WINDOW_MAXIMIZED = 2
# swFileLoadError_e (OpenDoc6 errors, bit flags)                                            # check
SW_OPEN_ERRORS = {
    1: "allgemeiner Fehler",
    2: "Datei nicht gefunden",
    1024: "ungültiger Dateityp",
    8192: "Datei aus einer neueren SolidWorks-Version",
    65536: "eine Datei mit demselben Namen ist bereits geöffnet",
}

MATE_NAMES = {
    SW_MATE_COINCIDENT: "Deckungsgleich",
    SW_MATE_CONCENTRIC: "Konzentrisch",
    SW_MATE_PERPENDICULAR: "Senkrecht",
    SW_MATE_PARALLEL: "Parallel",
    SW_MATE_TANGENT: "Tangential",
    SW_MATE_DISTANCE: "Abstand",
    SW_MATE_ANGLE: "Winkel",
    SW_MATE_SYMMETRIC: "Symmetrisch",
}
#: Selection marks per mate entity (in IMate2.MateEntity order) for AddMate; symmetric mates need
#: the symmetry plane marked differently from the two symmetric entities. Tried in this order.
MARK_SCHEMES: dict[int, list[tuple[int, ...]]] = {SW_MATE_SYMMETRIC: [(2, 1, 1), (4, 1, 1)]}
SUPPORTED_MATES = set(MATE_NAMES)

MATE_GROUP = "MateGroup"           # IFeature.GetTypeName2 of the "Mates" folder of an assembly
FOLDER_TYPE = "FtrFolder"
MAX_FEATURES = 200_000

# geometric matching (SolidWorks lengths are metres, angles radians)
LIN_TOL = 1e-4                     # 0.1 mm: max. deviation of a matched face / edge / point
ANG_TOL = math.radians(0.5)        # max. angle between normals / axes
COS_TOL = math.cos(ANG_TOL)
EQ_EPS = 1e-6                      # two candidates closer than this give the same mate constraint
AMBIG_MARGIN = LIN_TOL / 4         # a different candidate this close to the best one -> ambiguous

SELECT_MARK = 1                    # selection mark for AddMate (both entities)

NOT_OPEN = ("Die Baugruppe ist in SolidWorks nicht geöffnet. Bitte zuerst öffnen "
            "(Rechtsklick → Öffnen → In SolidWorks).")

Log = Callable[[str], None]


class EditError(RuntimeError):
    """A German message for the user; raised BEFORE anything was changed."""


@dataclass
class ReplaceResult:
    ok: bool
    inserted: list[str] = field(default_factory=list)      # new component instance names
    mates_total: int = 0
    mates_transferred: int = 0
    problems: list[str] = field(default_factory=list)      # German, one line each


# --- small helpers -------------------------------------------------------------------------------
def _nolog(_msg: str) -> None:
    pass


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _doc_type(path: str) -> int:
    return SW_DOC_ASSEMBLY if str(path).lower().endswith(".sldasm") else SW_DOC_PART


def _prop(obj: Any, name: str) -> Any:
    """Property value; tolerates pywin32 exposing it as a zero-argument method."""
    v = getattr(obj, name)
    if isinstance(v, types.MethodType):
        v = v()
    return v


def _probe(obj: Any, name: str, *args: Any) -> tuple[bool, Any]:
    """``(True, result)`` or ``(False, None)`` when the object has no such method / it fails."""
    try:
        return True, call(obj, name, *args)
    except Exception:
        return False, None


def _floats(value: Any) -> list[float]:
    return [float(v) for v in as_list(value)]


def _name(obj: Any) -> str:
    if obj is None:
        return ""
    try:
        return str(obj.Name2)
    except Exception:
        return ""


def _str_array(names: list[str]) -> Any:
    """A SAFEARRAY of BSTR for ``Config_names`` (a plain list for the fakes)."""
    if _com._wc is None:
        return list(names)
    return _com._wc.VARIANT(_com.pythoncom.VT_ARRAY | _com.pythoncom.VT_BSTR, list(names))


def _sel_doc_name(doc: Any) -> str:
    """Document name as used in ``SelectByID2`` strings ("Baugruppe" for Baugruppe.SLDASM)."""
    try:
        path = str(call(doc, "GetPathName") or "")
    except Exception:
        path = ""
    if path:
        return Path(path).stem
    title = str(call(doc, "GetTitle") or "")
    for ext in (".sldasm", ".sldprt"):
        if title.lower().endswith(ext):
            return title[: -len(ext)]
    return title


def _bring_to_front(sw: Any, log: Log) -> None:
    """SolidWorks main window visible, restored and (if Windows allows it) in the foreground."""
    try:
        sw.Visible = True
    except Exception as exc:
        log(f"SolidWorks.Visible nicht setzbar: {exc}")
    try:
        if int(sw.FrameState) == SW_WINDOW_MINIMIZED:
            sw.FrameState = SW_WINDOW_MAXIMIZED
    except Exception:
        pass
    try:
        frame = call(sw, "Frame")
        hwnd = 0
        if frame is not None:
            for meth in ("GetHWndx64", "GetHWnd"):
                ok, h = _probe(frame, meth)
                if ok and h:
                    hwnd = int(h)
                    break
        if hwnd:
            import win32con
            import win32gui
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.SetForegroundWindow(hwnd)
    except Exception as exc:  # Windows may refuse the foreground switch - not an error
        log(f"SolidWorks-Fenster nicht in den Vordergrund geholt: {exc}")


def _activate(sw: Any, doc: Any, log: Log) -> None:
    """``ActivateDoc3`` without rebuild (only used for explicit user actions / editing)."""
    for name in (call(doc, "GetPathName"), call(doc, "GetTitle")):
        if not name:
            continue
        err = byref_int()
        try:
            res = call(sw, "ActivateDoc3", str(name), False, SW_DONT_REBUILD_ACTIVE_DOC, err)
        except Exception as exc:
            log(f"ActivateDoc3({name}) fehlgeschlagen: {exc}")
            continue
        got, _ = out_values(res, [err])
        if got is not None:
            return
    log("Dokument konnte nicht aktiviert werden (ActivateDoc3)")


def _iter_open_docs(sw: Any) -> list[Any]:
    try:
        docs = as_list(call(sw, "GetDocuments"))
        if docs:
            return docs
    except Exception:
        pass
    out = []
    try:
        d = call(sw, "GetFirstDocument")
        while d is not None and len(out) < 10_000:
            out.append(d)
            d = call(d, "GetNext")
    except Exception:
        pass
    return out


def _find_loaded(sw: Any, path: str) -> Any:
    """The loaded document of ``path`` (visible or not), ``None`` if not loaded."""
    doc = None
    try:
        doc = call(sw, "GetOpenDocumentByName", path)
    except Exception:
        doc = None
    if doc is not None:
        return doc
    for d in _iter_open_docs(sw):
        try:
            if _same_path(call(d, "GetPathName"), path):
                return d
        except Exception:
            continue
    return None


def _find_open_doc(sw: Any, path: str, writable: bool) -> Any:
    """The document the user has open (visible) in SolidWorks, else :class:`EditError`."""
    doc = _find_loaded(sw, path)
    if doc is None:
        raise EditError(NOT_OPEN)
    try:
        visible = bool(doc.Visible)
    except Exception:
        visible = True
    if not visible:     # opened hidden (read-only) by the exporter - not the user's document
        raise EditError(NOT_OPEN)
    if writable:
        ro = False
        try:
            ro = bool(call(doc, "IsOpenedReadOnly"))
        except Exception:
            pass
        if ro:
            raise EditError(
                f"'{Path(path).name}' ist in SolidWorks schreibgeschützt geöffnet. Bitte die Datei in "
                "PDM auschecken und in SolidWorks schreibbar öffnen (das Tool checkt nie aus).")
    return doc


def _active_config_name(doc: Any) -> str:
    cfg = call(doc, "GetActiveConfiguration")
    return str(cfg.Name) if cfg is not None else ""


def _config_names(doc: Any) -> list[str]:
    return [str(n) for n in as_list(call(doc, "GetConfigurationNames"))]


# --- open / show ---------------------------------------------------------------------------------
def open_in_solidworks(sw: Any, path: str, config: str = "") -> None:
    """Explicit user action "Öffnen in SolidWorks": activate the document when it is already open,
    else open it normally (writable, visible, ``OpenDoc6`` silent) and activate it; SolidWorks is
    brought to the front. An already open document keeps its configuration."""
    log = _nolog
    doc = _find_loaded(sw, path)
    if doc is not None:
        try:
            visible = bool(doc.Visible)
        except Exception:
            visible = True
        if not visible:
            raise EditError(f"'{Path(path).name}' ist gerade vom Export im Hintergrund geöffnet. "
                            "Bitte nach dem Ende des Exports erneut versuchen.")
    else:
        if not Path(path).exists():
            raise EditError(f"Datei nicht gefunden: {path}")
        err, warn = byref_int(), byref_int()
        try:
            res = call(sw, "OpenDoc6", path, _doc_type(path), SW_OPEN_SILENT, config or "", err, warn)
        except Exception as exc:
            raise EditError(f"SolidWorks konnte '{Path(path).name}' nicht öffnen: {exc}") from exc
        doc, outs = out_values(res, [err, warn])
        if doc is None:
            code = int(outs[0] or 0)
            text = ", ".join(t for bit, t in SW_OPEN_ERRORS.items() if code & bit)
            raise EditError(f"SolidWorks konnte '{Path(path).name}' nicht öffnen "
                            f"(Fehlercode {code}{': ' + text if text else ''}).")
    _activate(sw, doc, log)
    _bring_to_front(sw, log)


def _select_by_id_name(doc: Any, sw: Any, component_name: str) -> str:
    """``SelectByID2`` name of a component: ``"part-1@Asm"``; nested ``"sub-1/part-1"`` ->
    ``"sub-1@Asm/part-1@sub"`` (each level names its parent document)."""
    parts = str(component_name).replace("\\", "/").split("/")
    out = [f"{parts[0]}@{_sel_doc_name(doc)}"]
    for depth in range(1, len(parts)):
        parent_name = "/".join(parts[:depth])
        parent_doc = ""
        try:
            comp = call(doc, "GetComponentByName", parent_name)
            if comp is not None:
                parent_doc = Path(str(call(comp, "GetPathName"))).stem
        except Exception:
            pass
        if not parent_doc:      # instance name "sub-1" -> document "sub"
            leaf = parts[depth - 1]
            parent_doc = leaf.rsplit("-", 1)[0] if leaf.rsplit("-", 1)[-1].isdigit() else leaf
        out.append(f"{parts[depth]}@{parent_doc}")
    return "/".join(out)


def _select_component(doc: Any, sw: Any, comp: Any, name: str, append: bool, mark: int = 0) -> bool:
    ext = doc.Extension
    try:
        if call(ext, "SelectByID2", _select_by_id_name(doc, sw, name), "COMPONENT", 0.0, 0.0, 0.0,
                append, mark, null_dispatch(), 0):
            return True
    except Exception:
        pass
    if comp is None:
        return False
    try:
        sd = call(doc.SelectionManager, "CreateSelectData")
        sd.Mark = mark
        return bool(call(comp, "Select4", append, sd, False))
    except Exception:
        return False


def show_component(sw: Any, asm_path: str, component_name: str) -> None:
    """Bring SolidWorks to the front, activate the assembly, select ``component_name`` there and
    zoom to it. Changes nothing in the model."""
    log = _nolog
    doc = _find_open_doc(sw, asm_path, writable=False)
    _bring_to_front(sw, log)
    _activate(sw, doc, log)
    call(doc, "ClearSelection2", True)
    comp = None
    try:
        comp = call(doc, "GetComponentByName", component_name)
    except Exception:
        pass
    if not _select_component(doc, sw, comp, component_name, append=False):
        raise EditError(f"Komponente '{component_name}' in der Baugruppe nicht gefunden "
                        "(evtl. unterdrückt oder umbenannt).")
    try:
        call(doc, "ViewZoomToSelection")
    except Exception as exc:
        log(f"ViewZoomToSelection: {exc}")


# --- add configuration ---------------------------------------------------------------------------
_COPY_CFG_FLAGS = ("SuppressNewFeatures", "SuppressNewComponentModels", "HideNewComponentModels",
                   "ChildComponentDisplayInBOM", "BOMPartNoSource")


def add_configuration(sw: Any, asm_path: str, name: str, log: Log | None = None) -> str:
    """Add configuration ``name`` to the open assembly (a copy of the active configuration's state:
    SolidWorks takes suppression / referenced configurations from the active configuration).
    The new configuration becomes the active one. Never saves. Returns the name."""
    log = log or _nolog
    name = (name or "").strip()
    if not name:
        raise EditError("Bitte einen Namen für die neue Konfiguration eingeben.")
    if "@" in name:
        raise EditError("Der Konfigurationsname darf kein '@' enthalten.")
    doc = _find_open_doc(sw, asm_path, writable=True)
    existing = _config_names(doc)
    if any(n.lower() == name.lower() for n in existing):
        raise EditError(f"Die Konfiguration '{name}' gibt es bereits.")
    active_cfg = call(doc, "GetActiveConfiguration")
    active = str(active_cfg.Name) if active_cfg is not None else ""
    description = ""
    try:
        description = str(active_cfg.Description or "") if active_cfg is not None else ""
    except Exception:
        pass
    comment = f"Kopie von '{active}' (SwSlicerPDM)" if active else "SwSlicerPDM"
    mgr = doc.ConfigurationManager
    cfg = None
    attempts = (
        (mgr, "AddConfiguration2", (name, comment, "", 0, "", description, False)),
        (mgr, "AddConfiguration", (name, comment, "", 0, "", description)),
        (doc, "AddConfiguration3", (name, comment, "", 0)),
    )
    for obj, meth, args in attempts:
        try:
            cfg = call(obj, meth, *args)
        except Exception as exc:
            log(f"{meth}: {exc}")
            continue
        if cfg is not None:
            log(f"Konfiguration '{name}' angelegt ({meth}, Basis: '{active}')")
            break
    if cfg is None:
        raise EditError(f"SolidWorks hat die Konfiguration '{name}' nicht angelegt.")
    if active_cfg is not None:
        for attr in _COPY_CFG_FLAGS:
            try:
                value = getattr(active_cfg, attr)
                if isinstance(value, (bool, int, str)):
                    setattr(cfg, attr, value)
            except Exception as exc:
                log(f"Einstellung {attr} nicht übernommen: {exc}")
    now = _active_config_name(doc)
    if now != name:
        log(f"SolidWorks hat '{name}' nicht aktiviert (aktiv: '{now}') - aktiviere sie")
        try:
            call(doc, "ShowConfiguration2", name)
        except Exception as exc:
            log(f"ShowConfiguration2: {exc}")
    return str(getattr(cfg, "Name", name) or name)


# --- geometry ------------------------------------------------------------------------------------
@dataclass
class _Geo:
    kind: str                           # plane cylinder cone sphere line circle point ref unknown
    point: tuple[float, float, float] = (0.0, 0.0, 0.0)
    dir: tuple[float, float, float] = (0.0, 0.0, 0.0)
    radius: float = 0.0
    angle: float = 0.0                  # cone half angle
    area: float = 0.0
    name: str = ""                      # reference feature name
    ftype: str = ""                     # reference feature type (RefPlane, RefAxis, ...)
    obj: Any = None


FACE_KINDS = ("plane", "cylinder", "cone", "sphere")
EDGE_KINDS = ("line", "circle")
WORDS = {"plane": "Fläche", "cylinder": "Fläche", "cone": "Fläche", "sphere": "Fläche",
         "line": "Kante", "circle": "Kante", "point": "Ecke"}


def _v(seq: list[float], i: int) -> tuple[float, float, float]:
    return (seq[i], seq[i + 1], seq[i + 2])


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-15 else (0.0, 0.0, 0.0)


def _line_dist(p, d, q) -> float:
    """Distance of point ``q`` from the line through ``p`` with unit direction ``d``."""
    return _norm(_cross(_sub(q, p), d))


def _face_geo(face: Any, surf: Any) -> _Geo:
    sense = True
    ok, s = _probe(face, "FaceInFaceSense")
    if ok and s is not None:
        sense = bool(s)
    ok, area = _probe(face, "GetArea")
    area = float(area) if ok and area is not None else 0.0
    if _probe(surf, "IsPlane")[1]:
        p = _floats(_prop(surf, "PlaneParams"))
        n = _unit(_v(p, 0))
        if not sense:
            n = (-n[0], -n[1], -n[2])
        return _Geo("plane", point=_v(p, 3), dir=n, area=area, obj=face)
    if _probe(surf, "IsCylinder")[1]:
        p = _floats(_prop(surf, "CylinderParams"))
        return _Geo("cylinder", point=_v(p, 0), dir=_unit(_v(p, 3)), radius=p[6], area=area, obj=face)
    if _probe(surf, "IsCone")[1]:
        p = _floats(_prop(surf, "ConeParams"))
        return _Geo("cone", point=_v(p, 0), dir=_unit(_v(p, 3)), radius=p[6],
                    angle=p[7] if len(p) > 7 else 0.0, area=area, obj=face)
    if _probe(surf, "IsSphere")[1]:
        p = _floats(_prop(surf, "SphereParams"))
        return _Geo("sphere", point=_v(p, 0), radius=p[3], area=area, obj=face)
    return _Geo("unknown", obj=face)


def _edge_geo(edge: Any, curve: Any) -> _Geo:
    if _probe(curve, "IsLine")[1]:
        p = _floats(_prop(curve, "LineParams"))
        return _Geo("line", point=_v(p, 0), dir=_unit(_v(p, 3)), obj=edge)
    if _probe(curve, "IsCircle")[1]:
        p = _floats(_prop(curve, "CircleParams"))
        return _Geo("circle", point=_v(p, 0), dir=_unit(_v(p, 3)), radius=p[6], obj=edge)
    return _Geo("unknown", obj=edge)


def _entity_geo(obj: Any) -> _Geo:
    """Classify a mate entity (face / edge / vertex / reference feature) by duck typing."""
    if obj is None:
        return _Geo("unknown")
    ok, surf = _probe(obj, "GetSurface")
    if ok and surf is not None:
        return _face_geo(obj, surf)
    ok, curve = _probe(obj, "GetCurve")
    if ok and curve is not None:
        return _edge_geo(obj, curve)
    ok, typ = _probe(obj, "GetTypeName2")
    if ok and typ is not None:
        try:
            name = str(obj.Name)
        except Exception:
            name = ""
        return _Geo("ref", name=name, ftype=str(typ), obj=obj)
    ok, pt = _probe(obj, "GetPoint")
    if ok and pt is not None:
        p = _floats(pt)
        if len(p) >= 3:
            return _Geo("point", point=_v(p, 0), obj=obj)
    return _Geo("unknown", obj=obj)


def _score(ref: _Geo, cand: _Geo, mate_type: int) -> float | None:
    """Deviation of ``cand`` from ``ref`` (metres) or ``None`` when incompatible / out of tolerance.
    For concentric mates the radius does not matter (only the axis), otherwise it must match."""
    if ref.kind != cand.kind:
        return None
    k = ref.kind
    radius_matters = mate_type != SW_MATE_CONCENTRIC
    if k == "plane":
        if _dot(ref.dir, cand.dir) < COS_TOL:        # same outward normal
            return None
        dev = abs(_dot(ref.dir, _sub(cand.point, ref.point)))
    elif k in ("cylinder", "cone", "line"):
        if abs(_dot(ref.dir, cand.dir)) < COS_TOL:   # parallel axis (any sense)
            return None
        dev = _line_dist(ref.point, ref.dir, cand.point)
        if k == "cone":
            if abs(ref.angle - cand.angle) > ANG_TOL:
                return None
            # a cone's "origin" lies on the axis; compare it along the axis too
            dev += abs(_dot(ref.dir, _sub(cand.point, ref.point))) if radius_matters else 0.0
        if k != "line" and radius_matters:
            rd = abs(ref.radius - cand.radius)
            if rd > LIN_TOL:
                return None
            dev += rd
    elif k == "circle":
        if abs(_dot(ref.dir, cand.dir)) < COS_TOL:
            return None
        dev = _norm(_sub(cand.point, ref.point)) if radius_matters else _line_dist(ref.point, ref.dir, cand.point)
        if radius_matters:
            rd = abs(ref.radius - cand.radius)
            if rd > LIN_TOL:
                return None
            dev += rd
    elif k in ("sphere", "point"):
        dev = _norm(_sub(cand.point, ref.point))
        if k == "sphere" and radius_matters:
            rd = abs(ref.radius - cand.radius)
            if rd > LIN_TOL:
                return None
            dev += rd
    else:
        return None
    return dev if dev <= LIN_TOL else None


def _best_match(ref: _Geo, cands: list[_Geo], mate_type: int) -> tuple[_Geo | None, str]:
    """``(candidate, "")`` or ``(None, "missing" | "ambiguous")``.

    Candidates that give the same mate constraint (coplanar faces with the same normal, coaxial
    cylinders for a concentric mate ...) are equivalent: the closest radius / area wins. Two
    *different* candidates about equally close are ambiguous."""
    scored = []
    for c in cands:
        s = _score(ref, c, mate_type)
        if s is not None:
            scored.append((s, abs(ref.radius - c.radius), abs(ref.area - c.area), c))
    if not scored:
        return None, "missing"
    scored.sort(key=lambda t: t[:3])
    best = scored[0]
    for s, _r, _a, c in scored[1:]:
        if s - best[0] > AMBIG_MARGIN:
            break
        eq = _score(best[3], c, mate_type)
        if eq is None or eq > EQ_EPS:
            return None, "ambiguous"
    return best[3], ""


class _Candidates:
    """Faces / edges / vertices of the new component (lazily read once)."""

    def __init__(self, comp: Any) -> None:
        self.comp = comp
        self._faces: list[_Geo] | None = None
        self._edges: list[_Geo] | None = None
        self._points: list[_Geo] | None = None

    def _bodies(self) -> list[Any]:
        ok, bodies = _probe(self.comp, "GetBodies3", SW_SOLID_BODY, byref_variant())
        if not ok or bodies is None:
            ok, bodies = _probe(self.comp, "GetBodies2", SW_SOLID_BODY)
        return as_list(bodies)

    def _collect(self, meth: str, make: Callable[[Any], _Geo]) -> list[_Geo]:
        out = []
        for body in self._bodies():
            for ent in as_list(call(body, meth)):
                try:
                    g = make(ent)
                except Exception:
                    continue
                if g.kind != "unknown":
                    out.append(g)
        return out

    def for_kind(self, kind: str) -> list[_Geo]:
        if kind in FACE_KINDS:
            if self._faces is None:
                self._faces = self._collect("GetFaces", lambda f: _face_geo(f, call(f, "GetSurface")))
            return self._faces
        if kind in EDGE_KINDS:
            if self._edges is None:
                self._edges = self._collect("GetEdges", lambda e: _edge_geo(e, call(e, "GetCurve")))
            return self._edges
        if kind == "point":
            if self._points is None:
                self._points = self._collect(
                    "GetVertices", lambda v: _Geo("point", point=_v(_floats(call(v, "GetPoint")), 0), obj=v))
            return self._points
        return []


# --- mates ---------------------------------------------------------------------------------------
@dataclass
class _MateInfo:
    name: str
    mate: Any
    feature: Any
    type: int = -1
    entities: list[tuple[str, Any]] = field(default_factory=list)   # (component name, reference)


def _walk_mates(asm: Any, log: Log) -> list[_MateInfo]:
    """Every unsuppressed mate of the assembly's own "Mates" folder (incl. sub-folders)."""
    out: list[_MateInfo] = []
    seen: set[str] = set()

    def visit_subs(parent: Any, depth: int) -> None:
        ok, sub = _probe(parent, "GetFirstSubFeature")
        n = 0
        while ok and sub is not None and n < MAX_FEATURES:
            n += 1
            typ = str(call(sub, "GetTypeName2") or "")
            if typ == FOLDER_TYPE and depth < 16:
                visit_subs(sub, depth + 1)
            else:
                add(sub)
            ok, sub = _probe(sub, "GetNextSubFeature")

    def add(feat: Any) -> None:
        name = str(feat.Name)
        if name in seen:
            return
        ok, mate = _probe(feat, "GetSpecificFeature2")
        if not ok or mate is None:
            return
        ok, count = _probe(mate, "GetMateEntityCount")
        if not ok or count is None:
            return                          # IMateInPlace, folders, ...
        seen.add(name)
        ok, sup = _probe(feat, "IsSuppressed")
        if ok and sup:
            return                          # not active in the active configuration
        info = _MateInfo(name=name, mate=mate, feature=feat)
        try:
            info.type = int(mate.Type)
        except Exception:
            info.type = -1
        for i in range(int(count)):
            ent = call(mate, "MateEntity", i)
            comp = _prop(ent, "ReferenceComponent")
            info.entities.append((_name(comp), _prop(ent, "Reference")))
        out.append(info)

    feat = call(asm, "FirstFeature")
    n = 0
    while feat is not None and n < MAX_FEATURES:
        n += 1
        if str(call(feat, "GetTypeName2")) == MATE_GROUP:
            visit_subs(feat, 0)
        feat = call(feat, "GetNextFeature")
    log(f"{len(out)} aktive Verknüpfungen in der Baugruppe gelesen")
    return out


def _mate_value(info: _MateInfo) -> float | None:
    """Distance (m) / angle (rad) of a distance / angle mate (active configuration)."""
    dd = None
    for obj, meth, args in ((info.feature, "GetFirstDisplayDimension", ()),
                            (info.mate, "DisplayDimension2", (0,))):
        ok, dd = _probe(obj, meth, *args)
        if ok and dd is not None:
            break
    if dd is None:
        return None
    ok, dim = _probe(dd, "GetDimension2", 0)
    if not ok or dim is None:
        return None
    try:
        return float(_prop(dim, "SystemValue"))
    except Exception:
        ok, vals = _probe(dim, "GetSystemValue3", SW_THIS_CONFIGURATION, None)
        vals = as_list(vals)
        return float(vals[0]) if ok and vals else None


def _select_entity(obj: Any, append: bool, sd: Any, mark: int = SELECT_MARK) -> bool:
    """Faces / edges / vertices: ``IEntity.Select4``; features: ``IFeature.Select2``."""
    for meth, args in (("Select4", (append, sd)), ("Select2", (append, mark))):
        ok, res = _probe(obj, meth, *args)
        if ok:
            return bool(res)
    return False


# --- replace -------------------------------------------------------------------------------------
def _top_level_component(asm: Any, name: str) -> Any:
    comp = None
    try:
        comp = call(asm, "GetComponentByName", name)
    except Exception:
        comp = None
    if comp is not None:
        return comp
    for c in as_list(call(asm, "GetComponents", True)):
        if _name(c) == name:
            return c
    return None


def _suppression_in_configs(asm: Any, comp_name: str, configs: list[str]) -> dict[str, bool | None]:
    """``{configuration: suppressed?}`` read through ``GetRootComponent3`` (no activation);
    ``None`` = not readable."""
    out: dict[str, bool | None] = {}
    for cfg_name in configs:
        state = None
        try:
            cfg = call(asm, "GetConfigurationByName", cfg_name)
            root = call(cfg, "GetRootComponent3", True) if cfg is not None else None
            for child in as_list(call(root, "GetChildren")) if root is not None else []:
                if _name(child) == comp_name:
                    # GetSuppression2 reports the state of *this* configuration's tree
                    # (checked on SolidWorks 2026); 0 = swComponentSuppressed.
                    state = call(child, "GetSuppression2") == SW_COMPONENT_SUPPRESSED
                    break
        except Exception:
            state = None
        out[cfg_name] = state
    return out


def _transform_equal(a: Any, b: Any) -> bool:
    try:
        x, y = _floats(_prop(a, "ArrayData")), _floats(_prop(b, "ArrayData"))
    except Exception:
        return False
    if len(x) < 12 or len(y) < 12:
        return False
    return all(abs(p - q) < 1e-6 for p, q in zip(x[:9], y[:9])) and \
        all(abs(p - q) < LIN_TOL / 10 for p, q in zip(x[9:12], y[9:12]))


def _validate_old(asm: Any, name: str, new_path: str, new_config: str) -> Any:
    if "/" in name or "\\" in name:
        sub = name.replace("\\", "/").split("/")[0]
        raise EditError(f"'{name}' liegt in der Unterbaugruppe '{sub}'. Ersetzt werden können nur "
                        f"Komponenten direkt in der geöffneten Baugruppe - bitte '{sub}' öffnen und "
                        "dort ersetzen.")
    comp = _top_level_component(asm, name)
    if comp is None:
        raise EditError(f"Komponente '{name}' in der geöffneten Baugruppe nicht gefunden.")
    path = str(call(comp, "GetPathName") or "")
    if path.lower().endswith(".sldasm"):
        raise EditError(f"'{name}' ist eine Baugruppe - ersetzt werden können nur Teile.")
    if call(comp, "IsSuppressed"):
        raise EditError(f"'{name}' ist in der aktiven Konfiguration bereits unterdrückt.")
    ok, env = _probe(comp, "IsEnvelope")
    if ok and env:
        raise EditError(f"'{name}' ist eine Hüllkomponente (Envelope) - wird nicht ersetzt.")
    ok, pat = _probe(comp, "IsPatternInstance")
    if ok and pat:
        raise EditError(f"'{name}' ist eine Muster-Instanz (Komponentenmuster) - bitte das Muster "
                        "von Hand anpassen.")
    old_cfg = str(comp.ReferencedConfiguration or "")
    if path and _same_path(path, new_path) and (not new_config or new_config == old_cfg):
        raise EditError(f"'{name}' verwendet bereits '{Path(new_path).name}' in dieser Konfiguration.")
    return comp


def _insert(sw: Any, asm: Any, new_path: str, new_config: str, xform: Any, log: Log) -> Any:
    arr = _floats(_prop(xform, "ArrayData")) if xform is not None else []
    x, y, z = (arr[9], arr[10], arr[11]) if len(arr) >= 12 else (0.0, 0.0, 0.0)

    def add() -> Any:
        ok, comp = _probe(asm, "AddComponent5", new_path, SW_ADD_COMP_CURRENT_SELECTED_CONFIG, "",
                          False, new_config or "", x, y, z)
        if not ok:
            ok, comp = _probe(asm, "AddComponent4", new_path, new_config or "", x, y, z)
        return comp

    comp = add()
    if comp is None and _find_loaded(sw, new_path) is None:
        # some SolidWorks versions want the file loaded first: open it silently in the background
        # (writable, invisible; it stays loaded as a component of the assembly - never closed here)
        log(f"lade {Path(new_path).name} im Hintergrund")
        dtype = _doc_type(new_path)
        was_visible = True
        ok, v = _probe(sw, "GetDocumentVisible", dtype)
        if ok and v is not None:
            was_visible = bool(v)
        err, warn = byref_int(), byref_int()
        call(sw, "DocumentVisible", False, dtype)
        try:
            call(sw, "OpenDoc6", new_path, dtype, SW_OPEN_SILENT, new_config or "", err, warn)
        finally:
            call(sw, "DocumentVisible", was_visible, dtype)
        _activate(sw, asm, log)
        comp = add()
    return comp


def replace_component(sw: Any, asm_path: str, component_names: list[str], new_path: str,
                      new_config: str = "", log: Log | None = None) -> ReplaceResult:
    """Insert ``new_path`` for each of ``component_names`` (top-level parts of the open assembly)
    at the same transform, re-create their mates on the matching faces / edges / reference
    features of the new part, suppress the old component in the ACTIVE configuration only and the
    new one in every OTHER configuration. Nothing is deleted, nothing is saved.

    Raises :class:`EditError` (before any change) when the input is not usable. Problems during
    the edit are returned as German lines in :attr:`ReplaceResult.problems` (``ok=False``); the new
    component then stays where the old one was (floating) for the user to position."""
    log = log or _nolog
    names = list(dict.fromkeys(str(n) for n in component_names if str(n).strip()))
    if not names:
        raise EditError("Keine Komponente zum Ersetzen ausgewählt.")
    if not new_path or not Path(new_path).exists():
        raise EditError(f"Neue Datei nicht gefunden: {new_path}")
    if _doc_type(new_path) != SW_DOC_PART or not str(new_path).lower().endswith(".sldprt"):
        raise EditError("Als Ersatz kann nur ein Teil (.SLDPRT) eingefügt werden.")
    asm = _find_open_doc(sw, asm_path, writable=True)
    try:
        if int(call(asm, "GetType")) != SW_DOC_ASSEMBLY:
            raise EditError("Das geöffnete Dokument ist keine Baugruppe.")
    except EditError:
        raise
    except Exception:
        pass
    olds = {n: _validate_old(asm, n, new_path, new_config) for n in names}

    active = _active_config_name(asm)
    others = [c for c in _config_names(asm) if c != active]
    result = ReplaceResult(ok=False)
    new_by_old: dict[str, Any] = {}
    suppressed_old: list[str] = []
    log(f"Ersetzen in Konfiguration '{active}' (andere: {', '.join(others) or '-'}): "
        f"{', '.join(names)} -> {Path(new_path).name}" + (f" [{new_config}]" if new_config else ""))
    try:
        _activate(sw, asm, log)
        old_states = {n: _suppression_in_configs(asm, n, others) for n in names}
        mates = _walk_mates(asm, log)
        # mates touching a replaced component (both sides may be replaced)
        relevant = [m for m in mates if any(cn in olds for cn, _ in m.entities)]
        result.mates_total = len(relevant)
        for n, comp in olds.items():
            ok, all_mates = _probe(comp, "GetMates")
            cnt = sum(1 for m in as_list(all_mates) if _probe(m, "GetMateEntityCount")[0]) if ok else 0
            mine = sum(1 for m in relevant if any(cn == n for cn, _ in m.entities))
            if cnt > mine:
                log(f"Hinweis {n}: GetMates meldet {cnt} Verknüpfungen, im Verknüpfungsordner "
                    f"gefunden {mine} (unterdrückte / in Unterbaugruppen nicht übertragen)")
        fixed_old = {n: bool(_probe(c, "IsFixed")[1]) for n, c in olds.items()}

        # 1) insert every new component at the old transform; suppress it in the other configs
        for n, old in olds.items():
            if call(old, "GetSuppression2") in (SW_COMPONENT_LIGHTWEIGHT, SW_COMPONENT_FULLY_LIGHTWEIGHT):
                call(old, "SetSuppression2", SW_COMPONENT_FULLY_RESOLVED)
                log(f"{n}: leichtgewichtig -> aufgelöst (für die Flächen der Verknüpfungen)")
            xform = old.Transform2
            new = _insert(sw, asm, new_path, new_config, xform, log)
            if new is None:
                result.problems.append(f"'{n}': SolidWorks hat '{Path(new_path).name}' nicht eingefügt.")
                continue
            new_name = _name(new)
            new_by_old[n] = new
            result.inserted.append(new_name)
            log(f"eingefügt: {new_name} (für {n})")
            if new_config and str(new.ReferencedConfiguration or "") != new_config:
                try:
                    new.ReferencedConfiguration = new_config
                except Exception as exc:
                    result.problems.append(f"'{new_name}': Konfiguration '{new_config}' nicht gesetzt ({exc}).")
            if xform is not None:
                try:
                    new.Transform2 = xform
                except Exception:
                    _probe(new, "SetTransformAndSolve2", xform)
                if not _transform_equal(new.Transform2, xform):
                    result.problems.append(f"'{new_name}': Lage von '{n}' nicht übernommen - bitte positionieren.")

        # 2) mates
        cands = {n: _Candidates(c) for n, c in new_by_old.items()}
        for m in relevant:
            if _transfer_mate(asm, m, olds, new_by_old, cands, result, log):
                result.mates_transferred += 1

        # 3) a fixed old component -> the new one is fixed too (FixComponent on the selection)
        for n, new in new_by_old.items():
            if fixed_old.get(n):
                call(asm, "ClearSelection2", True)
                if _select_component(asm, sw, new, _name(new), append=False):
                    call(asm, "FixComponent")
                    log(f"{_name(new)}: fixiert (wie {n})")

        # 4) new components: suppressed in every other configuration (last, it switches configurations)
        for n, new in new_by_old.items():
            _suppress_in_others(asm, sw, _name(new), others, active, result, log)

        # 5) old components: suppressed in the active configuration only
        for n, old in olds.items():
            if n not in new_by_old:
                continue                       # nothing inserted -> keep the old one active
            call(old, "SetSuppression2", SW_COMPONENT_SUPPRESSED)
            if not call(old, "IsSuppressed"):
                result.problems.append(f"'{n}': konnte in '{active}' nicht unterdrückt werden.")
                continue
            suppressed_old.append(n)
            log(f"{n}: in '{active}' unterdrückt")
            after = _suppression_in_configs(asm, n, others)
            before = old_states[n]
            changed = [c for c in others if before.get(c) is not None and after.get(c) is not None
                       and after[c] != before[c]]
            if changed:
                result.problems.append(f"'{n}': Unterdrückung hat sich auch in {', '.join(changed)} "
                                       "geändert - bitte prüfen.")
        call(asm, "ClearSelection2", True)
    except Exception as exc:  # a half-done replacement is reported, never hidden
        result.problems.append(f"Abbruch: {exc}")
        result.problems.append("Stand: eingefügt: " + (", ".join(result.inserted) or "nichts")
                               + "; unterdrückt (aktive Konfiguration): " + (", ".join(suppressed_old) or "nichts")
                               + ". Nichts gespeichert.")
        log(f"FEHLER beim Ersetzen: {exc}")
    result.ok = not result.problems and len(new_by_old) == len(olds)
    if not result.ok:
        log("Ersetzen mit Problemen: " + " | ".join(result.problems))
        _bring_to_front(sw, log)
        try:
            call(asm, "ClearSelection2", True)
            for i, new in enumerate(new_by_old.values()):
                _select_component(asm, sw, new, _name(new), append=i > 0)
        except Exception:
            pass
    log(f"Verknüpfungen übertragen: {result.mates_transferred}/{result.mates_total}. Nichts gespeichert.")
    return result


def _suppress_in_others(asm: Any, sw: Any, new_name: str, others: list[str], active: str,
                        result: ReplaceResult, log: Log) -> None:
    """Suppress the new component in every configuration except ``active`` and verify it.

    ``CompConfigProperties5`` with ``swSpecifyConfiguration`` reported success but changed nothing
    (SolidWorks 2026, checked on a real assembly), so each other configuration is shown briefly
    (``ShowConfiguration2``), the component suppressed there with ``SetSuppression2`` and the
    active configuration shown again. Only the assembly being edited is affected; nothing is saved."""
    if not others:
        return
    failed: list[str] = []
    try:
        for cfg in others:
            if not call(asm, "ShowConfiguration2", cfg):
                failed.append(cfg)
                continue
            comp = _top_level_component(asm, new_name)
            if comp is None:
                failed.append(cfg)
                continue
            call(comp, "SetSuppression2", SW_COMPONENT_SUPPRESSED)
            if call(comp, "GetSuppression2") != SW_COMPONENT_SUPPRESSED:
                failed.append(cfg)
    finally:
        if not call(asm, "ShowConfiguration2", active):
            result.problems.append(f"Konfiguration '{active}' konnte nicht wieder aktiviert werden - "
                                   "bitte in SolidWorks prüfen.")
    if failed:
        result.problems.append(f"'{new_name}': konnte in {', '.join(failed)} nicht unterdrückt "
                               "werden - bitte dort von Hand unterdrücken.")
    else:
        log(f"{new_name}: in {', '.join(others)} unterdrückt")


def _select_and_mate(asm: Any, m: _MateInfo, targets: list[tuple[str, Any]], marks: tuple[int, ...],
                     align: int, flip: bool, dist: float, angle: float) -> tuple[Any, Any, str]:
    """Select ``targets`` (each with its selection mark from ``marks``) and call AddMate5
    (AddMate3 fallback). Returns ``(result, err byref, failure text or "")``."""
    call(asm, "ClearSelection2", True)
    for i, (kind, obj) in enumerate(targets):
        append = i > 0
        mark = marks[i] if i < len(marks) else SELECT_MARK
        sd = call(asm.SelectionManager, "CreateSelectData")
        try:
            sd.Mark = mark
        except Exception:
            pass
        if kind == "ref":
            new, feat, geo = obj
            ok = _select_entity(feat, append, sd, mark)
            if not ok:
                sel_type = {"RefPlane": "PLANE", "RefAxis": "AXIS", "RefPoint": "DATUMPOINT",
                            "CoordSys": "COORDSYS"}.get(geo.ftype, "PLANE")
                ok = bool(_probe(asm.Extension, "SelectByID2",
                                 f"{geo.name}@{_name(new)}@{_sel_doc_name(asm)}", sel_type,
                                 0.0, 0.0, 0.0, append, mark, null_dispatch(), 0)[1])
        else:
            ok = _select_entity(obj, append, sd, mark)
        if not ok:
            call(asm, "ClearSelection2", True)
            return None, None, "Auswahl in SolidWorks fehlgeschlagen - bitte von Hand setzen."

    err = byref_int()
    try:
        res = call(asm, "AddMate5", m.type, align, flip, dist, dist, dist, 1.0, 1.0, angle, angle, angle,
                   False, False, SW_MATE_WIDTH_CENTERED, err)
    except Exception:
        err = byref_int()
        try:
            res = call(asm, "AddMate3", m.type, align, flip, dist, dist, dist, 1.0, 1.0, angle, angle,
                       angle, False, err)
        except Exception as exc:
            call(asm, "ClearSelection2", True)
            return None, None, f"SolidWorks hat die Verknüpfung nicht erzeugt ({exc})."
    return res, err, ""


def _transfer_mate(asm: Any, m: _MateInfo, olds: dict[str, Any], new_by_old: dict[str, Any],
                   cands: dict[str, _Candidates], result: ReplaceResult, log: Log) -> bool:
    label = f"Verknüpfung '{m.name}'"
    tname = MATE_NAMES.get(m.type, f"Typ {m.type}")
    if m.type not in SUPPORTED_MATES:
        result.problems.append(f"{label} ({tname}): dieser Typ wird nicht übertragen - bitte von Hand setzen.")
        return False
    want = 3 if m.type == SW_MATE_SYMMETRIC else 2
    if len(m.entities) != want:
        result.problems.append(f"{label}: {len(m.entities)} Elemente - wird nicht übertragen.")
        return False
    targets: list[tuple[str, Any]] = []        # ("entity" | "ref", object or (comp, feature name, type))
    for comp_name, ref in m.entities:
        if comp_name not in olds:
            targets.append(("entity", ref))     # partner: same entity as before
            continue
        new = new_by_old.get(comp_name)
        if new is None:
            result.problems.append(f"{label}: '{comp_name}' wurde nicht ersetzt.")
            return False
        geo = _entity_geo(ref)
        if geo.kind == "ref":
            ok, feat = _probe(new, "FeatureByName", geo.name)
            if not ok or feat is None:
                result.problems.append(f"{label}: Referenz '{geo.name}' fehlt am neuen Teil.")
                return False
            targets.append(("ref", (new, feat, geo)))
            continue
        if geo.kind == "unknown":
            result.problems.append(f"{label}: Element von '{comp_name}' nicht unterstützt - bitte von Hand setzen.")
            return False
        match, why = _best_match(geo, cands[comp_name].for_kind(geo.kind), m.type)
        word = WORDS.get(geo.kind, "Element")
        if match is None:
            if why == "ambiguous":
                result.problems.append(f"{label} ({tname}): passende {word} am neuen Teil nicht eindeutig "
                                       "(mehrere Kandidaten).")
            else:
                result.problems.append(f"{label} ({tname}): passende {word} am neuen Teil nicht gefunden.")
            return False
        targets.append(("entity", match.obj))

    mate = m.mate
    align = int(getattr(mate, "Alignment", SW_MATE_ALIGN_CLOSEST) or 0)
    flip = bool(getattr(mate, "Flipped", False))
    dist = angle = 0.0
    if m.type in (SW_MATE_DISTANCE, SW_MATE_ANGLE):
        try:
            if abs(float(mate.MinimumVariation or 0)) > 0 or abs(float(mate.MaximumVariation or 0)) > 0:
                result.problems.append(f"{label}: Grenzwert-Verknüpfung - bitte von Hand setzen.")
                return False
        except Exception:
            pass
        value = _mate_value(m)
        if value is None:
            result.problems.append(f"{label} ({tname}): Wert nicht lesbar - bitte von Hand setzen.")
            return False
        if m.type == SW_MATE_DISTANCE:
            dist = value
        else:
            angle = value

    schemes = MARK_SCHEMES.get(m.type, [tuple(SELECT_MARK for _ in targets)])
    for si, marks in enumerate(schemes):
        res, err, failed = _select_and_mate(asm, m, targets, marks, align, flip, dist, angle)
        if failed:
            result.problems.append(f"{label}: {failed}")
            return False
        if out_values(res, [err])[0] is not None or si == len(schemes) - 1:
            break
        call(asm, "ClearSelection2", True)
    new_mate, outs = out_values(res, [err])
    call(asm, "ClearSelection2", True)
    code = outs[0]
    code = int(code) if isinstance(code, (int, float)) else None
    if new_mate is None:
        text = SW_ADD_MATE_ERRORS.get(code, f"Fehlercode {code}") if code is not None else "kein Ergebnis"
        result.problems.append(f"{label} ({tname}): SolidWorks hat die Verknüpfung nicht erzeugt ({text}).")
        return False
    if code not in (None, 0, SW_ADD_MATE_NO_ERROR):
        text = SW_ADD_MATE_ERRORS.get(code, f"Fehlercode {code}")
        result.problems.append(f"{label} ({tname}): Verknüpfung erzeugt, aber mit Fehler ({text}) - bitte prüfen.")
        return False
    log(f"{label} ({tname}) übertragen")
    return True


__all__ = ["EditError", "ReplaceResult", "open_in_solidworks", "add_configuration",
           "replace_component", "show_component"]
