"""Read-only access to a running SolidWorks: BOM tree, configurations, custom properties and
copy-export (STEP AP214 / STL).

Safety rules (enforced here, tested in ``tests/test_core.py``):
- never ``Save`` / rebuild a model: exports use ``Extension.SaveAs3`` with
  ``swSaveAsOptions_Copy | swSaveAsOptions_Silent`` (writes a copy, the document keeps its path);
- never close, activate or switch the user's documents; a file that is not open is opened
  read-only, silently and invisibly and closed again (without saving) when the job ends;
- never switch a configuration: a configuration is *read* through
  ``GetConfigurationByName(...).GetRootComponent3`` and a part whose active configuration differs
  from the referenced one is skipped at export with a note;
- custom properties and the material are only read (``GetNames`` / ``Get6`` /
  ``GetMaterialPropertyName2``), never added, set or deleted;
- the STEP AP preference is set to 214 only for the job and restored in ``finally``;
- STL is tessellated from the exported STEP (``mesh.py``), never written by SolidWorks: its STL
  translator exports the *active* document, whatever document it is called on;
- the export folder must be outside the PDM vault (``paths.ensure_outside``), and the source
  files' LastWriteTime / size are compared before and after the export.

All calls must happen on the thread that created the :class:`SolidWorksClient` (COM apartment).
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from swslicer.core.com import (
    as_list,
    byref_bool,
    byref_int,
    byref_str,
    byref_variant,
    call,
    null_dispatch,
    out_values,
)
from swslicer.core.mesh import step_to_stl
from swslicer.core.model import (
    ASSEMBLY,
    FOLDER,
    PART,
    PRINT,
    STEP,
    STL,
    Bom,
    BomItem,
    BomNode,
    Cancelled,
    ExportedFile,
    ExportOptions,
    ExportResult,
)
from swslicer.core.paths import changed, ensure_outside, snapshot

# swconst values (SolidWorks 2026 interop)
DOC_PART, DOC_ASSEMBLY = 1, 2
OPEN_SILENT, OPEN_READONLY, OPEN_OVERRIDE_LIGHTWEIGHT = 1, 2, 64
SAVEAS_SILENT, SAVEAS_COPY = 1, 2
SAVEAS_CURRENT_VERSION = 0
BODY_SOLID = 0
SUPPRESSION_LIGHTWEIGHT = (1, 4)
PREF_STEP_AP = 75             # swUserPreferenceIntegerValue_e.swStepAP
FOLDER_TYPE = "FtrFolder"     # IFeature.GetTypeName2 of a FeatureManager folder
END_TAG = "___EndTag___"      # name part of the hidden folder end markers
MAX_FEATURES = 200_000        # guard against a feature walk that never ends

Log = Callable[[str], None]
Progress = Callable[[int, int, str], None]


def _doc_type(path: str) -> int:
    return DOC_ASSEMBLY if path.lower().endswith(".sldasm") else DOC_PART


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _leaf(name: str) -> str:
    """``"sub-1/part-1"`` -> ``"part-1"`` (component names are unique per assembly level)."""
    return str(name).replace("\\", "/").rsplit("/", 1)[-1]


class SolidWorksClient:
    """Thin read-only wrapper around ``SldWorks.Application``.

    ``sw`` is the COM object (``com.get_running_solidworks()``) or a test fake.
    """

    def __init__(self, sw: Any, log: Log | None = None, cancel: threading.Event | None = None,
                 mesher: Callable[[str, str], str] = step_to_stl) -> None:
        self.sw = sw
        self.mesher = mesher
        self.log = log or (lambda _m: None)
        self.cancel = cancel or threading.Event()
        self._opened: list[Any] = []          # documents this client opened (closed by close_own)

    # --- documents ---------------------------------------------------------------------------
    def revision(self) -> str:
        return str(call(self.sw, "RevisionNumber"))

    def open_documents(self) -> list[dict[str, Any]]:
        """Path, title, dirty flag and visibility of every loaded document."""
        out = []
        d = call(self.sw, "GetFirstDocument")
        while d is not None:
            out.append({"path": call(d, "GetPathName"), "title": call(d, "GetTitle"),
                        "dirty": bool(call(d, "GetSaveFlag")), "visible": bool(d.Visible)})
            d = call(d, "GetNext")
        return out

    def get_doc(self, path: str, config: str = "") -> tuple[Any, bool]:
        """``(document, opened_by_me)``. A document that is not loaded is opened read-only,
        silently and invisibly; the user's open documents and the active window stay as they are."""
        doc = call(self.sw, "GetOpenDocumentByName", path)
        if doc is not None:
            return doc, False
        if not Path(path).exists():
            raise FileNotFoundError(path)
        dtype = _doc_type(path)
        err, warn = byref_int(), byref_int()
        was_visible = True
        try:
            was_visible = bool(call(self.sw, "GetDocumentVisible", dtype))
        except Exception:
            pass
        call(self.sw, "DocumentVisible", False, dtype)
        try:
            doc = call(self.sw, "OpenDoc6", path, dtype,
                       OPEN_SILENT | OPEN_READONLY | OPEN_OVERRIDE_LIGHTWEIGHT, config or "", err, warn)
        finally:
            call(self.sw, "DocumentVisible", was_visible, dtype)
        if doc is None:
            raise RuntimeError(f"SolidWorks konnte {path} nicht öffnen (Fehler {err.value})")
        self._opened.append(doc)
        self.log(f"schreibgeschützt (unsichtbar) geöffnet: {Path(path).name}")
        return doc, True

    def close_own(self) -> None:
        """Close the documents this client opened, without saving. Never touches other documents."""
        while self._opened:
            doc = self._opened.pop()
            try:
                title = call(doc, "GetTitle")
                call(self.sw, "CloseDoc", title)
                self.log(f"geschlossen (vom Tool geöffnet): {title}")
            except Exception as exc:  # already closed by the user
                self.log(f"Schließen übersprungen: {exc}")

    @staticmethod
    def active_config(doc: Any) -> str:
        cfg = call(doc, "GetActiveConfiguration")
        return str(cfg.Name) if cfg is not None else ""

    def _check_cancel(self) -> None:
        if self.cancel.is_set():
            raise Cancelled()

    # --- configurations / properties ---------------------------------------------------------
    def list_configurations(self, path: str) -> tuple[list[str], str]:
        """``(configuration names, active configuration)`` of a part / assembly (read-only)."""
        doc, _ = self.get_doc(path)
        names = [str(n) for n in as_list(call(doc, "GetConfigurationNames"))]
        return names, self.active_config(doc)

    def custom_properties(self, path: str, config: str = "") -> dict[str, str]:
        """SolidWorks custom properties of ``path`` (configuration-specific over file-level,
        resolved values) plus ``Material`` for parts. Read-only."""
        doc, _ = self.get_doc(path)
        return self.read_properties(doc, config or self.active_config(doc), is_part=_doc_type(path) == DOC_PART)

    def read_properties(self, doc: Any, config: str, is_part: bool = True) -> dict[str, str]:
        props: dict[str, str] = {}
        ext = doc.Extension
        for cfg in ("", config) if config else ("",):
            try:
                mgr = call(ext, "CustomPropertyManager", cfg)
            except Exception as exc:
                self.log(f"benutzerdefinierte Eigenschaften ({cfg or 'Datei'}) nicht lesbar: {exc}")
                continue
            if mgr is None:
                continue
            for name in as_list(call(mgr, "GetNames")):
                name = str(name)
                value = self._property_value(mgr, name)
                if value is not None:
                    props[name] = value
        if is_part and not any(k.lower() == "material" for k in props):
            mat = self.material(doc, config)
            if mat:
                props["Material"] = mat
        return props

    @staticmethod
    def _property_value(mgr: Any, name: str) -> str | None:
        """Resolved value via ``Get6`` (fallback ``Get5`` / ``Get4``); ``None`` if unreadable."""
        attempts = (
            ("Get6", lambda: [byref_str(), byref_str(), byref_bool(), byref_bool()]),
            ("Get5", lambda: [byref_str(), byref_str(), byref_bool()]),
            ("Get4", lambda: [byref_str(), byref_str()]),
        )
        for method, make_refs in attempts:
            refs = make_refs()
            try:
                result = call(mgr, method, name, False, *refs)
            except Exception:
                continue
            _ret, outs = out_values(result, refs)
            raw, resolved = outs[0], outs[1]
            value = resolved if resolved not in (None, "") else raw
            return "" if value is None else str(value)
        return None

    def material(self, doc: Any, config: str) -> str:
        """Material name of a part configuration (``IPartDoc.GetMaterialPropertyName2``), "" if none."""
        db = byref_str()
        try:
            result = call(doc, "GetMaterialPropertyName2", config, db)
        except Exception:
            try:
                result = call(doc, "GetMaterialPropertyName2", config, "")
            except Exception:
                return ""
        if isinstance(result, tuple):
            result = result[0] if result else ""
        return str(result or "").strip()

    def _configuration(self, doc: Any, config: str | None) -> Any:
        """The configuration object, read WITHOUT activating it."""
        if not config:
            return call(doc, "GetActiveConfiguration")
        cfg = call(doc, "GetConfigurationByName", config)
        if cfg is None:
            names = ", ".join(str(n) for n in as_list(call(doc, "GetConfigurationNames")))
            raise ValueError(f"Konfiguration {config!r} nicht gefunden (vorhanden: {names})")
        return cfg

    # --- BOM ---------------------------------------------------------------------------------
    def read_bom(self, path: str, config: str | None = None) -> Bom:
        """BOM of ``path`` in ``config`` (default: the active configuration), never activating it.

        Returns the tree (:attr:`Bom.tree`: folders / sub-assemblies / parts, identical siblings
        collapsed) and the flat list of unique (part, configuration) items with quantities.
        Suppressed, excluded-from-BOM and envelope components are recorded in ``skipped``."""
        doc, _ = self.get_doc(path)
        source = call(doc, "GetPathName") or path
        active = self.active_config(doc)
        cfg_name = config or active
        bom = Bom(source=source, config=cfg_name, active_config=active)
        if _doc_type(path) == DOC_PART:
            self._configuration(doc, config)          # validates the name
            item = BomItem(path=source, config=cfg_name, qty=1)
            if cfg_name == active:
                item.solid_bodies = len(as_list(call(doc, "GetBodies2", BODY_SOLID, True)))
            item.props = self.read_properties(doc, cfg_name, is_part=True)
            bom.items.append(item)
            bom.tree = BomNode(kind=PART, name=Path(source).stem, path=source, config=cfg_name,
                               props=item.props)
            return bom
        cfg = self._configuration(doc, config)
        root = call(cfg, "GetRootComponent3", True)
        tree = BomNode(kind=ASSEMBLY, name=Path(source).stem, path=source, config=cfg_name,
                       props=self.read_properties(doc, cfg_name, is_part=False))
        bom.tree = tree
        if root is None:
            msg = (f"SolidWorks lieferte keinen Komponentenbaum für Konfiguration {cfg_name!r}"
                   + ("" if cfg_name == active else " (nicht die aktive Konfiguration)"))
            bom.warnings.append(msg)
            self.log("WARNUNG " + msg)
            return bom
        items: dict[str, BomItem] = {}
        children = as_list(call(root, "GetChildren"))
        self._build_level(tree, children, lambda: call(doc, "FirstFeature"), items, bom, Path(source).name)
        bom.items = sorted(items.values(), key=lambda i: (i.name.lower(), i.config))
        return bom

    def _build_level(self, parent: BomNode, comps: list[Any], first_feature: Callable[[], Any],
                     items: dict[str, BomItem], bom: Bom, where: str) -> None:
        """Add the components of one assembly level under ``parent`` (inside folder nodes where
        the FeatureManager tree has them in a folder)."""
        layout = self._folder_layout(first_feature, bom, where)
        folder_nodes: dict[tuple[str, ...], BomNode] = {}
        for comp in comps:
            self._check_cancel()
            node = self._component_node(comp, items, bom)
            fpath = layout.get(_leaf(comp.Name2), ())
            _add_child(self._folder_node(parent, folder_nodes, fpath), node)
        # folders first (like the FeatureManager tree), then the components in tree order
        for node in (parent, *folder_nodes.values()):
            node.children.sort(key=lambda n: n.kind != FOLDER)

    @staticmethod
    def _folder_node(parent: BomNode, cache: dict[tuple[str, ...], BomNode],
                     fpath: tuple[str, ...]) -> BomNode:
        node = parent
        for depth in range(1, len(fpath) + 1):
            key = fpath[:depth]
            sub = cache.get(key)
            if sub is None:
                sub = BomNode(kind=FOLDER, name=key[-1])
                cache[key] = sub
                node.children.append(sub)
            node = sub
        return node

    def _folder_layout(self, first_feature: Callable[[], Any], bom: Bom, where: str) -> dict[str, tuple[str, ...]]:
        """``{component leaf name: (folder, sub-folder, ...)}`` of one assembly level.

        Walks ``FirstFeature`` / ``GetNextFeature``; folders are features with
        ``GetTypeName2() == "FtrFolder"`` (the ``___EndTag___`` markers ignored); their content
        comes from ``GetSpecificFeature2()`` (IFeatureFolder) ``.GetFeatures()``; a component
        feature's ``GetSpecificFeature2()`` is its Component2. Any error -> no folders (logged)."""
        try:
            folders: list[tuple[str, set[str], set[str]]] = []
            feat = first_feature()
            n = 0
            while feat is not None and n < MAX_FEATURES:
                n += 1
                if str(call(feat, "GetTypeName2")) == FOLDER_TYPE:
                    name = str(feat.Name)
                    if END_TAG not in name:
                        folders.append((name, *self._folder_members(feat)))
                feat = call(feat, "GetNextFeature")
        except Cancelled:
            raise
        except Exception as exc:
            msg = f"Ordner im FeatureManager-Baum von {where} nicht lesbar ({exc}); zeige den einfachen Komponentenbaum"
            if msg not in bom.warnings:
                bom.warnings.append(msg)
                self.log("WARNUNG " + msg)
            return {}
        parent_of: dict[str, str] = {}
        for name, _comps, subs in folders:
            for s in subs:
                parent_of.setdefault(s, name)

        def chain(name: str) -> tuple[str, ...]:
            out = [name]
            while out[-1] in parent_of and len(out) < 64 and parent_of[out[-1]] not in out:
                out.append(parent_of[out[-1]])
            return tuple(reversed(out))

        layout: dict[str, tuple[str, ...]] = {}
        for name, comps, _subs in folders:
            path = chain(name)
            for leaf in comps:
                if len(path) > len(layout.get(leaf, ())):   # deepest folder wins
                    layout[leaf] = path
        return layout

    @staticmethod
    def _folder_members(feat: Any) -> tuple[set[str], set[str]]:
        """(component leaf names, sub-folder names) inside a folder feature."""
        folder = call(feat, "GetSpecificFeature2")
        comps: set[str] = set()
        subs: set[str] = set()
        for member in as_list(call(folder, "GetFeatures")):
            if str(call(member, "GetTypeName2")) == FOLDER_TYPE:
                name = str(member.Name)
                if END_TAG not in name:
                    subs.add(name)
                continue
            leaf = ""
            try:
                comp = call(member, "GetSpecificFeature2")
                leaf = _leaf(comp.Name2) if comp is not None else ""
            except Exception:
                pass
            comps.add(leaf or _leaf(member.Name))
        return comps, subs

    def _component_node(self, comp: Any, items: dict[str, BomItem], bom: Bom) -> BomNode:
        name = str(comp.Name2)
        cpath = str(call(comp, "GetPathName"))
        fname = Path(cpath).name
        conf = str(comp.ReferencedConfiguration or "")
        is_asm = cpath.lower().endswith(".sldasm")
        node = BomNode(kind=ASSEMBLY if is_asm else PART, name=Path(cpath).stem, path=cpath,
                       config=conf, instances=[name])
        if call(comp, "IsSuppressed"):
            bom.skipped.append(f"unterdrückt: {name} ({fname})")
            node.suppressed = True
            node.notes.append("suppressed")
            return node
        if comp.ExcludeFromBOM:
            bom.skipped.append(f"aus der Stückliste ausgeschlossen: {name} ({fname})")
            node.excluded = True
            node.notes.append("excluded from BOM")
            return node
        if call(comp, "IsEnvelope"):
            bom.skipped.append(f"Hüllkörper: {name} ({fname})")
            node.excluded = True
            node.notes.append("envelope")
            return node
        if is_asm:
            sub_doc = self._component_doc(comp, cpath)
            if sub_doc is not None:
                node.props = self.read_properties(sub_doc, conf, is_part=False)
            self._build_level(node, as_list(call(comp, "GetChildren")),
                              lambda: call(comp, "FirstFeature"), items, bom, fname)
            return node
        key = f"{cpath.lower()}|{conf}"
        item = items.get(key)
        if item is None:
            item = BomItem(path=cpath, config=conf, qty=0)
            items[key] = item
            if getattr(comp, "IsVirtual", False):
                item.notes.append("virtual component (stored inside the assembly)")
            elif not Path(cpath).exists():
                item.notes.append("file missing on disk")
            if call(comp, "GetSuppression2") in SUPPRESSION_LIGHTWEIGHT:
                item.notes.append("lightweight")
            item.solid_bodies = self._solid_bodies(comp)
            if item.solid_bodies == 0:
                item.notes.append("no solid body")
            part_doc = self._component_doc(comp, cpath)
            if part_doc is not None:
                item.props = self.read_properties(part_doc, conf, is_part=True)
            else:
                item.notes.append("properties not read (document not loaded)")
        item.qty += 1
        item.instances.append(name)
        node.props = item.props
        node.notes = list(item.notes)
        return node

    def _component_doc(self, comp: Any, path: str) -> Any:
        """The loaded document of a component (None when lightweight / not loaded). Never opens."""
        try:
            doc = call(comp, "GetModelDoc2")
        except Exception:
            doc = None
        if doc is None:
            try:
                doc = call(self.sw, "GetOpenDocumentByName", path)
            except Exception:
                doc = None
        return doc

    @staticmethod
    def _solid_bodies(comp: Any) -> int:
        try:
            return len(as_list(call(comp, "GetBodies3", BODY_SOLID, byref_variant())))
        except Exception:
            try:
                return len(as_list(call(comp, "GetBodies2", BODY_SOLID)))
            except Exception:
                return -1

    # --- export ------------------------------------------------------------------------------
    def save_copy(self, doc: Any, out_path: str) -> None:
        """``SaveAs3`` with Copy | Silent; raises on failure (also when SolidWorks reports
        success but the file is missing, which is how its STL translator fails)."""
        err, warn = byref_int(), byref_int()
        ok = call(doc.Extension, "SaveAs3", out_path, SAVEAS_CURRENT_VERSION,
                  SAVEAS_COPY | SAVEAS_SILENT, null_dispatch(), null_dispatch(), err, warn)
        if not ok or not Path(out_path).exists():
            raise RuntimeError(f"SaveAs3 fehlgeschlagen für {Path(out_path).name} "
                               f"(Fehler {err.value}, Warnung {warn.value})")

    def export(self, bom: Bom, items: list[BomItem], opts: ExportOptions,
               progress: Progress | None = None) -> ExportResult:
        """Copy-export ``items`` into ``opts.out_dir``: STEP AP214 from SolidWorks, STL tessellated
        from that STEP (see ``mesh.py``; the STEP is removed again when only STL was asked for).

        Raises :class:`paths.ForbiddenOutputError` (before anything is written) when ``out_dir``
        lies inside one of ``opts.forbidden_roots``."""
        ensure_outside(opts.out_dir, opts.forbidden_roots)
        progress = progress or (lambda *_: None)
        out = Path(opts.out_dir)
        sources = [bom.source, *(i.path for i in items)]
        before = snapshot(sources)
        out.mkdir(parents=True, exist_ok=True)
        result = ExportResult(out_dir=str(out))
        names = export_names(items)
        want_step, want_stl = STEP in opts.formats, STL in opts.formats
        old_ap = call(self.sw, "GetUserPreferenceIntegerValue", PREF_STEP_AP)
        self.log(f"STEP-AP-Einstellung vorher: {old_ap}")
        total = len(items) + (1 if opts.full_assembly_step and bom.is_assembly else 0)
        try:
            call(self.sw, "SetUserPreferenceIntegerValue", PREF_STEP_AP, 214)
            for n, item in enumerate(items):
                self._check_cancel()
                ef = ExportedFile(item=item)
                result.files.append(ef)
                stem = names[item.key]
                progress(n, total, stem)
                try:
                    doc, _ = self.get_doc(item.path, item.config)
                except Exception as exc:
                    ef.ok = False
                    ef.notes.append(f"nicht exportiert: {exc}")
                    self.log(f"FEHLER {item.name}: {exc}")
                    continue
                active = self.active_config(doc)
                if item.config and active != item.config:
                    ef.ok = False
                    ef.notes.append(f"nicht exportiert: das geöffnete Teil zeigt Konfiguration '{active}', "
                                    f"die Baugruppe verwendet '{item.config}' (das Tool schaltet sie nie um)")
                    self.log(f"ÜBERSPRUNGEN {item.name}: aktive Konfiguration {active!r} != {item.config!r}")
                    continue
                dirty_before = bool(call(doc, "GetSaveFlag"))
                step = out / f"{stem}.step"
                try:
                    self.save_copy(doc, str(step))
                    if want_step:
                        ef.step_file = step.name
                        self.log(f"exportiert: {step.name}")
                    if want_stl:
                        self._check_cancel()
                        stl = out / f"{stem}.stl"
                        self.mesher(str(step), str(stl))
                        ef.stl_file = stl.name
                        self.log(f"exportiert: {stl.name}")
                except Cancelled:
                    raise
                except Exception as exc:
                    ef.ok = False
                    ef.notes.append(str(exc))
                    self.log(f"FEHLER {stem}: {exc}")
                finally:
                    if not want_step and step.exists():
                        step.unlink()
                if bool(call(doc, "GetSaveFlag")) != dirty_before:
                    ef.notes.append("SolidWorks hat das Dokument beim Export als geändert markiert "
                                    "(nicht gespeichert)")
                    self.log(f"WARNUNG {item.name}: Änderungsmarkierung hat sich beim Export geändert "
                             "(nichts gespeichert)")
            if opts.full_assembly_step and bom.is_assembly:
                self._check_cancel()
                fname = f"{Path(bom.source).stem}_full.step"
                progress(len(items), total, fname)
                doc, _ = self.get_doc(bom.source)
                active = self.active_config(doc)
                if bom.config and active != bom.config:
                    msg = (f"STEP der ganzen Baugruppe nicht exportiert: die Baugruppe zeigt Konfiguration '{active}', "
                           f"die Stückliste wurde für '{bom.config}' gelesen (das Tool schaltet sie nie um)")
                    result.warnings.append(msg)
                    self.log("ÜBERSPRUNGEN " + msg)
                else:
                    self.save_copy(doc, str(out / fname))
                    result.assembly_step = fname
                    self.log(f"exportiert: {fname}")
            progress(total, total, "Export abgeschlossen")
        except Cancelled:
            result.cancelled = True
            self.log("Export abgebrochen")
        finally:
            call(self.sw, "SetUserPreferenceIntegerValue", PREF_STEP_AP, int(old_ap))
            self.log(f"STEP-AP-Einstellung wiederhergestellt: {call(self.sw, 'GetUserPreferenceIntegerValue', PREF_STEP_AP)}")
            result.source_changed = changed(before, snapshot(sources))
            for p in result.source_changed:
                msg = f"Quelldatei während des Exports geändert (LastWriteTime/Größe): {p}"
                result.warnings.append(msg)
                self.log("WARNUNG " + msg)
        return result


