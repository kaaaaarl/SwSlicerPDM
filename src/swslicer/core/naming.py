"""Part numbering scheme ``<Typ>-<PDM-Nummer>-<NAV-Nummer>`` and "similar file" search.

File names at the workplace look like ``ME-223456-789012.SLDPRT`` or ``BG-123456-789012.SLDASM``:
a short type code (letters), the 6-digit PDM number and the 6-digit NAV (ERP) number. Copies and
variants carry a suffix (``ME-223456-789012 - Kopie``, ``..._v2``, ``...-1`` as SolidWorks
instance number, ``...<Default>`` configuration text); ``_`` and blanks are accepted as
separators too.

No project imports - usable stand-alone.
"""

from __future__ import annotations

import difflib
import os
import re
from dataclasses import dataclass
from typing import Iterable

#: Regex for the numbering scheme (matched case-insensitively against the file stem).
#: Groups: ``typ``, ``pdm``, ``nav``, ``rest``. The numbers must be exactly 6 digits.
DEFAULT_PATTERN = r"^\s*(?P<typ>[A-Za-z]{1,6})\s*[-_ ]\s*(?P<pdm>\d{6})\s*[-_ ]\s*(?P<nav>\d{6})(?!\d)(?P<rest>.*)$"

#: File extensions that are stripped before matching (anything else is kept in the stem).
_EXT_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{1,7}$")

#: Version / copy suffixes removed to find the "base name" of a variant (applied repeatedly).
_SUFFIX_RES = [
    re.compile(r"\s*-\s*(kopie|copy)(\s*\(\d+\))?$", re.I),  # " - Kopie", " - Kopie (2)"
    re.compile(r"\s*\(\d{1,3}\)$"),  # " (2)"
    re.compile(r"[\s_\-.]*v(er(sion)?)?\s*\d{1,3}$", re.I),  # "_v2", "-V3", " version 2", "v2"
    re.compile(r"[\s_\-]+(rev\s*[a-z0-9]{1,2}|r\d{1,2})$", re.I),  # "_revB", " rev 2", "_r3"
    re.compile(r"[\s_\-]\d{1,3}$"),  # "-2", "_3", " 4" (short numbers only, not the 6-digit NAV)
    re.compile(r"\s*<[^<>]*>$"),  # "<Default>" configuration text
    re.compile(r"^(kopie von|copy of)\s+", re.I),  # "Kopie von X"
]


@dataclass(frozen=True)
class NameParts:
    """Parsed ``<Typ>-<PDM>-<NAV><rest>`` name; ``typ`` is upper-case, ``rest`` the suffix."""

    typ: str
    pdm_nummer: str
    nav_nummer: str
    rest: str = ""

    @property
    def base(self) -> str:
        """Canonical name without suffix, e.g. ``ME-223456-789012``."""
        return f"{self.typ}-{self.pdm_nummer}-{self.nav_nummer}"


_compiled: dict[str, re.Pattern[str]] = {}


def _regex(pattern: str) -> re.Pattern[str]:
    rx = _compiled.get(pattern)
    if rx is None:
        rx = _compiled[pattern] = re.compile(pattern, re.IGNORECASE)
    return rx


def stem_of(path_or_stem: str) -> str:
    """File name without folder and without a file extension (``.SLDPRT`` etc.)."""
    name = os.path.basename(str(path_or_stem).replace("/", os.sep).replace("\\", os.sep)).strip()
    return _EXT_RE.sub("", name)


def parse_name(path_or_stem: str, pattern: str = DEFAULT_PATTERN) -> NameParts | None:
    """Split a path, file name or stem into :class:`NameParts`; ``None`` if it does not match.

    A custom ``pattern`` must provide the named groups ``typ``, ``pdm``, ``nav`` (``rest``
    optional).
    """
    if not path_or_stem:
        return None
    m = _regex(pattern).match(stem_of(path_or_stem))
    if not m:
        return None
    groups = m.groupdict()
    rest = (groups.get("rest") or "").strip()
    return NameParts(
        typ=(groups.get("typ") or "").upper(),
        pdm_nummer=groups.get("pdm") or "",
        nav_nummer=groups.get("nav") or "",
        rest=rest,
    )


def sort_key(name: str, pattern: str = DEFAULT_PATTERN) -> tuple:
    """Sort key: matched names by (typ, PDM, NAV, name); unmatched names after them by name."""
    stem = stem_of(name).lower()
    parts = parse_name(name, pattern)
    if parts is None:
        return (1, "", "", "", stem, os.path.basename(str(name)).lower())
    return (0, parts.typ, parts.pdm_nummer, parts.nav_nummer, stem, os.path.basename(str(name)).lower())


def base_name(path_or_stem: str) -> str:
    """Lower-case stem with copy/version suffixes removed (``Halter_v2`` -> ``halter``)."""
    stem = stem_of(path_or_stem).strip()
    for _ in range(10):
        before = stem
        for rx in _SUFFIX_RES:
            stem = rx.sub("", stem).strip()
        if stem == before or not stem:
            break
    return (stem or stem_of(path_or_stem)).lower()


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def similar_files(
    path: str,
    candidates: Iterable[str],
    limit: int = 10,
    pattern: str = DEFAULT_PATTERN,
    min_ratio: float = 0.6,
) -> list[str]:
    """Other files that are probably variants of ``path`` (for "replace with similar part").

    Ranking: (1) same PDM number, (2) same base name after removing version/copy suffixes
    (``_v2``, ``-2``, `` (2)``, `` - Kopie``), (3) ``difflib`` similarity of the stems
    >= ``min_ratio``. Within a tier files with the same extension come first, then the more
    similar ones. ``path`` itself and duplicates are skipped.
    """
    me = parse_name(path, pattern)
    my_base = base_name(path)
    my_stem = stem_of(path).lower()
    my_ext = os.path.splitext(path)[1].lower()
    ranked: list[tuple[int, int, float, str, str]] = []
    seen: set[str] = set()
    for cand in candidates:
        if not cand:
            continue
        norm = os.path.normcase(os.path.abspath(cand))
        if norm in seen or _same_path(cand, path):
            continue
        seen.add(norm)
        stem = stem_of(cand).lower()
        ratio = difflib.SequenceMatcher(None, my_stem, stem).ratio()
        other = parse_name(cand, pattern)
        if me is not None and other is not None and other.pdm_nummer == me.pdm_nummer:
            tier = 0
        elif base_name(cand) == my_base:
            tier = 1
        elif ratio >= min_ratio:
            tier = 2
        else:
            continue
        ext_rank = 0 if os.path.splitext(cand)[1].lower() == my_ext else 1
        ranked.append((tier, ext_rank, -ratio, stem, cand))
    ranked.sort()
    return [r[-1] for r in ranked[: max(0, limit)]]


__all__ = ["DEFAULT_PATTERN", "NameParts", "base_name", "parse_name", "similar_files", "sort_key", "stem_of"]
