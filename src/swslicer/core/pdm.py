"""Read-only access to a SolidWorks PDM Professional vault (data card variables, state, versions).

This module only *reads*. It never checks files out or in, never changes a workflow state, never
writes a data card variable and never copies/fetches/moves files. Every COM method call goes
through :func:`_call`, which refuses the names in :data:`FORBIDDEN_METHODS` (and ``CloseFile``
with ``bFlush=True``) before anything reaches PDM. See ``docs/PDM_INTEGRATION.md``.

PDM API used (all late bound through pywin32, ProgID ``ConisioLib.EdmVault``):

* ``IEdmVault5``: ``IsLoggedIn``, ``LoginAuto(vault, 0)``, ``RootFolderPath``,
  ``GetFileFromPath(path)`` (out parameter: parent folder), ``GetFolderFromPath(path)``
* ``IEdmVault8.GetVaultViews(bOnlyLoggedIn)`` - only to guess the vault name from a path
* ``IEdmVariableMgr5``: ``GetFirstVariablePosition()``, ``GetNextVariable(pos)`` - variable list
* ``IEdmFile5``: ``IsLocked``, ``LockedByUser.Name``, ``CurrentState.Name``, ``CurrentRevision``,
  ``CurrentVersion``, ``GetLocalVersionNo(folder id / path)``, ``GetEnumeratorVariable()``,
  ``GetConfigurations()``
* ``IEdmEnumeratorVariable5.GetVar(name, config)`` (out parameter: value)
* ``IEdmStrLst5``: ``GetHeadPosition()``, ``GetNext(pos)``; ``IEdmPos5.IsNull``

Threading: COM objects belong to the thread (apartment) that created them. Create, use and
close one :class:`PdmReader` in the same worker thread. The reader calls
``pythoncom.CoInitialize()`` itself (``init_com=True``); if it is used from another thread it
drops its COM objects and reconnects in that thread (with a log warning).

The module imports nothing from the rest of the project, so it can be used and tested alone.
"""

from __future__ import annotations

import copy
import datetime as _dt
import decimal
import os
import struct
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

# ---------------------------------------------------------------------------------------------
# Read-only guarantee
# ---------------------------------------------------------------------------------------------

#: PDM API methods this module must never call (they modify the vault, the local cache or a
#: data card). :func:`_call` raises ``PermissionError`` for these names and for every name that
#: starts with one of :data:`FORBIDDEN_PREFIXES`. ``CloseFile`` is only allowed as
#: ``CloseFile(False)`` (see :func:`is_forbidden`).
FORBIDDEN_METHODS: frozenset[str] = frozenset(
    {
        # check-out / check-in
        "LockFile",
        "UnlockFile",
        "UnlockFiles",
        "UndoLockFile",
        "UndoLockFiles",
        # workflow
        "ChangeState",
        "ChangeState2",
        "ChangeState3",
        # data card writes
        "SetVar",
        "SetVar2",
        "SetVarEx",
        "Flush",
        "Flush2",
        # local cache ("get latest") and file operations
        "GetFileCopy",
        "GetFileCopy2",
        "AddFile",
        "AddFile2",
        "AddFiles",
        "DeleteFile",
        "DeleteFile2",
        "RenameFile",
        "RenameFileEx",
        "MoveFile",
        "MoveFile2",
        "CopyFile",
        "CopyFile2",
        # batch interfaces (BatchGet, BatchUnlock, BatchUpdate, BatchChangeState, ...) are
        # created through CreateUtility - not needed for reading, so refused completely
        "CreateUtility",
        "CreateBatchUpdate",
        "CommitUpdate",
        "CommitLock",
        "CommitUnlock",
        "CommitGet",
        "CommitStateChange",
    }
)

#: Name prefixes that are refused as well (catches ``ChangeState4``, ``SetVarFoo``, ...).
FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "ChangeState",
    "SetVar",
    "Flush",
    "LockFile",
    "UnlockFile",
    "UndoLock",
    "GetFileCopy",
    "AddFile",
    "DeleteFile",
    "RenameFile",
    "MoveFile",
    "CopyFile",
    "Batch",
    "Commit",
)


def is_forbidden(name: str, args: tuple = ()) -> bool:
    """True if calling PDM method ``name`` with ``args`` could modify anything.

    ``CloseFile(bFlush)`` is only allowed with an explicit falsy ``bFlush``.
    """
    if name == "CloseFile":
        return not args or bool(args[0])
    return name in FORBIDDEN_METHODS or name.startswith(FORBIDDEN_PREFIXES)


# ---------------------------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------------------------

#: Defaults for the ``pdm`` block of the app's ``config.json``. The variable names in ``fields``
#: are GUESSES for a German vault - check them with the "PDM-Diagnose" dump and fix them in the
#: config. Each column key maps to candidate PDM variable names; the first candidate that
#: exists in the vault (case-insensitive) is used.
DEFAULT_PDM_SETTINGS: dict[str, Any] = {
    "enabled": True,
    # "" = derive from the file path (IEdmVault8.GetVaultViews, then the registry); set it
    # explicitly if there are several vault views on the PC or the guess fails.
    "vault_name": "",
    "progid": "ConisioLib.EdmVault",
    # pywin32 binding: "auto" (gencache -> Dispatch -> dynamic), "gencache", "dispatch", "dynamic"
    "binding": "auto",
    "fields": {
        "beschreibung": ["Beschreibung", "Benennung", "Description"],
        "beschreibung2": ["Beschreibung 2", "Beschreibung2", "Benennung 2", "Description2"],
        "material": ["Material", "Werkstoff"],
        "zeichnung": ["Zeichnungsnummer", "Zeichnung", "DrawingNo"],
        "notes": ["Bemerkung", "Notiz", "Kommentar", "Notes"],
        "typ": ["Typ", "Teiletyp"],
        "pdm_nummer": ["PDM-Nummer", "Nummer", "Number"],
        "nav_nummer": ["NAV-Nummer", "NAV", "Artikelnummer"],
    },
    # no value for the configuration -> try "@" (file level); without a configuration:
    # "@" first, then the file's configurations
    "config_fallback": True,
    # "sibling": <same stem>.SLDDRW in the same folder (vault first, then local disk)
    # "variable": the value of the "zeichnung" field  |  "off"
    "drawing_lookup": "sibling",
    # log every failing COM call with details
    "debug": False,
}

