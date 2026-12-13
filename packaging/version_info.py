"""Version of the build, read from ``src/swslicer/__init__.py`` (``__version__``) - the one place to bump it.

Used by ``swslicer.spec`` (Windows file version resource of both exes) and ``make_zip.py``
(zip name). Read with a regex, so building never imports the package.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INIT = ROOT / "src" / "swslicer" / "__init__.py"

PRODUCT = "SwSlicerPDM"
COMPANY = ""
DESCRIPTION = "SolidWorks (PDM) -> Slicer Export"


def version() -> str:
    m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", INIT.read_text(encoding="utf-8"), re.M)
    if not m:
        raise RuntimeError(f"no __version__ in {INIT}")
    return m.group(1)


def version_tuple(v: str | None = None) -> tuple[int, int, int, int]:
    """'1.2.3' / '1.2.3rc1' -> (1, 2, 3, 0) for the Windows version resource."""
    nums = [int(x) for x in re.findall(r"\d+", (v or version()).split("+")[0])[:4]]
    return tuple((nums + [0, 0, 0, 0])[:4])  # type: ignore[return-value]


def windows_version_info(internal_name: str, original_filename: str):
    """PyInstaller ``VSVersionInfo`` for one exe (imported lazily: only available inside PyInstaller)."""
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo)

    v = version()
    t = version_tuple(v)
    strings = [
        StringStruct("CompanyName", COMPANY),
        StringStruct("FileDescription", DESCRIPTION),
        StringStruct("FileVersion", v),
        StringStruct("InternalName", internal_name),
        StringStruct("OriginalFilename", original_filename),
        StringStruct("ProductName", PRODUCT),
        StringStruct("ProductVersion", v),
    ]
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=t, prodvers=t, mask=0x3F, flags=0x0, OS=0x40004,
                          fileType=0x1, subtype=0x0, date=(0, 0)),
        kids=[StringFileInfo([StringTable("040704B0", strings)]),   # German, Unicode
              VarFileInfo([VarStruct("Translation", [0x0407, 1200])])],
    )


if __name__ == "__main__":
    print(version())
