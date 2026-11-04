"""
App-wide look: light / dark color tokens, a matching QPalette and one style sheet.
The theme follows the system appearance and switches live when it changes.

Widgets that paint themselves (page view, thumbnails, icons) read `tokens()` and
listen to `notifier.changed`.
"""
from __future__ import annotations

import os
import tempfile

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QPalette

import icons

LIGHT = {
    "dark": False,
    "window": "#f6f6f8",        # dialogs, general background
    "chrome": "#fbfbfc",        # toolbars
    "sidebar": "#f2f2f5",
    "surface": "#ffffff",       # inputs, menus, lists
    "canvas": "#e6e7eb",        # behind the pages
    "border": "#dcdce1",
    "border_strong": "#c8c8cf",
    "text": "#1d1d1f",
    "text2": "#6e6e76",
    "text3": "#a1a1a8",
    "icon": "#3c3c43",
    "icon_disabled": "#bdbdc4",
    "hover": "rgba(0,0,0,0.055)",
    "pressed": "rgba(0,0,0,0.10)",
    "accent": "#2f6df6",
    "accent_hover": "#2862e0",
    "accent_soft": "rgba(47,109,246,0.13)",
    "accent_text": "#ffffff",
    "selection": "rgba(47,109,246,0.16)",
    "shadow": (0, 0, 0),
    "scroll": "rgba(0,0,0,0.22)",
    "scroll_hover": "rgba(0,0,0,0.38)",
}

DARK = {
    "dark": True,
    "window": "#232326",
    "chrome": "#2b2b2f",
    "sidebar": "#262629",
    "surface": "#323236",
    "canvas": "#18181a",
    "border": "#3b3b40",
    "border_strong": "#4a4a50",
    "text": "#f2f2f5",
    "text2": "#a3a3ab",
    "text3": "#6f6f77",
    "icon": "#d6d6dc",
    "icon_disabled": "#5c5c63",
    "hover": "rgba(255,255,255,0.07)",
    "pressed": "rgba(255,255,255,0.12)",
    "accent": "#4d8bff",
    "accent_hover": "#6199ff",
    "accent_soft": "rgba(77,139,255,0.20)",
    "accent_text": "#ffffff",
    "selection": "rgba(77,139,255,0.24)",
    "shadow": (0, 0, 0),
    "scroll": "rgba(255,255,255,0.22)",
    "scroll_hover": "rgba(255,255,255,0.38)",
}


class _Notifier(QObject):
    changed = Signal()


notifier = _Notifier()
_current = LIGHT
_asset_dir = None


def tokens():
    return _current


def qcolor(key) -> QColor:
    """A token as QColor (understands both #hex and rgba(r,g,b,a) strings)."""
    v = _current[key]
    if isinstance(v, str) and v.startswith("rgba("):
        r, g, b, a = (float(x) for x in v[5:-1].split(","))
        return QColor(int(r), int(g), int(b), int(a * 255))
    return QColor(v)


def _system_is_dark(app):
    try:
        return app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except AttributeError:                       # Qt < 6.5
        return app.palette().color(QPalette.ColorRole.Window).lightness() < 128


def _palette(t):
    p = QPalette()
    C = QPalette.ColorRole
    sets = {
        C.Window: t["window"], C.WindowText: t["text"], C.Base: t["surface"],
        C.AlternateBase: t["sidebar"], C.Text: t["text"], C.Button: t["surface"],
        C.ButtonText: t["text"], C.ToolTipBase: t["surface"], C.ToolTipText: t["text"],
        C.PlaceholderText: t["text3"], C.Highlight: t["accent"],
        C.HighlightedText: t["accent_text"], C.Link: t["accent"], C.BrightText: "#ff453a",
        C.Light: t["surface"], C.Midlight: t["border"], C.Mid: t["border_strong"],
        C.Dark: t["border_strong"], C.Shadow: "#000000",
    }
    for role, val in sets.items():
        p.setColor(role, QColor(val))
    for role in (C.Text, C.WindowText, C.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(t["text3"]))
    return p


