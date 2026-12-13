"""PyInstaller runtime hook (runs before the PyInstaller/pywin32 hooks and before ``launcher.py``).

1. pywin32 ``gen_py`` cache: ``gencache.EnsureDispatch`` writes generated typelib wrappers. In a
   frozen app the default would be inside the (possibly read-only, e.g. network share) app folder
   or a shared %TEMP% folder, so it is pinned to ``%LOCALAPPDATA%\\SwSlicerPDM\\gen_py\\<py>``.
   win32com reads ``__gen_path__`` from a pre-registered ``win32com.gen_py`` module, so the module
   is registered here without importing win32com itself (pythoncom's DLLs are only on the search
   path after the pywin32 runtime hook).
2. Environment variables of a developer machine must not redirect the bundled libraries:
   ``OCCT_ESSENTIALS_ROOT`` (pythonocc raises if it points to a missing folder) and the Qt plugin
   paths (an incompatible Qt install's plugins would be loaded).
3. Intel MKL (numpy's BLAS): only the sequential layer and the generic ``mkl_def`` kernel are
   bundled (see the spec), so MKL is told to use exactly those on every CPU. Without this MKL
   would look for e.g. ``mkl_intel_thread``/``mkl_avx2`` and abort the process.
"""


def _setup() -> None:
    import os
    import sys
    import tempfile
    import types

    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    gen = os.path.join(base, "SwSlicerPDM", "gen_py", f"{sys.version_info[0]}.{sys.version_info[1]}")
    try:
        os.makedirs(gen, exist_ok=True)
    except OSError:
        gen = os.path.join(tempfile.gettempdir(), "SwSlicerPDM_gen_py",
                           f"{sys.version_info[0]}.{sys.version_info[1]}")
        os.makedirs(gen, exist_ok=True)
    if "win32com.gen_py" not in sys.modules:
        mod = types.ModuleType("win32com.gen_py")
        mod.__path__ = [gen]
        sys.modules[mod.__name__] = mod

    for var in ("OCCT_ESSENTIALS_ROOT", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH",
                "MKL_ENABLE_INSTRUCTIONS", "MKL_DEBUG_CPU_TYPE"):
        os.environ.pop(var, None)
    os.environ["MKL_THREADING_LAYER"] = "SEQUENTIAL"
    os.environ["MKL_CBWR"] = "COMPATIBLE"


_setup()
del _setup
