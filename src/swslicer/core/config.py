"""User settings, stored as JSON.

Location (:func:`resolve_path`):
1. ``--config <file>`` when given;
2. ``config.json`` next to the frozen exe when it exists (portable mode, ``sys.frozen``);
3. ``%APPDATA%\\SwSlicerPDM\\config.json`` (created with defaults on first run).

Unknown keys are preserved on save. A broken file never crashes the app: it is logged, moved to
``config.json.bad`` and the defaults are used (and written back).
"""

from __future__ import annotations

import copy
import json
import logging
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from swslicer.core.naming import DEFAULT_PATTERN as _NAMING_PATTERN
from swslicer.core.paths import DEFAULT_OUTPUT_ROOT, expand

log = logging.getLogger("swslicer.config")

APP_DIR = "SwSlicerPDM"
FILE_NAME = "config.json"
DEFAULT_SLICER_EXE = r"C:\Program Files\AnycubicSlicerNext\AnycubicSlicerNext.exe"
#: ``<Typ>-<PDM>-<NAV>`` file-name scheme = the tolerant pattern of :mod:`naming` (``-``, ``_`` or a
#: blank as separator, 1-6 letters type code, matched case-insensitively).
DEFAULT_NAME_PATTERN = _NAMING_PATTERN
THEMES = ("hell", "dunkel")


@dataclass
class Settings:
    slicer_exe: str = DEFAULT_SLICER_EXE
    output_root: str = DEFAULT_OUTPUT_ROOT            # %VAR% are expanded when used
    forbidden_output_roots: list[str] = field(default_factory=list)
    type_codes: list[str] = field(default_factory=lambda: ["BG", "ME", "MK", "EE", "EK", "OE", "OK", "MN"])
    dummy_markers: list[str] = field(default_factory=lambda: ["dummy"])
    #: Path substrings (case-insensitive) of library parts that are never printed (Toolbox,
    #: Design Library); such parts never count as "Druck".
    non_print_path_markers: list[str] = field(default_factory=lambda: [
        "\\solidworks data\\", "\\toolbox\\", "\\copiedparts\\", "\\design library\\"])
    print_materials: list[str] = field(default_factory=lambda: [
        "PLA", "PETG", "ABS", "ASA", "TPU", "PA", "PC", "CPE", "HIPS"])
    name_pattern: str = DEFAULT_NAME_PATTERN
    mesh_linear_mm: float = 0.01
    mesh_angular_deg: float = 5.0
    pdm: dict[str, Any] = field(default_factory=dict)  # passed through untouched (see core/pdm.py)
    visible_columns: list[str] | None = None
    recent_files: list[str] = field(default_factory=list)
    window: dict[str, Any] = field(default_factory=dict)       # UI state: geometry, log_collapsed
    # --- UI options / state of the work edition ----------------------------------------------
    theme: str = "hell"                                         # "hell" | "dunkel"
    column_widths: dict[str, Any] = field(default_factory=dict)  # column key -> width in px
    sort: dict[str, Any] = field(default_factory=dict)          # {"column": key, "order": "asc"|"desc"}
    last_source: str = ""
    out_dir: str = ""                                           # "" = <output_root>\<assembly stem>
    formats: list[str] = field(default_factory=lambda: ["step", "stl"])
    full_assembly_step: bool = False
    outlook_subject: str = "STEP-Dateien: {baugruppe}"          # {baugruppe} = assembly file stem
    outlook_body: str = ""

    # not stored: where the settings came from / go to, and keys this version does not know
    path: Path | None = field(default=None, compare=False, repr=False)
    extra: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    # --- (de)serialisation ------------------------------------------------------------------
    @classmethod
    def keys(cls) -> list[str]:
        return [f.name for f in fields(cls) if f.name not in ("path", "extra")]

    def to_dict(self) -> dict[str, Any]:
        data = copy.deepcopy(self.extra)
        data.update({k: copy.deepcopy(getattr(self, k)) for k in self.keys()})
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Settings:
        s = cls()
        known = set(cls.keys())
        for k, v in data.items():
            if k not in known:
                s.extra[k] = v
                continue
            default = getattr(s, k)
            if _type_ok(default, v, k):
                setattr(s, k, float(v) if isinstance(default, float) else v)
            else:
                log.warning("config: ignoring %s=%r (wrong type), using the default", k, v)
        return s

    # --- derived values ---------------------------------------------------------------------
    def output_root_path(self) -> str:
        return expand(self.output_root or DEFAULT_OUTPUT_ROOT)

    def forbidden_roots(self, vault_root: str | None = None) -> list[str]:
        roots = [expand(r) for r in self.forbidden_output_roots if r and str(r).strip()]
        if vault_root:
            roots.append(vault_root)
        return roots

    def add_recent(self, path: str, limit: int = 15) -> None:
        self.recent_files = [path] + [p for p in self.recent_files if os.path.normcase(p) != os.path.normcase(path)]
        del self.recent_files[limit:]

    # --- file I/O ---------------------------------------------------------------------------
    def save(self, path: str | Path | None = None) -> Path:
        """Write the settings (unknown keys kept). Atomic: a temp file is renamed over the old one."""
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError("no config path")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
        self.path = target
        return target


def _type_ok(default: Any, value: Any, key: str) -> bool:
    if key == "visible_columns":
        return value is None or (isinstance(value, list) and all(isinstance(x, str) for x in value))
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(default, list):
        return isinstance(value, list) and all(isinstance(x, str) for x in value)
    if isinstance(default, dict):
        return isinstance(value, dict)
    if isinstance(default, str):
        return isinstance(value, str)
    return True


def default_path() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / APP_DIR / FILE_NAME


def resolve_path(explicit: str | Path | None = None, *, frozen: bool | None = None,
                 executable: str | None = None) -> Path:
    """Where the settings live (see the module docstring)."""
    if explicit:
        return Path(explicit)
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if frozen:
        portable = Path(executable or sys.executable).resolve().parent / FILE_NAME
        if portable.is_file():
            return portable
    return default_path()


def config_arg(argv: Sequence[str]) -> str | None:
    """The value of ``--config <file>`` / ``--config=<file>`` in ``argv`` (None if absent)."""
    for i, a in enumerate(argv):
        if a == "--config" and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--config="):
            return a.split("=", 1)[1]
    return None


def load(path: str | Path | None = None, *, frozen: bool | None = None,
         executable: str | None = None, create: bool = True) -> Settings:
    """Load the settings; never raises for a missing or broken file."""
    target = resolve_path(path, frozen=frozen, executable=executable)
    if not target.exists():
        s = Settings(path=target)
        if create:
            try:
                s.save()
                log.info("config: created %s with defaults", target)
            except OSError as exc:
                log.warning("config: cannot create %s: %s", target, exc)
        return s
    try:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("the top level is not a JSON object")
    except (OSError, ValueError) as exc:
        log.error("config: %s is unreadable (%s); using defaults, the file is kept as %s.bad",
                  target, exc, target.name)
        s = Settings(path=target)
        try:
            os.replace(target, target.with_name(target.name + ".bad"))
            s.save()
        except OSError as exc2:
            log.warning("config: could not keep the broken file: %s", exc2)
        return s
    s = Settings.from_dict(data)
    s.path = target
    return s
