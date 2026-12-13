"""The jobs of the tool, each a plain blocking function (run them in a worker thread).

``Backend`` bundles the outside world so tests can replace it: ``connect`` returns the
SolidWorks COM object (default: the running SolidWorks), ``popen`` starts processes.
"""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from swslicer.core import slicer
from swslicer.core.classify import apply_rules
from swslicer.core.com import com_apartment, get_running_solidworks
from swslicer.core.config import Settings
from swslicer.core.manifest import write_manifest
from swslicer.core.mesh import step_to_stl
from swslicer.core.model import PRINT, STEP, STL, Bom, BomItem, ExportOptions, ExportResult
from swslicer.core.paths import ensure_outside
from swslicer.core.solidworks import SolidWorksClient

Log = Callable[[str], None]
Progress = Callable[[int, int, str], None]


def _nolog(_m: str) -> None:
    pass


def _noprogress(_d: int, _t: int, _m: str) -> None:
    pass


@dataclass
class Backend:
    connect: Callable[[], Any] = get_running_solidworks
    popen: Callable[..., Any] = subprocess.Popen
    mesher: Callable[[str, str], str] = step_to_stl
    slicer_exe: str = ""
    log: Log = _nolog
    progress: Progress = _noprogress
    cancel: threading.Event = field(default_factory=threading.Event)

    @classmethod
    def from_settings(cls, settings: Settings, **kw: Any) -> Backend:
        """Backend with the slicer exe and mesh precision of ``settings``."""
        kw.setdefault("slicer_exe", settings.slicer_exe)
        kw.setdefault("mesher", partial(step_to_stl, linear=settings.mesh_linear_mm,
                                        angular_deg=settings.mesh_angular_deg))
        return cls(**kw)

    def client(self) -> SolidWorksClient:
        return SolidWorksClient(self.connect(), log=self.log, cancel=self.cancel, mesher=self.mesher)


def scan(path: str, backend: Backend, settings: Settings | None = None, config: str | None = None) -> Bom:
    """Read the BOM (tree + flat items) of a part / assembly in ``config`` (default: active)
    from the running SolidWorks and classify it."""
    with com_apartment():
        sw = backend.client()
        try:
            backend.log(f"SolidWorks {sw.revision()}: lese {Path(path).name}"
                        + (f" [{config}]" if config else ""))
            bom = sw.read_bom(path, config)
        finally:
            sw.close_own()
    apply_rules(bom.items, settings)
    bom.items.sort(key=lambda i: (i.category != PRINT, i.name.lower(), i.config))
    n_print = sum(1 for i in bom.items if i.category == PRINT)
    backend.log(f"{len(bom.items)} verschiedene Teile, {n_print} zum Drucken, "
                f"{len(bom.skipped)} Komponenten übersprungen")
    for s in bom.skipped:
        backend.log("  übersprungen: " + s)
    for w in bom.warnings:
        backend.log("  WARNUNG " + w)
    return bom


def configurations(path: str, backend: Backend) -> tuple[list[str], str]:
    """``(configuration names, active one)`` of a part / assembly."""
    with com_apartment():
        sw = backend.client()
        try:
            return sw.list_configurations(path)
        finally:
            sw.close_own()


def custom_properties(path: str, backend: Backend, config: str = "") -> dict[str, str]:
    """Read-only SolidWorks custom properties (+ Material) of one file."""
    with com_apartment():
        sw = backend.client()
        try:
            return sw.custom_properties(path, config)
        finally:
            sw.close_own()


def export(bom: Bom, items: list[BomItem], opts: ExportOptions, backend: Backend,
           forbidden_roots: Iterable[str | None] = ()) -> ExportResult:
    """Copy-export the selected items and write ``manifest.csv``.

    ``forbidden_roots`` (e.g. ``settings.forbidden_roots(vault_root)``) is added to
    ``opts.forbidden_roots``; an ``out_dir`` inside any of them raises
    :class:`paths.ForbiddenOutputError` before SolidWorks is contacted or anything is written."""
    roots = tuple(r for r in (*opts.forbidden_roots, *forbidden_roots) if r)
    ensure_outside(opts.out_dir, roots)
    opts = ExportOptions(opts.out_dir, opts.formats, opts.full_assembly_step, roots)
    with com_apartment():
        sw = backend.client()
        try:
            result = sw.export(bom, items, opts, progress=backend.progress)
        finally:
            sw.close_own()
    if not result.cancelled:
        write_manifest(bom, result)
        backend.log(f"manifest.csv geschrieben: {result.manifest}")
    return result


def export_checked(bom: Bom, keys: Iterable[str], opts: ExportOptions, backend: Backend,
                   forbidden_roots: Iterable[str | None] = ()) -> ExportResult:
    """Export the items the user ticked (``keys`` = :attr:`BomItem.key`), whatever their category
    (work edition: print parts are only ticked by default). Raises ``ValueError`` when nothing
    is ticked."""
    items = bom.select(keys)
    if not items:
        raise ValueError("Keine Teile markiert")
    return export(bom, items, opts, backend, forbidden_roots)


def open_in_slicer(result: ExportResult, prefer: str, backend: Backend) -> list[str]:
    """Open the exported files (``prefer`` format first) in a new slicer window."""
    files = result.files_for(prefer) or result.files_for(STL if prefer == STEP else STEP)
    if not files:
        raise RuntimeError("keine exportierten Dateien zum Öffnen")
    slicer.open_in_slicer(files, backend.slicer_exe, popen=backend.popen)
    backend.log(f"{len(files)} Dateien in einem neuen Slicer-Fenster geöffnet (Stückzahlen dort einstellen)")
    return files