DRAWING_LOOKUP_MODES = ("sibling", "variable", "off")

MSG_STALE = "Lokale Kopie veraltet/fehlt – in PDM 'Neueste Version holen'"
MSG_LOGIN_HINT = (
    "Bitte einmal im Windows Explorer die Tresoransicht öffnen und sich anmelden "
    "(gleicher Windows-Benutzer), dann neu verbinden."
)

HRESULT_CLASS_NOT_REGISTERED = -2147221164  # 0x80040154 REGDB_E_CLASSNOTREG
HRESULT_INVALID_CLASS_STRING = -2147221005  # 0x800401F3 CO_E_CLASSSTRING
HRESULT_PARAM_NOT_OPTIONAL = -2147352561  # 0x8002000F DISP_E_PARAMNOTOPTIONAL
HRESULT_BAD_PARAM_COUNT = -2147352562  # 0x8002000E DISP_E_BADPARAMCOUNT


def merge_settings(user: dict | None) -> dict:
    """``DEFAULT_PDM_SETTINGS`` overlaid with the user's ``pdm`` block.

    ``fields`` is merged per column key (a user key replaces that key's candidate list; a
    single string is accepted instead of a list; ``[]`` disables a column). Unknown keys are
    kept so newer config files do not break older builds.
    """
    out = copy.deepcopy(DEFAULT_PDM_SETTINGS)
    user = dict(user or {})
    fields = user.pop("fields", None)
    out.update(user)
    if isinstance(fields, dict):
        for key, cands in fields.items():
            if cands is None:
                cands = []
            elif isinstance(cands, str):
                cands = [cands]
            out["fields"][str(key)] = [str(c) for c in cands if str(c).strip()]
    if out.get("drawing_lookup") not in DRAWING_LOOKUP_MODES:
        out["drawing_lookup"] = "sibling"
    return out


# ---------------------------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------------------------


@dataclass
class PdmFileInfo:
    """What the vault knows about one file. Empty strings / ``None`` mean "unknown"."""

    in_vault: bool
    checked_out_by: str = ""  # IEdmFile5.IsLocked -> LockedByUser.Name
    state: str = ""  # CurrentState.Name
    revision: str = ""  # CurrentRevision
    version_local: int | None = None  # GetLocalVersionNo(folder)
    version_latest: int | None = None  # CurrentVersion
    drawing: str = ""  # path of the drawing found ("" = none)
    vars: dict[str, str] = field(default_factory=dict)  # column key -> value
    errors: list[str] = field(default_factory=list)  # German messages for the UI

    @property
    def outdated(self) -> bool:
        """True if the local copy is missing or older than the latest vault version."""
        return any(e.startswith(MSG_STALE) for e in self.errors)


# ---------------------------------------------------------------------------------------------
# COM helpers
# ---------------------------------------------------------------------------------------------

try:  # Windows + pywin32
    import pythoncom as _pythoncom
except ImportError:  # pragma: no cover - other platforms / docs builds
    _pythoncom = None


class PdmConnectError(RuntimeError):
    """Connecting to the vault failed; the message is German and meant for the user."""


def _call(obj: Any, name: str, *args: Any) -> Any:
    """Call COM method ``name`` on ``obj`` - the single choke point for all PDM method calls.

    Refuses forbidden (writing) methods. Flags the name as a method first, because pywin32's
    dynamic dispatch otherwise treats argument-less methods as properties.
    """
    if is_forbidden(name, args):
        raise PermissionError(f"PDM-Methode '{name}' ist gesperrt (das Tool arbeitet nur lesend)")
    flag = getattr(obj, "_FlagAsMethod", None)
    if flag is not None:
        try:
            flag(name)
        except Exception:
            pass
    return getattr(obj, name)(*args)


def _prop(obj: Any, name: str, default: Any = None) -> Any:
    """Read a COM property; any error -> ``default``."""
    if obj is None:
        return default
    try:
        value = getattr(obj, name)
    except Exception:
        return default
    return default if value is None else value


def _has_method(obj: Any, name: str) -> bool:
    if obj is None:
        return False
    flag = getattr(obj, "_FlagAsMethod", None)
    if flag is not None:
        try:
            flag(name)
        except Exception:
            pass
    try:
        return callable(getattr(obj, name))
    except Exception:
        return False


def _hresult(exc: BaseException) -> int | None:
    """HRESULT of a ``pywintypes.com_error`` (or a fake with ``.hresult``)."""
    hr = getattr(exc, "hresult", None)
    if isinstance(hr, int):
        return hr
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], int):
        return args[0]
    return None