def _assets(t):
    """Small SVG files referenced from the style sheet (combo / spin arrows, checkmarks)."""
    global _asset_dir
    if _asset_dir is None:
        _asset_dir = tempfile.mkdtemp(prefix="pdfeditor-theme-")
    mode = "dark" if t["dark"] else "light"
    out = {}
    for name, color in (("chev_down", t["text2"]), ("chev_up", t["text2"])):
        path = os.path.join(_asset_dir, f"{name}-{mode}.svg")
        icons.write_svg_file(name, color, path, stroke=2.2)
        out[name] = path.replace("\\", "/")
    return out


def style_sheet(t):
    a = _assets(t)
    return f"""
* {{ outline: 0; }}
QMainWindow, QDialog {{ background: {t['window']}; }}
QToolTip {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']};
    border-radius: 6px; padding: 4px 8px;
}}

/* ---------- Toolbars ---------- */
QToolBar {{
    background: {t['chrome']}; border: none; spacing: 2px; padding: 5px;
}}
QToolBar#annotation_toolbar {{
    border-bottom: 1px solid {t['border']};
}}
QToolBar::separator {{ background: {t['border']}; width: 1px; margin: 7px 8px; }}
QToolBar QToolButton {{
    background: transparent; border: none; border-radius: 7px;
    padding: 4px; margin: 0px; color: {t['text']};
}}
QToolBar QToolButton:hover {{ background: {t['hover']}; }}
QToolBar QToolButton:pressed {{ background: {t['pressed']}; }}
QToolBar QToolButton:checked {{ background: {t['accent_soft']}; color: {t['accent']}; }}
QToolBar QToolButton:disabled {{ color: {t['text3']}; }}
QToolBar QToolButton[popupMode="1"] {{ padding-right: 14px; }}
QToolBar QToolButton::menu-button {{ border: none; width: 12px; }}
QToolBar QLabel {{ color: {t['text2']}; padding: 0 2px; }}
QToolBar QToolButton#text_button {{ padding: 5px 10px; font-weight: 500; }}
QToolBar QToolButton#primary {{
    background: {t['accent']}; color: {t['accent_text']}; padding: 5px 12px; font-weight: 600;
}}
QToolBar QToolButton#primary:hover {{ background: {t['accent_hover']}; }}

/* ---------- Inputs ---------- */
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{
    background: {t['surface']}; color: {t['text']};
    border: 1px solid {t['border']}; border-radius: 7px;
    padding: 2px 8px; min-height: 20px;
    selection-background-color: {t['accent']}; selection-color: {t['accent_text']};
}}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover {{
    border-color: {t['border_strong']};
}}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{
    border: 1px solid {t['accent']};
}}
QComboBox:disabled, QSpinBox:disabled, QLineEdit:disabled {{ color: {t['text3']}; }}
QComboBox {{ padding-right: 22px; }}
QComboBox::drop-down {{ border: none; width: 20px; subcontrol-origin: padding; subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url("{a['chev_down']}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']};
    border-radius: 8px; padding: 4px; selection-background-color: {t['accent']};
    selection-color: {t['accent_text']};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border; subcontrol-position: top right; width: 18px; border: none;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border; subcontrol-position: bottom right; width: 18px; border: none;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url("{a['chev_up']}"); width: 10px; height: 10px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url("{a['chev_down']}"); width: 10px; height: 10px; }}
QSpinBox#page_spin {{ padding: 3px 4px; font-weight: 600; }}

/* ---------- Buttons (dialogs) ---------- */
QPushButton {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']};
    border-radius: 7px; padding: 5px 16px; min-height: 18px;
}}
QPushButton:hover {{ border-color: {t['border_strong']}; background: {t['window']}; }}
QPushButton:pressed {{ background: {t['pressed']}; }}
QPushButton:default {{
    background: {t['accent']}; color: {t['accent_text']}; border: 1px solid {t['accent']};
}}
QPushButton:default:hover {{ background: {t['accent_hover']}; }}
QPushButton:disabled {{ color: {t['text3']}; background: {t['window']}; }}
QCheckBox, QRadioButton {{ spacing: 7px; }}
QGroupBox {{
    border: 1px solid {t['border']}; border-radius: 9px; margin-top: 14px; padding: 10px 8px 8px 8px;
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {t['text2']}; font-weight: 600;
}}

/* ---------- Sidebar ---------- */
QWidget#sidebar {{ background: {t['sidebar']}; }}
QWidget#segmented {{
    background: {t['hover']}; border-radius: 8px;
}}
QWidget#segmented QToolButton {{
    background: transparent; border: none; border-radius: 6px;
    padding: 4px 6px; color: {t['text2']}; font-weight: 500;
}}
QWidget#segmented QToolButton:hover {{ color: {t['text']}; }}
QWidget#segmented QToolButton:checked {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']};
}}
QListWidget#thumbnails, QTreeWidget#sidebar_tree {{
    background: {t['sidebar']}; border: none; color: {t['text']};
}}
QTreeWidget#sidebar_tree {{ padding: 0 6px 0 8px; }}
QTreeWidget#sidebar_tree::item {{ padding: 4px 2px; border-radius: 6px; }}
QTreeWidget#sidebar_tree::item:hover {{ background: {t['hover']}; }}
QTreeWidget#sidebar_tree::item:selected {{ background: {t['selection']}; color: {t['text']}; }}
QLabel#empty_hint {{ color: {t['text3']}; }}
QSplitter::handle {{ background: {t['border']}; }}
QSplitter::handle:horizontal {{ width: 1px; }}

/* ---------- Scroll bars ---------- */
QScrollBar:vertical {{ background: transparent; width: 11px; margin: 2px 1px; }}
QScrollBar:horizontal {{ background: transparent; height: 11px; margin: 1px 2px; }}
QScrollBar::handle:vertical {{ background: {t['scroll']}; border-radius: 4px; min-height: 36px; margin: 0 2px; }}
QScrollBar::handle:horizontal {{ background: {t['scroll']}; border-radius: 4px; min-width: 36px; margin: 2px 0; }}
QScrollBar::handle:hover {{ background: {t['scroll_hover']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; border: none; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

/* ---------- Menus ---------- */
QMenu {{
    background: {t['surface']}; color: {t['text']}; border: 1px solid {t['border']};
    border-radius: 9px; padding: 5px;
}}
QMenu::item {{ padding: 5px 22px 5px 12px; border-radius: 5px; }}
QMenu::item:selected {{ background: {t['accent']}; color: {t['accent_text']}; }}
QMenu::item:disabled {{ color: {t['text3']}; }}
QMenu::separator {{ height: 1px; background: {t['border']}; margin: 4px 8px; }}

/* ---------- Status bar ---------- */
QStatusBar {{
    background: {t['chrome']}; color: {t['text2']}; border-top: 1px solid {t['border']};
}}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {t['text2']}; padding: 0 8px; }}

/* ---------- Lists / tables in dialogs ---------- */
QListWidget, QTreeWidget, QTableWidget {{
    background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px;
}}
QListWidget::item:selected, QTreeWidget::item:selected {{
    background: {t['selection']}; color: {t['text']};
}}
"""


def apply(app):
    """Install the Fusion style + theme on `app` and keep it in sync with the system."""
    global _current
    app.setStyle("Fusion")
    _current = DARK if _system_is_dark(app) else LIGHT
    app.setPalette(_palette(_current))
    app.setStyleSheet(style_sheet(_current))
    if not getattr(app, "_theme_hooked", False):
        app._theme_hooked = True
        try:
            app.styleHints().colorSchemeChanged.connect(lambda *_: _reapply(app))
        except AttributeError:
            pass


def _reapply(app):
    global _current
    new = DARK if _system_is_dark(app) else LIGHT
    if new is _current:
        return
    _current = new
    app.setPalette(_palette(_current))
    app.setStyleSheet(style_sheet(_current))
    notifier.changed.emit()
