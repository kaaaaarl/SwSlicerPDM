"""Clean-machine check of a built bundle: does every DLL find its dependencies?

    pixi run python packaging/check_deps.py [dist/SwSlicerPDM]

Reads the PE import tables (pefile, shipped with PyInstaller) of every .exe/.dll/.pyd in the
bundle. A dependency is fine when it is inside the bundle or part of Windows itself
(``api-ms-win-*``/``ext-ms-*`` API sets, or present in System32 and not a redistributable
runtime). The MSVC/OpenMP runtimes (vcruntime/msvcp/concrt/vcomp) count only when bundled - a
clean PC does not have them in System32. Exit code 1 when anything is missing.
Delay-loaded imports are listed for information only (they are loaded on demand, if at all).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pefile

ROOT = Path(__file__).resolve().parent.parent
REDIST = re.compile(r"^(vcruntime|msvcp|concrt|vcomp|vccorlib|ucrtbased|msvcr(?=\d))\d*", re.I)
SYSTEM32 = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"


def _imports(path: Path) -> tuple[set[str], set[str]]:
    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT"],
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
        hard = {e.dll.decode(errors="replace").lower() for e in getattr(pe, "DIRECTORY_ENTRY_IMPORT", [])}
        # export forwarders ("other.dll.func", e.g. conda's libcblas -> mkl_rt.3.dll) bind at load time
        exports = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
        for sym in exports.symbols if exports else []:
            if sym.forwarder:
                mod = sym.forwarder.decode(errors="replace").rsplit(".", 1)[0].lower()
                hard.add(mod if mod.endswith(".dll") else mod + ".dll")
        delay = {e.dll.decode(errors="replace").lower()
                 for e in getattr(pe, "DIRECTORY_ENTRY_DELAY_IMPORT", [])}
        return hard, delay
    finally:
        pe.close()


def _is_os(name: str) -> bool:
    if name.startswith(("api-ms-win-", "ext-ms-")):
        return True
    return not REDIST.match(name) and (SYSTEM32 / name).is_file()


def check(bundle: Path) -> int:
    files = [p for p in bundle.rglob("*") if p.suffix.lower() in (".dll", ".pyd", ".exe") and p.is_file()]
    present = {p.name.lower() for p in files}
    missing: dict[str, set[str]] = {}
    delay_missing: dict[str, set[str]] = {}
    from_os: set[str] = set()
    for f in files:
        try:
            hard, delay = _imports(f)
        except pefile.PEFormatError:
            continue
        rel = str(f.relative_to(bundle))
        for dep in hard:
            if dep in present:
                continue
            if _is_os(dep):
                from_os.add(dep)
            else:
                missing.setdefault(dep, set()).add(rel)
        for dep in delay:
            if dep not in present and not _is_os(dep):
                delay_missing.setdefault(dep, set()).add(rel)
    redist = sorted(n for n in present if REDIST.match(n))
    print(f"{len(files)} PE-Dateien/files in {bundle}")
    print(f"MSVC-Laufzeit im Paket / bundled runtime: {', '.join(redist) or '-'}")
    print(f"aus Windows / from Windows ({len(from_os)}): "
          f"{', '.join(sorted(n for n in from_os if not n.startswith(('api-ms-', 'ext-ms-'))))}")
    for dep, users in sorted(delay_missing.items()):
        print(f"  info: delay-load {dep} fehlt/missing (used by {sorted(users)[0]}"
              f"{f' +{len(users) - 1}' if len(users) > 1 else ''})")
    for dep, users in sorted(missing.items()):
        print(f"FEHLT/MISSING: {dep} (needed by {', '.join(sorted(users)[:3])}"
              f"{f' +{len(users) - 3}' if len(users) > 3 else ''})")
    print("ERGEBNIS/RESULT:", "ok" if not missing else f"{len(missing)} fehlende/missing DLL(s)")
    return 1 if missing else 0


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "SwSlicerPDM"
    raise SystemExit(check(target))
