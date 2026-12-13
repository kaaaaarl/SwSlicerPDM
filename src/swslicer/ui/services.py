"""The outside world of the window (SolidWorks, PDM, Outlook, slicer, Explorer) behind one class,
so tests and the demo mode can replace it. Every method that talks COM is called from a worker
thread (:class:`runner.JobRunner`), never from the GUI thread.
"""

from __future__ import annotations

import importlib
import logging
import os
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from swslicer.core import jobs, outlook
from swslicer.core.config import Settings
from swslicer.core.model import Bom, ExportOptions, ExportResult

log = logging.getLogger("swslicer.ui.services")

CAD_EXTENSIONS = (".sldprt", ".sldasm")
SW_EDIT_MODULE = "swslicer.core.sw_edit"


def explorer_select_command(path: str) -> str:
    """Command line that opens Explorer with ``path`` selected (``explorer /select,"<path>"``)."""
    return f'explorer /select,"{os.path.normpath(path)}"'


def similar_candidates(path: str, limit_files: int = 5000) -> list[str]:
    """CAD files in the folder of ``path`` and in its sibling folders (for "Ähnliche Teile")."""
    folder = Path(path).parent
    dirs = [folder]
    try:
        parent = folder.parent
        if parent != folder:
            dirs += sorted(d for d in parent.iterdir() if d.is_dir() and d != folder)
    except OSError:
        pass
    out: list[str] = []
    for d in dirs:
        try:
            for f in d.iterdir():
                if f.suffix.lower() in CAD_EXTENSIONS and f.is_file():
                    out.append(str(f))
                    if len(out) >= limit_files:
                        return out
        except OSError:
            continue
    return out


class Services:
    """Real implementation (SolidWorks via ``jobs``, PDM via ``PdmReader``, Outlook via COM)."""

    demo = False

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    # --- SolidWorks (read / copy-export) -------------------------------------------------------
    def backend(self, log: Callable[[str], None], progress: Callable[[int, int, str], None],
                cancel: threading.Event) -> jobs.Backend:
        return jobs.Backend.from_settings(self.settings, log=log, progress=progress, cancel=cancel)

    def configurations(self, path: str, backend: jobs.Backend) -> tuple[list[str], str]:
        return jobs.configurations(path, backend)

    def scan(self, path: str, config: str | None, backend: jobs.Backend) -> Bom:
        return jobs.scan(path, backend, self.settings, config)

    def export(self, bom: Bom, keys: set[str], opts: ExportOptions, backend: jobs.Backend,
               forbidden: list[str]) -> ExportResult:
        return jobs.export_checked(bom, keys, opts, backend, forbidden)

    def open_in_slicer(self, result: ExportResult, prefer: str, backend: jobs.Backend) -> list[str]:
        return jobs.open_in_slicer(result, prefer, backend)

    # --- SolidWorks editing (optional module) ---------------------------------------------------
    def sw_edit(self) -> ModuleType | None:
        try:
            return importlib.import_module(SW_EDIT_MODULE)
        except ImportError:
            return None

    def solidworks(self) -> Any:
        from swslicer.core.com import get_running_solidworks
        return get_running_solidworks()

    # --- PDM ----------------------------------------------------------------------------------
    def pdm_reader(self, log: Callable[[str], None]) -> Any:
        from swslicer.core.pdm import PdmReader
        return PdmReader(self.settings.pdm, log=log)

    # --- Outlook / Explorer / files -----------------------------------------------------------
    def compose_mail(self, attachments: list[str], subject: str, body: str) -> Any:
        return outlook.compose_mail(attachments, subject, body)

    def reveal(self, path: str) -> None:
        subprocess.Popen(explorer_select_command(path))   # noqa: S603 - fixed command, quoted path

    def open_folder(self, path: str) -> None:
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606

    def similar_candidates(self, path: str) -> list[str]:
        return similar_candidates(path)


__all__ = ["CAD_EXTENSIONS", "Services", "explorer_select_command", "similar_candidates"]
