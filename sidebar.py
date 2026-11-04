"""
Left sidebar: a tab widget that switches between page thumbnails, the document's
bookmarks (outline / table of contents) and a list of all annotations.

The bookmark and annotation lists are rebuilt lazily: a document change only marks
them dirty, and they are rescanned when their tab is actually visible.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QHBoxLayout,
                               QHeaderView, QLabel, QMenu, QSizePolicy,
                               QStackedWidget, QToolButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

PAGE_ROLE = Qt.ItemDataRole.UserRole          # page index (0-based)
FY_ROLE = Qt.ItemDataRole.UserRole + 1        # vertical position on the page, 0..1 (or None)
XREF_ROLE = Qt.ItemDataRole.UserRole + 2      # annotation xref
TYPE_ROLE = Qt.ItemDataRole.UserRole + 3      # annotation type name

ANNOT_NAMES = {
    "Highlight": "Highlight", "Underline": "Underline", "StrikeOut": "Strikeout",
    "Squiggly": "Squiggly", "FreeText": "Text box", "Text": "Note", "Ink": "Pen",
    "Square": "Rectangle", "Circle": "Ellipse", "Line": "Line", "PolyLine": "Polyline",
    "Polygon": "Polygon", "Stamp": "Stamp", "Caret": "Caret", "FileAttachment": "Attachment",
    "Sound": "Sound", "Redact": "Redaction",
}
TEXT_MARKUP = ("Highlight", "Underline", "StrikeOut", "Squiggly")
SKIP_TYPES = ("Popup", "Widget", "Link")


def _display_fy(page, point):
    """Vertical position (0..1) of an unrotated page-space point on the displayed page."""
    try:
        p = point * page.rotation_matrix
        r = page.rect
        return max(0.0, min(1.0, (p.y - r.y0) / (r.height or 1)))
    except Exception:
        return None


def _markup_text(annot, words):
    """Text covered by a highlight/underline: whole words whose center lies in one of
    the annotation's quads (falls back to its bounding rect)."""
    v = annot.vertices or []
    rects = [_quad_rect(v[i:i + 4]) for i in range(0, len(v) - 3, 4)] or [annot.rect]
    out = []
    for x0, y0, x1, y1, w, *_ in words:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in rects):
            out.append(w)
    return " ".join(out)


