"""
Main reading area: all pages laid out vertically in a continuous column.

Performance notes:
- Only pages visible on screen are rendered (plus one page of read-ahead above and
  below); other pages are just placeholders.
- Rendering happens one page at a time via a timer, returning control to the UI after
  each page, so opening a large file does not freeze the interface.
- While zooming, the existing image is stretched first, and a crisp version is
  re-rendered once zooming stops.

Note: PyMuPDF does not officially support multithreading and rendering in a thread
risks crashes, so this uses "batched rendering on the main thread" rather than a
background thread.
"""
from __future__ import annotations

import math
from bisect import bisect_right
import sys
from collections import OrderedDict

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF, QTextCursor
from PySide6.QtWidgets import (QAbstractScrollArea, QApplication, QComboBox, QFrame, QLineEdit,
                               QListWidget, QListWidgetItem, QPlainTextEdit, QToolTip)

import icons
import theme
from document import PT_PER_MM

PX_PER_PT = 96 / 72           # Screen pixels per pt at 100% zoom
GAP = 14                      # Space between pages
MARGIN = 20                   # Padding around the content
MIN_ZOOM, MAX_ZOOM = 0.1, 6.0
ZOOM_STEPS = [0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75,
              2.0, 2.5, 3.0, 4.0, 5.0, 6.0]
MAX_RENDER_PIXELS = 24_000_000          # Per-page pixel cap to avoid running out of memory at high zoom
CACHE_LIMIT_BYTES = 400 * 1024 * 1024
HANDLE = 7                              # Hit radius of the crop box handles

ACCENT = QColor("#2f6df6")