def com_message(exc: BaseException) -> str:
    """Short readable text for a COM exception (HRESULT in hex + source message)."""
    hr = _hresult(exc)
    parts: list[str] = []
    if hr is not None:
        parts.append(f"0x{hr & 0xFFFFFFFF:08X}")
    args = getattr(exc, "args", ())
    # com_error.args = (hresult, text, excepinfo, argerror); excepinfo[2] is the source message
    if len(args) >= 3 and isinstance(args[2], tuple) and len(args[2]) >= 3 and args[2][2]:
        parts.append(str(args[2][2]).strip())
    elif len(args) >= 2 and isinstance(args[1], str):
        parts.append(args[1].strip())
    elif str(exc):
        parts.append(str(exc))
    return " ".join(p for p in parts if p) or exc.__class__.__name__


def _byref_variant() -> Any:
    """By-reference VARIANT for an out parameter (only needed for dynamic dispatch)."""
    if _pythoncom is None:
        return None
    import win32com.client as wc

    return wc.VARIANT(_pythoncom.VT_BYREF | _pythoncom.VT_VARIANT, None)


def _byref_dispatch() -> Any:
    if _pythoncom is None:
        return None
    import win32com.client as wc

    return wc.VARIANT(_pythoncom.VT_BYREF | _pythoncom.VT_DISPATCH, None)


def _variant_value(v: Any) -> Any:
    return getattr(v, "value", None) if v is not None else None


