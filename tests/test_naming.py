"""Tests for swslicer.core.naming (no SolidWorks, no PDM, no display needed)."""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest


def _load():
    try:
        from swslicer.core import naming  # type: ignore

        return naming
    except Exception:  # package not importable yet -> load the file directly
        path = pathlib.Path(__file__).resolve().parents[1] / "src" / "swslicer" / "core" / "naming.py"
        spec = importlib.util.spec_from_file_location("_swslicer_naming_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        return mod


naming = _load()
NameParts = naming.NameParts
parse_name = naming.parse_name


@pytest.mark.parametrize(
    "text, expected",
    [
        ("ME-223456-789012.SLDPRT", NameParts("ME", "223456", "789012", "")),
        ("BG-123456-789012.SLDASM", NameParts("BG", "123456", "789012", "")),
        (r"C:\PDM\Projekt\me-223456-789012.sldprt", NameParts("ME", "223456", "789012", "")),
        ("C:/PDM/Projekt/ME-223456-789012.SLDPRT", NameParts("ME", "223456", "789012", "")),
        ("ME-223456-789012", NameParts("ME", "223456", "789012", "")),
        ("ME_223456_789012.SLDPRT", NameParts("ME", "223456", "789012", "")),
        ("ME-223456_789012.SLDPRT", NameParts("ME", "223456", "789012", "")),
        ("ME-223456-789012 - Kopie.SLDPRT", NameParts("ME", "223456", "789012", "- Kopie")),
        ("ME-223456-789012_v2.SLDPRT", NameParts("ME", "223456", "789012", "_v2")),
        ("ME-223456-789012-1", NameParts("ME", "223456", "789012", "-1")),
        ("ME-223456-789012<Default>", NameParts("ME", "223456", "789012", "<Default>")),
        ("ME-223456-789012 Halter links.SLDPRT", NameParts("ME", "223456", "789012", "Halter links")),
        ("bg-000001-000002.SLDASM", NameParts("BG", "000001", "000002", "")),
    ],
)
def test_parse_name_matches(text, expected):
    assert parse_name(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Halter.SLDPRT",
        "ME-22345-789012.SLDPRT",  # 5 digits
        "ME-223456-7890123.SLDPRT",  # 7 digits
        "ME-223456.SLDPRT",
        "223456-789012.SLDPRT",
        "ME--223456-789012x",
    ],
)
def test_parse_name_rejects(text):
    assert parse_name(text) is None


def test_name_parts_base():
    assert parse_name("me_223456_789012 - Kopie").base == "ME-223456-789012"


def test_custom_pattern():
    pattern = r"^(?P<typ>[A-Z]{2})(?P<pdm>\d{6})(?P<nav>\d{6})(?P<rest>.*)$"
    assert parse_name("ME223456789012.SLDPRT", pattern) == NameParts("ME", "223456", "789012", "")


def test_sort_key_orders_matched_before_unmatched():
    names = [
        "zzz.SLDPRT",
        "ME-223456-789012.SLDPRT",
        "BG-123456-789012.SLDASM",
        "ME-123456-000001.SLDPRT",
        "Aaa.SLDPRT",
        "me-123456-000001 - Kopie.SLDPRT",
    ]
    ordered = sorted(names, key=naming.sort_key)
    assert ordered == [
        "BG-123456-789012.SLDASM",
        "ME-123456-000001.SLDPRT",
        "me-123456-000001 - Kopie.SLDPRT",
        "ME-223456-789012.SLDPRT",
        "Aaa.SLDPRT",
        "zzz.SLDPRT",
    ]


@pytest.mark.parametrize(
    "name, base",
    [
        ("Halter_v2.SLDPRT", "halter"),
        ("Halter-2.SLDPRT", "halter"),
        ("Halter (2).SLDPRT", "halter"),
        ("Halter - Kopie.SLDPRT", "halter"),
        ("Halter - Kopie (3).SLDPRT", "halter"),
        ("Halter_revB.SLDPRT", "halter"),
        ("Halter-Rad.SLDPRT", "halter-rad"),
        ("ME-223456-789012-1", "me-223456-789012"),
        ("Halter.SLDPRT", "halter"),
    ],
)
def test_base_name(name, base):
    assert naming.base_name(name) == base


def test_similar_files_ranking():
    me = r"C:\V\ME-223456-789012.SLDPRT"
    cands = [
        me,  # itself -> skipped
        r"C:\V\Unrelated Thing.SLDPRT",
        r"C:\V\ME-999999-789012.SLDPRT",  # only NAV equal, name similar -> difflib tier
        r"C:\V\ME-223456-111111.SLDPRT",  # same PDM number
        r"C:\V\ME-223456-789012 - Kopie.SLDPRT",  # same PDM number
        r"C:\V\ME-223456-789012.SLDDRW",  # same PDM number, other extension -> after same ext
        r"C:\V\me-223456-789012 - kopie.sldprt",  # duplicate path (case) -> skipped
        r"C:\V\ME-223456-789012 - Kopie.SLDPRT",  # exact duplicate -> skipped
    ]
    result = naming.similar_files(me, cands)
    assert result[:3] == [
        r"C:\V\ME-223456-789012 - Kopie.SLDPRT",
        r"C:\V\ME-223456-111111.SLDPRT",
        r"C:\V\ME-223456-789012.SLDDRW",
    ]
    assert r"C:\V\ME-999999-789012.SLDPRT" in result
    assert r"C:\V\Unrelated Thing.SLDPRT" not in result
    assert me not in result
    assert len(result) == 4


def test_similar_files_base_name_variants_and_limit():
    me = r"C:\V\Halter.SLDPRT"
    cands = [
        r"C:\V\Halter_v2.SLDPRT",
        r"C:\V\Halter (2).SLDPRT",
        r"C:\V\Halter-3.SLDPRT",
        r"C:\V\Haltex.SLDPRT",  # only similar by difflib
        r"C:\V\Motor.SLDPRT",
    ]
    result = naming.similar_files(me, cands)
    assert set(result[:3]) == {r"C:\V\Halter_v2.SLDPRT", r"C:\V\Halter (2).SLDPRT", r"C:\V\Halter-3.SLDPRT"}
    assert result[3] == r"C:\V\Haltex.SLDPRT"
    assert r"C:\V\Motor.SLDPRT" not in result
    assert naming.similar_files(me, cands, limit=2) == result[:2]
    assert naming.similar_files(me, cands, limit=0) == []


def test_similar_files_unmatched_vs_numbered():
    # a numbered part must not pull in unrelated numbered parts only because of the format
    me = r"C:\V\ME-223456-789012.SLDPRT"
    assert naming.similar_files(me, [r"C:\V\BG-555555-444444.SLDASM"]) == []