class PageView(QAbstractScrollArea):
    current_page_changed = Signal(int)
    zoom_changed = Signal(float)
    crop_changed = Signal()
    crop_apply_requested = Signal()
    crop_cancel_requested = Signal()
    selection_changed = Signal()            # Text selection changed
    annotation_committed = Signal(dict)      # A drawn annotation is finished; the main window writes it to the document
    annotation_moved = Signal(dict)          # Annotations were dragged: {page, xrefs, dx, dy}
    annotation_edit_requested = Signal(int, int)   # Request to edit a text box (page, xref)
    field_value_committed = Signal(int, int, object)   # A form field was filled in: (page, xref, value)
    link_activated = Signal(dict)            # A link was clicked (link dict from Document.page_links)

    FILL_FIELDS = ("text", "checkbox", "radio", "combobox", "listbox")   # kinds we can fill in
    TAB_FIELDS = ("text", "combobox", "listbox")                         # kinds Tab moves between

    DRAW_TOOLS = ("pen", "rect", "line", "arrow", "textbox")
    MOVABLE_ANNOTS = ("Square", "Circle", "FreeText", "Line", "Ink", "PolyLine", "Polygon")

    def __init__(self, document, parent=None):
        super().__init__(parent)
        self.doc = document
        self.setFrameShape(QFrame.Shape.NoFrame)
        # Keep the vertical scrollbar always on, so it does not flicker in "fit width" mode
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.viewport().setMouseTracking(True)
        self.verticalScrollBar().setSingleStep(40)
        self.horizontalScrollBar().setSingleStep(40)

        self._sizes = []              # Page sizes used by the current layout (pt)
        self._tops = []               # Top y coordinate of each page within the content (px)
        self._content_w = 0.0
        self._content_h = 0.0
        self._zoom = 1.0
        self._mode = "fit_width"      # "fit_width" / "fit_page" / "custom"
        self._current = 0

        self._cache = OrderedDict()   # page -> (render key, QPixmap or None)
        self._cache_bytes = 0
        self._pending = []
        self._pending_key = 0.0
        self._render_delay = 0
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.timeout.connect(self._render_next)

        self._crop_mode = False
        self._crop_page = None
        self._crop = None             # [x0, y0, x1, y1], fractional coordinates relative to the page
        self._drag = None

        # Tools and annotations
        self._tool = "select"         # "select" or one of DRAW_TOOLS
        self._draw_color = QColor("#e03131")
        self._draw_width = 2.0
        self._anno = None             # Annotation currently being drawn (for preview)

        # Text selection (character-level)
        self._chars_cache = {}        # page -> list of characters in fractional coordinates
        self._sel_page = None
        self._sel_range = None        # (start, end) caret indices, half-open
        self._sel_anchor = None
        self._selecting = False
        self._sel_moved = False

        # Text search (find)
        self._matches = []            # [(page, [(fx0, fy0, fx1, fy1), ...]), ...] one rect per line
        self._match_i = -1            # index of the current match, or -1

        # Form fields (AcroForm)
        self._has_form = False
        self._fields_cache = {}       # page -> [field dict from Document.page_fields]
        self._show_fields = True      # tint fillable fields
        self._field_editor = None     # in-place editor widget while filling a field
        self._editing = None          # (page, field dict) being edited

        # Existing annotations (for dragging / editing / deleting)
        self._annots_cache = {}       # page -> [(xref, type, fractional rect), ...]
        self._amove = None            # Annotation group currently being dragged
        self._sel_annots = []         # Selected annotations [(page, xref, frac rect, type)], all on one page
        self._marquee = None          # Rubber-band selection box in progress

        # Hyperlinks
        self._links_cache = {}        # page -> [link dict from Document.page_links]
        self._hover_link = None       # (page, link) under the mouse, for the hover outline
        self._press_link = None       # (page, link, press position) for click-to-follow

        self.verticalScrollBar().valueChanged.connect(self._on_scrolled)
        self.horizontalScrollBar().valueChanged.connect(self.viewport().update)
        self.horizontalScrollBar().valueChanged.connect(self._place_field_editor)
        self.zoom_changed.connect(self._place_field_editor)
        document.changed.connect(self._on_document_changed)
        document.pages_rerendered.connect(self.refresh_pages)

    # ------------------------------------------------------------ Public interface
    @property
    def current_page(self):
        return self._current

    @property
    def zoom(self):
        return self._zoom

    @property
    def zoom_mode(self):
        return self._mode

    @property
    def tool(self):
        return self._tool

    @property
    def has_pending(self):
        return bool(self._pending)

    def go_to_page(self, index: int):
        if not self._tops:
            return
        index = max(0, min(index, len(self._tops) - 1))
        self.verticalScrollBar().setValue(int(self._tops[index] - MARGIN / 2))
        if index != self._current:
            self._current = index
            self.current_page_changed.emit(index)

    def go_to_location(self, index: int, fy=None):
        """Scroll so that vertical position `fy` (0..1, top to bottom) of page `index`
        is near the top of the view. Without `fy`, behaves like go_to_page."""
        if fy is None or not self._tops:
            self.go_to_page(index)
            return
        index = max(0, min(index, len(self._tops) - 1))
        h = self._sizes[index][1] * self._scale()
        y = self._tops[index] + max(0.0, min(1.0, fy)) * h - MARGIN
        self.verticalScrollBar().setValue(int(max(self._tops[index] - MARGIN / 2, y)))
        self._update_current()

    # ---- Text search (find)
    def set_search_matches(self, matches):
        """Show `matches` (from Document.search) as highlights; jump to the first."""
        self._matches = matches or []
        self._match_i = 0 if self._matches else -1
        if self._match_i >= 0:
            self._scroll_to_match()
        self.viewport().update()

    def clear_search(self):
        if self._matches or self._match_i >= 0:
            self._matches = []
            self._match_i = -1
            self.viewport().update()

    def match_count(self):
        return len(self._matches)

    def current_match_index(self):
        return self._match_i

    def goto_match(self, i):
        """Make match `i` current (wraps around) and scroll it into view."""
        if not self._matches:
            return
        self._match_i = i % len(self._matches)
        self._scroll_to_match()
        self.viewport().update()

    def next_match(self):
        self.goto_match(self._match_i + 1)

    def prev_match(self):
        self.goto_match(self._match_i - 1)

    def _scroll_to_match(self):
        page, rects = self._matches[self._match_i]
        self.go_to_location(page, max(0.0, rects[0][1] - 0.12))   # a little context above
        # When zoomed in, also bring the start of the hit into view horizontally
        r = self.page_rect(page)
        x0 = r.x() + rects[0][0] * r.width()
        x1 = r.x() + rects[0][2] * r.width()
        vw = self.viewport().width()
        if x0 < 0 or x1 > vw:
            hb = self.horizontalScrollBar()
            hb.setValue(int(hb.value() + (x0 + x1) / 2 - vw / 2))

    # ---- Form fields (fill in)
    def set_show_fields(self, on: bool):
        """Tint fillable form fields (like other PDF viewers do) so they are easy to find."""
        self._show_fields = on
        self.viewport().update()

    def _fields(self, page):
        if not self._has_form or page is None:
            return []
        fields = self._fields_cache.get(page)
        if fields is None:
            try:
                fields = self.doc.page_fields(page)
            except Exception:
                fields = []
            self._fields_cache[page] = fields
        return fields

    def _field_rect(self, page, field) -> QRectF:
        r = self.page_rect(page)
        x0, y0, x1, y1 = field["frac"]
        return QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(),
                      (x1 - x0) * r.width(), (y1 - y0) * r.height())

    def _field_at(self, page, pos: QPointF):
        """The fillable (not read-only) form field under `pos` on `page`, or None."""
        for f in self._fields(page):
            if (f["kind"] in self.FILL_FIELDS and not f["readonly"]
                    and self._field_rect(page, f).contains(pos)):
                return f
        return None

    def _paint_fields(self, p: QPainter):
        if not (self._has_form and self._show_fields):
            return
        first, last = self._visible_range()
        editing = self._editing[1]["xref"] if self._editing else None
        p.save()
        p.setPen(QPen(QColor(47, 109, 246, 110), 1))
        p.setBrush(QColor(47, 109, 246, 28))
        for page in range(first, last + 1):
            for f in self._fields(page):
                if f["kind"] in self.FILL_FIELDS and not f["readonly"] and f["xref"] != editing:
                    p.drawRect(self._field_rect(page, f))
        p.restore()

    def _field_click(self, pos: QPointF) -> bool:
        """Handle a click on a form field (select tool). Returns True if one was hit."""
        page = self._page_at(pos)
        field = self._field_at(page, pos) if page is not None else None
        if field is None:
            return False
        self.clear_selection()
        self.clear_annot_selection()
        kind = field["kind"]
        if kind == "checkbox":
            self.field_value_committed.emit(page, field["xref"], not field["checked"])
        elif kind == "radio":
            if not field["checked"]:
                self.field_value_committed.emit(page, field["xref"], True)
        else:
            self._open_field_editor(page, field)
        return True

    def _open_field_editor(self, page, field):
        """Show an in-place editor over a text / combo / list field."""
        self._finish_field_edit(commit=True)
        kind, value = field["kind"], field["value"]
        current = "" if value in (None, False) else str(value)
        vp = self.viewport()
        if kind == "text":
            if field["multiline"]:
                ed = QPlainTextEdit(vp)
                ed.setPlainText(current)
                ed.moveCursor(QTextCursor.MoveOperation.End)
            else:
                ed = QLineEdit(vp)
                ed.setText(current)
                if field["maxlen"]:
                    ed.setMaxLength(field["maxlen"])
                if field["password"]:
                    ed.setEchoMode(QLineEdit.EchoMode.Password)
                ed.returnPressed.connect(lambda: self._finish_field_edit(commit=True))
        elif kind == "combobox":
            ed = QComboBox(vp)
            ed.setEditable(field["editable"])
            for export, label in field["options"]:
                ed.addItem(label, export)
            i = ed.findData(current) if current else -1
            if i < 0 and current:
                i = ed.findText(current)
            ed.setCurrentIndex(i)
            if i < 0 and field["editable"]:
                ed.setEditText(current)
            ed.activated.connect(lambda _i: self._finish_field_edit(commit=True))
        else:                                               # listbox
            ed = QListWidget(vp)
            for export, label in field["options"]:
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, export)
                ed.addItem(item)
                if current and current in (export, label):
                    ed.setCurrentItem(item)
            ed.itemClicked.connect(lambda _it: self._finish_field_edit(commit=True))
        self._field_editor, self._editing = ed, (page, field)
        ed.installEventFilter(self)
        self._place_field_editor()
        ed.show()
        ed.setFocus()
        if kind == "combobox" and not field["editable"]:
            QTimer.singleShot(0, ed.showPopup)         # open the list right away
        self.viewport().update()

    def _place_field_editor(self, *_):
        """Keep the editor on top of its field (after scrolling / zooming / resizing)."""
        ed = self._field_editor
        if ed is None or self._editing is None:
            return
        page, field = self._editing
        if page >= len(self._sizes):
            return
        rect = self._field_rect(page, field)
        kind = field["kind"]
        if field["fontsize"]:
            px = field["fontsize"] * self._scale()
        elif kind == "listbox" or field.get("multiline"):
            px = 11 * self._scale()
        else:                                       # auto size: fit the box height
            px = rect.height() * 0.6
        font = QFont(ed.font())
        font.setPixelSize(max(8, round(px)))
        ed.setFont(font)
        geom = rect.toAlignedRect()
        if kind in ("text", "combobox") and not field.get("multiline"):
            geom.setHeight(max(geom.height(), round(font.pixelSize() * 1.7)))
        ed.setGeometry(geom)

    def _finish_field_edit(self, commit=True):
        """Close the in-place editor; with `commit`, write a changed value to the document."""
        ed = self._field_editor
        if ed is None:
            return
        page, field = self._editing
        self._field_editor, self._editing = None, None
        old = "" if field["value"] in (None, False) else str(field["value"])
        value = None
        if commit:
            kind = field["kind"]
            if kind == "text":
                value = ed.toPlainText() if isinstance(ed, QPlainTextEdit) else ed.text()
            elif kind == "combobox":
                i = ed.currentIndex()
                if field["editable"] and (i < 0 or ed.currentText() != ed.itemText(i)):
                    value = ed.currentText()
                elif i >= 0:
                    value = ed.itemData(i)
            else:
                item = ed.currentItem()
                value = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
            if value is not None and str(value) == old:
                value = None                         # unchanged: no undo step
        ed.removeEventFilter(self)
        ed.hide()
        ed.deleteLater()
        if self.isVisible():
            self.setFocus()
        self.viewport().update()
        if value is not None:
            self.field_value_committed.emit(page, field["xref"], value)

    def _tab_from_field(self, step: int):
        """Commit the open field and move to the next (step=1) / previous (-1) one."""
        if self._editing is None:
            return
        page, field = self._editing
        self._finish_field_edit(commit=True)
        order = [(p, f["xref"]) for p in range(len(self._sizes)) for f in self._fields(p)
                 if f["kind"] in self.TAB_FIELDS and not f["readonly"]]
        if not order:
            return
        try:
            i = order.index((page, field["xref"]))
        except ValueError:
            i = -1 if step > 0 else 0
        target = order[(i + step) % len(order)]
        QTimer.singleShot(0, lambda: self._open_field_by_xref(*target))

    def _open_field_by_xref(self, page, xref):
        field = next((f for f in self._fields(page) if f["xref"] == xref), None)
        if field is None:
            return
        if not QRectF(self.viewport().rect()).contains(self._field_rect(page, field)):
            self.go_to_location(page, max(0.0, field["frac"][1] - 0.15))
        self._open_field_editor(page, field)

    def eventFilter(self, obj, event):
        # The scroll area also filters its own viewport / scroll bars (even during __init__)
        if obj is not None and obj is getattr(self, "_field_editor", None):
            t = event.type()
            if t == QEvent.Type.KeyPress:
                key = event.key()
                if key == Qt.Key.Key_Escape:
                    self._finish_field_edit(commit=False)
                    return True
                if key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                    back = key == Qt.Key.Key_Backtab or bool(
                        event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                    self._tab_from_field(-1 if back else 1)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and isinstance(obj, QListWidget):
                    self._finish_field_edit(commit=True)
                    return True
            elif t == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
                # Decide once focus has settled: a combo box's popup also steals focus
                QTimer.singleShot(0, self._commit_if_focus_left)
        return super().eventFilter(obj, event)

    def _commit_if_focus_left(self):
        """Commit the open field if keyboard focus moved outside its editor (and popup)."""
        ed = self._field_editor
        if ed is None:
            return
        if isinstance(ed, QComboBox) and ed.view().isVisible():
            return
        w = QApplication.focusWidget()
        while w is not None:
            if w is ed:
                return
            w = w.parentWidget()
        self._finish_field_edit(commit=True)

    def set_zoom(self, zoom=None, mode="custom", anchor_y=None):
        if anchor_y is None:
            anchor_y = self.viewport().height() / 2
        anchor = self._capture_anchor(anchor_y)
        hcenter = self._capture_hcenter()
        self._mode = mode
        if mode == "custom" and zoom is not None:
            self._zoom = max(MIN_ZOOM, min(MAX_ZOOM, zoom))
        self._relayout()
        self._restore_anchor(anchor)
        self._restore_hcenter(hcenter)
        self._render_delay = 150      # Skip rendering during continuous zoom; render crisp once it stops
        self.viewport().update()
        self.zoom_changed.emit(self._zoom)

    def zoom_in(self):
        steps = [z for z in ZOOM_STEPS if z > self._zoom * 1.01]
        self.set_zoom(steps[0] if steps else MAX_ZOOM)

    def zoom_out(self):
        steps = [z for z in ZOOM_STEPS if z < self._zoom * 0.99]
        self.set_zoom(steps[-1] if steps else MIN_ZOOM)

    # ------------------------------------------------------------ Layout
    def _scale(self):
        return self._zoom * PX_PER_PT

    def _fit_zoom(self, mode):
        if not self._sizes:
            return self._zoom
        vw = max(50, self.viewport().width() - 2 * MARGIN)
        vh = max(50, self.viewport().height() - 2 * MARGIN)
        if mode == "fit_width":
            z = vw / (max(w for w, _ in self._sizes) * PX_PER_PT)
        else:
            w, h = self._sizes[min(self._current, len(self._sizes) - 1)]
            z = min(vw / (w * PX_PER_PT), vh / (h * PX_PER_PT))
        return max(MIN_ZOOM, min(MAX_ZOOM, z))

    def _relayout(self):
        self._sizes = list(self.doc.sizes)
        # No scroll bar on the empty welcome screen (it would show as a full-height handle)
        want = (Qt.ScrollBarPolicy.ScrollBarAlwaysOn if self._sizes
                else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if self.verticalScrollBarPolicy() != want:
            self.setVerticalScrollBarPolicy(want)
        if self._mode != "custom":
            self._zoom = self._fit_zoom(self._mode)
        s = self._scale()
        tops, y, max_w = [], MARGIN, 0.0
        for w, h in self._sizes:
            tops.append(y)
            y += h * s + GAP
            max_w = max(max_w, w * s)
        self._tops = tops
        self._content_h = (y - GAP + MARGIN) if tops else 0
        self._content_w = max_w + 2 * MARGIN
        vp = self.viewport()
        vb, hb = self.verticalScrollBar(), self.horizontalScrollBar()
        vb.setPageStep(vp.height())
        extra_h = self._content_h - vp.height()
        vb.setRange(0, int(math.ceil(extra_h)) if extra_h >= 1 else 0)
        hb.setPageStep(vp.width())
        extra_w = self._content_w - vp.width()
        hb.setRange(0, int(math.ceil(extra_w)) if extra_w >= 1 else 0)

    def _page_px_height(self, i):
        return self._sizes[i][1] * self._scale()

    def _capture_anchor(self, vy):
        """Record which page and position the viewport point vy maps to, so the reading
        position can be kept after zoom/change."""
        if not self._tops:
            return None
        y = self.verticalScrollBar().value() + vy
        i = max(0, bisect_right(self._tops, y) - 1)
        h = self._page_px_height(i) or 1
        return i, (y - self._tops[i]) / h, vy

    def _restore_anchor(self, anchor):
        if anchor is None or not self._tops:
            return
        i, ratio, vy = anchor
        i = min(i, len(self._tops) - 1)
        y = self._tops[i] + ratio * self._page_px_height(i) - vy
        self.verticalScrollBar().setValue(int(round(y)))

    def _capture_hcenter(self):
        vw = self.viewport().width()
        if self._content_w <= vw:
            return 0.5
        return (self.horizontalScrollBar().value() + vw / 2) / self._content_w

    def _restore_hcenter(self, ratio):
        hb = self.horizontalScrollBar()
        hb.setValue(int(round(ratio * self._content_w - self.viewport().width() / 2)))

    def page_rect(self, i) -> QRectF:
        """The rectangle of page i within the viewport."""
        s = self._scale()
        w, h = self._sizes[i]
        pw, ph = w * s, h * s
        vw = self.viewport().width()
        if self._content_w <= vw:
            x = (vw - pw) / 2
        else:
            x = MARGIN + (self._content_w - 2 * MARGIN - pw) / 2 - self.horizontalScrollBar().value()
        y = self._tops[i] - self.verticalScrollBar().value()
        return QRectF(x, y, pw, ph)

    def _visible_range(self):
        top = self.verticalScrollBar().value()
        bottom = top + self.viewport().height()
        first = max(0, bisect_right(self._tops, top) - 1)
        last = max(0, bisect_right(self._tops, bottom) - 1)
        return first, min(last, len(self._tops) - 1)

    def _page_at(self, pos: QPointF):
        if not self._tops:
            return None
        first, last = self._visible_range()
        for i in range(first, last + 1):
            if self.page_rect(i).contains(pos):
                return i
        return None

    # ------------------------------------------------------------ Events
    def _on_document_changed(self, reset):
        anchor = None if reset else self._capture_anchor(0)
        self._clear_cache()
        self._clear_annotation_state()
        self.clear_search()          # match positions may be stale after an edit
        self._finish_field_edit(commit=False)   # e.g. undo / a new file under the editor
        self._fields_cache.clear()
        self._has_form = self.doc.has_form
        self._crop_page, self._crop, self._drag = None, None, None
        n = self.doc.page_count
        if reset:
            self._current = 0
        self._current = min(self._current, max(0, n - 1))
        self._relayout()
        if anchor:
            self._restore_anchor(anchor)
        else:
            self.verticalScrollBar().setValue(0)
        self._restore_hcenter(0.5)
        self.viewport().update()
        self.crop_changed.emit()
        self.zoom_changed.emit(self._zoom)
        self._update_current(force=True)

    def _on_scrolled(self):
        self._update_current()
        self._place_field_editor()
        self.viewport().update()

    def _update_current(self, force=False):
        if not self._tops:
            return
        vb = self.verticalScrollBar()
        if vb.maximum() > 0 and vb.value() >= vb.maximum():
            y = vb.value() + self.viewport().height() - 1   # At the very bottom, use the bottom edge
        else:
            y = vb.value() + self.viewport().height() * 0.3
        i = max(0, min(len(self._tops) - 1, bisect_right(self._tops, y) - 1))
        if i != self._current or force:
            self._current = i
            self.current_page_changed.emit(i)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        anchor = self._capture_anchor(0)
        hcenter = self._capture_hcenter()
        old_zoom = self._zoom
        self._relayout()
        self._restore_anchor(anchor)
        self._restore_hcenter(hcenter)
        if self._zoom != old_zoom:
            self._render_delay = 150
            self.zoom_changed.emit(self._zoom)
        self._place_field_editor()

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:   # Command on macOS
            dy = event.angleDelta().y()
            if dy:
                self.set_zoom(self._zoom * (1.0015 ** dy), "custom", event.position().y())
            event.accept()
            return
        super().wheelEvent(event)

    def viewportEvent(self, event):
        # macOS trackpad two-finger pinch zoom
        if event.type() == QEvent.Type.NativeGesture and \
                event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            self.set_zoom(self._zoom * (1 + event.value()), "custom", event.position().y())
            return True
        if event.type() == QEvent.Type.Leave:
            self._set_hover_link(None)
        return super().viewportEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        if self._crop_mode:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._crop:
                self.crop_apply_requested.emit()
                return
            if key == Qt.Key.Key_Escape:
                self.crop_cancel_requested.emit()
                return
        elif key == Qt.Key.Key_Escape and self._sel_annots:
            self.clear_annot_selection()
            return
        if key == Qt.Key.Key_Home:
            self.go_to_page(0)
            return
        if key == Qt.Key.Key_End:
            self.go_to_page(len(self._tops) - 1)
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------ Painting and rendering
    def paintEvent(self, event):
        p = QPainter(self.viewport())
        p.fillRect(self.viewport().rect(), theme.qcolor("canvas"))
        if not self._tops:
            self._paint_empty(p)
            return

        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        key = round(self._scale() * self.devicePixelRatioF(), 4)
        first, last = self._visible_range()
        need = []
        for i in range(first, last + 1):
            r = self.page_rect(i)
            self._paint_shadow(p, r)
            p.fillRect(r, Qt.GlobalColor.white)
            entry = self._cache.get(i)
            if entry is None:
                need.append(i)
                continue
            self._cache.move_to_end(i)
            cached_key, pix = entry
            if pix is not None:
                if abs(cached_key - key) < 1e-6:
                    self._draw_pixmap_crisp(p, r, pix)      # Crisp 1:1 drawing
                else:
                    p.drawPixmap(r, pix, QRectF(pix.rect()))   # Temporary stretch while zooming
            else:
                p.setPen(QColor(180, 0, 0))
                p.drawText(r, Qt.AlignmentFlag.AlignCenter, "This page cannot be displayed")
            if cached_key != key:
                need.append(i)

        self._paint_fields(p)
        self._paint_links(p)
        self._paint_matches(p)
        self._paint_selection(p)
        self._paint_sel_annot(p)
        self._paint_crop(p)
        self._paint_anno_preview(p)
        self._paint_amove(p)

        need.sort(key=lambda i: abs(i - self._current))
        for i in (last + 1, first - 1):        # Read-ahead for adjacent pages
            if 0 <= i < len(self._tops) and i not in need:
                entry = self._cache.get(i)
                if entry is None or entry[0] != key:
                    need.append(i)
        self._pending = need
        self._pending_key = key
        if need and not self._render_timer.isActive():
            self._render_timer.start(self._render_delay)

    def _paint_shadow(self, p: QPainter, r: QRectF):
        """Soft drop shadow: a few expanding, fading rounded rects under the page."""
        dark = theme.tokens()["dark"]
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        base = 0.20 if dark else 0.075
        for k, spread in enumerate((1, 3, 6, 10)):
            c = QColor(0, 0, 0, int(255 * base / (k + 1)))
            p.setBrush(c)
            p.drawRoundedRect(r.adjusted(-spread, -spread + 2, spread, spread + 3),
                              spread + 1, spread + 1)
        p.restore()
        # Hairline border so white pages don't melt into a light canvas
        p.setPen(QColor(0, 0, 0, 60 if dark else 28))
        p.drawRect(r.adjusted(-0.5, -0.5, 0.5, 0.5))

    def _paint_empty(self, p: QPainter):
        """Welcome state: a document glyph, a title and a hint."""
        t = theme.tokens()
        vr = QRectF(self.viewport().rect())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(0, 0, 340, 230)
        card.moveCenter(vr.center())
        pen = QPen(theme.qcolor("border_strong"), 1.5, Qt.PenStyle.DashLine)
        pen.setDashPattern([4, 4])
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(card, 18, 18)
        pm = icons.pixmap("document", t["text3"], 56, stroke=1.4)
        p.drawPixmap(int(card.center().x() - 28), int(card.top() + 38), pm)
        f = QFont(p.font())
        f.setPointSizeF(f.pointSizeF() * 1.35)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        p.setPen(QColor(t["text"]))
        p.drawText(QRectF(card.left(), card.top() + 110, card.width(), 30),
                   Qt.AlignmentFlag.AlignCenter, "Open a PDF to get started")
        f.setPointSizeF(f.pointSizeF() / 1.35)
        f.setWeight(QFont.Weight.Normal)
        p.setFont(f)
        p.setPen(QColor(t["text2"]))
        p.drawText(QRectF(card.left() + 20, card.top() + 144, card.width() - 40, 50),
                   Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
                   f"Drag a file here, or press {'⌘O' if sys.platform == 'darwin' else 'Ctrl+O'}.\n"
                   "Images and other formats are converted to PDF.")

    def _draw_pixmap_crisp(self, p: QPainter, r: QRectF, pix: QPixmap):
        """Draw the page image 1:1 in device pixels: snap the position to whole device
        pixels and make the target size equal the pixmap's native pixels, so Qt does not
        bilinearly resample the whole image and text/lines stay crisp (especially on
        high-DPI / 150% scaling)."""
        dpr = self.devicePixelRatioF()
        # Fall back to stretching if the pixmap size does not match the page rect
        # (e.g. an oversized page that was downsampled)
        if (abs(pix.width() - r.width() * dpr) > 1.5 or
                abs(pix.height() - r.height() * dpr) > 1.5):
            p.drawPixmap(r, pix, QRectF(pix.rect()))
            return
        x = round(r.x() * dpr) / dpr
        y = round(r.y() * dpr) / dpr
        w = pix.width() / dpr
        h = pix.height() / dpr
        p.drawPixmap(QRectF(x, y, w, h), pix, QRectF(pix.rect()))

    def _render_page_pix(self, i, key):
        w, h = self._sizes[i]
        scale = key
        if w * h * scale * scale > MAX_RENDER_PIXELS:
            scale = math.sqrt(MAX_RENDER_PIXELS / (w * h))
        try:
            return QPixmap.fromImage(self.doc.render(i, scale))
        except Exception:
            return None

    def _render_next(self):
        self._render_delay = 0
        if not self._pending or not self.doc.is_open:
            return
        i = self._pending.pop(0)
        if i >= len(self._sizes):
            return
        self._store(i, self._pending_key, self._render_page_pix(i, self._pending_key))
        self.viewport().update()

    def refresh_pages(self, indices):
        """Annotations on some pages changed: re-render the visible ones in place (without
        clearing the whole cache, to avoid flicker)."""
        if not self.doc.is_open or not self._tops:
            return
        key = round(self._scale() * self.devicePixelRatioF(), 4)
        first, last = self._visible_range()
        for i in indices:
            self._annots_cache.pop(i, None)
            self._fields_cache.pop(i, None)
            self._links_cache.pop(i, None)
            if 0 <= i < len(self._sizes) and first <= i <= last:
                self._store(i, key, self._render_page_pix(i, key))
            else:
                self._drop_cache(i)
        self.viewport().update()

    def _store(self, i, key, pix):
        old = self._cache.pop(i, None)
        if old and old[1] is not None:
            self._cache_bytes -= old[1].width() * old[1].height() * 4
        self._cache[i] = (key, pix)
        if pix is not None:
            self._cache_bytes += pix.width() * pix.height() * 4
        while self._cache_bytes > CACHE_LIMIT_BYTES and len(self._cache) > 4:
            _, (_, old_pix) = self._cache.popitem(last=False)
            if old_pix is not None:
                self._cache_bytes -= old_pix.width() * old_pix.height() * 4

    def _drop_cache(self, i):
        old = self._cache.pop(i, None)
        if old and old[1] is not None:
            self._cache_bytes -= old[1].width() * old[1].height() * 4

    def _clear_cache(self):
        self._cache.clear()
        self._cache_bytes = 0
        self._pending = []

    def refresh_all(self):
        """Drop all cached page images and repaint (e.g. after the reading background changes)."""
        self._clear_cache()
        self.viewport().update()

    # ------------------------------------------------------------ Cropping
    def set_crop_mode(self, on: bool):
        self._crop_mode = on
        self._crop_page, self._crop, self._drag = None, None, None
        if on:
            self.clear_selection()
            self._anno = None
        if on:
            cursor = Qt.CursorShape.CrossCursor
        elif self._tool == "select":
            cursor = Qt.CursorShape.IBeamCursor
        elif self._tool in self.DRAW_TOOLS:
            cursor = Qt.CursorShape.CrossCursor
        else:
            cursor = Qt.CursorShape.ArrowCursor
        self.viewport().setCursor(cursor)
        self.viewport().update()
        self.crop_changed.emit()

    def crop_selection(self):
        """Return (page, (x0, y0, x1, y1)), or None when there is no selection."""
        if self._crop is None or self._crop_page is None:
            return None
        return self._crop_page, tuple(self._crop)

    def crop_size_mm(self):
        sel = self.crop_selection()
        if not sel:
            return None
        page, (x0, y0, x1, y1) = sel
        w, h = self._sizes[page]
        return (x1 - x0) * w / PT_PER_MM, (y1 - y0) * h / PT_PER_MM

    def _crop_view_rect(self) -> QRectF:
        r = self.page_rect(self._crop_page)
        x0, y0, x1, y1 = self._crop
        return QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(),
                      (x1 - x0) * r.width(), (y1 - y0) * r.height())

    def _frac_at(self, page, pos: QPointF):
        r = self.page_rect(page)
        fx = (pos.x() - r.x()) / r.width()
        fy = (pos.y() - r.y()) / r.height()
        return max(0.0, min(1.0, fx)), max(0.0, min(1.0, fy))

    def _hit_test(self, pos: QPointF):
        """Determine where the mouse is on the crop box: a set of edges, "move", or None."""
        if self._crop is None:
            return None
        cr = self._crop_view_rect()
        x, y = pos.x(), pos.y()
        in_x = cr.left() - HANDLE <= x <= cr.right() + HANDLE
        in_y = cr.top() - HANDLE <= y <= cr.bottom() + HANDLE
        edges = set()
        if in_y and abs(x - cr.left()) <= HANDLE:
            edges.add("l")
        elif in_y and abs(x - cr.right()) <= HANDLE:
            edges.add("r")
        if in_x and abs(y - cr.top()) <= HANDLE:
            edges.add("t")
        elif in_x and abs(y - cr.bottom()) <= HANDLE:
            edges.add("b")
        if edges:
            return frozenset(edges)
        if cr.contains(pos):
            return "move"
        return None

    def _cursor_for(self, hit):
        C = Qt.CursorShape
        if hit == "move":
            return C.SizeAllCursor
        if hit in (frozenset("l"), frozenset("r")):
            return C.SizeHorCursor
        if hit in (frozenset("t"), frozenset("b")):
            return C.SizeVerCursor
        if hit in (frozenset("lt"), frozenset("rb")):
            return C.SizeFDiagCursor
        if hit in (frozenset("rt"), frozenset("lb")):
            return C.SizeBDiagCursor
        return C.CrossCursor

    def mousePressEvent(self, event):
        self._finish_field_edit(commit=True)        # clicking elsewhere commits an open field
        if event.button() == Qt.MouseButton.LeftButton and self.doc.is_open:
            if not self._crop_mode and self._tool == "select":
                if self._field_click(event.position()):
                    return
                self._press_link = None
                if not event.modifiers() & self.ADDITIVE:
                    hit = self.link_at(event.position())
                    if hit is not None:
                        self._press_link = (hit[0], hit[1], event.position())
                self._sel_press(event.position(), event.modifiers())
                return
            if not self._crop_mode and self._tool in self.DRAW_TOOLS:
                self._draw_press(event.position())
                return
            if not self._crop_mode and self._tool == "link":
                self._link_press(event.position())
                return
        if not self._crop_mode or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        hit = self._hit_test(pos)
        if hit == "move":
            self._drag = ("move", pos, list(self._crop))
            return
        if hit:
            self._drag = ("resize", hit)
            return
        page = self._page_at(pos)
        if page is None:
            return
        fx, fy = self._frac_at(page, pos)
        self._crop_page = page
        self._crop = [fx, fy, fx, fy]
        self._drag = ("new", (fx, fy))
        self.viewport().update()

    def mouseMoveEvent(self, event):
        if not self._crop_mode and self._tool == "select":
            self._sel_move(event.position())
            return
        if not self._crop_mode and self._tool in self.DRAW_TOOLS:
            self._draw_move(event.position())
            return
        if not self._crop_mode and self._tool == "link":
            self._link_move(event.position())
            return
        if not self._crop_mode:
            super().mouseMoveEvent(event)
            return
        pos = event.position()
        if self._drag is None:
            self.viewport().setCursor(self._cursor_for(self._hit_test(pos)))
            return
        kind = self._drag[0]
        fx, fy = self._frac_at(self._crop_page, pos)
        c = self._crop
        min_size = 0.005
        if kind == "new":
            ox, oy = self._drag[1]
            self._crop = [min(ox, fx), min(oy, fy), max(ox, fx), max(oy, fy)]
        elif kind == "resize":
            edges = self._drag[1]
            if "l" in edges:
                c[0] = min(fx, c[2] - min_size)
            if "r" in edges:
                c[2] = max(fx, c[0] + min_size)
            if "t" in edges:
                c[1] = min(fy, c[3] - min_size)
            if "b" in edges:
                c[3] = max(fy, c[1] + min_size)
        elif kind == "move":
            start, orig = self._drag[1], self._drag[2]
            r = self.page_rect(self._crop_page)
            dx = (pos.x() - start.x()) / r.width()
            dy = (pos.y() - start.y()) / r.height()
            w, h = orig[2] - orig[0], orig[3] - orig[1]
            x0 = max(0.0, min(1.0 - w, orig[0] + dx))
            y0 = max(0.0, min(1.0 - h, orig[1] + dy))
            self._crop = [x0, y0, x0 + w, y0 + h]
        self.viewport().update()
        self.crop_changed.emit()

    def mouseReleaseEvent(self, event):
        if not self._crop_mode and event.button() == Qt.MouseButton.LeftButton:
            link, self._press_link = self._press_link, None
            if self._tool == "select" and (self._selecting or self._amove is not None
                                           or self._marquee is not None or link is not None):
                if self._selecting or self._amove is not None or self._marquee is not None:
                    self._sel_release()
                # A click (not a drag) on a link follows it
                if link is not None and (event.position() - link[2]).manhattanLength() < 5:
                    self.clear_selection()
                    self.link_activated.emit(link[1])
                return
            if self._tool in self.DRAW_TOOLS and self._anno is not None:
                self._draw_release()
                return
            if self._tool == "link" and (self._selecting or self._anno is not None):
                self._link_release()
                return
        if self._crop_mode and self._drag is not None:
            self._drag = None
            c = self._crop
            if c and (c[2] - c[0] < 0.01 or c[3] - c[1] < 0.01):
                self._crop_page, self._crop = None, None   # Too small: treat as a stray click and cancel
            self.viewport().update()
            self.crop_changed.emit()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._crop_mode and self._crop and self._hit_test(event.position()) == "move":
            self.crop_apply_requested.emit()
            return
        if not self._crop_mode and self._tool == "select" and self.doc.is_open:
            page = self._page_at(event.position())
            if page is not None:
                hit = self._annot_at(page, event.position())
                if hit is not None and hit[1] == "FreeText":
                    self.annotation_edit_requested.emit(page, hit[0])   # Double-click to edit a text box
                    return
            self._sel_word_at(event.position())     # Double-click selects a word
            return
        if not self._crop_mode and self._tool == "link" and self.doc.is_open:
            self._anno = None
            self._sel_word_at(event.position())     # Double-click a word to link it
            self._emit_link_selection()
            return
        super().mouseDoubleClickEvent(event)

    def _paint_crop(self, p: QPainter):
        if not self._crop_mode or self._crop is None or self._crop_page is None:
            return
        r = self.page_rect(self._crop_page)
        cr = self._crop_view_rect()
        shade = QColor(0, 0, 0, 120)
        p.fillRect(QRectF(r.left(), r.top(), r.width(), cr.top() - r.top()), shade)
        p.fillRect(QRectF(r.left(), cr.bottom(), r.width(), r.bottom() - cr.bottom()), shade)
        p.fillRect(QRectF(r.left(), cr.top(), cr.left() - r.left(), cr.height()), shade)
        p.fillRect(QRectF(cr.right(), cr.top(), r.right() - cr.right(), cr.height()), shade)

        p.setPen(QPen(ACCENT, 1.5, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(cr)

        p.setPen(QPen(ACCENT, 1.2))
        p.setBrush(Qt.GlobalColor.white)
        xs = (cr.left(), cr.center().x(), cr.right())
        ys = (cr.top(), cr.center().y(), cr.bottom())
        for x in xs:
            for y in ys:
                if x == xs[1] and y == ys[1]:
                    continue
                p.drawRect(QRectF(x - 4, y - 4, 8, 8))

        size = self.crop_size_mm()
        if size:
            text = f"{size[0]:.0f} × {size[1]:.0f} mm"
            fm = p.fontMetrics()
            tw, th = fm.horizontalAdvance(text) + 12, fm.height() + 6
            ty = cr.top() - th - 6 if cr.top() - th - 6 > r.top() else cr.top() + 6
            label = QRectF(cr.left(), ty, tw, th)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(ACCENT)
            p.drawRoundedRect(label, 4, 4)
            p.setPen(Qt.GlobalColor.white)
            p.drawText(label, Qt.AlignmentFlag.AlignCenter, text)

    # ------------------------------------------------------------ Tools / annotations
    def set_tool(self, name: str):
        """Switch the current tool: 'select' or one of DRAW_TOOLS."""
        if name != "select" and self._crop_mode:
            return
        self._finish_field_edit(commit=True)
        self._tool = name
        self._anno = None
        self._set_hover_link(None)
        self.clear_annot_selection()
        if name != "select":
            self.clear_selection()
        cursors = {"select": Qt.CursorShape.IBeamCursor,
                   "textbox": Qt.CursorShape.IBeamCursor,
                   "link": Qt.CursorShape.IBeamCursor,
                   "none": Qt.CursorShape.ArrowCursor}
        self.viewport().setCursor(cursors.get(name, Qt.CursorShape.CrossCursor))
        self.viewport().update()

    def set_draw_color(self, color: QColor):
        self._draw_color = QColor(color)

    def set_draw_width(self, width: float):
        self._draw_width = float(width)

    def draw_color(self) -> QColor:
        return QColor(self._draw_color)

    def _clear_annotation_state(self):
        self._chars_cache.clear()
        self._annots_cache.clear()
        self._links_cache.clear()
        self._hover_link = self._press_link = None
        self._anno = None
        self._amove = None
        self._sel_annots = []
        self._marquee = None
        self._sel_page = self._sel_range = self._sel_anchor = None
        self._selecting = self._sel_moved = False

    # ---- Selecting / deleting existing annotations
    ADDITIVE = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier  # ⌘ on macOS

    def selected_annotation(self):
        """Return (page, xref) when exactly one annotation is selected, else None."""
        if len(self._sel_annots) != 1:
            return None
        return self._sel_annots[0][0], self._sel_annots[0][1]

    def selected_annotations(self):
        """Return (page, [xref, ...]) for the current selection, or None when empty."""
        if not self._sel_annots:
            return None
        return self._sel_annots[0][0], [a[1] for a in self._sel_annots]

    def selected_is_textbox(self):
        """True when exactly one annotation is selected and it is a text box (FreeText)."""
        return len(self._sel_annots) == 1 and self._sel_annots[0][3] == "FreeText"

    def is_annotation_selected(self, page, xref):
        return any(a[0] == page and a[1] == xref for a in self._sel_annots)

    def select_annotation(self, page, xref):
        self.set_annotation_selection(page, [xref])

    def set_annotation_selection(self, page, xrefs):
        wanted = list(xrefs)
        items = {item[0]: item for item in self._annotations(page)}
        self._sel_annots = [(page, x, items[x][2], items[x][1]) for x in wanted if x in items]
        if self._sel_annots:
            self.clear_selection()
        self.viewport().update()

    def clear_annot_selection(self):
        if self._sel_annots:
            self._sel_annots = []
            self.viewport().update()

    def annotation_at(self, pos: QPointF):
        """The annotation at viewport point pos: return (page, xref, type), or None."""
        page = self._page_at(pos)
        if page is None:
            return None
        hit = self._annot_at(page, pos, movable_only=False)
        if hit is None:
            return None
        return page, hit[0], hit[1]

    # ---- Hyperlinks
    def _links(self, page):
        if page is None:
            return []
        links = self._links_cache.get(page)
        if links is None:
            try:
                links = self.doc.page_links(page)
            except Exception:
                links = []
            self._links_cache[page] = links
        return links

    def _link_rect(self, page, link) -> QRectF:
        r = self.page_rect(page)
        x0, y0, x1, y1 = link["frac"]
        return QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(),
                      (x1 - x0) * r.width(), (y1 - y0) * r.height())

    def _link_at(self, page, pos: QPointF):
        for link in reversed(self._links(page)):
            if self._link_rect(page, link).contains(pos):
                return link
        return None

    def link_at(self, pos: QPointF):
        """The link at viewport point pos: (page, link dict), or None. Annotations on
        top of a link win (they are what a click selects)."""
        page = self._page_at(pos)
        if page is None or self._annot_at(page, pos, movable_only=False) is not None:
            return None
        link = self._link_at(page, pos)
        return (page, link) if link is not None else None

    @staticmethod
    def link_description(link):
        if link["kind"] == "uri":
            return link["uri"]
        if link["kind"] == "goto":
            return f"Go to page {link['page'] + 1}"
        if link["kind"] == "file":
            return f"Open file: {link['file']}"
        return "Link"

    def _set_hover_link(self, hover):
        old = self._hover_link
        same = (old is None and hover is None) or (
            old is not None and hover is not None and old[0] == hover[0]
            and old[1]["xref"] == hover[1]["xref"] and old[1]["frac"] == hover[1]["frac"])
        if same:
            return
        self._hover_link = hover
        if hover is None:
            QToolTip.hideText()
        else:
            rect = self._link_rect(*hover).toAlignedRect()
            QToolTip.showText(self.viewport().mapToGlobal(rect.bottomLeft()),
                              self.link_description(hover[1]), self.viewport(), rect)
        self.viewport().update()

    def _paint_links(self, p: QPainter):
        """Subtle outline under the hovered link (links themselves are invisible in most PDFs)."""
        if self._hover_link is None or self._tool != "select":
            return
        page, link = self._hover_link
        if not (0 <= page < len(self._tops)):
            return
        r = self._link_rect(page, link)
        p.save()
        p.setPen(QPen(QColor(47, 109, 246, 150), 1))
        p.setBrush(QColor(47, 109, 246, 28))
        p.drawRect(r.adjusted(-1, -1, 1, 1))
        p.restore()

    def current_location(self):
        """(page, fy) of the top of the view; go_to_location(page, fy) returns here."""
        if not self._tops:
            return 0, None
        y = self.verticalScrollBar().value() + MARGIN
        i = max(0, min(len(self._tops) - 1, bisect_right(self._tops, y) - 1))
        h = self._sizes[i][1] * self._scale() or 1
        return i, max(0.0, min(1.0, (y - self._tops[i]) / h))

    # ---- Hit-testing existing annotations (for dragging / editing)
    def _annotations(self, page):
        if page not in self._annots_cache:
            try:
                self._annots_cache[page] = self.doc.page_annotations(page)
            except Exception:
                self._annots_cache[page] = []
        return self._annots_cache[page]

    def _annot_at(self, page, pos: QPointF, movable_only=True):
        fx, fy = self._frac_at(page, pos)
        for item in reversed(self._annotations(page)):   # Later-added ones are on top
            _, typ, (x0, y0, x1, y1) = item
            if movable_only and typ not in self.MOVABLE_ANNOTS:
                continue
            if x0 <= fx <= x1 and y0 <= fy <= y1:
                return item
        return None

    # ---- Text selection (character-level)
    def _chars(self, page):
        if page not in self._chars_cache:
            try:
                self._chars_cache[page] = self.doc.page_chars(page)
            except Exception:
                self._chars_cache[page] = []
        return self._chars_cache[page]

    def _char_caret(self, page, pos: QPointF):
        """Return a caret index (0..N) into the character list for the point `pos`.

        Picks the line nearest to the point, then the insertion point within that line
        by the x position, so selection grows one character at a time.
        """
        chars = self._chars(page)
        if not chars:
            return None
        fx, fy = self._frac_at(page, pos)
        # Group characters into lines (contiguous runs sharing the same (block, line))
        lines = []          # (key, start, end)  end exclusive
        start = 0
        for i in range(1, len(chars) + 1):
            if i == len(chars) or (chars[i][5], chars[i][6]) != (chars[start][5], chars[start][6]):
                lines.append((start, i))
                start = i
        # Choose the line by 2D distance to its bounding box (so columns are respected:
        # a point in the right column snaps to a right-column line, not a left one at the
        # same height). A box that contains the point has distance 0.
        best = None
        for (s, e) in lines:
            x0 = min(chars[k][0] for k in range(s, e))
            y0 = min(chars[k][1] for k in range(s, e))
            x1 = max(chars[k][2] for k in range(s, e))
            y1 = max(chars[k][3] for k in range(s, e))
            dx = max(x0 - fx, 0.0, fx - x1)
            dy = max(y0 - fy, 0.0, fy - y1)
            d = dx * dx + dy * dy
            if best is None or d < best[0]:
                best = (d, (s, e))
        s, e = best[1]
        # Find the insertion point within the line by x
        for k in range(s, e):
            c = chars[k]
            mid = (c[0] + c[2]) / 2
            if fx <= mid:
                return k
        return e

    def _char_index_at(self, page, pos: QPointF):
        """Return the index of the character under `pos` (for double-click word select)."""
        chars = self._chars(page)
        caret = self._char_caret(page, pos)
        if caret is None:
            return None
        return min(caret, len(chars) - 1)

    def _sel_press(self, pos: QPointF, modifiers=Qt.KeyboardModifier.NoModifier):
        page = self._page_at(pos)
        if page is None:
            self.clear_selection()
            return
        additive = bool(modifiers & self.ADDITIVE)
        if self._sel_annots and self._sel_annots[0][0] != page:
            self._sel_annots = []                    # A selection never spans pages
        hit = self._annot_at(page, pos, movable_only=False)   # First check if an existing annotation was clicked
        if hit is not None:
            xref, typ, rect = hit
            was_selected = self.is_annotation_selected(page, xref)
            if not was_selected:
                entry = (page, xref, rect, typ)
                self._sel_annots = self._sel_annots + [entry] if additive else [entry]
            # Pressing on any selected annotation drags the whole selection
            self._amove = {"page": page, "start": pos, "dx": 0.0, "dy": 0.0,
                           "items": list(self._sel_annots),
                           "toggle_off": xref if (additive and was_selected) else None}
            self.clear_selection()
            self.viewport().update()
            return
        if additive:
            # ⌘ / Shift + drag on empty space: rubber-band select annotations
            f = self._frac_at(page, pos)
            self._marquee = {"page": page, "start": f, "end": f, "base": list(self._sel_annots)}
            self.clear_selection()
            return
        self.clear_annot_selection()
        caret = self._char_caret(page, pos)
        if caret is None:
            self.clear_selection()
            return
        self._sel_page = page
        self._sel_anchor = caret
        self._sel_range = (caret, caret)
        self._selecting = True
        self._sel_moved = False
        self.viewport().update()

    def _marquee_update(self, pos: QPointF):
        mq = self._marquee
        mq["end"] = self._frac_at(mq["page"], pos)
        (ax, ay), (bx, by) = mq["start"], mq["end"]
        x0, x1, y0, y1 = min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)
        chosen = list(mq["base"])
        have = {a[1] for a in chosen}
        for xref, typ, (rx0, ry0, rx1, ry1) in self._annotations(mq["page"]):
            if xref not in have and rx0 <= x1 and rx1 >= x0 and ry0 <= y1 and ry1 >= y0:
                chosen.append((mq["page"], xref, (rx0, ry0, rx1, ry1), typ))
        self._sel_annots = chosen
        self.viewport().update()

    def _sel_move(self, pos: QPointF):
        if self._amove is not None:
            if any(it[3] in self.MOVABLE_ANNOTS for it in self._amove["items"]):
                page = self._amove["page"]
                r = self.page_rect(page)
                self._amove["dx"] = (pos.x() - self._amove["start"].x()) / r.width()
                self._amove["dy"] = (pos.y() - self._amove["start"].y()) / r.height()
                self.viewport().update()
            return
        if self._marquee is not None:
            self._marquee_update(pos)
            return
        if not self._selecting or self._sel_page is None:
            page = self._page_at(pos)                 # Hover feedback
            field = self._field_at(page, pos) if page is not None else None
            if field is not None:
                self._set_hover_link(None)
                self.viewport().setCursor(Qt.CursorShape.IBeamCursor if field["kind"] == "text"
                                          else Qt.CursorShape.PointingHandCursor)
                return
            hit = self._annot_at(page, pos, movable_only=False) if page is not None else None
            link = self._link_at(page, pos) if page is not None and hit is None else None
            self._set_hover_link((page, link) if link is not None else None)
            if link is not None:
                self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            elif hit is None:
                self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
            elif hit[1] in self.MOVABLE_ANNOTS:
                self.viewport().setCursor(Qt.CursorShape.SizeAllCursor)
            else:
                self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)
            return
        caret = self._char_caret(self._sel_page, pos)
        if caret is None:
            return
        self._sel_moved = True
        self._sel_range = (min(self._sel_anchor, caret), max(self._sel_anchor, caret))
        self.viewport().update()
        self.selection_changed.emit()

    def _sel_release(self):
        if self._amove is not None:
            am, self._amove = self._amove, None
            movable = [it[1] for it in am["items"] if it[3] in self.MOVABLE_ANNOTS]
            if movable and (abs(am["dx"]) > 0.002 or abs(am["dy"]) > 0.002):
                # The main window applies the move and re-selects the moved annotations
                self.annotation_moved.emit({"page": am["page"], "xrefs": movable,
                                            "dx": am["dx"], "dy": am["dy"]})
            elif am["toggle_off"] is not None:
                # ⌘ / Shift-click on an already selected annotation: deselect it
                self._sel_annots = [a for a in self._sel_annots if a[1] != am["toggle_off"]]
            self.viewport().update()
            return
        if self._marquee is not None:
            self._marquee = None
            self.viewport().update()
            return
        self._selecting = False
        if not self._sel_moved:
            self.clear_selection()       # A plain click clears the selection
        else:
            self.selection_changed.emit()

    def _sel_word_at(self, pos: QPointF):
        page = self._page_at(pos)
        if page is None:
            return
        chars = self._chars(page)
        i = self._char_index_at(page, pos)
        if i is None or not chars:
            return
        line = (chars[i][5], chars[i][6])
        if chars[i][4].isspace():        # clicked on a space: select nothing meaningful
            return
        a = i
        while a > 0 and (chars[a - 1][5], chars[a - 1][6]) == line and not chars[a - 1][4].isspace():
            a -= 1
        b = i + 1
        while b < len(chars) and (chars[b][5], chars[b][6]) == line and not chars[b][4].isspace():
            b += 1
        self._sel_page = page
        self._sel_anchor = a
        self._sel_range = (a, b)
        self._selecting = False
        self._sel_moved = True
        self.viewport().update()
        self.selection_changed.emit()

    def _selected_chars(self):
        if self._sel_page is None or self._sel_range is None:
            return []
        i0, i1 = self._sel_range
        return self._chars(self._sel_page)[i0:i1]

    def has_selection(self):
        return bool(self._selected_chars())

    def clear_selection(self):
        had = self._sel_range is not None
        self._sel_page = self._sel_range = self._sel_anchor = None
        self._selecting = self._sel_moved = False
        self.viewport().update()
        if had:
            self.selection_changed.emit()

    def selected_text(self):
        chars = self._selected_chars()
        parts, prev = [], None
        for c in chars:
            key = (c[5], c[6])
            if prev is not None and key != prev:
                parts.append("\n")
            parts.append(c[4])
            prev = key
        return "".join(parts)

    def _selected_line_rects(self):
        """Merge the selected characters into one fractional rect per line (for drawing/highlight)."""
        rects, run, key = [], None, None
        for c in self._selected_chars():
            k = (c[5], c[6])
            if run is None or k != key:
                if run:
                    rects.append(tuple(run))
                run, key = [c[0], c[1], c[2], c[3]], k
            else:
                run[0] = min(run[0], c[0])
                run[1] = min(run[1], c[1])
                run[2] = max(run[2], c[2])
                run[3] = max(run[3], c[3])
        if run:
            rects.append(tuple(run))
        return rects

    def selection_quads(self):
        """Return (page, [fractional rect per line]), used for highlighting."""
        rects = self._selected_line_rects()
        if not rects:
            return None
        return self._sel_page, rects

    # ---- Link tool: select text (or drag a box where there is no text) to link it
    def _near_text(self, page, pos: QPointF):
        """True when pos is on, or within about a line height of, a character."""
        fx, fy = self._frac_at(page, pos)
        for x0, y0, x1, y1, *_ in self._chars(page):
            m = (y1 - y0) * 0.6
            if x0 - m <= fx <= x1 + m and y0 - m <= fy <= y1 + m:
                return True
        return False

    def _link_press(self, pos: QPointF):
        page = self._page_at(pos)
        self.clear_selection()
        if page is None:
            return
        caret = self._char_caret(page, pos) if self._near_text(page, pos) else None
        if caret is None:
            self._draw_press(pos)                 # no text here: drag out a link area
            return
        self._sel_page = page
        self._sel_anchor = caret
        self._sel_range = (caret, caret)
        self._selecting = True
        self._sel_moved = False
        self.viewport().update()

    def _link_move(self, pos: QPointF):
        if self._anno is not None:
            self._draw_move(pos)
        elif self._selecting:
            self._sel_move(pos)
        else:                                     # hover: I-beam over text, crosshair elsewhere
            page = self._page_at(pos)
            near = page is not None and self._near_text(page, pos)
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor if near
                                      else Qt.CursorShape.CrossCursor)

    def _link_release(self):
        if self._anno is not None:
            self._draw_release()
            return
        self._selecting = False
        if self._sel_moved:
            self._emit_link_selection()
        else:
            self.clear_selection()

    def _emit_link_selection(self):
        data = self.selection_quads()
        if data:
            self.annotation_committed.emit({"kind": "link", "page": data[0], "fracs": data[1]})

    # ---- Drawing annotations
    def _draw_press(self, pos: QPointF):
        page = self._page_at(pos)
        if page is None:
            return
        fx, fy = self._frac_at(page, pos)
        if self._tool == "pen":
            self._anno = {"page": page, "pts": [(fx, fy)]}
        else:
            self._anno = {"page": page, "start": (fx, fy), "end": (fx, fy)}
        self.viewport().update()

    def _draw_move(self, pos: QPointF):
        if self._anno is None:
            return
        page = self._anno["page"]
        fx, fy = self._frac_at(page, pos)
        if self._tool == "pen":
            self._anno["pts"].append((fx, fy))
        else:
            self._anno["end"] = (fx, fy)
        self.viewport().update()

    def _draw_release(self):
        anno, self._anno = self._anno, None
        if anno is None:
            return
        page = anno["page"]
        color = (self._draw_color.redF(), self._draw_color.greenF(), self._draw_color.blueF())
        width = self._draw_width
        payload = None
        if self._tool == "pen":
            pts = anno["pts"]
            if len(pts) >= 2:
                payload = {"kind": "ink", "page": page, "strokes": [pts],
                           "color": color, "width": width}
        else:
            x0, y0 = anno["start"]
            x1, y1 = anno["end"]
            if self._tool in ("rect",):
                if abs(x1 - x0) > 0.004 and abs(y1 - y0) > 0.004:
                    payload = {"kind": "rect", "page": page,
                               "frac": (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                               "color": color, "width": width}
            elif self._tool in ("line", "arrow"):
                if abs(x1 - x0) > 0.004 or abs(y1 - y0) > 0.004:
                    payload = {"kind": "line", "page": page, "p1": (x0, y0), "p2": (x1, y1),
                               "color": color, "width": width, "arrow": self._tool == "arrow"}
            elif self._tool == "link":
                if abs(x1 - x0) > 0.004 and abs(y1 - y0) > 0.004:
                    payload = {"kind": "link", "page": page,
                               "fracs": [(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))]}
            elif self._tool == "textbox":
                # Too small: use a default-sized text box
                if abs(x1 - x0) < 0.06 or abs(y1 - y0) < 0.03:
                    x1, y1 = x0 + 0.25, y0 + 0.08
                payload = {"kind": "textbox", "page": page,
                           "frac": (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                           "color": color}
        self.viewport().update()
        if payload is not None:
            self.annotation_committed.emit(payload)

    # ---- Painting the selection and annotation previews
    def _frac_to_view(self, page, fx, fy):
        r = self.page_rect(page)
        return QPointF(r.x() + fx * r.width(), r.y() + fy * r.height())

    def _paint_matches(self, p: QPainter):
        """Highlight search hits: all in soft yellow, the current one stronger with an outline."""
        if not self._matches:
            return
        first, last = self._visible_range()
        p.save()
        for idx, (page, rects) in enumerate(self._matches):
            if page < first or page > last:
                continue
            r = self.page_rect(page)
            if idx == self._match_i:
                p.setPen(QPen(QColor(230, 140, 0), 1.5))
                p.setBrush(QColor(255, 165, 0, 130))
            else:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(255, 230, 0, 90))
            for fx0, fy0, fx1, fy1 in rects:             # a hit across lines: one box per line
                p.drawRect(QRectF(r.x() + fx0 * r.width(), r.y() + fy0 * r.height(),
                                  (fx1 - fx0) * r.width(), (fy1 - fy0) * r.height()))
        p.restore()

    def _paint_selection(self, p: QPainter):
        rects = self._selected_line_rects()
        if not rects:
            return
        r = self.page_rect(self._sel_page)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(26, 115, 232, 80))
        for x0, y0, x1, y1 in rects:
            p.drawRect(QRectF(r.x() + x0 * r.width(), r.y() + y0 * r.height(),
                              (x1 - x0) * r.width(), (y1 - y0) * r.height()))

    def _paint_anno_preview(self, p: QPainter):
        if self._anno is None:
            return
        page = self._anno["page"]
        pen = QPen(self._draw_color, max(1.0, self._draw_width * self._scale()))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._tool == "pen":
            pts = [self._frac_to_view(page, fx, fy) for fx, fy in self._anno["pts"]]
            if len(pts) >= 2:
                p.drawPolyline(QPolygonF(pts))
        else:
            a = self._frac_to_view(page, *self._anno["start"])
            b = self._frac_to_view(page, *self._anno["end"])
            if self._tool == "rect":
                p.drawRect(QRectF(a, b))
            elif self._tool in ("textbox", "link"):
                p.setPen(QPen(ACCENT, 1.2, Qt.PenStyle.DashLine))
                if self._tool == "link":
                    p.setBrush(QColor(47, 109, 246, 40))
                p.drawRect(QRectF(a, b))
            else:
                p.drawLine(a, b)
                if self._tool == "arrow":
                    self._draw_arrow_head(p, a, b)

    def _draw_arrow_head(self, p: QPainter, a: QPointF, b: QPointF):
        import math as _m
        scale = self._scale()
        length = _m.hypot(b.x() - a.x(), b.y() - a.y()) or 1.0
        # Keep in sync with arrow_head's size formula in document.py (converted to view pixels)
        head = min(max(self._draw_width * 4.0, 9.0) * scale, length * 0.4, 22.0 * scale)
        ang = _m.atan2(b.y() - a.y(), b.x() - a.x())
        for off in (_m.radians(180 - 26), _m.radians(-(180 - 26))):
            x = b.x() + head * _m.cos(ang + off)
            y = b.y() + head * _m.sin(ang + off)
            p.drawLine(b, QPointF(x, y))

    def _annot_view_rect(self, page, frac, dx=0.0, dy=0.0):
        r = self.page_rect(page)
        x0, y0, x1, y1 = frac
        return QRectF(r.x() + (x0 + dx) * r.width(), r.y() + (y0 + dy) * r.height(),
                      (x1 - x0) * r.width(), (y1 - y0) * r.height())

    def _paint_sel_annot(self, p: QPainter):
        if self._amove is not None:
            return
        p.setPen(QPen(ACCENT, 1.5, Qt.PenStyle.DashLine))
        p.setBrush(QColor(ACCENT.red(), ACCENT.green(), ACCENT.blue(), 30))
        for page, _, frac, _ in self._sel_annots:
            p.drawRect(self._annot_view_rect(page, frac).adjusted(-2, -2, 2, 2))
        if self._marquee is not None:
            mq = self._marquee
            (ax, ay), (bx, by) = mq["start"], mq["end"]
            box = self._annot_view_rect(mq["page"], (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)))
            p.setPen(QPen(ACCENT, 1))
            p.setBrush(QColor(ACCENT.red(), ACCENT.green(), ACCENT.blue(), 22))
            p.drawRect(box)

    def _paint_amove(self, p: QPainter):
        if self._amove is None:
            return
        am = self._amove
        p.setPen(QPen(ACCENT, 1.5, Qt.PenStyle.DashLine))
        p.setBrush(QColor(ACCENT.red(), ACCENT.green(), ACCENT.blue(), 40))
        for page, _, frac, typ in am["items"]:
            moves = typ in self.MOVABLE_ANNOTS
            p.drawRect(self._annot_view_rect(page, frac, am["dx"] if moves else 0.0,
                                             am["dy"] if moves else 0.0))
