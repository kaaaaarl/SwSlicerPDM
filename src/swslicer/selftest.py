"""Self-test of the heavy dependencies, meant for the frozen app (``SwSlicerPDM-Konsole.exe --selftest``).

Every check prints one line (German / English) and the same lines go to
``%TEMP%\\swslicer_selftest.log`` (plus full tracebacks for failures). Exit code 0 when all
checks pass, 1 otherwise. Nothing here touches SolidWorks, PDM or the user's real config file.

Checks: Qt widgets on the real ``windows`` platform plugin, the bundled Qt plugins (styles,
image formats), pythonocc-core (box -> STEP -> STL via :func:`swslicer.core.mesh.step_to_stl`),
pywin32 (COM dispatch + a writable ``gen_py`` cache for ``gencache.EnsureDispatch``), openpyxl
and the config path resolution (:func:`swslicer.core.config.resolve_path`).
"""

from __future__ import annotations

import datetime as _dt
import os
import platform
import sys
import tempfile
import traceback
from collections.abc import Callable
from pathlib import Path

LOG_NAME = "swslicer_selftest.log"


class _Report:
    """Prints and appends every line to the log at once: a native library that kills the process
    (e.g. a missing DLL inside MKL/OCC) still leaves the lines up to the failing check."""

    def __init__(self, log: Path) -> None:
        self.lines: list[str] = []
        self.failed = 0
        self.log: Path | None = log
        try:
            log.write_text("", encoding="utf-8")
        except OSError:
            self.log = None

    def _append(self, text: str) -> None:
        if self.log is not None:
            try:
                with self.log.open("a", encoding="utf-8") as f:
                    f.write(text + "\n")
            except OSError:
                pass

    def out(self, line: str) -> None:
        self.lines.append(line)
        self._append(line)
        stream = sys.stdout
        if stream is not None:
            try:
                print(line, flush=True)
            except (OSError, ValueError, UnicodeError):
                pass

    def check(self, label: str, fn: Callable[[], str]) -> None:
        try:
            info = fn()
        except BaseException as exc:  # noqa: BLE001 - a self-test reports everything
            if isinstance(exc, KeyboardInterrupt):
                raise
            self.failed += 1
            msg = f"{type(exc).__name__}: {exc}".splitlines()[0] if str(exc) else type(exc).__name__
            self.out(f"[FEHLER/FAIL] {label}: {msg}")
            self._append(f"--- {label} ---\n{traceback.format_exc()}")
        else:
            self.out(f"[OK]          {label}: {info}")


def _bundle_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))


def _short(path: str | os.PathLike[str]) -> str:
    """Path relative to the bundle when inside it (keeps the lines short)."""
    p = Path(path)
    try:
        return str(Path("<app>") / p.resolve().relative_to(_bundle_dir().resolve()))
    except (ValueError, OSError):
        return str(p)


# --- checks -------------------------------------------------------------------------------------

_app = None  # keep the QApplication alive between the Qt checks


def _check_qt_widgets() -> str:
    global _app
    from PySide6 import __version__ as pyside_version
    from PySide6.QtCore import QCoreApplication, Qt
    from PySide6.QtWidgets import QApplication, QWidget

    _app = QApplication.instance() or QApplication([sys.argv[0] if sys.argv else "swslicer"])
    platform_name = _app.platformName()
    if platform_name != "windows":
        raise RuntimeError(f"platform plugin is {platform_name!r}, expected 'windows'")
    w = QWidget()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)  # real native window, never visible
    w.resize(120, 80)
    w.show()
    QCoreApplication.processEvents()
    if not w.winId():
        raise RuntimeError("no native window handle")
    w.close()
    w.deleteLater()
    QCoreApplication.processEvents()
    return f"PySide6 {pyside_version}, Plattform/platform '{platform_name}', Fenster/window ok"


def _plugin_dirs() -> list[Path]:
    from PySide6.QtCore import QCoreApplication, QLibraryInfo

    dirs = [Path(p) for p in QCoreApplication.libraryPaths()]
    dirs.append(Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.PluginsPath)))
    seen: list[Path] = []
    for d in dirs:
        if d.is_dir() and d not in seen:
            seen.append(d)
    return seen


