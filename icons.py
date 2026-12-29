"""
Line icons drawn as inline SVG (24x24 grid, 1.75px rounded strokes), tinted at runtime
so they follow the light / dark theme. All icons are original to this project.
"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

# Only the inner SVG markup; stroke / fill attributes are applied by _svg().
PATHS = {
    "sidebar": '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/><path d="M9.5 4.5v15"/>'
               '<path d="M5.8 8h1.6M5.8 11h1.6M5.8 14h1.6"/>',
    "open": '<path d="M3.5 7.5a2 2 0 0 1 2-2h3.6l2 2h7.4a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    "save": '<path d="M12 4v10"/><path d="M8 10.5l4 4 4-4"/><path d="M5 15.5v2a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-2"/>',
    "print": '<path d="M7 9V4.5h10V9"/><rect x="3.5" y="9" width="17" height="7.5" rx="2"/>'
             '<path d="M7 14h10v5.5H7z"/>',
    "undo": '<path d="M9 7.5L5 11.5l4 4"/><path d="M5 11.5h9a5 5 0 0 1 0 10h-2"/>',
    "redo": '<path d="M15 7.5l4 4-4 4"/><path d="M19 11.5h-9a5 5 0 0 0 0 10h2"/>',
    "chev_up": '<path d="M6.5 14.5l5.5-5.5 5.5 5.5"/>',
    "chev_down": '<path d="M6.5 9.5l5.5 5.5 5.5-5.5"/>',
    "minus": '<path d="M6 12h12"/>',
    "plus": '<path d="M12 6v12M6 12h12"/>',
    "fit_width": '<rect x="4" y="4.5" width="16" height="15" rx="2"/>'
                 '<path d="M7.5 12h9M9.5 10l-2 2 2 2M14.5 10l2 2-2 2"/>',
    "rotate_left": '<path d="M4.5 4.5v5h5"/><path d="M5 9.5A7.5 7.5 0 1 1 6.6 17"/>',
    "rotate_right": '<path d="M19.5 4.5v5h-5"/><path d="M19 9.5A7.5 7.5 0 1 0 17.4 17"/>',
    "crop": '<path d="M7 3.5V17h13.5"/><path d="M3.5 7H17v13.5"/>',
    "trash": '<path d="M4.5 7h15"/><path d="M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2"/>'
             '<path d="M6.5 7l.8 11.6a1.5 1.5 0 0 0 1.5 1.4h6.4a1.5 1.5 0 0 0 1.5-1.4L17.5 7"/>'
             '<path d="M10.2 11v5M13.8 11v5"/>',
    "eye": '<path d="M2.8 12s3.4-6.5 9.2-6.5 9.2 6.5 9.2 6.5-3.4 6.5-9.2 6.5S2.8 12 2.8 12z"/>'
           '<circle cx="12" cy="12" r="2.8"/>',
    "cursor": '<path d="M9 4.5h6M9 19.5h6M12 4.5v15"/>',
    "copy": '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/>'
            '<path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
    "highlight": '<path d="M14.5 4.5l5 5-7.5 7.5H7v-5z"/><path d="M7 17l-2.5 2.5h5"/>'
                 '<path d="M11.5 7.5l5 5"/>',
    "pen": '<path d="M4.5 19.5l1-4.2L15.8 5a2 2 0 0 1 2.8 0l.4.4a2 2 0 0 1 0 2.8L8.7 18.5z"/>'
           '<path d="M13.8 7l3.2 3.2"/>',
    "rect": '<rect x="4.5" y="6" width="15" height="12" rx="1.5"/>',
    "line": '<path d="M5.5 18.5l13-13"/>',
    "arrow": '<path d="M5.5 18.5l13-13"/><path d="M10 5.5h8.5V14"/>',
    "text": '<path d="M5.5 7V5h13v2"/><path d="M12 5v14"/><path d="M9.5 19h5"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1.2 1.2"/>'
            '<path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1.2-1.2"/>',
    "eraser": '<path d="M8.5 19.5l-4-4a1.5 1.5 0 0 1 0-2.1L13.4 4.5a1.5 1.5 0 0 1 2.1 0l4 4a1.5 1.5 0 0 1 0 2.1L11 19.5z"/>'
              '<path d="M8.5 19.5h11"/><path d="M9 9l6 6"/>',
    "document": '<path d="M14 3.5H7.5a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h9a2 2 0 0 0 2-2V8z"/>'
                '<path d="M14 3.5V8h4.5"/><path d="M8.8 12.5h6.4M8.8 15.5h4.4"/>',
}


def _svg(name, color: QColor, stroke=1.75):
    body = PATHS[name]
    c = color.name()
    a = color.alphaF()
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
            f'stroke="{c}" stroke-opacity="{a:.3f}" stroke-width="{stroke}" '
            f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>')


def _dpr():
    app = QApplication.instance()
    screen = app.primaryScreen() if app else None
    return max(2.0, screen.devicePixelRatio() if screen else 2.0)


def pixmap(name, color, size=18, stroke=1.75) -> QPixmap:
    dpr = _dpr()
    px = round(size * dpr)
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    r = QSvgRenderer(QByteArray(_svg(name, QColor(color), stroke).encode()))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r.render(p, QRectF(0, 0, px, px))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name, t, size=18) -> QIcon:
    """Themed icon: normal / disabled / checked (accent) states. `t` is the theme tokens."""
    ic = QIcon()
    normal = pixmap(name, t["icon"], size)
    ic.addPixmap(normal, QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(normal, QIcon.Mode.Active, QIcon.State.Off)
    ic.addPixmap(pixmap(name, t["icon_disabled"], size), QIcon.Mode.Disabled, QIcon.State.Off)
    ic.addPixmap(pixmap(name, t["icon_disabled"], size), QIcon.Mode.Disabled, QIcon.State.On)
    on = pixmap(name, t["accent"], size)
    ic.addPixmap(on, QIcon.Mode.Normal, QIcon.State.On)
    ic.addPixmap(on, QIcon.Mode.Active, QIcon.State.On)
    return ic


def swatch(color, size=18, ring=None) -> QIcon:
    """A round color swatch (current annotation / highlight color)."""
    dpr = _dpr()
    px = round(size * dpr)
    pm = QPixmap(px, px)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(dpr, dpr)
    d = size * 0.62
    rect = QRectF((size - d) / 2, (size - d) / 2, d, d)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(rect)
    pen_c = QColor(ring) if ring is not None else QColor(0, 0, 0, 60)
    p.setPen(pen_c)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(rect.adjusted(0.5, 0.5, -0.5, -0.5))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return QIcon(pm)


def write_svg_file(name, color, path, stroke=2.0):
    """Write a tinted icon to disk (for Qt style sheets, which need image files)."""
    with open(path, "w", encoding="utf-8") as f:
        f.write(_svg(name, QColor(color), stroke))
