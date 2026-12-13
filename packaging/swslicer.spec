# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: one-folder build ``dist/SwSlicerPDM/``.

    pixi run build        (= pyinstaller packaging/swslicer.spec --noconfirm --clean + zip)

Output::

    dist/SwSlicerPDM/SwSlicerPDM.exe           windowed UI
    dist/SwSlicerPDM/SwSlicerPDM-Konsole.exe   same program with a console (--selftest, logs)
    dist/SwSlicerPDM/config.beispiel.json      defaults; rename to config.json = portable mode
    dist/SwSlicerPDM/_internal/                Python, Qt, OpenCASCADE, pywin32, MSVC runtime

Both exes share one ``_internal`` folder (two EXE() in one COLLECT()). Dependencies are found by
PyInstaller's import + binary (PE import table) analysis of what the code really imports; this
picks exactly the OpenCASCADE ``TK*.dll`` (and tbb/freetype/...) needed by the OCC modules in use
instead of all ~1 GB of the conda env's ``Library/bin``. Run ``python packaging/check_deps.py``
after a build to prove every DLL in the bundle finds its dependencies inside the bundle or in
Windows itself.
"""

import json
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

HERE = Path(SPECPATH).resolve()          # noqa: F821 - injected by PyInstaller
ROOT = HERE.parent
SRC = ROOT / "src"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SRC))

import version_info  # noqa: E402 - packaging/version_info.py

APP = "SwSlicerPDM"
CONSOLE_APP = "SwSlicerPDM-Konsole"
ICON = HERE / "swslicer.ico"             # optional; used when present

# Qt modules a widgets app does not need. They are only bundled when imported anyway; excluding
# them also stops optional imports (e.g. from QtCore hooks) from dragging in QML/WebEngine.
# If the UI starts using one of them, remove it here.
QT_EXCLUDES = [f"PySide6.{m}" for m in (
    "Qt3DAnimation", "Qt3DCore", "Qt3DExtras", "Qt3DInput", "Qt3DLogic", "Qt3DRender",
    "QtAxContainer", "QtBluetooth", "QtCharts", "QtDataVisualization", "QtDBus", "QtDesigner",
    "QtGraphs", "QtGraphsWidgets", "QtHelp", "QtHttpServer", "QtLabsStyleKit", "QtLocation",
    "QtMultimedia", "QtMultimediaWidgets", "QtNetworkAuth", "QtNfc", "QtPdf", "QtPdfWidgets",
    "QtPositioning", "QtQml", "QtQuick", "QtQuick3D", "QtQuickControls2", "QtQuickTest",
    "QtQuickWidgets", "QtRemoteObjects", "QtScxml", "QtSensors", "QtSerialBus", "QtSerialPort",
    "QtSpatialAudio", "QtSql", "QtStateMachine", "QtTest", "QtTextToSpeech", "QtUiTools",
    "QtWebChannel", "QtWebEngineCore", "QtWebEngineQuick", "QtWebEngineWidgets", "QtWebSockets",
    "QtWebView", "scripts",
)]

EXCLUDES = QT_EXCLUDES + [
    # GUI toolkits / scientific stack not used (numpy IS used: OCC.Core.TColStd etc. import it)
    "tkinter", "_tkinter", "matplotlib", "scipy", "pandas", "PIL", "IPython", "jedi",
    # test + dev tooling from the dev environment
    "pytest", "_pytest", "pytestqt", "pluggy", "py", "numpy.tests", "numpy.f2py",
    "win32com.test", "win32com.demos", "win32comext.axdebug", "win32comext.axscript",
    "pythonwin", "win32ui", "win32uiole", "Pythonwin",
    # pythonocc parts not used (viewer, helpers)
    "OCC.Display", "OCC.Extend",
    # never bundle a gen_py cache from the build machine (see rthook_swslicer.py)
    "win32com.gen_py",
    "lib2to3", "pydoc_data", "setuptools", "pkg_resources", "distutils",
]

# Our own package: every module (some are imported lazily inside functions) + its data files.
hiddenimports = collect_submodules("swslicer") + ["swslicer.selftest"]
datas = collect_data_files("swslicer", excludes=["**/__pycache__/**"])

a = Analysis(
    [str(HERE / "launcher.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(HERE / "rthook_swslicer.py")],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,  # keep asserts/docstrings: pywin32 + numpy rely on docstrings
)


# --- trim what the generic hooks collect but this app never loads -------------------------------
# Intel MKL: conda-forge numpy here is linked against libblas/libcblas/liblapack, shims that
# forward to mkl_rt.3.dll, and numpy runs a BLAS sanity check (x.dot(x)) on import - so pythonocc
# (which imports numpy) needs a working MKL. The full MKL is ~600 MB (one kernel DLL per CPU
# generation + threading layers). rthook_swslicer.py pins MKL_THREADING_LAYER=SEQUENTIAL and
# MKL_CBWR=COMPATIBLE, with which MKL loads exactly the DLLs below (~166 MB) on every x64 CPU.
# Nothing here needs fast linear algebra. Smaller alternative: OpenBLAS in the env
# (pixi.toml: libblas = { version = "*", build = "*openblas" }, ~40 MB); the filter then matches
# nothing and the MKL variables are ignored.
_MKL_KEEP = {"mkl_rt.3.dll", "mkl_core.3.dll", "mkl_sequential.3.dll", "mkl_def.3.dll",
             "mkl_vml_cmpt.3.dll"}
_MKL_KERNELS = ("mkl_", "libiomp5md")

# The conda numpy hook also sweeps in the DLLs of numpy's whole conda dependency tree (python's
# tk/sqlite, extra ICU libs, tbb, OpenMP, libxml2 ...). None of these is imported by any bundled
# .pyd/.dll/Qt plugin (checked with a PE import-table walk; OCC here is built without TBB) and
# nothing loads them dynamically. check_deps.py would flag it if that ever changes.
_UNUSED_DLLS = {
    "tcl86t.dll", "tk86t.dll", "sqlite3.dll", "libxml2.dll", "iconv.dll", "charset.dll",
    "icuuc.dll", "icuin.dll", "icudt.dll",  # unversioned duplicates of icu*79.dll
    "icuio79.dll", "icuio.dll", "icutu79.dll", "icutu.dll", "icutest79.dll", "icutest.dll",
    "tbb12.dll", "tbbmalloc.dll", "tbbmalloc_proxy.dll", "tbbbind_2_5.dll", "hwloc-15.dll",
    "tcm.dll", "libomp.dll", "libimalloc.dll",
}


def _keep(dest: str) -> bool:
    d = dest.replace("\\", "/").lower()
    name = d.rsplit("/", 1)[-1]
    if name.startswith(_MKL_KERNELS) and name not in _MKL_KEEP:
        return False
    if "/" not in d and name in _UNUSED_DLLS:
        return False
    if "/translations/" in d and d.endswith(".qm"):
        # Qt's own dialog texts: keep German + English only
        return name.endswith(("_de.qm", "_en.qm"))
    for sub in ("/plugins/qmltooling/", "/plugins/designer/", "/plugins/sqldrivers/",
                "/plugins/multimedia/", "/plugins/position/", "/plugins/sceneparser/",
                "/plugins/renderers/", "/plugins/qmllint/", "/plugins/qmlls/"):
        if sub in d:
            return False
    return True


a.binaries = [e for e in a.binaries if _keep(e[0])]
a.datas = [e for e in a.datas if _keep(e[0])]

pyz = PYZ(a.pure)

common = dict(
    exclude_binaries=True,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                  # UPX'd DLLs trigger antivirus false positives and break Qt plugins
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON) if ICON.is_file() else None,
)

exe_gui = EXE(
    pyz, a.scripts, [],
    name=APP,
    console=False,
    version=version_info.windows_version_info(APP, f"{APP}.exe"),
    **common,
)

exe_console = EXE(
    pyz, a.scripts, [],
    name=CONSOLE_APP,
    console=True,
    version=version_info.windows_version_info(CONSOLE_APP, f"{CONSOLE_APP}.exe"),
    **common,
)

coll = COLLECT(
    exe_gui, exe_console,
    a.binaries, a.datas,
    strip=False,
    upx=False,
    name=APP,
)

# --- config template next to the exes (not config.json: that would switch on portable mode) ---
try:
    from swslicer.core.config import Settings

    template = Settings().to_dict()
    for per_user in ("recent_files", "window", "visible_columns"):
        template.pop(per_user, None)
    out = Path(DISTPATH) / APP / "config.beispiel.json"  # noqa: F821 - injected by PyInstaller
    out.write_text(json.dumps(template, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
except Exception as exc:  # noqa: BLE001 - the template is a convenience, never fail the build
    print(f"WARNING: config.beispiel.json not written: {exc}")
