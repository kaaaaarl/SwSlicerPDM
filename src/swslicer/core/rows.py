"""Column values of one BOM tree row (pure Python, no Qt).

:func:`build_row` merges, for one :class:`BomNode`:

1. the file name (``<Typ>-<PDM>-<NAV>``, :func:`classify.parse_name` / :func:`classify.type_of`),
2. the SolidWorks custom properties read with the BOM (``BomNode.props``, incl. ``Material``),
3. the PDM data card / vault state (:class:`pdm.PdmFileInfo`) - PDM wins where it has a value.

The SolidWorks fallback uses the same candidate names as the PDM data card (``pdm.fields`` in the
config), because data card variables are usually mapped onto custom properties of the same name.

Typ = type code of the file name; else the data card field ``typ``; else ``None`` (shown as
"Ohne"). Druck = no recognised type AND the material is a print material or empty
(:func:`classify.is_print`), parts only.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from swslicer.core import classify
from swslicer.core.config import Settings
from swslicer.core.model import ASSEMBLY, FOLDER, PART, BomNode

#: (key, German header) of every data column, in the default order.
COLUMNS: tuple[tuple[str, str], ...] = (
    ("name", "Name"),
    ("config", "Konfiguration"),
    ("beschreibung", "Beschreibung"),
    ("beschreibung2", "Beschreibung 2"),
    ("typ", "Typ"),
    ("anzahl", "Anzahl"),
    ("material", "Material"),
    ("ausgecheckt", "Ausgecheckt"),
    ("zeichnung", "Zeichnung"),
    ("revision", "Rev."),
    ("status", "Status"),
    ("bemerkung", "Bemerkung"),
    ("pdm_nr", "PDM-Nr."),
    ("nav_nr", "NAV-Nr."),
    ("pfad", "Pfad"),
)
COLUMN_KEYS: tuple[str, ...] = tuple(k for k, _ in COLUMNS)
HEADERS: dict[str, str] = dict(COLUMNS)
HIDDEN_BY_DEFAULT: tuple[str, ...] = ("pdm_nr", "nav_nr", "pfad")
DEFAULT_VISIBLE: tuple[str, ...] = tuple(k for k in COLUMN_KEYS if k not in HIDDEN_BY_DEFAULT)

#: Typ chips besides the configured type codes.
ALL = "Alle"
DUMMY = classify.DUMMY          # "Dummy"
OHNE = "Ohne"
DRUCK = "Druck"

#: SolidWorks custom property names tried when PDM has no value (besides ``pdm.fields``).
SW_EXTRA_CANDIDATES: dict[str, list[str]] = {
    "revision": ["Revision", "Rev", "Rev.", "Revisionsstand"],
    "material": ["Material", "Werkstoff"],
}

#: German texts for the (English) notes the SolidWorks reader attaches to nodes.
NOTE_DE: dict[str, str] = {
    "suppressed": "unterdrückt",
    "excluded from BOM": "aus der Stückliste ausgeschlossen",
    "envelope": "Hüllkörper (nicht in der Stückliste)",
    "lightweight": "vereinfacht geladen (Lightweight) – Eigenschaften evtl. unvollständig",
    "file missing on disk": "Datei fehlt auf der Festplatte",
    "virtual component (stored inside the assembly)": "virtuelle Komponente (in der Baugruppe gespeichert)",
    "properties not read (document not loaded)": "Eigenschaften nicht gelesen (Dokument nicht geladen)",
    "no solid body": "kein Volumenkörper (Layout/Skizze) – nicht druckbar",
}


def note_de(note: str) -> str:
    return NOTE_DE.get(note, note)


def natural_key(text: Any) -> tuple:
    """Sort key: numbers compare numerically ("Teil 2" < "Teil 10"), text case-insensitively;
    empty values sort last."""
    s = "" if text is None else str(text).strip()
    if not s:
        return (1, ())
    parts = re.split(r"(\d+)", s.casefold())
    key = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != "")
    return (0, key)


def lookup(props: Mapping[str, Any] | None, candidates: Iterable[str]) -> str:
    """Value of the first candidate present in ``props`` (case-insensitive) with a value."""
    if not props:
        return ""
    low = {str(k).strip().lower(): v for k, v in props.items()}
    for c in candidates:
        v = low.get(str(c).strip().lower())
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def field_candidates(settings: Settings | None = None) -> dict[str, list[str]]:
    """Column key -> candidate variable / property names (the merged ``pdm.fields``)."""
    from swslicer.core.pdm import merge_settings   # pdm.py imports nothing from the project

    s = settings or Settings()
    fields_ = {k: list(v) for k, v in merge_settings(s.pdm)["fields"].items()}
    for key, extra in SW_EXTRA_CANDIDATES.items():
        fields_[key] = list(dict.fromkeys([*fields_.get(key, []), *extra]))
    return fields_


@dataclass
class Row:
    """Everything the table shows for one node."""

    values: dict[str, str]
    kind: str
    typ: str | None = None           # type code, "Dummy" or None (= "Ohne")
    druck: bool = False              # 3-D print part (see module docstring)
    inactive: bool = False           # suppressed / excluded: greyed, not exportable
    warnings: list[str] = field(default_factory=list)
    pdm: bool = False                # PDM values were merged in

    @property
    def material(self) -> str:
        return self.values.get("material", "")


def build_row(node: BomNode, settings: Settings | None = None, info: Any = None,
              candidates: dict[str, list[str]] | None = None) -> Row:
    """Column values of ``node`` (``info``: :class:`pdm.PdmFileInfo` or ``None``)."""
    s = settings or Settings()
    cands = candidates if candidates is not None else field_candidates(s)
    values = {k: "" for k in COLUMN_KEYS}
    values["name"] = node.name
    row = Row(values=values, kind=node.kind, inactive=bool(node.suppressed or node.excluded))
    row.warnings = [note_de(n) for n in node.notes if n]
    if node.kind == FOLDER:
        return row

    pdm_vars: dict[str, str] = dict(getattr(info, "vars", {}) or {}) if info is not None else {}
    row.pdm = info is not None and bool(getattr(info, "in_vault", False))

    def merged(key: str) -> str:
        v = str(pdm_vars.get(key) or "").strip()
        return v or lookup(node.props, cands.get(key, [key]))

    values["config"] = node.config
    values["anzahl"] = str(node.qty)
    values["pfad"] = node.path
    for key, col in (("beschreibung", "beschreibung"), ("beschreibung2", "beschreibung2"),
                     ("material", "material"), ("notes", "bemerkung")):
        values[col] = merged(key)
    stem = os.path.splitext(os.path.basename(node.path))[0] if node.path else node.name
    groups = classify.parse_name(stem, s) or {}
    values["pdm_nr"] = groups.get("pdm", "") or merged("pdm_nummer")
    values["nav_nr"] = groups.get("nav", "") or merged("nav_nummer")

    typ = classify.type_of(stem, s)
    if typ is None:
        card = merged("typ").strip()
        typ = card.upper() if card else None
        if typ and typ.lower() == DUMMY.lower():
            typ = DUMMY
    row.typ = typ
    values["typ"] = typ or OHNE

    drawing = merged("zeichnung")
    if not drawing and info is not None and getattr(info, "drawing", ""):
        drawing = os.path.basename(str(info.drawing))
    values["zeichnung"] = drawing
    values["revision"] = (str(getattr(info, "revision", "") or "") if info is not None else "") or merged("revision")
    if info is not None:
        values["status"] = str(getattr(info, "state", "") or "")
        values["ausgecheckt"] = str(getattr(info, "checked_out_by", "") or "")
        row.warnings += [str(e) for e in (getattr(info, "errors", None) or []) if e]
    row.druck = (node.kind == PART and classify.is_print(values["material"], typ, s)
                 and "no solid body" not in node.notes and not is_library_part(node.path, s))
    return row


def is_library_part(path: str, settings: Settings | None = None) -> bool:
    """True for Toolbox / Design-Library parts (``non_print_path_markers``), which are never printed."""
    s = settings or Settings()
    norm = (path or "").replace("/", "\\").lower()
    return any(m and m.lower() in norm for m in getattr(s, "non_print_path_markers", []))


def matches(row: Row, chip: str, settings: Settings | None = None) -> bool:
    """True when ``row`` itself belongs to the Typ chip ``chip`` (folders never do)."""
    if not chip or chip == ALL:
        return True
    if row.kind not in (PART, ASSEMBLY):
        return False
    if chip == DRUCK:
        return row.druck
    if chip == OHNE:
        return row.typ is None
    if chip == DUMMY:
        return row.typ == DUMMY
    return (row.typ or "").upper() == chip.upper()


def chips(settings: Settings | None = None) -> list[str]:
    """Chip labels in display order: Alle, the type codes, Dummy, Ohne, Druck."""
    s = settings or Settings()
    codes = [c.upper() for c in s.type_codes if c and c.strip()]
    return [ALL, *dict.fromkeys(codes), DUMMY, OHNE, DRUCK]


def table_text(headers: list[str], rows: list[list[str]]) -> str:
    """Tab-separated text with a header line (tabs / line breaks inside values become blanks)."""
    def clean(v: Any) -> str:
        return re.sub(r"[\t\r\n]+", " ", "" if v is None else str(v))
    lines = ["\t".join(clean(h) for h in headers)]
    lines += ["\t".join(clean(v) for v in r) for r in rows]
    return "\n".join(lines)


__all__ = [
    "ALL", "COLUMNS", "COLUMN_KEYS", "DEFAULT_VISIBLE", "DRUCK", "DUMMY", "HEADERS", "HIDDEN_BY_DEFAULT",
    "OHNE", "Row", "build_row", "chips", "field_candidates", "lookup", "matches", "natural_key", "note_de",
    "table_text",
]
