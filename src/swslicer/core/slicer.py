"""Anycubic Slicer Next: find the exe and open files in a NEW slicer window.

``open_in_slicer(files)`` launches the exe detached with the files as arguments (STEP works: the
slicer GUI asks for the mesh precision). The running slicer window and its unsaved project are
never touched (``single_instance`` off in the slicer's settings).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Callable

from swslicer.core.config import DEFAULT_SLICER_EXE

DEFAULT_EXE = DEFAULT_SLICER_EXE
MAX_CMDLINE = 32000          # CreateProcess limit is 32767 characters


def _candidates(hint: str) -> list[str]:
    out = [hint, DEFAULT_EXE]
    for env in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            out.append(str(Path(base) / "AnycubicSlicerNext" / "AnycubicSlicerNext.exe"))
    return out


def find_exe(hint: str = "") -> str:
    """The configured exe (``hint``) if it exists, else a standard install location; "" if none."""
    for cand in _candidates(os.path.expandvars(hint) if hint else ""):
        if cand and Path(cand).is_file():
            return cand
    return ""


def open_in_slicer(files: list[str], exe: str = "",
                   popen: Callable[..., Any] = subprocess.Popen) -> Any:
    """Start a new slicer window that loads ``files`` (STEP, STL, 3MF ...), detached."""
    if not files:
        raise ValueError("keine Dateien zum Öffnen")
    exe = find_exe(exe)
    if not exe:
        raise FileNotFoundError("Anycubic Slicer Next nicht gefunden ('slicer_exe' in den Einstellungen setzen)")
    missing = [f for f in files if not Path(f).is_file()]
    if missing:
        raise FileNotFoundError(f"Datei fehlt: {missing[0]}")
    cmd = [exe, *files]
    if len(subprocess.list2cmdline(cmd)) > MAX_CMDLINE:
        raise ValueError(f"zu viele Dateien für ein Slicer-Fenster ({len(files)}); bitte weniger Teile auswählen")
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return popen(cmd, cwd=str(Path(files[0]).parent), creationflags=flags, close_fds=True)
