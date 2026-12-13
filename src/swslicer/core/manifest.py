"""``manifest.csv`` next to the exported files (UTF-8 with BOM so Excel shows umlauts).

The first seven columns are those of the original tool (readers that index by name keep working);
the work edition appends ``typ``, ``pdm_number``, ``nav_number`` and ``material``.
"""

from __future__ import annotations

import csv
from pathlib import Path

from swslicer.core.model import HARDWARE, REFERENCE, Bom, ExportResult

LEGACY_COLUMNS = ("part_file", "configuration", "quantity", "category", "step_file", "notes", "stl_file")
COLUMNS = LEGACY_COLUMNS + ("typ", "pdm_number", "nav_number", "material")


def manifest_rows(bom: Bom, result: ExportResult) -> list[dict[str, str]]:
    """One row per BOM item (exported or not) plus the optional full-assembly row."""
    exported = {f.item.key: f for f in result.files}
    rows = []
    for item in bom.items:
        ef = exported.get(item.key)
        notes = [item.note_text()] if item.note_text() else []
        if ef is not None:
            notes += ef.notes
        elif item.category != HARDWARE and not item.include:
            notes.append("nicht zum Export ausgewählt")
        rows.append({
            "part_file": item.path,
            "configuration": item.config,
            "quantity": str(item.qty),
            "category": item.category,
            "step_file": ef.step_file if ef else "",
            "notes": "; ".join(n for n in notes if n),
            "stl_file": ef.stl_file if ef else "",
            "typ": item.typ or "",
            "pdm_number": item.pdm_number,
            "nav_number": item.nav_number,
            "material": item.material,
        })
    if result.assembly_step:
        rows.append({"part_file": f"(Baugruppe) {Path(bom.source).name}", "configuration": bom.config,
                     "quantity": "1", "category": REFERENCE, "step_file": result.assembly_step,
                     "notes": "Kopie-Export der ganzen Baugruppe", "stl_file": "",
                     "typ": "", "pdm_number": "", "nav_number": "", "material": ""})
    return rows


def write_manifest(bom: Bom, result: ExportResult, name: str = "manifest.csv") -> str:
    path = Path(result.out_dir) / name
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, quoting=csv.QUOTE_ALL)
        w.writeheader()
        w.writerows(manifest_rows(bom, result))
    result.manifest = str(path)
    return str(path)


def read_manifest(path: str) -> list[dict[str, str]]:
    """Rows as dicts; manifests of the original tool (7 columns) get empty work-edition columns."""
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for c in COLUMNS:
            r.setdefault(c, "")
    return rows
