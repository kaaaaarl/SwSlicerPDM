"""Small pywin32 helpers for the SolidWorks API (late binding).

pywin32's dynamic dispatch treats SolidWorks methods without arguments as properties
(``doc.GetTitle`` would already be the string). :func:`call` flags the name as a method first,
so every API method is called the same way: ``call(doc, "GetTitle")``. Properties are plain
attributes (``comp.Name2``). Tests pass plain Python fakes; the helpers work on both.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

try:  # Windows + pywin32
    import pythoncom
    import win32com.client as _wc
except ImportError:  # pragma: no cover - other platforms / docs builds
    pythoncom = None
    _wc = None

PROG_ID = "SldWorks.Application"


class Ref:
    """Stand-in for a by-reference argument when pywin32 is missing (tests)."""

    def __init__(self, value: Any = 0) -> None:
        self.value = value


def call(obj: Any, name: str, *args: Any) -> Any:
    """Call API method ``name`` on a COM (or fake) object."""
    flag = getattr(obj, "_FlagAsMethod", None)
    if flag is not None:
        try:
            flag(name)
        except Exception:  # unknown name: let getattr raise the real error
            pass
    return getattr(obj, name)(*args)


def byref_int(value: int = 0) -> Any:
    if _wc is None:
        return Ref(value)
    return _wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, value)


def byref_str(value: str = "") -> Any:
    if _wc is None:
        return Ref(value)
    return _wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BSTR, value)


def byref_bool(value: bool = False) -> Any:
    if _wc is None:
        return Ref(value)
    return _wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, value)


def byref_variant() -> Any:
    if _wc is None:
        return Ref(None)
    return _wc.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_VARIANT, None)


def null_dispatch() -> Any:
    """``Nothing`` for optional object arguments (``SaveAs3`` ExportData / AdvancedSaveAsOptions)."""
    if _wc is None:
        return None
    return _wc.VARIANT(pythoncom.VT_DISPATCH, None)


def out_values(result: Any, refs: list[Any]) -> tuple[Any, list[Any]]:
    """``(return value, [out values])`` of a call with by-reference arguments.

    Depending on the type information pywin32 has, out parameters come back either in the
    by-reference VARIANTs (``.value``) or as a tuple ``(return value, out1, out2, ...)``.
    """
    if isinstance(result, tuple) and len(result) == len(refs) + 1:
        return result[0], list(result[1:])
    return result, [getattr(r, "value", None) for r in refs]


def as_list(value: Any) -> list:
    """SAFEARRAY results arrive as tuples or ``None``."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


@contextmanager
def com_apartment() -> Iterator[None]:
    """Initialise COM for the calling thread (every worker thread needs its own)."""
    if pythoncom is None:
        yield
        return
    pythoncom.CoInitialize()
    try:
        yield
    finally:
        pythoncom.CoUninitialize()


def get_running_solidworks() -> Any:
    """The running SolidWorks (never starts one). Raises ``RuntimeError`` when none runs."""
    if _wc is None:
        raise RuntimeError("pywin32 is not installed")
    try:
        return _wc.GetActiveObject(PROG_ID)
    except Exception as exc:  # pywintypes.com_error
        raise RuntimeError("SolidWorks is not running - start it and open the assembly first") from exc
