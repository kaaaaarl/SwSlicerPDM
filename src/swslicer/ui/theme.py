"""Look of the tool: Fusion style, a calm light office palette (default) or a dark variant.

The ONE place for colours, spacing and fonts. Widgets use :data:`SP` (spacing) and the helpers
below instead of hard-coded values; colours come from the active :class:`Palette`.
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QStyleFactory

LIGHT = "hell"
DARK = "dunkel"


@dataclass(frozen=True)
class Spacing:
    """4/8 px grid (logical pixels - Qt scales them with the Windows display scaling)."""

    xs: int = 2
    s: int = 4
    m: int = 8
    l: int = 12          # noqa: E741
    xl: int = 16
    margin: int = 10      # window content margin
    radius: int = 4
    check_col: int = 30   # width of the checkbox column (before scaling with the font)


SP = Spacing()


@dataclass(frozen=True)
class Palette:
    name: str
    window: str
    base: str
    alt_base: str
    text: str
    muted: str
    disabled: str
    border: str
    button: str
    accent: str
    accent_text: str
    highlight: str
    highlight_text: str
    warning: str
    danger: str
    inactive_row: str
    chip_hover: str


LIGHT_PALETTE = Palette(
    name=LIGHT,
    window="#f3f4f6", base="#ffffff", alt_base="#f7f8fa", text="#1f2328", muted="#5f6670",
    disabled="#9aa0a8", border="#c9ced6", button="#fbfbfc", accent="#1f6fbf", accent_text="#ffffff",
    highlight="#cfe3f8", highlight_text="#0f1a26", warning="#b26a00", danger="#b3261e",
    inactive_row="#8c939c", chip_hover="#e6ecf3",
)

DARK_PALETTE = Palette(
    name=DARK,
    window="#202328", base="#1a1d21", alt_base="#22262b", text="#e3e6eb", muted="#a2a9b4",
    disabled="#6b727d", border="#3b4048", button="#2a2e35", accent="#4c9be8", accent_text="#ffffff",
    highlight="#264f78", highlight_text="#ffffff", warning="#e3b55f", danger="#e5676a",
    inactive_row="#7d8590", chip_hover="#30353d",
)

_current: Palette = LIGHT_PALETTE


def current() -> Palette:
    return _current


def palette_for(name: str | None) -> Palette:
    return DARK_PALETTE if (name or "").strip().lower() in (DARK, "dark") else LIGHT_PALETTE


def mono_font(point_size: int | None = None) -> QFont:
    """Monospace font for the log (Consolas on Windows)."""
    f = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    f.setFamilies(["Consolas", "Cascadia Mono", f.family()])
    f.setStyleHint(QFont.StyleHint.Monospace)
    if point_size:
        f.setPointSize(point_size)
    else:
        f.setPointSize(max(8, QApplication.font().pointSize()))
    return f


def _qpalette(p: Palette) -> QPalette:
    pal = QPalette()
    c = QColor
    for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
        pal.setColor(group, QPalette.ColorRole.Window, c(p.window))
        pal.setColor(group, QPalette.ColorRole.WindowText, c(p.text))
        pal.setColor(group, QPalette.ColorRole.Base, c(p.base))
        pal.setColor(group, QPalette.ColorRole.AlternateBase, c(p.alt_base))
        pal.setColor(group, QPalette.ColorRole.Text, c(p.text))
        pal.setColor(group, QPalette.ColorRole.Button, c(p.button))
        pal.setColor(group, QPalette.ColorRole.ButtonText, c(p.text))
        pal.setColor(group, QPalette.ColorRole.ToolTipBase, c(p.base))
        pal.setColor(group, QPalette.ColorRole.ToolTipText, c(p.text))
        pal.setColor(group, QPalette.ColorRole.PlaceholderText, c(p.muted))
        pal.setColor(group, QPalette.ColorRole.Highlight, c(p.highlight))
        pal.setColor(group, QPalette.ColorRole.HighlightedText, c(p.highlight_text))
        pal.setColor(group, QPalette.ColorRole.Link, c(p.accent))
        pal.setColor(group, QPalette.ColorRole.Mid, c(p.border))
        pal.setColor(group, QPalette.ColorRole.Midlight, c(p.alt_base))
        pal.setColor(group, QPalette.ColorRole.Dark, c(p.border))
    d = QPalette.ColorGroup.Disabled
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        pal.setColor(d, role, c(p.disabled))
    pal.setColor(d, QPalette.ColorRole.Base, c(p.window))
    pal.setColor(d, QPalette.ColorRole.Button, c(p.window))
    pal.setColor(d, QPalette.ColorRole.Window, c(p.window))
    pal.setColor(d, QPalette.ColorRole.Highlight, c(p.border))
    return pal


def stylesheet(p: Palette) -> str:
    r = SP.radius
    return f"""
QToolButton[chip="true"] {{
    border: 1px solid {p.border}; border-radius: {r + 6}px; padding: 2px 10px;
    background: {p.button}; color: {p.text};
}}
QToolButton[chip="true"]:hover {{ background: {p.chip_hover}; }}
QToolButton[chip="true"]:checked {{
    background: {p.accent}; color: {p.accent_text}; border-color: {p.accent};
}}
QPushButton[primary="true"] {{
    background: {p.accent}; color: {p.accent_text}; border: 1px solid {p.accent};
    border-radius: {r}px; padding: 4px 14px; font-weight: 600;
}}
QPushButton[primary="true"]:disabled {{ background: {p.border}; border-color: {p.border}; color: {p.disabled}; }}
QPushButton {{ padding: 4px 12px; }}
QLabel[muted="true"] {{ color: {p.muted}; }}
QToolButton[logtoggle="true"] {{ border: none; color: {p.muted}; padding: 2px 4px; font-weight: 600; }}
QToolButton[logtoggle="true"]:hover {{ color: {p.text}; }}
QTreeView {{ border: 1px solid {p.border}; }}
QPlainTextEdit[log="true"] {{ border: 1px solid {p.border}; background: {p.base}; }}
QHeaderView::section {{ padding: 3px 6px; }}
"""


def apply(app: QApplication, name: str | None = LIGHT) -> Palette:
    """Fusion style + palette + small stylesheet for ``app``; returns the palette used."""
    global _current
    p = palette_for(name)
    _current = p
    style = QStyleFactory.create("Fusion")
    if style is not None:
        app.setStyle(style)
    font = app.font()
    font.setFamilies(["Segoe UI", font.family()])
    if font.pointSize() < 9:
        font.setPointSize(9)
    app.setFont(font)
    app.setPalette(_qpalette(p))
    app.setStyleSheet(stylesheet(p))
    return p


__all__ = ["DARK", "DARK_PALETTE", "LIGHT", "LIGHT_PALETTE", "Palette", "SP", "Spacing", "apply",
           "current", "mono_font", "palette_for", "stylesheet"]
