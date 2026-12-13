"""Output locations and the "never write into the vault" guard.

Every file the tool creates lives OUTSIDE the SolidWorks PDM vault. The default output is
``%USERPROFILE%\\Documents\\SwSlicerPDM\\Export\\<assembly stem>``; :func:`ensure_outside` raises
:class:`ForbiddenOutputError` before anything is written when an export directory lies inside a
forbidden root (config ``forbidden_output_roots`` plus the vault root known at runtime).
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

DEFAULT_OUTPUT_ROOT = r"%USERPROFILE%\Documents\SwSlicerPDM\Export"


class ForbiddenOutputError(ValueError):
    """The export directory is inside a forbidden root (e.g. the PDM vault)."""


def expand(path: str) -> str:
    """``%VAR%`` / ``~`` expanded (``%USERPROFILE%`` falls back to the home folder)."""
    if "%USERPROFILE%" in path.upper() and "USERPROFILE" not in os.environ:
        path = path.replace("%USERPROFILE%", str(Path.home()))
    return os.path.expanduser(os.path.expandvars(path))


def default_output_root() -> str:
    return expand(DEFAULT_OUTPUT_ROOT)


def default_out_dir(source: str, output_root: str = "") -> str:
    """``<output_root>\\<source stem>`` (``output_root`` defaults to Documents\\SwSlicerPDM\\Export)."""
    root = expand(output_root) if output_root else default_output_root()
    return str(Path(root) / Path(source).stem)


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(os.path.realpath(expand(str(p))))).rstrip("\\/")


def is_inside(path: str, root: str) -> bool:
    """True when ``path`` is ``root`` or anywhere below it (case-insensitive on Windows)."""
    p, r = _norm(path), _norm(root)
    if not r:
        return False
    return p == r or p.startswith(r + os.sep)


def ensure_outside(out_dir: str, roots: Iterable[str | None]) -> None:
    """Raise :class:`ForbiddenOutputError` when ``out_dir`` lies inside any of ``roots``."""
    for root in roots:
        if root and str(root).strip() and is_inside(out_dir, str(root)):
            raise ForbiddenOutputError(
                f"Exportordner {out_dir} liegt im geschützten Ordner {root} (PDM-Tresor / "
                "gesperrter Ausgabeordner). Bitte einen Ordner außerhalb des Tresors wählen – "
                "es wurde nichts geschrieben.")


def snapshot(files: Iterable[str]) -> dict[str, tuple[int, int]]:
    """``{path: (mtime_ns, size)}`` of the existing files (to prove an export changed nothing)."""
    out: dict[str, tuple[int, int]] = {}
    for f in files:
        try:
            st = os.stat(f)
        except OSError:
            continue
        out[f] = (st.st_mtime_ns, st.st_size)
    return out


def changed(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    return sorted(p for p, v in before.items() if after.get(p) != v)