def _find_plugin(sub: str, stem: str) -> Path:
    for d in _plugin_dirs():
        for cand in (d / sub).glob(f"{stem}*.dll"):
            return cand
    raise FileNotFoundError(f"{sub}/{stem}.dll not found in {[str(d) for d in _plugin_dirs()]}")


def _check_qt_plugins() -> str:
    from PySide6.QtGui import QImageReader
    from PySide6.QtWidgets import QApplication, QStyleFactory

    qwindows = _find_plugin("platforms", "qwindows")
    styles = [k.lower() for k in QStyleFactory.keys()]
    native = [s for s in ("windows11", "windowsvista") if s in styles]
    if not native:
        raise RuntimeError(f"no native Windows style plugin (styles: {styles})")
    current = QApplication.style().name() if QApplication.instance() else "?"
    formats = sorted(bytes(f).decode() for f in QImageReader.supportedImageFormats())
    missing = [f for f in ("png", "jpg", "ico") if f not in formats]
    if missing:
        raise RuntimeError(f"image formats missing: {missing} (have {formats})")
    return (f"{_short(qwindows)}; Stile/styles {', '.join(native)} (aktiv/active: {current}); "
            f"Bildformate/image formats {', '.join(formats)}")


def _check_occ(tmp: Path) -> str:
    from OCC import VERSION as occ_version
    from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCC.Core.IFSelect import IFSelect_RetDone
    from OCC.Core.STEPControl import STEPControl_AsIs, STEPControl_Writer

    from swslicer.core.mesh import step_to_stl

    box = BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape()
    step = tmp / "selftest_box.step"
    writer = STEPControl_Writer()
    writer.Transfer(box, STEPControl_AsIs)
    if writer.Write(str(step)) != IFSelect_RetDone or not step.is_file():
        raise RuntimeError("STEP write failed")
    stl = Path(step_to_stl(str(step), str(tmp / "selftest_box.stl")))
    data = stl.read_bytes()
    n = int.from_bytes(data[80:84], "little") if len(data) >= 84 else -1
    if n < 12 or len(data) != 84 + 50 * n:
        raise RuntimeError(f"unexpected STL ({len(data)} bytes, {n} triangles)")
    return f"pythonocc-core {occ_version}: Quader/box -> STEP -> STL ({n} Dreiecke/triangles)"


def _check_numpy() -> str:
    """numpy is imported by pythonocc; its BLAS/LAPACK backend DLLs are loaded on first use."""
    import numpy as np

    a = np.arange(1.0, 26.0).reshape(5, 5) + np.eye(5) * 50.0
    if not np.allclose(np.linalg.inv(a) @ a, np.eye(5)):   # LAPACK + BLAS
        raise RuntimeError("inv(a) @ a != I")
    blas = os.environ.get("MKL_THREADING_LAYER")
    backend = f"MKL {blas.lower()}/{os.environ.get('MKL_CBWR', '-').lower()}" if blas else "BLAS"
    return f"numpy {np.__version__} (BLAS/LAPACK ok, {backend})"


def _check_pywin32(tmp: Path) -> str:
    import pythoncom
    import win32com
    import win32com.client
    from win32com.client import gencache

    gen_path = Path(win32com.__gen_path__)
    if getattr(sys, "frozen", False):
        local = Path(os.environ.get("LOCALAPPDATA", "")).resolve()
        if local not in gen_path.resolve().parents:
            raise RuntimeError(f"gen_py cache {gen_path} is not under %LOCALAPPDATA%")
    if gencache.is_readonly:
        raise RuntimeError(f"gen_py cache is read-only ({gen_path})")
    pythoncom.CoInitialize()
    try:
        fso = win32com.client.Dispatch("Scripting.FileSystemObject")
        if not fso.FolderExists(str(tmp)):
            raise RuntimeError("FileSystemObject.FolderExists returned False")
        typed = gencache.EnsureDispatch("Scripting.FileSystemObject")  # writes into gen_py
        if not typed.FolderExists(str(tmp)):
            raise RuntimeError("EnsureDispatch object returned False")
        generated = type(typed).__module__
    finally:
        fso = typed = None
        pythoncom.CoUninitialize()
    return f"COM Dispatch + gencache ok ({generated.rsplit('.', 1)[-1]}), gen_py: {gen_path}"