def _add_child(parent: BomNode, node: BomNode) -> None:
    """Append ``node`` or, when an identical sibling exists, count it there (qty += 1)."""
    for c in parent.children:
        if c.kind != FOLDER and c.merge_key == node.merge_key:
            c.qty += node.qty
            c.instances += node.instances
            return
    parent.children.append(node)


def export_names(items: list[BomItem]) -> dict[str, str]:
    """File stem per item: the part name, plus ``__<config>`` when one part is used in several
    configurations, plus ``_2`` ... when two folders hold parts of the same name."""
    by_stem: dict[str, list[BomItem]] = {}
    for it in items:
        by_stem.setdefault(it.name.lower(), []).append(it)
    names: dict[str, str] = {}
    for group in by_stem.values():
        paths: list[str] = []
        for it in group:
            if not any(_same_path(it.path, p) for p in paths):
                paths.append(it.path)
        for it in group:
            stem = it.name
            idx = next(i for i, p in enumerate(paths) if _same_path(it.path, p))
            if idx:
                stem += f"_{idx + 1}"
            if sum(1 for o in group if _same_path(o.path, it.path)) > 1 and it.config:
                stem += "__" + "".join(c if c.isalnum() or c in " -_." else "_" for c in it.config)
            names[it.key] = stem
    return names


__all__ = ["SolidWorksClient", "export_names", "PRINT", "STEP", "STL"]