def to_text(value: Any) -> str:
    """Card variable value (VARIANT) -> display string.

    ``None`` -> "", bool -> "Ja"/"Nein", integral floats without ".0", dates as ``dd.mm.yyyy``
    (plus ``HH:MM`` if the time is not midnight), arrays joined with "; ".
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Ja" if value else "Nein"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:  # NaN
            return ""
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return f"{value:.10g}"
    if isinstance(value, decimal.Decimal):
        return format(value.normalize(), "f") if value == value.to_integral() else str(value)
    if isinstance(value, _dt.datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.strftime("%d.%m.%Y")
        return value.strftime("%d.%m.%Y %H:%M")
    if isinstance(value, _dt.date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace").strip()
    if isinstance(value, (list, tuple)):
        return "; ".join(t for t in (to_text(v) for v in value) if t)
    return str(value).strip()


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _is_under(path: str, root: str) -> bool:
    p, r = _norm(path), _norm(root).rstrip("\\/")
    return p == r or p.startswith(r + os.sep)


def _python_bits() -> int:
    return struct.calcsize("P") * 8


def default_dispatch(progid: str, binding: str = "auto") -> Any:
    """Create the vault COM object with pywin32.

    ``auto`` tries ``gencache.EnsureDispatch`` (typed, out parameters come back as tuples),
    then ``Dispatch``, then ``dynamic.Dispatch``. Raises :class:`PdmConnectError` with a German
    explanation (PDM client missing, 32/64-bit mismatch, ...).
    """
    try:
        import win32com.client as wc
        import win32com.client.dynamic as wcd
    except ImportError as exc:
        raise PdmConnectError(f"pywin32 ist nicht installiert ({exc})") from exc

    def _gencache(p: str) -> Any:
        return wc.gencache.EnsureDispatch(p)

    attempts: list[tuple[str, Callable[[str], Any]]] = {
        "gencache": [("gencache", _gencache)],
        "dispatch": [("Dispatch", wc.Dispatch)],
        "dynamic": [("dynamic", wcd.Dispatch)],
    }.get(binding, [("gencache", _gencache), ("Dispatch", wc.Dispatch), ("dynamic", wcd.Dispatch)])

    errors: list[tuple[str, BaseException]] = []
    for label, fn in attempts:
        try:
            return fn(progid)
        except Exception as exc:  # pywintypes.com_error, makepy problems, ...
            errors.append((label, exc))
    raise PdmConnectError(_explain_dispatch_errors(progid, errors))


def _explain_dispatch_errors(progid: str, errors: list[tuple[str, BaseException]]) -> str:
    codes = {_hresult(e) for _, e in errors}
    detail = "; ".join(f"{label}: {com_message(e)}" for label, e in errors)
    if HRESULT_CLASS_NOT_REGISTERED in codes:
        return (
            f"PDM-Client nicht gefunden: 'Klasse nicht registriert' (0x80040154) für '{progid}'. "
            f"Entweder ist der SOLIDWORKS PDM Client nicht installiert oder die Bitness passt "
            f"nicht (dieses Python ist {_python_bits()}-bit, der PDM-Client muss gleich sein). [{detail}]"
        )
    if HRESULT_INVALID_CLASS_STRING in codes:
        return (
            f"ProgID '{progid}' unbekannt (0x800401F3) – SOLIDWORKS PDM Client nicht installiert "
            f"oder Einstellung pdm.progid falsch. [{detail}]"
        )
    return f"PDM-COM-Objekt '{progid}' konnte nicht erzeugt werden. [{detail}]"


def _cast(obj: Any, method: str, interfaces: Iterable[str]) -> Any:
    """``obj`` if it has ``method``; otherwise try ``win32com.client.CastTo`` to each interface."""
    if _has_method(obj, method):
        return obj
    try:
        from win32com.client import CastTo
    except ImportError:
        return None
    for iface in interfaces:
        try:
            cast = CastTo(obj, iface)
        except Exception:
            continue
        if _has_method(cast, method):
            return cast
    return None


def _first_com_obj(res: Any, attr: str) -> Any:
    """Pick the object with attribute ``attr`` out of a COM result that may be a tuple."""
    if isinstance(res, tuple):
        for item in res:
            if item is not None and not isinstance(item, (bool, int, str)) and _prop(item, attr) is not None:
                return item
        return None
    return res


def _str_list(lst: Any, limit: int = 10000) -> list[str]:
    """IEdmStrLst5 -> list of str (GetHeadPosition / GetNext). Tuples / lists pass through."""
    if lst is None:
        return []
    if isinstance(lst, (list, tuple)):
        return [str(x) for x in lst if x is not None]
    out: list[str] = []
    pos = _call(lst, "GetHeadPosition")
    while pos is not None and not _prop(pos, "IsNull", True) and len(out) < limit:
        res = _call(lst, "GetNext", pos)
        if isinstance(res, tuple):  # (string, pos) if pywin32 returns the in/out position
            if len(res) > 1 and res[1] is not None and not isinstance(res[1], str):
                pos = res[1]
            res = res[0]
        out.append(str(res))
    return out


# ---------------------------------------------------------------------------------------------
# Vault view discovery (only used when settings["vault_name"] is empty)
# ---------------------------------------------------------------------------------------------

_REG_DATABASES = r"SOFTWARE\SolidWorks\Applications\PDMWorks Enterprise\Databases"


def registry_vault_views() -> list[tuple[str, str]]:
    """``(vault name, local view path)`` from the registry - a GUESS at the PDM client's layout.

    The PDM client keeps one subkey per vault view under
    ``HK{LM,CU}\\SOFTWARE\\SolidWorks\\Applications\\PDMWorks Enterprise\\Databases`` with a
    ``Location`` value. Missing keys simply give an empty list.
    """
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return []
    out: list[tuple[str, str]] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            key = winreg.OpenKey(hive, _REG_DATABASES)
        except OSError:
            continue
        with key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(key, name) as sub:
                        loc, _ = winreg.QueryValueEx(sub, "Location")
                except OSError:
                    continue
                if loc and (name, str(loc)) not in out:
                    out.append((name, str(loc)))
    return out


# ---------------------------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------------------------


class PdmReader:
    """Read-only access to one PDM vault, with per-reader caches.

    ``settings`` is the ``pdm`` block of the app config (merged with
    :data:`DEFAULT_PDM_SETTINGS`), ``log`` a ``callable(str)``, ``dispatch`` an optional
    ``callable(progid) -> vault object`` (tests inject a fake; default:
    :func:`default_dispatch`). ``init_com`` calls ``pythoncom.CoInitialize()`` in the thread
    that connects (balanced in :meth:`close`).

    One vault per reader: files in another vault view are reported as "not in the vault".
    Use the reader from one thread only.
    """

    def __init__(
        self,
        settings: dict | None = None,
        log: Callable[[str], Any] | None = print,
        dispatch: Callable[[str], Any] | None = None,
        init_com: bool = True,
    ) -> None:
        self.settings = merge_settings(settings)
        self._log_fn = log or (lambda _msg: None)
        self._dispatch = dispatch
        self._init_com = init_com
        #: why the last :meth:`connect` failed (German, for the UI); "" when connected
        self.reason = ""
        #: name of the vault actually used
        self.vault_name = ""
        self._vault: Any = None
        self._vault_obj: Any = None  # created, maybe not logged in yet
        self._root: str | None = None
        self._thread: int | None = None
        self._com_thread: int | None = None
        self._failed = False  # non-retryable connect failure (don't retry for every file)
        self._var_names: dict[str, str] | None = None  # lower-case name -> exact vault name
        self._var_list_ok = False
        self._resolved: dict[str, list[str]] = {}
        self._warned: set[str] = set()
        self._files: dict[str, tuple[Any, Any]] = {}  # norm path -> (IEdmFile5|None, IEdmFolder5|None)
        self._enums: dict[str, Any] = {}
        self._configs: dict[str, list[str]] = {}

    # ---------------------------------------------------------------- logging
    def _log(self, msg: str) -> None:
        try:
            self._log_fn(msg)
        except Exception:
            pass

    def _warn_once(self, key: str, msg: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            self._log(msg)

    def _debug(self, msg: str) -> None:
        if self.settings.get("debug"):
            self._log(f"[PDM debug] {msg}")

    # ---------------------------------------------------------------- connection
    @property
    def enabled(self) -> bool:
        return bool(self.settings.get("enabled", True))

    @property
    def connected(self) -> bool:
        """True after a successful :meth:`connect` (in the current thread)."""
        return self._vault is not None and self._thread == threading.get_ident()

    @property
    def root(self) -> str | None:
        """Local root folder of the vault view (``IEdmVault5.RootFolderPath``) or ``None``.

        The app uses it to refuse export folders inside the vault.
        """
        return self._root

    def path_in_vault(self, path: str) -> bool:
        """True if ``path`` lies inside the vault view (by path only, no PDM call)."""
        return bool(self._root) and _is_under(path, self._root)

    def connect(self, path_hint: str | None = None) -> bool:
        """Create the vault COM object and log in with ``LoginAuto`` (Windows/PDM session).

        Never asks for or stores a password. ``path_hint`` (a file in the vault) is used to
        pick the vault view when ``vault_name`` is empty. Returns ``False`` and sets
        :attr:`reason` if PDM is disabled, the client is not installed, the vault name cannot
        be determined or the login fails. Failures that would repeat for every file are
        remembered (call :meth:`close` or :meth:`reset` to try again).
        """
        if not self.enabled:
            self.reason = "PDM ist deaktiviert (Einstellung pdm.enabled = false)"
            return False
        if self._vault is not None:
            if self._thread == threading.get_ident():
                return True
            self._log(
                "PDM: Reader wird aus einem anderen Thread benutzt – COM-Objekte werden in diesem "
                "Thread neu erzeugt (einen Reader pro Worker-Thread verwenden)."
            )
            self._drop_com()
        if self._failed:
            return False
        self._co_initialize()
        try:
            if self._vault_obj is None or self._thread != threading.get_ident():
                self._vault_obj = self._create_vault()
                self._thread = threading.get_ident()
        except PdmConnectError as exc:
            return self._fail(str(exc), permanent=True)
        except Exception as exc:  # dispatch callable raised something unexpected
            return self._fail(_explain_dispatch_errors(self.settings["progid"], [("dispatch", exc)]), True)

        vault = self._vault_obj
        name = str(self.settings.get("vault_name") or "").strip()
        if not name:
            name = self._guess_vault_name(vault, path_hint) or ""
            if not name:
                views = self.list_vault_views()
                listed = ", ".join(f"'{n}' ({p})" for n, p in views) or "keine gefunden"
                return self._fail(
                    "Tresorname unbekannt – bitte pdm.vault_name in der config.json setzen. "
                    f"Gefundene Tresoransichten: {listed}",
                    permanent=path_hint is not None,
                )

        if not self._is_logged_in(vault):
            try:
                _call(vault, "LoginAuto", name, 0)
            except Exception as exc:
                return self._fail(
                    f"Tresor '{name}': nicht angemeldet (LoginAuto: {com_message(exc)}). {MSG_LOGIN_HINT}",
                    permanent=True,
                )
            if not self._is_logged_in(vault, default=True):
                return self._fail(f"Tresor '{name}': nicht angemeldet. {MSG_LOGIN_HINT}", permanent=True)

        root = _prop(vault, "RootFolderPath", None)
        self._root = str(root) if root else None
        self._vault = vault
        self.vault_name = name
        self.reason = ""
        self._log(f"PDM: verbunden mit Tresor '{name}' ({self._root or 'Stammordner unbekannt'})")
        return True

    def _is_logged_in(self, vault: Any, default: bool = False) -> bool:
        try:
            return bool(getattr(vault, "IsLoggedIn"))
        except Exception:
            return default

    def _fail(self, reason: str, permanent: bool) -> bool:
        self.reason = reason
        self._failed = permanent
        self._warn_once("connect:" + reason, f"PDM: {reason}")
        return False

    def _create_vault(self) -> Any:
        progid = self.settings.get("progid") or DEFAULT_PDM_SETTINGS["progid"]
        if self._dispatch is not None:
            return self._dispatch(progid)
        return default_dispatch(progid, str(self.settings.get("binding") or "auto"))

    def _co_initialize(self) -> None:
        if not self._init_com or _pythoncom is None:
            return
        ident = threading.get_ident()
        if self._com_thread == ident:
            return
        try:
            _pythoncom.CoInitialize()
            self._com_thread = ident
        except Exception as exc:  # RPC_E_CHANGED_MODE: thread already MTA - usable as is
            self._debug(f"CoInitialize: {com_message(exc)}")

    def _drop_com(self) -> None:
        self._vault = None
        self._vault_obj = None
        self._files.clear()
        self._enums.clear()
        self._configs.clear()

    def reset(self) -> None:
        """Forget cached files, the variable list and earlier connect failures."""
        self._drop_com()
        self._failed = False
        self._var_names = None
        self._var_list_ok = False
        self._resolved.clear()
        self._warned.clear()
        self.reason = ""

    def clear_cache(self) -> None:
        """Forget cached file objects (e.g. after the user got the latest version)."""
        self._files.clear()
        self._enums.clear()
        self._configs.clear()

    def close(self) -> None:
        """Release all COM objects; ``CoUninitialize`` if this reader initialised COM here."""
        self.reset()
        self._root = None
        if self._com_thread is not None and self._com_thread == threading.get_ident() and _pythoncom:
            try:
                _pythoncom.CoUninitialize()
            except Exception:
                pass
        self._com_thread = None
        self._thread = None

    def __enter__(self) -> "PdmReader":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---------------------------------------------------------------- vault views
    def list_vault_views(self) -> list[tuple[str, str]]:
        """Local vault views on this PC as ``(vault name, root path)``.

        Uses ``IEdmVault8.GetVaultViews`` if possible, otherwise the registry
        (:func:`registry_vault_views`). Never raises.
        """
        views: list[tuple[str, str]] = []
        vault = self._vault_obj
        try:
            if vault is not None:
                v8 = _cast(vault, "GetVaultViews", ("IEdmVault8", "IEdmVault9", "IEdmVault11"))
                if v8 is not None:
                    res = None
                    for args in ((False,), (None, False)):
                        try:
                            res = _call(v8, "GetVaultViews", *args)
                            break
                        except Exception as exc:
                            self._debug(f"GetVaultViews{args}: {com_message(exc)}")
                    views = self._parse_views(res)
        except Exception as exc:
            self._debug(f"GetVaultViews: {com_message(exc)}")
        if not views:
            try:
                views = registry_vault_views()
            except Exception:
                views = []
        return views

    @staticmethod
    def _parse_views(res: Any) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []

        def visit(item: Any, depth: int = 0) -> None:
            if item is None or depth > 3:
                return
            if isinstance(item, (list, tuple)):
                for sub in item:
                    visit(sub, depth + 1)
                return
            name = _prop(item, "mbsVaultName") or _prop(item, "VaultName")
            path = _prop(item, "mbsPath") or _prop(item, "Path")
            if name and path:
                out.append((str(name), str(path)))

        visit(res)
        return out

    def _guess_vault_name(self, vault: Any, path_hint: str | None) -> str | None:
        views = self.list_vault_views()
        if path_hint:
            best = ""
            name = None
            for vname, vpath in views:
                if _is_under(path_hint, vpath) and len(vpath) > len(best):
                    best, name = vpath, vname
            if name:
                return name
        if len(views) == 1:
            return views[0][0]
        return None

    # ---------------------------------------------------------------- variable list
    def _load_variables(self) -> None:
        """Read all variable names of the vault once (IEdmVariableMgr5)."""
        if self._var_names is not None:
            return
        names: dict[str, str] = {}
        mgr = _cast(
            self._vault,
            "GetFirstVariablePosition",
            ("IEdmVariableMgr5", "IEdmVariableMgr6", "IEdmVariableMgr7"),
        )
        if mgr is None:
            self._warn_once(
                "varmgr",
                "PDM: Variablenliste des Tresors nicht lesbar (IEdmVariableMgr5 nicht erreichbar) – "
                "Feldnamen werden ungeprüft und mit exakter Schreibweise verwendet.",
            )
        else:
            try:
                pos = _call(mgr, "GetFirstVariablePosition")
                last = None
                steps = 0
                while pos is not None and not _prop(pos, "IsNull", True) and steps < 20000:
                    steps += 1
                    var = _first_com_obj(_call(mgr, "GetNextVariable", pos), "Name")
                    name = str(_prop(var, "Name", "") or "")
                    if not name:
                        continue
                    if name == last:  # position does not advance -> stop instead of looping
                        self._debug("GetNextVariable liefert dieselbe Variable erneut – Abbruch")
                        break
                    last = name
                    names.setdefault(name.lower(), name)
            except Exception as exc:
                self._warn_once(
                    "varmgr",
                    f"PDM: Variablenliste konnte nicht gelesen werden ({com_message(exc)}) – "
                    "Feldnamen werden ungeprüft verwendet.",
                )
                names = {}
        self._var_names = names
        self._var_list_ok = bool(names)
        if names:
            self._debug(f"{len(names)} Variablen im Tresor")

    def variable_names(self) -> list[str]:
        """All variable names of the vault (empty if the list is not readable)."""
        if not self.connected:
            return []
        self._load_variables()
        return sorted((self._var_names or {}).values(), key=str.lower)

    def _resolve(self, key: str) -> list[str]:
        """Vault variable names to try for column ``key`` (first existing candidate wins)."""
        if key in self._resolved:
            return self._resolved[key]
        self._load_variables()
        cands = [c for c in self.settings["fields"].get(key, []) if c.strip()]
        if not self._var_list_ok:
            result = cands  # unverified: try them in order, first one with a value wins
        else:
            result = []
            for cand in cands:
                exact = self._var_names.get(cand.strip().lower())  # type: ignore[union-attr]
                if exact:
                    result = [exact]
                    break
            if not result and cands:
                avail = sorted(self._var_names.values(), key=str.lower)  # type: ignore[union-attr]
                shown = ", ".join(avail[:80]) + (f", … (+{len(avail) - 80})" if len(avail) > 80 else "")
                self._warn_once(
                    "field:" + key,
                    "PDM-Variable "
                    + " / ".join(f"'{c}'" for c in cands)
                    + f" nicht gefunden (Spalte '{key}') – verfügbare Variablen: {shown}",
                )
        self._resolved[key] = result
        return result

    # ---------------------------------------------------------------- file lookup
    def _get_file(self, path: str) -> tuple[Any, Any]:
        """``(IEdmFile5 | None, IEdmFolder5 | None)`` for a local path, cached per reader."""
        key = _norm(path)
        if key in self._files:
            return self._files[key]
        file, folder = self._file_from_path(path)
        if file is not None and folder is None:
            try:
                folder = _call(self._vault, "GetFolderFromPath", os.path.dirname(path))
            except Exception as exc:
                self._debug(f"GetFolderFromPath: {com_message(exc)}")
        self._files[key] = (file, folder)
        return file, folder

    def _file_from_path(self, path: str) -> tuple[Any, Any]:
        """``GetFileFromPath`` copes with typed (tuple) and dynamic (out VARIANT) pywin32 binding."""
        vault = self._vault
        try:
            res = _call(vault, "GetFileFromPath", path)
        except Exception as first:
            hr = _hresult(first)
            if hr not in (HRESULT_PARAM_NOT_OPTIONAL, HRESULT_BAD_PARAM_COUNT) and not isinstance(first, TypeError):
                raise
            out = _byref_dispatch()
            res = _call(vault, "GetFileFromPath", path, out)
            if not isinstance(res, tuple):
                res = (res, _variant_value(out))
        if isinstance(res, tuple):
            file = res[0] if len(res) > 0 else None
            folder = res[1] if len(res) > 1 else None
            return file, folder
        return res, None

    def _enumerator(self, path: str, file: Any) -> Any:
        key = _norm(path)
        if key not in self._enums:
            try:
                self._enums[key] = _call(file, "GetEnumeratorVariable")
            except Exception as first:
                try:
                    self._enums[key] = _call(file, "GetEnumeratorVariable", "")
                except Exception:
                    raise first
        return self._enums[key]

    def _file_configs(self, path: str, file: Any) -> list[str]:
        key = _norm(path)
        if key not in self._configs:
            lst = None
            for args in ((), (0,)):
                try:
                    lst = _call(file, "GetConfigurations", *args)
                    break
                except Exception as exc:
                    self._debug(f"GetConfigurations{args}: {com_message(exc)}")
            if isinstance(lst, tuple) and lst and not isinstance(lst[0], str):
                lst = _first_com_obj(lst, "Count") or lst[0]
            try:
                self._configs[key] = [c for c in _str_list(lst) if c]
            except Exception as exc:
                self._debug(f"Konfigurationsliste: {com_message(exc)}")
                self._configs[key] = []
        return self._configs[key]

    def _get_var(self, enum: Any, name: str, config: str) -> str:
        """``IEdmEnumeratorVariable5.GetVar(name, config, out value)`` -> text ("" = no value)."""
        try:
            res = _call(enum, "GetVar", name, config)
        except Exception as first:
            out = _byref_variant()
            if out is None:
                raise
            try:
                res = _call(enum, "GetVar", name, config, out)
            except Exception:
                raise first
            if not isinstance(res, tuple):
                res = (res, _variant_value(out))
        if isinstance(res, tuple):
            if not res:
                return ""
            if len(res) >= 2:
                ok, value = res[0], res[1]
                if ok is False and value in (None, ""):
                    return ""
                return to_text(value)
            return to_text(res[0])
        if isinstance(res, bool):
            # Only the success flag came back - the out value was lost (dynamic binding without
            # type info). Try once more with an explicit by-ref VARIANT.
            out = _byref_variant()
            if out is None:
                return ""
            try:
                _call(enum, "GetVar", name, config, out)
            except Exception:
                return ""
            return to_text(_variant_value(out))
        return to_text(res)

    def _read_var(self, path: str, file: Any, enum: Any, name: str, config: str | None) -> str:
        """Value of one variable with the configuration fallback rules."""
        cfg = self._config_name(config)
        fallback = bool(self.settings.get("config_fallback", True))
        tried: list[str] = []
        order = [cfg] if cfg != "@" else ["@"]
        if fallback and cfg != "@":
            order.append("@")
        for c in order:
            tried.append(c)
            value = self._get_var_safe(enum, name, c)
            if value:
                return value
        if fallback and config is None:
            for c in self._file_configs(path, file):
                if c in tried:
                    continue
                value = self._get_var_safe(enum, name, c)
                if value:
                    return value
        return ""

    def _get_var_safe(self, enum: Any, name: str, config: str) -> str:
        try:
            return self._get_var(enum, name, config)
        except PermissionError:
            raise
        except Exception as exc:
            self._warn_once(
                f"getvar:{name.lower()}",
                f"PDM: Variable '{name}' nicht lesbar ({com_message(exc)}) – Name prüfen (PDM-Diagnose)",
            )
            return ""

    def _config_name(self, config: str | None) -> str:
        """``None``/"" -> "@" (file level). "Name@Something" -> "Name" (logged once)."""
        if not config or not str(config).strip():
            return "@"
        cfg = str(config).strip()
        if cfg != "@" and "@" in cfg:
            base = cfg.split("@", 1)[0].strip()
            self._warn_once(
                "cfg@" + cfg,
                f"PDM: Konfigurationsname '{cfg}' enthält '@' – verwendet wird '{base or '@'}'",
            )
            return base or "@"
        return cfg

    # ---------------------------------------------------------------- public reads
    def info(self, path: str, config: str | None = None) -> PdmFileInfo:
        """Everything the table needs for one file. Never raises; problems go to ``.errors``.

        ``config`` is the SolidWorks configuration whose card values are read (``None`` = file
        level "@"). ``vars`` always contains every configured column key ("" if no value).
        """
        info = PdmFileInfo(in_vault=False, vars={k: "" for k in self.settings["fields"]})
        if not self.enabled:
            return info
        try:
            if not self.connect(path):
                info.errors.append(f"PDM nicht verbunden: {self.reason}")
                return info
            self._fill(info, path, config)
        except PermissionError as exc:  # a forbidden call was attempted - must never happen
            info.errors.append(str(exc))
            self._log(f"PDM: {exc}")
        except Exception as exc:
            info.errors.append(f"PDM-Fehler: {com_message(exc)}")
            self._debug(f"info({path!r}): {exc!r}")
        return info

    def _fill(self, info: PdmFileInfo, path: str, config: str | None) -> None:
        path = os.path.abspath(path)
        if self._root and not _is_under(path, self._root):
            info.errors.append(f"Nicht im PDM-Tresor (Datei liegt außerhalb von {self._root})")
            return
        try:
            file, folder = self._get_file(path)
        except Exception as exc:
            info.errors.append(f"PDM: Datei nicht abrufbar ({com_message(exc)})")
            return
        if file is None:
            info.errors.append(
                "Nicht im PDM-Tresor gefunden (nicht eingecheckt, lokal angelegt oder keine Leserechte)"
            )
            return
        info.in_vault = True

        def guarded(label: str, fn: Callable[[], Any]) -> Any:
            try:
                return fn()
            except PermissionError:
                raise
            except Exception as exc:
                info.errors.append(f"PDM: {label} nicht lesbar ({com_message(exc)})")
                return None

        # check-out state
        locked = guarded("Auscheck-Status", lambda: bool(getattr(file, "IsLocked")))
        if locked:
            user = guarded("Benutzer", lambda: getattr(file, "LockedByUser"))
            info.checked_out_by = str(_prop(user, "Name", "") or "") or "(ausgecheckt)"
        # workflow state and revision
        state = guarded("Status", lambda: getattr(file, "CurrentState"))
        info.state = str(_prop(state, "Name", "") or "")
        rev = guarded("Revision", lambda: getattr(file, "CurrentRevision"))
        info.revision = to_text(rev)
        # versions / local cache
        latest = guarded("Version", lambda: getattr(file, "CurrentVersion"))
        info.version_latest = int(latest) if isinstance(latest, (int, float)) else None
        info.version_local = self._local_version(path, file, folder)
        exists = os.path.exists(path)
        if not exists or (info.version_local is not None and info.version_local <= 0):
            info.errors.append(f"{MSG_STALE} (keine lokale Kopie, neueste Version {info.version_latest or '?'})")
        elif (
            info.version_local is not None
            and info.version_latest is not None
            and info.version_local < info.version_latest
        ):
            info.errors.append(f"{MSG_STALE} (lokal {info.version_local}, neueste {info.version_latest})")

        # data card variables
        enum = guarded("Datenkarte", lambda: self._enumerator(path, file))
        if enum is not None:
            for key in list(info.vars):
                for name in self._resolve(key):
                    value = self._read_var(path, file, enum, name, config)
                    if value:
                        info.vars[key] = value
                        break

        # drawing
        info.drawing = guarded("Zeichnung", lambda: self._find_drawing(path, info)) or ""

    def _local_version(self, path: str, file: Any, folder: Any) -> int | None:
        args: list[Any] = []
        fid = _prop(folder, "ID")
        if fid is not None:
            args.append(fid)
        args.append(_prop(folder, "LocalPath") or os.path.dirname(path))
        for arg in args:
            try:
                res = _call(file, "GetLocalVersionNo", arg)
            except PermissionError:
                raise
            except Exception as exc:
                self._debug(f"GetLocalVersionNo({arg!r}): {com_message(exc)}")
                continue
            if isinstance(res, tuple):
                res = res[0] if res else None
            try:
                return int(res)
            except (TypeError, ValueError):
                continue
        return None

    def _exists_in_vault_or_disk(self, path: str) -> bool:
        if self._root is None or _is_under(path, self._root):
            try:
                file, _ = self._get_file(path)
                if file is not None:
                    return True
            except Exception as exc:
                self._debug(f"Zeichnungssuche {path!r}: {com_message(exc)}")
        return os.path.exists(path)

    def _find_drawing(self, path: str, info: PdmFileInfo) -> str:
        mode = self.settings.get("drawing_lookup", "sibling")
        stem, ext = os.path.splitext(path)
        if mode == "off" or ext.lower() == ".slddrw":
            return ""
        if mode == "sibling":
            cand = stem + ".SLDDRW"
            return cand if self._exists_in_vault_or_disk(cand) else ""
        if mode == "variable":
            value = info.vars.get("zeichnung", "").strip()
            if not value:
                return ""
            if value.lower().endswith(".slddrw"):
                cand = value if os.path.isabs(value) else os.path.join(os.path.dirname(path), value)
            else:
                cand = os.path.join(os.path.dirname(path), value + ".SLDDRW")
            return cand if self._exists_in_vault_or_disk(cand) else value
        return ""

    def dump_variables(self, path: str) -> list[tuple[str, str, str]]:
        """``(variable name, configuration, value)`` for every vault variable with a value on
        this file, for "@" and every configuration - for the "PDM-Diagnose" dump.

        If the vault's variable list is not readable, only the configured candidate names are
        tried. Never raises (problems are logged; the result is then empty or partial).
        """
        out: list[tuple[str, str, str]] = []
        try:
            if not self.connect(path):
                self._log(f"PDM-Diagnose: nicht verbunden – {self.reason}")
                return out
            path = os.path.abspath(path)
            file, _folder = self._get_file(path)
            if file is None:
                self._log(f"PDM-Diagnose: '{path}' ist nicht im Tresor '{self.vault_name}'")
                return out
            enum = self._enumerator(path, file)
            configs = ["@"] + [c for c in self._file_configs(path, file) if c != "@"]
            self._load_variables()
            if self._var_list_ok:
                names = sorted(self._var_names.values(), key=str.lower)  # type: ignore[union-attr]
            else:
                names = []
                for cands in self.settings["fields"].values():
                    names.extend(c for c in cands if c not in names)
                self._log("PDM-Diagnose: Variablenliste nicht lesbar – nur konfigurierte Namen geprüft")
            for name in names:
                for cfg in configs:
                    try:
                        value = self._get_var(enum, name, cfg)
                    except PermissionError:
                        raise
                    except Exception as exc:
                        self._debug(f"GetVar({name!r}, {cfg!r}): {com_message(exc)}")
                        continue
                    if value:
                        out.append((name, cfg, value))
        except Exception as exc:
            self._log(f"PDM-Diagnose fehlgeschlagen: {com_message(exc)}")
        return out


__all__ = [
    "DEFAULT_PDM_SETTINGS",
    "DRAWING_LOOKUP_MODES",
    "FORBIDDEN_METHODS",
    "FORBIDDEN_PREFIXES",
    "MSG_STALE",
    "PdmConnectError",
    "PdmFileInfo",
    "PdmReader",
    "com_message",
    "default_dispatch",
    "is_forbidden",
    "merge_settings",
    "registry_vault_views",
    "to_text",
]
