"""The BOM tree for the QTreeView: :class:`BomTreeModel` (tree, checkboxes, PDM updates) and
:class:`BomProxy` (Typ chip filter with recursive context, natural sort within each level).

Columns: 0 = checkbox ("☰" header opens the column chooser), 1 = narrow tree column (the view's
indentation and expand arrow are drawn there, ``QTreeView.setTreePosition(1)``), then the data
columns of :data:`rows.COLUMNS`.

Check state is kept per BOM item key (path + configuration), so every occurrence of the same
part shows the same tick; folders / assemblies are tristate and propagate to the parts below
them that are in the current Typ scope.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from PySide6.QtCore import QAbstractItemModel, QModelIndex, QPersistentModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from swslicer.core import rows as R
from swslicer.core.config import Settings
from swslicer.core.model import ASSEMBLY, FOLDER, PART, Bom, BomNode
from swslicer.ui import theme

COL_CHECK = 0
COL_TREE = 1
FIRST_DATA_COL = 2
DATA_KEYS: tuple[str, ...] = R.COLUMN_KEYS
COL_OF: dict[str, int] = {k: FIRST_DATA_COL + i for i, k in enumerate(DATA_KEYS)}
COLUMN_COUNT = FIRST_DATA_COL + len(DATA_KEYS)
CORNER = "☰"

KindRole = Qt.ItemDataRole.UserRole + 1
KeyRole = Qt.ItemDataRole.UserRole + 2
PathRole = Qt.ItemDataRole.UserRole + 3
SortRole = Qt.ItemDataRole.UserRole + 4
DepthRole = Qt.ItemDataRole.UserRole + 5

Index = QModelIndex | QPersistentModelIndex


class TreeItem:
    __slots__ = ("node", "parent", "children", "row_no", "row", "depth", "state")

    def __init__(self, node: BomNode | None, parent: TreeItem | None, row_no: int, depth: int) -> None:
        self.node = node
        self.parent = parent
        self.children: list[TreeItem] = []
        self.row_no = row_no
        self.depth = depth
        self.row: R.Row | None = None
        self.state: Qt.CheckState | None = None

    @property
    def kind(self) -> str:
        return self.node.kind if self.node is not None else ""

    @property
    def key(self) -> str:
        return self.node.key if self.node is not None and self.node.kind == PART else ""

    def walk(self) -> Iterator[TreeItem]:
        yield self
        for c in self.children:
            yield from c.walk()

    def ancestors(self) -> Iterator[TreeItem]:
        p = self.parent
        while p is not None and p.node is not None:
            yield p
            p = p.parent


class BomTreeModel(QAbstractItemModel):
    """Tree of a :class:`Bom` (the root assembly's children are the top-level rows)."""

    def __init__(self, settings: Settings | None = None, parent=None) -> None:
        super().__init__(parent)
        self.settings = settings or Settings()
        self.bom: Bom | None = None
        self.root = TreeItem(None, None, 0, -1)
        self.checked: set[str] = set()
        self.checkable_keys: set[str] = set()
        self.infos: dict[tuple[str, str], Any] = {}
        self.chip = R.ALL
        self._by_file: dict[tuple[str, str], list[TreeItem]] = {}
        self._cands = R.field_candidates(self.settings)
        self._scope_cache: dict[int, bool] = {}
        self.max_depth = 0
        self.user_changed = False          # the user ticked / unticked something since set_bom

    # --- loading ------------------------------------------------------------------------------
    def set_bom(self, bom: Bom | None, checked: set[str] | None = None) -> None:
        """Show ``bom``; ``checked`` = item keys to tick (default: the print parts)."""
        self.beginResetModel()
        self.bom = bom
        self.root = TreeItem(None, None, 0, -1)
        self._by_file.clear()
        self.infos.clear()
        self.max_depth = 0
        if bom is not None and bom.tree is not None:
            tops = bom.tree.children if bom.tree.kind == ASSEMBLY else [bom.tree]
            for n in tops:
                self._add(n, self.root)
        self.checkable_keys = {it.key for it in self.root.walk() if self._checkable(it)}
        self.checked = set(self.default_checks() if checked is None else checked) & self.checkable_keys
        self.user_changed = False
        self._scope_cache.clear()
        self._recompute()
        self.endResetModel()

    def _add(self, node: BomNode, parent: TreeItem) -> TreeItem:
        it = TreeItem(node, parent, len(parent.children), parent.depth + 1)
        it.row = R.build_row(node, self.settings, None, self._cands)
        parent.children.append(it)
        self.max_depth = max(self.max_depth, it.depth)
        if node.path:
            self._by_file.setdefault((node.path.lower(), node.config), []).append(it)
        for c in node.children:
            self._add(c, it)
        return it

    def files(self) -> list[tuple[str, str]]:
        """Unique (path, configuration) of all parts / assemblies (for the PDM lookup), tree order."""
        out: dict[tuple[str, str], tuple[str, str]] = {}
        for it in self.root.walk():
            n = it.node
            if n is not None and n.path and n.kind in (PART, ASSEMBLY):
                out.setdefault((n.path.lower(), n.config), (n.path, n.config))
        return list(out.values())

    def update_info(self, path: str, config: str, info: Any) -> int:
        """Merge PDM values into every row of this file; returns the number of rows updated."""
        items = self._by_file.get((path.lower(), config), [])
        self.infos[(path.lower(), config)] = info
        for it in items:
            it.row = R.build_row(it.node, self.settings, info, self._cands)
            idx = self.index_of(it)
            self.dataChanged.emit(idx, idx.siblingAtColumn(COLUMN_COUNT - 1))
        if items:
            self._scope_cache.clear()
        return len(items)

    # --- check state --------------------------------------------------------------------------
    @staticmethod
    def _checkable(it: TreeItem) -> bool:
        n = it.node
        return (n is not None and n.kind == PART and not n.suppressed and not n.excluded
                and not any(a.node.suppressed or a.node.excluded for a in it.ancestors()))

    def set_chip(self, chip: str) -> None:
        self.chip = chip or R.ALL
        self._scope_cache.clear()
        self._recompute()
        self._emit_checks()

    def matches(self, it: TreeItem) -> bool:
        return it.row is not None and R.matches(it.row, self.chip, self.settings)

    def in_scope(self, it: TreeItem) -> bool:
        """Row matches the chip itself or lies below a row that does (a matching sub-assembly
        brings its content). Ancestors are added by the proxy's recursive filtering."""
        if self.chip == R.ALL:
            return True
        k = id(it)
        v = self._scope_cache.get(k)
        if v is None:
            v = self.matches(it) or (it.parent is not None and it.parent.node is not None and self.in_scope(it.parent))
            self._scope_cache[k] = v
        return v

    def _recompute(self) -> None:
        def visit(it: TreeItem) -> list[bool]:
            """Tick states of the checkable in-scope parts at / below ``it``."""
            if it.node is not None and it.node.kind == PART:
                if self._checkable(it):
                    on = it.key in self.checked
                    it.state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
                    return [on] if self.in_scope(it) else []
                it.state = None
                return []
            states: list[bool] = []
            for c in it.children:
                states += visit(c)
            if not states:
                it.state = None
            elif all(states):
                it.state = Qt.CheckState.Checked
            elif any(states):
                it.state = Qt.CheckState.PartiallyChecked
            else:
                it.state = Qt.CheckState.Unchecked
            return states
        visit(self.root)

    def _emit_checks(self) -> None:
        def emit(parent: TreeItem, pidx: QModelIndex) -> None:
            if not parent.children:
                return
            self.dataChanged.emit(self.index(0, COL_CHECK, pidx),
                                  self.index(len(parent.children) - 1, COL_CHECK, pidx),
                                  [Qt.ItemDataRole.CheckStateRole])
            for c in parent.children:
                if c.children:
                    emit(c, self.index(c.row_no, 0, pidx))
        emit(self.root, QModelIndex())
        self.checks_changed()

    def checks_changed(self) -> None:          # replaced by the window (simple hook, no signal)
        pass

    def set_checked(self, it: TreeItem, on: bool) -> None:
        """Tick / untick ``it`` and every checkable in-scope part below it."""
        keys = {d.key for d in it.walk() if self._checkable(d) and self.in_scope(d)}
        if on:
            self.checked |= keys
        else:
            self.checked -= keys
        self._recompute()
        self._emit_checks()

    def set_checked_keys(self, keys: set[str]) -> None:
        self.checked = set(keys) & self.checkable_keys
        self._recompute()
        self._emit_checks()

    def default_checks(self) -> set[str]:
        """Keys ticked by default: the 3-D print parts (Druck)."""
        return {it.key for it in self.root.walk()
                if self._checkable(it) and it.row is not None and it.row.druck}

    def checked_count(self) -> tuple[int, int]:
        return len(self.checked), len(self.checkable_keys)

    # --- lookup helpers -----------------------------------------------------------------------
    def item(self, index: Index) -> TreeItem | None:
        if not index.isValid():
            return None
        return index.internalPointer()

    def index_of(self, it: TreeItem, column: int = 0) -> QModelIndex:
        if it is self.root or it.parent is None:
            return QModelIndex()
        return self.createIndex(it.row_no, column, it)

    def items(self) -> Iterator[TreeItem]:
        for c in self.root.children:
            yield from c.walk()

    def value(self, it: TreeItem, key: str) -> str:
        return it.row.values.get(key, "") if it.row is not None else ""

    # --- QAbstractItemModel -------------------------------------------------------------------
    def index(self, row: int, column: int, parent: Index = QModelIndex()) -> QModelIndex:
        p = self.item(parent) if parent.isValid() else self.root
        if p is None or row < 0 or row >= len(p.children) or column < 0 or column >= COLUMN_COUNT:
            return QModelIndex()
        return self.createIndex(row, column, p.children[row])

    def parent(self, index: Index = QModelIndex()) -> QModelIndex:  # type: ignore[override]
        it = self.item(index)
        if it is None or it.parent is None or it.parent is self.root:
            return QModelIndex()
        return self.createIndex(it.parent.row_no, 0, it.parent)

    def rowCount(self, parent: Index = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid() and parent.column() != 0:
            return 0
        p = self.item(parent) if parent.isValid() else self.root
        return len(p.children) if p is not None else 0

    def columnCount(self, parent: Index = QModelIndex()) -> int:  # noqa: N802
        return COLUMN_COUNT

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if section == COL_CHECK:
                return CORNER
            if section == COL_TREE:
                return ""
            return R.HEADERS[DATA_KEYS[section - FIRST_DATA_COL]]
        if role == Qt.ItemDataRole.ToolTipRole:
            if section == COL_CHECK:
                return "Spalten ein-/ausblenden"
            if section == COL_TREE:
                return "Auf-/Zuklappen"
            return "Klicken zum Sortieren (auf-/absteigend/Baumreihenfolge) – Rechtsklick: Spalten…"
        if role == Qt.ItemDataRole.TextAlignmentRole and section == COL_CHECK:
            return int(Qt.AlignmentFlag.AlignCenter)
        return None

    def flags(self, index: Index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        f = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        it = self.item(index)
        if index.column() == COL_CHECK and it is not None and it.state is not None:
            f |= Qt.ItemFlag.ItemIsUserCheckable
        return f

    def data(self, index: Index, role=Qt.ItemDataRole.DisplayRole):
        it = self.item(index)
        if it is None or it.row is None:
            return None
        col = index.column()
        row = it.row
        key = DATA_KEYS[col - FIRST_DATA_COL] if col >= FIRST_DATA_COL else ""
        if role == Qt.ItemDataRole.DisplayRole:
            if not key:
                return None
            v = row.values.get(key, "")
            if key == "typ" and it.kind == FOLDER:
                return ""
            return v
        if role == Qt.ItemDataRole.CheckStateRole and col == COL_CHECK:
            return it.state
        if role == KindRole:
            return it.kind
        if role == DepthRole:
            return it.depth
        if role == KeyRole:
            return it.key
        if role == PathRole:
            return it.node.path if it.node is not None else ""
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(it, key)
        if role == Qt.ItemDataRole.ForegroundRole:
            pal = theme.current()
            inactive = row.inactive or (it.node is not None and any(
                a.node.suppressed or a.node.excluded for a in it.ancestors()))
            if inactive:
                return QColor(pal.inactive_row)
            if key == "typ" and row.typ is None:
                return QColor(pal.muted)
            if key == "name" and row.warnings:
                return QColor(pal.warning)
            return None
        if role == Qt.ItemDataRole.FontRole:
            if key == "name" and it.kind == ASSEMBLY:
                f = QFont(QApplication.font())
                f.setBold(True)
                return f
            if row.inactive:
                f = QFont(QApplication.font())
                f.setItalic(True)
                return f
            return None
        if role == Qt.ItemDataRole.DecorationRole and key == "name":
            style = QApplication.style()
            if row.warnings and not row.inactive:
                return style.standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning)
            if it.kind == FOLDER:
                return style.standardIcon(QStyle.StandardPixmap.SP_DirIcon)
            return None
        if role == Qt.ItemDataRole.TextAlignmentRole and key == "anzahl":
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def _tooltip(self, it: TreeItem, key: str) -> str | None:
        row = it.row
        lines: list[str] = []
        if key == "name" or not key or row.warnings:
            n = it.node
            if n is not None and n.path and key == "name":
                lines.append(n.path)
            if row.warnings:
                lines += [f"⚠ {w}" for w in row.warnings]
        if not key and it.state is None and it.kind == PART:
            lines.append("Nicht exportierbar (unterdrückt / ausgeschlossen)")
        if key == "typ" and row.typ is None and it.kind != FOLDER:
            lines.append("Name passt nicht zum Schema <Typ>-<PDM>-<NAV> und kein Typ auf der Datenkarte")
        if key and not lines:
            v = row.values.get(key, "")
            return v if v and len(v) > 30 else None
        return "\n".join(lines) or None

    def setData(self, index: Index, value: Any, role=Qt.ItemDataRole.EditRole) -> bool:  # noqa: N802
        if role != Qt.ItemDataRole.CheckStateRole or index.column() != COL_CHECK:
            return False
        it = self.item(index)
        if it is None or it.state is None:
            return False
        state = value if isinstance(value, Qt.CheckState) else Qt.CheckState(int(value))
        self.user_changed = True
        self.set_checked(it, state == Qt.CheckState.Checked)
        return True


class NameDelegate(QStyledItemDelegate):
    """Name column: indented by tree depth (the expand arrow lives in the narrow column 1, so the
    hierarchy is shown here too); text of rows without an icon is aligned with iconed rows."""

    def __init__(self, step: int, parent=None) -> None:
        super().__init__(parent)
        self.step = step

    def _pad(self, option: QStyleOptionViewItem, index: Index) -> int:
        depth = index.data(DepthRole) or 0
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        icon_w = 0 if icon is not None else option.decorationSize.width() + 4
        return int(depth) * self.step + icon_w

    def paint(self, painter, option, index) -> None:  # noqa: D102
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        style.drawPrimitive(QStyle.PrimitiveElement.PE_PanelItemViewItem, opt, painter, widget)
        opt.rect.adjust(self._pad(opt, index), 0, 0, 0)
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, widget)

    def sizeHint(self, option, index):  # noqa: N802, D102
        s = super().sizeHint(option, index)
        s.setWidth(s.width() + self._pad(option, index))
        return s


class BomProxy(QSortFilterProxyModel):
    """Typ filter (recursive: ancestors of matching rows stay as context) + natural sort."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setRecursiveFilteringEnabled(True)
        self.setDynamicSortFilter(False)

    def src(self) -> BomTreeModel:
        return self.sourceModel()  # type: ignore[return-value]

    def set_chip(self, chip: str) -> None:
        self.refilter(lambda: self.src().set_chip(chip))

    def refilter(self, change: Callable[[], None] | None = None) -> None:
        """Re-run the filter (after ``change`` altered what it depends on)."""
        if hasattr(self, "beginFilterChange"):          # Qt >= 6.9 (invalidateFilter is deprecated)
            self.beginFilterChange()
            if change is not None:
                change()
            self.endFilterChange()
        else:  # pragma: no cover - older Qt
            if change is not None:
                change()
            self.invalidateFilter()

    def filterAcceptsRow(self, row: int, parent: Index) -> bool:  # noqa: N802
        m = self.src()
        idx = m.index(row, 0, parent)
        it = m.item(idx)
        return it is not None and m.in_scope(it)

    def lessThan(self, left: Index, right: Index) -> bool:  # noqa: N802
        lk, rk = left.data(KindRole), right.data(KindRole)
        lf, rf = lk == FOLDER, rk == FOLDER
        if lf != rf:          # folders first in both directions (like the FeatureManager)
            return lf if self.sortOrder() == Qt.SortOrder.AscendingOrder else rf
        a = R.natural_key(left.data(Qt.ItemDataRole.DisplayRole))
        b = R.natural_key(right.data(Qt.ItemDataRole.DisplayRole))
        if a == b:
            return left.row() < right.row()
        return a < b

    def item(self, index: Index) -> TreeItem | None:
        return self.src().item(self.mapToSource(index)) if index.isValid() else None

    def visible_items(self, parent: QModelIndex = QModelIndex()) -> Iterator[TreeItem]:
        """Items passing the filter, depth first in view order (expanded or not)."""
        for r in range(self.rowCount(parent)):
            idx = self.index(r, 0, parent)
            it = self.item(idx)
            if it is not None:
                yield it
            yield from self.visible_items(idx)


__all__ = ["BomProxy", "BomTreeModel", "DepthRole", "NameDelegate", "COLUMN_COUNT", "COL_CHECK", "COL_OF", "COL_TREE", "CORNER",
           "DATA_KEYS", "FIRST_DATA_COL", "KeyRole", "KindRole", "PathRole", "SortRole", "TreeItem"]