def _quad_rect(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _short(text, n=80):
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


class _LazyTree(QTreeWidget):
    """A tree that rebuilds itself from the document only when visible and dirty."""
    navigate = Signal(int, object)     # page, fy (float or None)

    def __init__(self, document, parent=None):
        super().__init__(parent)
        self.doc = document
        self._dirty = True
        self.setObjectName("sidebar_tree")
        self.setFrameShape(QTreeWidget.Shape.NoFrame)
        self.setIndentation(14)
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setUniformRowHeights(True)
        self.setMouseTracking(True)
        self.itemClicked.connect(self._on_clicked)
        self.itemActivated.connect(self._on_clicked)
        document.changed.connect(self.mark_dirty)

        self.empty_label = QLabel(self.viewport())
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setObjectName("empty_hint")
        self.empty_label.hide()

    def mark_dirty(self, *_):
        self._dirty = True
        if self.isVisible():
            self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        if self._dirty:
            self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.empty_label.setGeometry(self.viewport().rect().adjusted(12, 12, -12, -12))

    def refresh(self):
        self._dirty = False
        expanded = self._expanded_keys()
        self.clear()
        message = self._populate() if self.doc.is_open else "No document open."
        self._restore_expanded(expanded)
        self.empty_label.setText(message or "")
        self.empty_label.setVisible(bool(message))

    def _on_clicked(self, item, _column=0):
        page = item.data(0, PAGE_ROLE)
        if page is not None and 0 <= page < self.doc.page_count:
            self.navigate.emit(page, item.data(0, FY_ROLE))

    # Subclasses: fill the tree; return a message to show when it is empty, else None
    def _populate(self):
        raise NotImplementedError

    def _expanded_keys(self):
        return None

    def _restore_expanded(self, keys):
        pass


class OutlinePanel(_LazyTree):
    """The PDF's bookmarks (outline)."""

    def _populate(self):
        try:
            toc = self.doc.doc.get_toc(simple=False)
        except Exception:
            toc = []
        if not toc:
            return "This document has no bookmarks."
        n = self.doc.page_count
        stack = []          # (level, item)
        for entry in toc:
            level, title, page = entry[0], entry[1], entry[2]
            dest = entry[3] if len(entry) > 3 and isinstance(entry[3], dict) else {}
            idx = page - 1
            item = QTreeWidgetItem([_short(title, 200) or "(untitled)",
                                    str(page) if 0 <= idx < n else ""])
            item.setToolTip(0, title)
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if 0 <= idx < n:
                item.setData(0, PAGE_ROLE, idx)
                to = dest.get("to")
                if to is not None:
                    item.setData(0, FY_ROLE, _display_fy(self.doc.doc[idx], to))
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                stack[-1][1].addChild(item)
            else:
                self.addTopLevelItem(item)
            stack.append((level, item))
        return None


class AnnotationPanel(_LazyTree):
    """All annotations in the document, grouped by page."""
    edit_requested = Signal(int, int)      # page, xref (text boxes)
    delete_requested = Signal(int, int)    # page, xref

    def __init__(self, document, parent=None):
        super().__init__(document, parent)
        # Annotation edits only repaint pages; they do not emit `changed`
        document.pages_rerendered.connect(self.mark_dirty)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._context_menu)
        self.itemDoubleClicked.connect(self._on_double_clicked)

    def _populate(self):
        total = 0
        for pno in range(self.doc.page_count):
            page = self.doc.doc[pno]
            words = None        # extracted on demand, once per page
            rows = []
            for a in page.annots():
                tname = a.type[1]
                if tname in SKIP_TYPES:
                    continue
                text = (a.info.get("content") or "").strip()
                if not text and tname in TEXT_MARKUP:
                    if words is None:
                        words = page.get_text("words")
                    text = _markup_text(a, words)
                label = ANNOT_NAMES.get(tname, tname)
                rows.append((a.rect.y0, a.xref, tname, label, text, a.rect.tl))
            if not rows:
                continue
            rows.sort(key=lambda r: r[0])
            group = QTreeWidgetItem([f"Page {pno + 1}", str(len(rows))])
            group.setData(0, PAGE_ROLE, pno)
            group.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            for _, xref, tname, label, text, tl in rows:
                child = QTreeWidgetItem([f"{label}: {_short(text)}" if text else label, ""])
                child.setToolTip(0, f"{label}\n{text}" if text else label)
                child.setData(0, PAGE_ROLE, pno)
                child.setData(0, FY_ROLE, _display_fy(page, tl))
                child.setData(0, XREF_ROLE, xref)
                child.setData(0, TYPE_ROLE, tname)
                group.addChild(child)
            self.addTopLevelItem(group)
            group.setExpanded(True)
            total += len(rows)
        return None if total else "This document has no annotations."

    # Keep collapsed pages collapsed across rebuilds
    def _expanded_keys(self):
        return {self.topLevelItem(i).data(0, PAGE_ROLE)
                for i in range(self.topLevelItemCount())
                if not self.topLevelItem(i).isExpanded()}

    def _restore_expanded(self, collapsed):
        if not collapsed:
            return
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            if it.data(0, PAGE_ROLE) in collapsed:
                it.setExpanded(False)

    def _on_double_clicked(self, item, _column):
        if item.data(0, TYPE_ROLE) == "FreeText":
            self.edit_requested.emit(item.data(0, PAGE_ROLE), item.data(0, XREF_ROLE))

    def _context_menu(self, pos):
        item = self.itemAt(pos)
        if item is None or item.data(0, XREF_ROLE) is None:
            return
        page, xref = item.data(0, PAGE_ROLE), item.data(0, XREF_ROLE)
        menu = QMenu(self)
        menu.addAction("Go to", lambda: self._on_clicked(item))
        if item.data(0, TYPE_ROLE) == "FreeText":
            menu.addAction("Edit text…", lambda: self.edit_requested.emit(page, xref))
        menu.addSeparator()
        menu.addAction("Delete annotation", lambda: self.delete_requested.emit(page, xref))
        menu.exec(self.viewport().mapToGlobal(pos))


class Sidebar(QWidget):
    """Segmented switch above the left panel: Pages (thumbnails) / Bookmarks / Annotations."""
    TABS = ("pages", "bookmarks", "annotations")

    def __init__(self, thumbs, document, parent=None):
        super().__init__(parent)
        self.thumbs = thumbs
        self.outline = OutlinePanel(document)
        self.annotations = AnnotationPanel(document)

        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.stack = QStackedWidget()
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        seg = QWidget()
        seg.setObjectName("segmented")
        bar = QHBoxLayout(seg)
        bar.setContentsMargins(2, 2, 2, 2)
        bar.setSpacing(2)
        for i, (widget, text, tip) in enumerate((
                (thumbs, "Pages", "Page thumbnails"),
                (self.outline, "Bookmarks", "Bookmarks (table of contents)"),
                (self.annotations, "Notes", "All annotations in the document"))):
            self.stack.addWidget(widget)
            b = QToolButton()
            b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setMinimumWidth(20)
            self.group.addButton(b, i)
            bar.addWidget(b)
        self.group.button(0).setChecked(True)
        self.group.idClicked.connect(self.stack.setCurrentIndex)

        top = QHBoxLayout()
        top.setContentsMargins(10, 10, 10, 8)
        top.addWidget(seg)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(top)
        lay.addWidget(self.stack)
        self.setMinimumWidth(thumbs.minimumWidth())

    def current_tab(self):
        return self.TABS[self.stack.currentIndex()]

    def set_current_tab(self, name):
        if name in self.TABS:
            i = self.TABS.index(name)
            self.group.button(i).setChecked(True)
            self.stack.setCurrentIndex(i)
