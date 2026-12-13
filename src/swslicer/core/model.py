"""Plain data of the SolidWorks -> Slicer tool (no Qt, no COM)."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PRINT = "print"
HARDWARE = "hardware"            # not printed: PDM-typed / purchased part or non-print material
REFERENCE = "reference"          # the optional full-assembly STEP row of the manifest
CATEGORIES = (PRINT, HARDWARE)

STEP = "step"
STL = "stl"
FORMATS = (STEP, STL)

# BomNode kinds
FOLDER = "folder"
ASSEMBLY = "assembly"
PART = "part"
NODE_KINDS = (FOLDER, ASSEMBLY, PART)


def item_key(path: str, config: str) -> str:
    return f"{path.lower()}|{config}"


@dataclass
class BomItem:
    """One unique (part file, referenced configuration) of an assembly (flat, aggregated)."""

    path: str
    config: str = ""
    qty: int = 1
    category: str = PRINT
    include: bool = True
    notes: list[str] = field(default_factory=list)
    reason: str = ""                  # why the classifier chose the category
    solid_bodies: int = -1            # -1 = unknown (lightweight / not loaded)
    instances: list[str] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)   # SolidWorks custom properties (+ "Material")
    typ: str | None = None            # type code from the file name (classify.type_of)
    pdm_number: str = ""
    nav_number: str = ""

    @property
    def key(self) -> str:
        return item_key(self.path, self.config)

    @property
    def name(self) -> str:
        return Path(self.path).stem

    @property
    def material(self) -> str:
        for k, v in self.props.items():
            if k.lower() == "material":
                return str(v)
        return ""

    def note_text(self) -> str:
        parts = [self.reason] if self.reason else []
        parts += [n for n in self.notes if n and n != self.reason]
        return "; ".join(parts)


@dataclass
class BomNode:
    """One node of the BOM tree: a feature-tree folder, a (sub-)assembly or a part.

    Identical siblings (same path + configuration under the same parent) are collapsed into one
    node with ``qty`` > 1; ``qty`` is per instance of the parent. A collapsed sub-assembly keeps the
    children of its first instance. Suppressed / excluded / envelope components stay in the tree
    (flagged) but are not in :attr:`Bom.items`.
    """

    kind: str
    name: str
    path: str = ""
    config: str = ""
    qty: int = 1
    children: list[BomNode] = field(default_factory=list)
    suppressed: bool = False
    excluded: bool = False
    notes: list[str] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    instances: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        """:attr:`BomItem.key` of a part node ("" for folders)."""
        return item_key(self.path, self.config) if self.path else ""

    @property
    def merge_key(self) -> tuple:
        return (self.kind, self.path.lower(), self.config, self.suppressed, self.excluded)

    def walk(self) -> Iterator[BomNode]:
        """This node and all descendants, depth first."""
        yield self
        for c in self.children:
            yield from c.walk()

    def find(self, name: str) -> BomNode | None:
        return next((n for n in self.walk() if n.name == name), None)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "name": self.name, "path": self.path, "config": self.config,
                "qty": self.qty, "suppressed": self.suppressed, "excluded": self.excluded,
                "notes": list(self.notes), "props": dict(self.props),
                "children": [c.to_dict() for c in self.children]}


@dataclass
class Bom:
    """Result of reading an assembly (or a single part): the tree and the flat item list."""

    source: str
    items: list[BomItem] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)   # suppressed / excluded / envelope components
    warnings: list[str] = field(default_factory=list)
    config: str = ""                                    # configuration that was read
    active_config: str = ""                             # active configuration of the source document
    tree: BomNode | None = None

    @property
    def is_assembly(self) -> bool:
        return self.source.lower().endswith(".sldasm")

    def printable(self) -> list[BomItem]:
        return [i for i in self.items if i.include and i.category == PRINT and i.qty > 0]

    def select(self, keys: Iterable[str]) -> list[BomItem]:
        """Mark exactly the items with these :attr:`BomItem.key` values as ``include`` (all others
        not) and return them (qty > 0), REGARDLESS of the category: the work edition exports
        whatever the user ticked. The flags also end up in ``manifest.csv``."""
        wanted = set(keys)
        for i in self.items:
            i.include = i.key in wanted
        return [i for i in self.items if i.include and i.qty > 0]

    def selected(self) -> list[BomItem]:
        """The included items (qty > 0), whatever their category."""
        return [i for i in self.items if i.include and i.qty > 0]

    def item(self, key: str) -> BomItem | None:
        return next((i for i in self.items if i.key == key), None)


@dataclass
class ExportOptions:
    out_dir: str
    formats: tuple[str, ...] = (STEP,)
    full_assembly_step: bool = False
    forbidden_roots: tuple[str, ...] = ()     # out_dir must not be inside any of these (vault ...)


@dataclass
class ExportedFile:
    item: BomItem
    step_file: str = ""      # file names relative to out_dir ("" = not exported)
    stl_file: str = ""
    notes: list[str] = field(default_factory=list)
    ok: bool = True


@dataclass
class ExportResult:
    out_dir: str
    files: list[ExportedFile] = field(default_factory=list)
    manifest: str = ""
    assembly_step: str = ""
    cancelled: bool = False
    warnings: list[str] = field(default_factory=list)
    source_changed: list[str] = field(default_factory=list)   # source files whose mtime/size changed

    def stl_jobs(self) -> list[tuple[str, int]]:
        """(absolute STL path, quantity) for every exported print part."""
        out = Path(self.out_dir)
        return [(str(out / f.stl_file), f.item.qty) for f in self.files if f.ok and f.stl_file]

    def files_for(self, fmt: str) -> list[str]:
        out = Path(self.out_dir)
        attr = "step_file" if fmt == STEP else "stl_file"
        return [str(out / getattr(f, attr)) for f in self.files if f.ok and getattr(f, attr)]


class Cancelled(Exception):
    """Raised inside a job when the user pressed Cancel."""
