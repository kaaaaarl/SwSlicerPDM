"""Settings (JSON load / save / fallback / portable mode) and the work-edition classification."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from swslicer.__main__ import main
from swslicer.core import config
from swslicer.core.classify import is_print, material_is_print, parse_name, type_of
from swslicer.core.config import Settings


# --- config -------------------------------------------------------------------------------------
def test_first_run_creates_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    s = config.load(frozen=False)
    target = tmp_path / "Roaming" / "SwSlicerPDM" / "config.json"
    assert s.path == target and target.is_file()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert set(data) == set(Settings.keys())
    assert data["slicer_exe"] == r"C:\Program Files\AnycubicSlicerNext\AnycubicSlicerNext.exe"
    assert data["type_codes"] == ["BG", "ME", "MK", "EE", "EK", "OE", "OK", "MN"]
    assert data["dummy_markers"] == ["dummy"] and "PETG" in data["print_materials"]
    assert data["mesh_linear_mm"] == 0.01 and data["mesh_angular_deg"] == 5.0
    assert data["pdm"] == {} and data["visible_columns"] is None and data["recent_files"] == []
    assert data["window"] == {} and data["forbidden_output_roots"] == []
    assert data["name_pattern"] == r"^(?P<typ>[A-Za-z]{2})-(?P<pdm>\d{6})-(?P<nav>\d{6})"


def test_save_preserves_unknown_keys_and_pdm(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"slicer_exe": r"D:\s.exe", "future_key": {"a": 1},
                             "pdm": {"vault": "Konstruktion", "columns": ["Nummer"]}}), encoding="utf-8")
    s = config.load(p)
    assert s.slicer_exe == r"D:\s.exe" and s.pdm == {"vault": "Konstruktion", "columns": ["Nummer"]}
    s.add_recent(r"C:\a.SLDASM")
    s.add_recent(r"C:\b.SLDASM")
    s.add_recent(r"c:\A.sldasm")
    s.visible_columns = ["name", "qty"]
    s.save()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["future_key"] == {"a": 1} and data["pdm"]["vault"] == "Konstruktion"
    assert data["recent_files"] == [r"c:\A.sldasm", r"C:\b.SLDASM"]
    assert config.load(p) == s


def test_broken_json_falls_back_and_keeps_bad_file(tmp_path, caplog):
    p = tmp_path / "config.json"
    p.write_text("{ not json", encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        s = config.load(p)
    assert s == Settings()
    assert (tmp_path / "config.json.bad").read_text(encoding="utf-8") == "{ not json"
    assert json.loads(p.read_text(encoding="utf-8"))["slicer_exe"] == Settings().slicer_exe
    assert "unreadable" in caplog.text


def test_wrong_types_use_defaults(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps({"type_codes": "BG", "mesh_linear_mm": "fine", "mesh_angular_deg": 2,
                             "visible_columns": None, "window": [1]}), encoding="utf-8")
    s = config.load(p)
    assert s.type_codes == Settings().type_codes and s.mesh_linear_mm == 0.01
    assert s.mesh_angular_deg == 2.0 and isinstance(s.mesh_angular_deg, float) and s.window == {}
    p.write_text("[1, 2]", encoding="utf-8")                 # valid JSON, wrong shape
    assert config.load(p) == Settings() and (tmp_path / "c.json.bad").exists()


def test_portable_mode_and_explicit_path(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    exe_dir = tmp_path / "app"
    exe_dir.mkdir()
    exe = str(exe_dir / "SwSlicerPDM.exe")
    # frozen, but no config.json next to the exe -> %APPDATA%
    assert config.resolve_path(frozen=True, executable=exe) == tmp_path / "Roaming" / "SwSlicerPDM" / "config.json"
    (exe_dir / "config.json").write_text(json.dumps({"slicer_exe": "portable.exe"}), encoding="utf-8")
    s = config.load(frozen=True, executable=exe)
    assert s.path == (exe_dir / "config.json").resolve() and s.slicer_exe == "portable.exe"
    # not frozen -> the portable file is ignored
    assert config.resolve_path(frozen=False, executable=exe) == tmp_path / "Roaming" / "SwSlicerPDM" / "config.json"
    # --config wins over everything
    assert config.resolve_path(str(tmp_path / "x.json"), frozen=True, executable=exe) == tmp_path / "x.json"
    assert config.config_arg(["a.SLDASM", "--config", "c.json"]) == "c.json"
    assert config.config_arg(["--config=d.json"]) == "d.json" and config.config_arg([]) is None


def test_settings_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    s = Settings(forbidden_output_roots=["", r"%USERPROFILE%\Vault"])
    assert s.output_root_path() == str(tmp_path / "Documents" / "SwSlicerPDM" / "Export")
    assert s.forbidden_roots(r"C:\PDM") == [str(tmp_path / "Vault"), r"C:\PDM"]


def test_main_placeholder(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "c.json")]) == 0
    assert "UI not built yet" in capsys.readouterr().out and (tmp_path / "c.json").exists()


# --- classify -----------------------------------------------------------------------------------
@pytest.mark.parametrize("name, typ", [
    ("BG-123456-654321 Grundplatte", "BG"),
    ("me-123456-654321", "ME"),
    ("MK-123456-654321_Rev2", "MK"),
    ("XX-123456-654321 Unknown code", "XX"),        # matches the pattern, but is no PDM type code
    ("BG-12345-654321", None),                      # five digits
    ("Halter links", None),
    ("BG-123456-654321 DUMMY Motor", "Dummy"),
    ("Motor_dummy", "Dummy"),
])
def test_type_of(name, typ):
    assert type_of(name, Settings()) == typ


def test_parse_name_groups():
    assert parse_name("EE-111111-222222 Kabel") == {"typ": "EE", "pdm": "111111", "nav": "222222"}
    assert parse_name("x", Settings(name_pattern="(")) is None        # invalid regex -> default pattern


@pytest.mark.parametrize("material, typ, expected", [
    ("PLA", None, True),
    ("pla schwarz", None, True),
    ("PETG-CF", None, True),
    ("PA12", None, True),
    ("", None, True),                     # no material -> print
    (None, None, True),
    ("Plastik", None, False),             # "PLA" only as a word
    ("1.4301", None, False),
    ("Aluminium 6061", None, False),
    ("PLA", "BG", False),                 # recognised PDM type -> never print
    ("", "ME", False),
    ("PLA", "XX", True),                  # unknown code -> material decides
    ("", "Dummy", False),
])
def test_is_print(material, typ, expected):
    assert is_print(material, typ, Settings()) is expected


def test_print_materials_configurable():
    s = Settings(print_materials=["Resin"], type_codes=["ZZ"])
    assert material_is_print("Grey resin V4", s) and not material_is_print("PLA", s)
    assert is_print("PLA", "BG", s) is False and is_print("", "ZZ", s) is False
    assert is_print("Resin", "BG", s) is True                      # BG is no type code in this config
