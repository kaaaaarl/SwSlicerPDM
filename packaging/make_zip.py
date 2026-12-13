"""Zip the built folder: ``dist/SwSlicerPDM/`` -> ``dist/SwSlicerPDM-<version>.zip``.

The zip contains the top-level folder ``SwSlicerPDM/`` so it can be unpacked anywhere.
Run by ``pixi run build`` (after PyInstaller) or alone with ``pixi run dist-zip``.
``--dist DIR`` when PyInstaller was run with ``--distpath DIR`` (e.g. to build on another drive).
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import version_info  # noqa: E402

APP = "SwSlicerPDM"
DIST = version_info.ROOT / "dist"


def make_zip(dist: Path = DIST) -> Path:
    src = dist / APP
    if not (src / f"{APP}.exe").is_file():
        raise SystemExit(f"{src / (APP + '.exe')} fehlt - erst bauen / build first: pixi run build")
    out = dist / f"{APP}-{version_info.version()}.zip"
    tmp = out.with_suffix(".zip.tmp")
    out.unlink(missing_ok=True)  # do not hold old + new zip at once on a nearly full disk
    files = sorted(p for p in src.rglob("*") if p.is_file())
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in files:
            zf.write(p, Path(APP) / p.relative_to(src))
    tmp.replace(out)
    folder = sum(p.stat().st_size for p in files)
    print(f"{out}  ({len(files)} Dateien/files, Ordner/folder {folder / 2**20:.1f} MB, "
          f"zip {out.stat().st_size / 2**20:.1f} MB)")
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    make_zip(Path(args[args.index("--dist") + 1]) if "--dist" in args else DIST)
