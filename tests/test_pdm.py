"""Tests for swslicer.core.pdm against a fake PDM vault (no PDM client, SolidWorks or display).

The fake objects mimic the PDM COM API as seen through pywin32. Every fake raises
``ForbiddenCall`` when a writing method (``FORBIDDEN_METHODS``, ``CloseFile(True)``) is
touched and records it in ``FORBIDDEN_LOG``; the autouse fixture asserts the log stays empty.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import os
import pathlib
import sys

import pytest


def _load():
    try:
        from swslicer.core import pdm  # type: ignore

        return pdm
    except Exception:  # package not importable yet -> load the file directly
        path = pathlib.Path(__file__).resolve().parents[1] / "src" / "swslicer" / "core" / "pdm.py"
        spec = importlib.util.spec_from_file_location("_swslicer_pdm_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod


pdm = _load()

# ------------------------------------------------------------------------------- fake PDM

FORBIDDEN_LOG: list[str] = []
SPEC_FORBIDDEN = [
    "LockFile",
    "UnlockFile",
    "UndoLockFile",
    "ChangeState",
    "SetVar",
    "Flush",
    "GetFileCopy",
    "AddFile",
    "DeleteFile",
    "RenameFile",
    "MoveFile",
    "CopyFile",
]


class ForbiddenCall(AssertionError):
    pass


class FakeCom:
    """Base: touching any forbidden name is recorded and raises."""

    def __getattr__(self, name):
        if name in pdm.FORBIDDEN_METHODS or name.startswith(pdm.FORBIDDEN_PREFIXES) or name in SPEC_FORBIDDEN:
            FORBIDDEN_LOG.append(f"{type(self).__name__}.{name}")
            raise ForbiddenCall(name)
        raise AttributeError(name)


class FakeComError(Exception):
    def __init__(self, hresult, text="", source=""):
        super().__init__(hresult, text, (0, "PDM", source, None, 0, hresult), None)
        self.hresult = hresult


class FakePos(FakeCom):
    def __init__(self, items):
        self.items = list(items)
        self.i = 0

    @property
    def IsNull(self):
        return self.i >= len(self.items)


class FakeStrLst(FakeCom):
    def __init__(self, items):
        self.items = list(items)

    @property
    def Count(self):
        return len(self.items)

    def GetHeadPosition(self):
        return FakePos(self.items)

    def GetNext(self, pos):
        value = pos.items[pos.i]
        pos.i += 1
        return value


class FakeNamed(FakeCom):
    def __init__(self, name, **kw):
        self.Name = name
        for k, v in kw.items():
            setattr(self, k, v)


class FakeEnum(FakeCom):
    """IEdmEnumeratorVariable5. ``values``: {(var name, config): value}."""

    def __init__(self, values, tuple_mode=True, calls=None):
        self.values = values
        self.tuple_mode = tuple_mode
        self.calls = calls if calls is not None else []

    def GetVar(self, name, config):
        self.calls.append(("GetVar", name, config))
        if (name, config) in self.values:
            value = self.values[(name, config)]
            return (True, value) if self.tuple_mode else value
        return (False, None) if self.tuple_mode else None

    def CloseFile(self, flush):
        if flush:
            FORBIDDEN_LOG.append("FakeEnum.CloseFile(True)")
            raise ForbiddenCall("CloseFile(True)")


class FakeFile(FakeCom):
    def __init__(
        self,
        name,
        values=None,
        configs=("Standard",),
        locked_by=None,
        state="Freigegeben",
        revision="B",
        version=3,
        local_version=3,
        tuple_mode=True,
    ):
        self.Name = name
        self.ID = abs(hash(name)) % 100000
        self.IsLocked = locked_by is not None
        self.LockedByUser = FakeNamed(locked_by) if locked_by else None
        self.CurrentState = FakeNamed(state)
        self.CurrentRevision = revision
        self.CurrentVersion = version
        self.local_version = local_version
        self.configs = list(configs)
        self.enum = FakeEnum(values or {}, tuple_mode=tuple_mode)
        self.enum_count = 0

    def GetLocalVersionNo(self, folder_id_or_path):
        return self.local_version

    def GetEnumeratorVariable(self, caption=""):
        self.enum_count += 1
        return self.enum

    def GetConfigurations(self, version=None):
        return FakeStrLst(self.configs)


class FakeFolder(FakeCom):
    def __init__(self, path, fid=7):
        self.LocalPath = path
        self.ID = fid
        self.Name = os.path.basename(path)


class FakeViewInfo:
    def __init__(self, name, path):
        self.mbsVaultName = name
        self.mbsPath = path


class FakeVault(FakeCom):
    """IEdmVault5 + IEdmVault8 + IEdmVariableMgr5 in one object (like the real coclass)."""

    def __init__(
        self,
        root,
        files=None,
        variables=("Beschreibung", "Material", "Zeichnungsnummer", "Nummer", "Werkstoff"),
        login_ok=True,
        tuple_mode=True,
        views=None,
        has_varmgr=True,
    ):
        self.RootFolderPath = root
        self.files = {os.path.normcase(os.path.abspath(p)): f for p, f in (files or {}).items()}
        self.variables = [FakeNamed(v) for v in variables]
        self.login_ok = login_ok
        self.tuple_mode = tuple_mode
        self.views = views if views is not None else [FakeViewInfo("Konstruktion", root)]
        self.has_varmgr = has_varmgr
        self._logged_in = False
        self.login_calls = []
        self.file_lookups = 0
        self.var_list_reads = 0

    # IEdmVault5
    @property
    def IsLoggedIn(self):
        return self._logged_in

    def LoginAuto(self, vault_name, hwnd):
        self.login_calls.append((vault_name, hwnd))
        if not self.login_ok:
            raise FakeComError(-2147467259, "Anmeldung fehlgeschlagen")
        self._logged_in = True

    def Login(self, *args):  # password login - must never be used
        FORBIDDEN_LOG.append("FakeVault.Login")
        raise ForbiddenCall("Login")

    def GetFileFromPath(self, path):
        self.file_lookups += 1
        f = self.files.get(os.path.normcase(os.path.abspath(path)))
        folder = FakeFolder(os.path.dirname(path)) if f is not None else None
        return (f, folder) if self.tuple_mode else f

    def GetFolderFromPath(self, path):
        return FakeFolder(path, fid=8)

    # IEdmVault8
    def GetVaultViews(self, only_logged_in):
        return tuple(self.views)

    # IEdmVariableMgr5
    def __getattr__(self, name):
        if name in ("GetFirstVariablePosition", "GetNextVariable") and self.__dict__.get("has_varmgr"):
            return getattr(self, "_" + name)
        return super().__getattr__(name)

    def _GetFirstVariablePosition(self):
        self.var_list_reads += 1
        return FakePos(self.variables)

    def _GetNextVariable(self, pos):
        var = pos.items[pos.i]
        pos.i += 1
        return var


# ------------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _no_forbidden_calls():
    FORBIDDEN_LOG.clear()
    yield
    assert FORBIDDEN_LOG == [], f"forbidden PDM calls: {FORBIDDEN_LOG}"


@pytest.fixture
def vault_dir(tmp_path):
    root = tmp_path / "Konstruktion"
    (root / "Projekt").mkdir(parents=True)
    return root


def _part(vault_dir, name="ME-223456-789012.SLDPRT", create=True):
    p = vault_dir / "Projekt" / name
    if create:
        p.write_bytes(b"x")
    return str(p)


def _reader(vault, settings=None, logs=None):
    logs = logs if logs is not None else []
    dispatched = []

    def dispatch(progid):
        dispatched.append(progid)
        return vault

    r = pdm.PdmReader(settings or {}, log=logs.append, dispatch=dispatch, init_com=False)
    r._dispatched = dispatched
    return r


STD_VALUES = {
    ("Beschreibung", "Standard"): "Halter links",
    ("Beschreibung", "@"): "Halter (Datei)",
    ("Material", "@"): "S235JR",
    ("Zeichnungsnummer", "@"): 4711,
    ("Nummer", "@"): "223456",
}

# ------------------------------------------------------------------------------- tests


def test_forbidden_constant_covers_spec():
    for name in SPEC_FORBIDDEN + ["UnlockFile", "ChangeState2", "SetVar", "Flush", "GetFileCopy"]:
        assert pdm.is_forbidden(name), name
    assert pdm.is_forbidden("CloseFile", (True,))
    assert pdm.is_forbidden("CloseFile", ())
    assert not pdm.is_forbidden("CloseFile", (False,))
    for ok in ("GetVar", "GetFileFromPath", "LoginAuto", "GetLocalVersionNo", "GetConfigurations"):
        assert not pdm.is_forbidden(ok), ok


def test_call_chokepoint_refuses_forbidden_before_reaching_com():
    f = FakeFile("x.sldprt")
    for name in SPEC_FORBIDDEN:
        with pytest.raises(PermissionError):
            pdm._call(f, name, 0)
    with pytest.raises(PermissionError):
        pdm._call(f.enum, "CloseFile", True)
    pdm._call(f.enum, "CloseFile", False)  # allowed
    assert FORBIDDEN_LOG == []  # blocked before the fake was touched


def test_source_never_calls_forbidden_methods_directly():
    import re

    src = pathlib.Path(pdm.__file__).read_text(encoding="utf-8")
    for name in pdm.FORBIDDEN_METHODS:
        assert not re.search(rf"\.\s*{name}\s*\(", src), name
        assert not re.search(rf"_call\([^)]*[\"']{name}[\"']", src), name
    assert '"Login"' not in src and ".Login(" not in src


def test_fake_guard_really_raises():
    with pytest.raises(ForbiddenCall):
        FakeFile("x").LockFile(0, "")
    assert FORBIDDEN_LOG == ["FakeFile.LockFile"]
    FORBIDDEN_LOG.clear()


@pytest.mark.parametrize("tuple_mode", [True, False])
def test_info_reads_everything(vault_dir, tuple_mode):
    part = _part(vault_dir)
    _part(vault_dir, "ME-223456-789012.SLDDRW", create=False)
    drw = str(vault_dir / "Projekt" / "ME-223456-789012.SLDDRW")
    f = FakeFile(part, STD_VALUES, locked_by="kh", tuple_mode=tuple_mode)
    vault = FakeVault(
        str(vault_dir), {part: f, drw: FakeFile(drw)}, tuple_mode=tuple_mode
    )
    logs = []
    r = _reader(vault, logs=logs)
    info = r.info(part, "Standard")
    assert info.in_vault
    assert info.errors == []
    assert info.checked_out_by == "kh"
    assert info.state == "Freigegeben"
    assert info.revision == "B"
    assert (info.version_local, info.version_latest) == (3, 3)
    assert info.drawing == drw
    assert info.vars["beschreibung"] == "Halter links"  # per configuration
    assert info.vars["material"] == "S235JR"  # fallback "@"
    assert info.vars["zeichnung"] == "4711"  # number -> str
    assert info.vars["pdm_nummer"] == "223456"  # second candidate "Nummer"
    assert info.vars["nav_nummer"] == ""  # not in vault -> warning once
    assert set(info.vars) == set(pdm.DEFAULT_PDM_SETTINGS["fields"])
    assert vault.login_calls == [("Konstruktion", 0)]
    assert r.root == str(vault_dir)
    assert r.path_in_vault(part)
    warn = [m for m in logs if m.startswith("PDM-Variable")]
    assert any("'NAV-Nummer'" in m and "verfügbare Variablen" in m and "Beschreibung" in m for m in warn)


def test_file_level_when_no_config(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES)})
    info = _reader(vault).info(part, None)
    assert info.vars["beschreibung"] == "Halter (Datei)"


def test_no_config_falls_back_to_configurations(vault_dir):
    part = _part(vault_dir)
    values = {("Beschreibung", "Variante B"): "nur in Konfig"}
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, values, configs=["Standard", "Variante B"])})
    assert _reader(vault).info(part).vars["beschreibung"] == "nur in Konfig"
    vault2 = FakeVault(str(vault_dir), {part: FakeFile(part, values, configs=["Standard", "Variante B"])})
    off = _reader(vault2, {"config_fallback": False}).info(part)
    assert off.vars["beschreibung"] == ""


def test_config_fallback_off(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES)})
    info = _reader(vault, {"config_fallback": False}).info(part, "Standard")
    assert info.vars["beschreibung"] == "Halter links"
    assert info.vars["material"] == ""


def test_config_with_at_sign(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES)})
    logs = []
    info = _reader(vault, logs=logs).info(part, "Standard@ME-223456-789012")
    assert info.vars["beschreibung"] == "Halter links"
    assert any("enthält '@'" in m for m in logs)


def test_case_insensitive_field_resolution_and_custom_fields(vault_dir):
    part = _part(vault_dir)
    values = {("WERKSTOFF", "@"): "1.4301", ("Mein Feld", "@"): dt.datetime(2026, 12, 13)}
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, values)}, variables=("WERKSTOFF", "Mein Feld"))
    settings = {"fields": {"material": ["werkstoff"], "datum": "mein feld"}}
    info = _reader(vault, settings).info(part)
    assert info.vars["material"] == "1.4301"
    assert info.vars["datum"] == "13.12.2026"
    assert "beschreibung" in info.vars  # default columns stay


def test_unknown_field_warned_once_for_many_files(vault_dir):
    files = {}
    for i in range(5):
        p = _part(vault_dir, f"ME-22345{i}-789012.SLDPRT")
        files[p] = FakeFile(p, STD_VALUES)
    vault = FakeVault(str(vault_dir), files)
    logs = []
    r = _reader(vault, logs=logs)
    for p in files:
        r.info(p, "Standard")
    assert sum(1 for m in logs if "'NAV-Nummer'" in m) == 1
    # vault opened, logged in and the variable list read only once for 5 files
    assert len(r._dispatched) == 1
    assert len(vault.login_calls) == 1
    assert vault.var_list_reads == 1


def test_file_and_enumerator_cached(vault_dir):
    part = _part(vault_dir)
    f = FakeFile(part, STD_VALUES)
    vault = FakeVault(str(vault_dir), {part: f}, views=[])
    r = _reader(vault, {"vault_name": "Konstruktion", "drawing_lookup": "off"})
    r.info(part, "Standard")
    r.info(part, "Standard")
    assert vault.file_lookups == 1
    assert f.enum_count == 1
    r.clear_cache()
    r.info(part, "Standard")
    assert vault.file_lookups == 2


def test_not_logged_in(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part)}, login_ok=False)
    logs = []
    r = _reader(vault, logs=logs)
    assert r.connect(part) is False
    assert "nicht angemeldet" in r.reason and "Explorer" in r.reason
    info = r.info(part)
    assert not info.in_vault
    assert info.errors and "nicht angemeldet" in info.errors[0]
    r.info(part)
    assert len(vault.login_calls) == 1  # failure remembered, no retry per file
    assert sum(1 for m in logs if "nicht angemeldet" in m) == 1


def test_already_logged_in_skips_login(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part)})
    vault._logged_in = True
    r = _reader(vault)
    assert r.connect(part)
    assert vault.login_calls == []


def test_pdm_not_installed():
    def dispatch(progid):
        raise FakeComError(pdm.HRESULT_CLASS_NOT_REGISTERED, "Klasse nicht registriert")

    r = pdm.PdmReader({}, log=lambda m: None, dispatch=dispatch, init_com=False)
    assert r.connect() is False
    assert "0x80040154" in r.reason and "bit" in r.reason
    info = r.info(r"C:\x\ME-223456-789012.SLDPRT")
    assert not info.in_vault and "PDM nicht verbunden" in info.errors[0]
    assert r.root is None


def test_explain_invalid_class_string():
    msg = pdm._explain_dispatch_errors("ConisioLib.EdmVault", [("Dispatch", FakeComError(pdm.HRESULT_INVALID_CLASS_STRING))])
    assert "0x800401F3" in msg


def test_disabled():
    r = pdm.PdmReader({"enabled": False}, log=lambda m: None, dispatch=lambda p: 1 / 0, init_com=False)
    assert r.connect() is False
    info = r.info("x.sldprt")
    assert info.errors == [] and not info.in_vault


def test_vault_name_from_views_and_ambiguity(vault_dir, tmp_path):
    other = tmp_path / "Andere"
    other.mkdir()
    part = _part(vault_dir)
    views = [FakeViewInfo("Andere", str(other)), FakeViewInfo("Konstruktion", str(vault_dir))]
    vault = FakeVault(str(vault_dir), {part: FakeFile(part)}, views=views)
    r = _reader(vault)
    assert r.connect() is False  # two views, no hint -> retryable
    assert "vault_name" in r.reason and "Konstruktion" in r.reason
    assert r.connect(part) is True
    assert r.vault_name == "Konstruktion"
    assert vault.login_calls == [("Konstruktion", 0)]


def test_explicit_vault_name(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part)}, views=[])
    r = _reader(vault, {"vault_name": "MeinTresor"})
    assert r.connect()
    assert vault.login_calls == [("MeinTresor", 0)]


def test_file_not_in_vault(vault_dir, tmp_path):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {})
    r = _reader(vault)
    info = r.info(part)
    assert not info.in_vault
    assert "Nicht im PDM-Tresor" in info.errors[0]
    outside = tmp_path / "Desktop" / "ME-1.SLDPRT"
    info2 = r.info(str(outside))
    assert not info2.in_vault and "außerhalb" in info2.errors[0]
    assert not r.path_in_vault(str(outside))


@pytest.mark.parametrize(
    "local, create, expect",
    [(2, True, "lokal 2, neueste 3"), (-1, True, "keine lokale Kopie"), (3, False, "keine lokale Kopie")],
)
def test_local_copy_outdated_or_missing(vault_dir, local, create, expect):
    part = _part(vault_dir, create=create)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES, version=3, local_version=local)})
    info = _reader(vault).info(part)
    assert info.in_vault
    stale = [e for e in info.errors if e.startswith(pdm.MSG_STALE)]
    assert len(stale) == 1 and expect in stale[0]
    assert info.outdated


def test_drawing_lookup_modes(vault_dir):
    part = _part(vault_dir)
    local_drw = _part(vault_dir, "ME-223456-789012.SLDDRW")  # only on disk, not in vault
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES)})
    assert _reader(vault).info(part).drawing == local_drw
    assert _reader(vault, {"drawing_lookup": "off"}).info(part).drawing == ""
    num_drw = _part(vault_dir, "4711.SLDDRW")
    assert _reader(vault, {"drawing_lookup": "variable"}).info(part).drawing == num_drw
    os.remove(num_drw)
    assert _reader(vault, {"drawing_lookup": "variable"}).info(part).drawing == "4711"
    os.remove(local_drw)
    assert _reader(vault).info(part).drawing == ""


def test_no_variable_manager_uses_names_unchecked(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES)}, has_varmgr=False)
    logs = []
    info = _reader(vault, logs=logs).info(part, "Standard")
    assert info.vars["beschreibung"] == "Halter links"
    assert info.vars["pdm_nummer"] == "223456"
    assert any("Variablenliste" in m for m in logs)


def test_getvar_raising_is_contained(vault_dir):
    part = _part(vault_dir)
    f = FakeFile(part, STD_VALUES)

    def boom(name, cfg, *rest):
        if name == "Material":
            raise FakeComError(-2147467259, "kaputt")
        return FakeEnum.GetVar(f.enum, name, cfg)

    f.enum.GetVar = boom
    vault = FakeVault(str(vault_dir), {part: f})
    logs = []
    info = _reader(vault, logs=logs).info(part, "Standard")
    assert info.in_vault
    assert info.vars["material"] == ""
    assert info.vars["beschreibung"] == "Halter links"
    assert any("Variable 'Material' nicht lesbar" in m for m in logs)


def test_info_never_raises_on_broken_file(vault_dir):
    part = _part(vault_dir)

    class Broken(FakeFile):
        @property
        def CurrentState(self):
            raise FakeComError(-2147467259, "Status kaputt")

        @CurrentState.setter
        def CurrentState(self, v):
            pass

    vault = FakeVault(str(vault_dir), {part: Broken(part, STD_VALUES)})
    info = _reader(vault).info(part, "Standard")
    assert info.in_vault and info.state == ""
    assert any("Status nicht lesbar" in e for e in info.errors)
    assert info.vars["beschreibung"] == "Halter links"


def test_dump_variables(vault_dir):
    part = _part(vault_dir)
    values = dict(STD_VALUES)
    values[("Material", "Variante B")] = "Alu"
    values[("Nummer", "Variante B")] = None  # no value -> not listed
    f = FakeFile(part, values, configs=["Standard", "Variante B"])
    vault = FakeVault(str(vault_dir), {part: f})
    rows = _reader(vault).dump_variables(part)
    assert ("Beschreibung", "@", "Halter (Datei)") in rows
    assert ("Beschreibung", "Standard", "Halter links") in rows
    assert ("Material", "Variante B", "Alu") in rows
    assert ("Zeichnungsnummer", "@", "4711") in rows
    assert all(v for _, _, v in rows)
    assert not any(n == "Nummer" and c == "Variante B" for n, c, _ in rows)
    # every vault variable x every configuration (incl. "@") was asked
    asked = {(n, c) for op, n, c in f.enum.calls}
    assert ("Werkstoff", "Variante B") in asked and ("Werkstoff", "@") in asked


def test_dump_variables_not_in_vault_and_not_connected(vault_dir):
    part = _part(vault_dir)
    assert _reader(FakeVault(str(vault_dir), {})).dump_variables(part) == []
    r = _reader(FakeVault(str(vault_dir), {part: FakeFile(part)}, login_ok=False))
    assert r.dump_variables(part) == []


def test_reconnect_from_other_thread(vault_dir):
    import threading

    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part, STD_VALUES)})
    logs = []
    r = _reader(vault, logs=logs)
    assert r.connect(part)
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("info", r.info(part, "Standard")))
    t.start()
    t.join()
    assert result["info"].vars["beschreibung"] == "Halter links"
    assert len(r._dispatched) == 2
    assert any("anderen Thread" in m for m in logs)


def test_close_and_context_manager(vault_dir):
    part = _part(vault_dir)
    vault = FakeVault(str(vault_dir), {part: FakeFile(part)})
    with _reader(vault) as r:
        assert r.connect(part) and r.connected
    assert not r.connected and r.root is None


def test_merge_settings():
    s = pdm.merge_settings({"fields": {"material": "Werkstoff", "notes": None}, "drawing_lookup": "bogus", "x": 1})
    assert s["fields"]["material"] == ["Werkstoff"]
    assert s["fields"]["notes"] == []
    assert s["fields"]["beschreibung"] == pdm.DEFAULT_PDM_SETTINGS["fields"]["beschreibung"]
    assert s["drawing_lookup"] == "sibling"
    assert s["x"] == 1
    assert pdm.DEFAULT_PDM_SETTINGS["fields"]["material"] == ["Material", "Werkstoff"]  # not mutated


@pytest.mark.parametrize(
    "value, text",
    [
        (None, ""),
        ("  a ", "a"),
        (True, "Ja"),
        (False, "Nein"),
        (5, "5"),
        (5.0, "5"),
        (2.5, "2.5"),
        (dt.datetime(2026, 1, 2), "02.01.2026"),
        (dt.datetime(2026, 1, 2, 13, 5), "02.01.2026 13:05"),
        (("a", None, "b"), "a; b"),
    ],
)
def test_to_text(value, text):
    assert pdm.to_text(value) == text


def test_com_message():
    msg = pdm.com_message(FakeComError(pdm.HRESULT_CLASS_NOT_REGISTERED, "Klasse nicht registriert", "Quelle"))
    assert msg.startswith("0x80040154") and "Quelle" in msg