def _check_openpyxl(tmp: Path) -> str:
    import openpyxl

    path = tmp / "selftest.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Test"
    ws.append(["Teil", "Anzahl"])
    ws.append(["ÄÖÜ-äöü-ß", 3])
    wb.save(path)
    back = openpyxl.load_workbook(path, read_only=True)
    rows = list(back["Test"].iter_rows(values_only=True))
    back.close()
    if rows != [("Teil", "Anzahl"), ("ÄÖÜ-äöü-ß", 3)]:
        raise RuntimeError(f"read back {rows!r}")
    return f"openpyxl {openpyxl.__version__}: xlsx geschrieben+gelesen/written+read"


def _check_config(tmp: Path) -> str:
    from swslicer.core import config

    active = config.resolve_path()
    fake_exe = tmp / "SwSlicerPDM.exe"
    (tmp / config.FILE_NAME).write_text("{}", encoding="utf-8")
    portable = config.resolve_path(frozen=True, executable=str(fake_exe))
    if portable != (tmp / config.FILE_NAME).resolve():
        raise RuntimeError(f"portable mode resolved to {portable}")
    (tmp / config.FILE_NAME).unlink()
    if config.resolve_path(frozen=True, executable=str(fake_exe)) != config.default_path():
        raise RuntimeError("fallback to %APPDATA% failed")
    mode = "portabel/portable" if active.parent == Path(sys.executable).resolve().parent else "%APPDATA%"
    exists = "vorhanden/exists" if active.is_file() else "neu/new"
    return f"{active} ({mode}, {exists})"


def _vc_runtime() -> str:
    """Where the loaded MSVC runtime DLLs come from (informational)."""
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    parts = []
    for name in ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll"):
        h = k32.GetModuleHandleW(name)
        if not h:
            parts.append(f"{name} -")
            continue
        buf = ctypes.create_unicode_buffer(1024)
        k32.GetModuleFileNameW(h, buf, 1024)
        parts.append(f"{name} {_short(buf.value)}")
    return "; ".join(parts)


# --- entry --------------------------------------------------------------------------------------

def run() -> int:
    """Run all checks; 0 when everything passed."""
    log = Path(tempfile.gettempdir()) / LOG_NAME
    rep = _Report(log)
    from swslicer import __version__

    frozen = bool(getattr(sys, "frozen", False))
    rep.out(f"SwSlicerPDM {__version__} Selbsttest/self-test  "
            f"{_dt.datetime.now():%Y-%m-%d %H:%M:%S}")
    rep.out(f"  Python {platform.python_version()} ({platform.architecture()[0]}), "
            f"Windows {platform.version()}, frozen={frozen}")
    rep.out(f"  exe: {sys.executable}")
    with tempfile.TemporaryDirectory(prefix="swslicer_selftest_") as tmp_name:
        tmp = Path(tmp_name)
        rep.check("Qt-Widgets / Qt widgets", _check_qt_widgets)
        rep.check("Qt-Plugins / Qt plugins", _check_qt_plugins)
        rep.check("numpy (BLAS/LAPACK)", _check_numpy)
        rep.check("OpenCASCADE (STEP->STL)", lambda: _check_occ(tmp))
        rep.check("pywin32 / COM", lambda: _check_pywin32(tmp))
        rep.check("openpyxl (Excel)", lambda: _check_openpyxl(tmp))
        rep.check("Konfiguration / config path", lambda: _check_config(tmp))
        rep.check("VC-Laufzeit / VC runtime", _vc_runtime)
    if rep.failed:
        rep.out(f"ERGEBNIS/RESULT: {rep.failed} Prüfung(en) fehlgeschlagen / check(s) failed")
    else:
        rep.out("ERGEBNIS/RESULT: alles ok / all checks passed")
    rep.out(f"  Protokoll/log: {log}" if rep.log else f"  Protokoll nicht schreibbar / cannot write log {log}")
    run.last_lines = list(rep.lines)  # type: ignore[attr-defined]  # for the windowed launcher
    return 1 if rep.failed else 0


if __name__ == "__main__":
    raise SystemExit(run())
