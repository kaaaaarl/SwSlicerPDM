"""Work-edition classification of BOM items (pure Python, rules come from :class:`Settings`).

- :func:`type_of` reads the PDM type code from the file name (``BG-123456-654321 ...`` -> ``BG``).
- :func:`is_print` decides whether a part is a 3-D print: not a recognised PDM type and a print
  material (PLA, PETG, ...) or no material at all.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache

from swslicer.core.config import DEFAULT_NAME_PATTERN, Settings
from swslicer.core.model import HARDWARE, PRINT, BomItem

log = logging.getLogger("swslicer.classify")

DUMMY = "Dummy"


@lru_cache(maxsize=16)
def _compile(pattern: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as exc:
        log.error("name_pattern %r is not a valid regex (%s); using the default", pattern, exc)
        return re.compile(DEFAULT_NAME_PATTERN)


def parse_name(name: str, settings: Settings | None = None) -> dict[str, str] | None:
    """Named groups (``typ``, ``pdm``, ``nav``) of ``name_pattern`` matched at the start of ``name``."""
    s = settings or Settings()
    m = _compile(s.name_pattern).match(name or "")
    if m is None:
        return None
    return {k: v for k, v in m.groupdict().items() if v is not None}


def is_dummy(name: str, settings: Settings | None = None) -> bool:
    s = settings or Settings()
    low = (name or "").lower()
    return any(mk and mk.lower() in low for mk in s.dummy_markers)


def type_of(name: str, settings: Settings | None = None) -> str | None:
    """Type code from the name (upper-cased), ``"Dummy"`` when a dummy marker is in the name,
    ``None`` when the name does not match ``name_pattern``."""
    if is_dummy(name, settings):
        return DUMMY
    groups = parse_name(name, settings)
    if groups is None:
        return None
    typ = groups.get("typ", "")
    return typ.upper() if typ else None


def is_recognised_type(typ: str | None, settings: Settings | None = None) -> bool:
    s = settings or Settings()
    if not typ:
        return False
    return typ == DUMMY or typ.upper() in {t.upper() for t in s.type_codes}


def material_is_print(material: str, settings: Settings | None = None) -> bool:
    """One of ``print_materials`` appears in ``material`` as a word (case-insensitive): "PLA schwarz",
    "PETG-CF", "PA12" match; "Plastik" does not match "PLA"."""
    s = settings or Settings()
    for m in s.print_materials:
        if m and re.search(rf"(?<![A-Za-z]){re.escape(m)}(?![A-Za-z])", material, re.IGNORECASE):
            return True
    return False


def is_print(material: str | None, typ: str | None, settings: Settings | None = None) -> bool:
    """True when the part is not a recognised PDM type and its material is a print material or empty."""
    if is_recognised_type(typ, settings):
        return False
    material = (material or "").strip()
    return not material or material_is_print(material, settings)


def classify(item: BomItem, settings: Settings | None = None) -> tuple[str, str]:
    """``(category, reason)`` of an item."""
    typ = type_of(item.name, settings)
    if is_recognised_type(typ, settings):
        return HARDWARE, f"PDM type {typ}"
    mat = item.material.strip()
    if is_print(mat, typ, settings):
        return PRINT, f"material {mat}" if mat else "no material"
    return HARDWARE, f"material {mat}"


def apply_rules(items: list[BomItem], settings: Settings | None = None) -> None:
    """Set ``typ``, ``pdm_number``, ``nav_number``, ``category`` and ``reason`` in place.

    ``include`` is left as it is (default True for parts): the UI shows the checkbox, the export
    takes the included *print* items (:meth:`Bom.printable`)."""
    for it in items:
        groups = parse_name(it.name, settings) or {}
        it.typ = type_of(it.name, settings)
        it.pdm_number = groups.get("pdm", "")
        it.nav_number = groups.get("nav", "")
        it.category, it.reason = classify(it, settings)
