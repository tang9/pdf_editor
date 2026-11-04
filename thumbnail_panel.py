"""
Left-side thumbnail panel: shows thumbnails of all pages, supports multi-selection
and drag-to-reorder. Thumbnails are also rendered on demand, and yield priority to
the main reading area.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap

import theme
from PySide6.QtWidgets import (QAbstractItemView, QListWidget, QListWidgetItem,
                               QStyle, QStyledItemDelegate)

THUMB_W = 110
MAX_THUMB_H = THUMB_W * 2


def _thumb_size(w, h):
    th = THUMB_W * h / w
    if th > MAX_THUMB_H:
        return MAX_THUMB_H * w / h, MAX_THUMB_H
    return THUMB_W, th


class _ThumbDelegate(QStyledItemDelegate):
    def paint(self, p, opt, index):
        panel = self.parent()
        page = index.data(Qt.ItemDataRole.UserRole)
        sizes = panel.doc.sizes
        if page is None or page >= len(sizes):
            return
        t = theme.tokens()
        r = opt.rect
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        current = index.row() == panel.current_page
        if selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor("selection"))
            p.drawRoundedRect(QRectF(r).adjusted(8, 2, -8, -2), 9, 9)
        elif opt.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor("hover"))
            p.drawRoundedRect(QRectF(r).adjusted(8, 2, -8, -2), 9, 9)

        tw, th = _thumb_size(*sizes[page])
        tr = QRectF(r.x() + (r.width() - tw) / 2, r.y() + 8, tw, th)
        # Soft shadow + page
        p.setPen(Qt.PenStyle.NoPen)
        for k, spread in enumerate((1, 3)):
            p.setBrush(QColor(0, 0, 0, (46 if t["dark"] else 20) // (k + 1)))
            p.drawRoundedRect(tr.adjusted(-spread, -spread + 1, spread, spread + 2), spread + 1, spread + 1)
        p.fillRect(tr, Qt.GlobalColor.white)
        pix = panel.thumbnail(page)
        if pix is not None and not pix.isNull():
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawPixmap(tr, pix, QRectF(pix.rect()))
        p.setBrush(Qt.BrushStyle.NoBrush)
        if current:
            p.setPen(QPen(theme.qcolor("accent"), 2.5))
            p.drawRoundedRect(tr.adjusted(-3.5, -3.5, 3.5, 3.5), 4, 4)
        else:
            p.setPen(QPen(QColor(0, 0, 0, 40), 1))
            p.drawRect(tr.adjusted(-0.5, -0.5, 0.5, 0.5))

        # Page number (a filled pill for the current page)
        label = str(index.row() + 1)
        f = QFont(opt.font)
        f.setPointSizeF(max(8.0, f.pointSizeF() * 0.85))
        f.setWeight(QFont.Weight.DemiBold if current else QFont.Weight.Normal)
        p.setFont(f)
        fm = p.fontMetrics()
        pw = max(22, fm.horizontalAdvance(label) + 12)
        pill = QRectF(r.x() + (r.width() - pw) / 2, tr.bottom() + 7, pw, fm.height() + 2)
        if current:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(theme.qcolor("accent"))
            p.drawRoundedRect(pill, pill.height() / 2, pill.height() / 2)
            p.setPen(QColor(t["accent_text"]))
        else:
            p.setPen(QColor(t["text2"]))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)
        p.restore()

    def sizeHint(self, opt, index):
        return index.data(Qt.ItemDataRole.SizeHintRole) or QSize(THUMB_W + 24, 186)


class ThumbnailPanel(QListWidget):
    page_clicked = Signal(int)
    reorder_requested = Signal(list, list)   # new order, new positions of the moved pages

    def __init__(self, document, page_view, parent=None):
        super().__init__(parent)
        self.doc = document
        self.page_view = page_view
        self.current_page = 0
        self._cache = {}
        self._pending = []
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._render_next)

        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setObjectName("thumbnails")
        self.setMouseTracking(True)               # hover highlight
        self.setFrameShape(QListWidget.Shape.NoFrame)
        self.setSpacing(2)
        self.setItemDelegate(_ThumbDelegate(self))
        self.setMinimumWidth(THUMB_W + 44)
        self.clicked.connect(lambda idx: self.page_clicked.emit(idx.row()))
        document.changed.connect(self.rebuild)

    # ------------------------------------------------------------ List
    def rebuild(self, reset=False):
        self._cache.clear()
        self._pending.clear()
        self.clear()
        for i, (w, h) in enumerate(self.doc.sizes):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setSizeHint(QSize(THUMB_W + 24, int(_thumb_size(w, h)[1]) + 40))
            self.addItem(item)
        self.current_page = min(self.current_page, max(0, self.count() - 1))
        if reset:
            self.current_page = 0

    def refresh(self):
        """Drop cached thumbnails and repaint (e.g. after the reading background changes)."""
        self._cache.clear()
        self._pending.clear()
        self.viewport().update()

    def selected_pages(self):
        return sorted(self.row(it) for it in self.selectedItems())

    def select_pages(self, pages):
        self.clearSelection()
        for i in pages:
            item = self.item(i)
            if item:
                item.setSelected(True)
        if pages and self.item(pages[0]):
            self.selectionModel().setCurrentIndex(
                self.indexFromItem(self.item(pages[0])),
                self.selectionModel().SelectionFlag.NoUpdate)
            self.scrollToItem(self.item(pages[0]))

    def set_current_page(self, i):
        self.current_page = i
        item = self.item(i)
        if item is None:
            return
        # When at most one page is selected, the selection follows the current page;
        # with a multi-selection, the user's selection is preserved
        if len(self.selectedItems()) <= 1:
            self.blockSignals(True)
            self.clearSelection()
            item.setSelected(True)
            self.selectionModel().setCurrentIndex(
                self.indexFromItem(item), self.selectionModel().SelectionFlag.NoUpdate)
            self.blockSignals(False)
        self.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
        self.viewport().update()

    # ------------------------------------------------------------ Drag to reorder
    def dragEnterEvent(self, event):
        if event.source() is not self:
            event.ignore()      # Files dragged in from outside are handled by the main window
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.source() is not self:
            event.ignore()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.source() is not self:
            event.ignore()
            return
        moved = [it.data(Qt.ItemDataRole.UserRole) for it in self.selectedItems()]
        super().dropEvent(event)
        order = [self.item(r).data(Qt.ItemDataRole.UserRole) for r in range(self.count())]
        if sorted(order) != list(range(len(self.doc.sizes))):
            QTimer.singleShot(0, self.rebuild)        # Unexpected state; restore the original list
            return
        if order != list(range(len(order))):
            new_pos = sorted(order.index(m) for m in moved)
            # Modify the document after the drop event finishes, to avoid rebuilding
            # the list during event handling
            QTimer.singleShot(0, lambda: self.reorder_requested.emit(order, new_pos))

    # ------------------------------------------------------------ Thumbnail rendering
    def thumbnail(self, page):
        pix = self._cache.get(page)
        if pix is None and page not in self._pending:
            self._pending.append(page)
            if not self._timer.isActive():
                self._timer.start(0)
        return pix

    def paintEvent(self, event):
        self._pending.clear()    # Only render thumbnails visible in this paint
        super().paintEvent(event)

    def _render_next(self):
        if not self._pending or not self.doc.is_open:
            return
        if self.page_view.has_pending:
            self._timer.start(40)       # The main reading area has priority
            return
        page = self._pending.pop(0)
        if page < len(self.doc.sizes):
            w, h = self.doc.sizes[page]
            tw, _ = _thumb_size(w, h)
            scale = tw * self.devicePixelRatioF() / w
            try:
                self._cache[page] = QPixmap.fromImage(self.doc.render(page, scale))
            except Exception:
                self._cache[page] = QPixmap()
        self.viewport().update()
        if self._pending:
            self._timer.start(0)
