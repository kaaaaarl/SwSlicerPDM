"""Write the BOM table as ``.xlsx`` (openpyxl): bold header, autofilter, column widths, frozen header."""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from swslicer.core.paths import ensure_outside

MAX_WIDTH = 60
SHEET_TITLE = "Stückliste"


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return v
    s = str(v)
    if re.fullmatch(r"\d{1,9}", s) and not (len(s) > 1 and s.startswith("0")):
        return int(s)        # quantities sort / sum as numbers; 6-digit numbers with leading 0 stay text
    return s


def file_name(assembly: str) -> str:
    """``<assembly stem>_Stückliste.xlsx``"""
    stem = Path(assembly).stem if assembly else "Stückliste"
    stem = re.sub(r'[<>:"/\\|?*]+', "_", stem) or "Stückliste"
    return f"{stem}_Stückliste.xlsx"


def export_xlsx(rows: Sequence[Sequence[Any]], headers: Sequence[str], path: str | os.PathLike,
                forbidden_roots: Sequence[str | None] = ()) -> str:
    """Write ``headers`` + ``rows`` to ``path``; raises :class:`paths.ForbiddenOutputError` when the
    folder lies inside a forbidden root (PDM vault) - before anything is written."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    target = Path(path)
    ensure_outside(str(target.parent), forbidden_roots)
    target.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_TITLE
    ws.append([str(h) for h in headers])
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([_cell(v) for v in r])
    ncols = max(len(headers), max((len(r) for r in rows), default=0))
    if ncols:
        last = get_column_letter(ncols)
        ws.auto_filter.ref = f"A1:{last}{max(1, len(rows) + 1)}"
        for i in range(1, ncols + 1):
            values = [headers[i - 1] if i - 1 < len(headers) else ""]
            values += [r[i - 1] if i - 1 < len(r) else "" for r in rows]
            width = max(len(str(v)) for v in values) + 2
            ws.column_dimensions[get_column_letter(i)].width = min(MAX_WIDTH, max(6, width))
    ws.freeze_panes = "A2"
    wb.save(str(target))
    return str(target)


__all__ = ["export_xlsx", "file_name"]
