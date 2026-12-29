"""Main window: menus, toolbars, status bar, and wiring the UI to the document model."""
from __future__ import annotations

import os
import subprocess
import sys
from contextlib import contextmanager

from PySide6.QtCore import QRectF, QSettings, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QKeySequence, QPainter
from PySide6.QtWidgets import (QApplication, QColorDialog, QComboBox, QFileDialog,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMainWindow,
                               QMenu, QMessageBox, QSizePolicy, QSpinBox, QSplitter, QStyle,
                               QToolBar, QToolButton, QVBoxLayout, QWidget)

from dialogs import (CropScopeDialog, ImagesDialog, InsertBlankDialog,
                     InsertFileDialog, LinkDialog, MergeDialog, OcrDialog, PageRangeDialog,
                     PrintDialog, ScanDialog)
from document import (CONVERTIBLE_EXTS, IMAGE_EXTS, PT_PER_MM, OperationCancelled,
                      PdfDocument, file_kind)
import icons
import theme
from page_view import PageView
from sidebar import Sidebar
from thumbnail_panel import ThumbnailPanel

APP_NAME = "PDF Editor"
MAX_RECENT = 10
OPEN_FILTER = ("PDF and convertible files (*.pdf " + " ".join("*" + e for e in sorted(CONVERTIBLE_EXTS)) + ");;"
               "PDF files (*.pdf);;"
               "Images (converted to PDF) (" + " ".join("*" + e for e in sorted(IMAGE_EXTS)) + ");;"
               "All files (*)")


@contextmanager
def busy():
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QApplication.restoreOverrideCursor()


class FindBar(QWidget):
    """A slim search bar shown above the page view (Ctrl+F)."""
    search = Signal(str)        # query changed
    go_next = Signal()
    go_prev = Signal()
    closed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAutoFillBackground(True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(6)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("Find in document")
        self.edit.setClearButtonEnabled(True)
        self.count = QLabel("")
        self.count.setStyleSheet("color: gray;")
        self.btn_prev = QToolButton(); self.btn_prev.setText("‹"); self.btn_prev.setToolTip("Previous (Shift+Enter)")
        self.btn_next = QToolButton(); self.btn_next.setText("›"); self.btn_next.setToolTip("Next (Enter)")
        self.btn_close = QToolButton(); self.btn_close.setText("✕"); self.btn_close.setToolTip("Close (Esc)")
        for w in (self.edit, self.count, self.btn_prev, self.btn_next, self.btn_close):
            lay.addWidget(w, 1 if w is self.edit else 0)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(180)
        self._debounce.timeout.connect(lambda: self.search.emit(self.edit.text()))
        self.edit.textChanged.connect(lambda _: self._debounce.start())
        self.edit.returnPressed.connect(self._on_return)
        self.btn_next.clicked.connect(self.go_next)
        self.btn_prev.clicked.connect(self.go_prev)
        self.btn_close.clicked.connect(self.closed)
        self.hide()

    def _on_return(self):
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.go_prev.emit()
        else:
            self.go_next.emit()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.closed.emit()
        else:
            super().keyPressEvent(e)

    def open_bar(self):
        self.show()
        self.edit.setFocus()
        self.edit.selectAll()

    def set_count(self, current, total):
        if not self.edit.text():
            self.count.setText("")
        elif total == 0:
            self.count.setText("No results")
        else:
            self.count.setText(f"{current + 1} / {total}")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("OpenPdfTools", "PdfEditor")
        self.document = PdfDocument(self)
        self.view = PageView(self.document)
        self.thumbs = ThumbnailPanel(self.document, self.view)
        self.sidebar = Sidebar(self.thumbs, self.document)

        # The view with a (hidden) find bar stacked above it
        self.find_bar = FindBar()
        view_pane = QWidget()
        vlay = QVBoxLayout(view_pane)
        vlay.setContentsMargins(0, 0, 0, 0)
        vlay.setSpacing(0)
        vlay.addWidget(self.find_bar)
        vlay.addWidget(self.view)
        self.find_bar.search.connect(self._find_run)
        self.find_bar.go_next.connect(self._find_next)
        self.find_bar.go_prev.connect(self._find_prev)
        self.find_bar.closed.connect(self._close_find)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self.sidebar)
        self.splitter.addWidget(view_pane)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setCollapsible(1, False)
        self.splitter.setHandleWidth(1)
        self.splitter.setSizes([230, 1000])
        self.setCentralWidget(self.splitter)

        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_statusbar()
        self._connect()

        self.setAcceptDrops(True)
        self.resize(1200, 850)
        geometry = self.settings.value("geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        # Restore the saved reading-background mode
        saved_bg = self.settings.value("bg_mode", "normal")
        for a in self.bg_group.actions():
            if a.data() == saved_bg:
                a.setChecked(True)
        self.document.set_bg_mode(saved_bg)
        self._update_ui()

    # ============================================================ UI construction
    def _act(self, text, slot=None, shortcut=None, icon=None, checkable=False):
        a = QAction(text, self)
        if isinstance(shortcut, QKeySequence.StandardKey):
            a.setShortcuts(shortcut)
        elif shortcut:
            a.setShortcut(QKeySequence(shortcut))
        if icon is not None:
            a.setIcon(self.style().standardIcon(icon))
        a.setCheckable(checkable)
        if slot is not None:
            a.triggered.connect(lambda checked=False, s=slot: s())
        return a

    def _color_icon(self, color, size=18):
        """Round swatch showing an annotation / highlight color."""
        return icons.swatch(color, size)

    # Icon name for each action (see icons.PATHS); refreshed when the theme changes
    def _icon_map(self):
        return {
            self.act_thumbs: "sidebar", self.act_open: "open", self.act_save: "save",
            self.act_print: "print", self.act_undo: "undo", self.act_redo: "redo",
            self.act_prev: "chev_up", self.act_next: "chev_down",
            self.act_zoom_out: "minus", self.act_zoom_in: "plus",
            self.act_fit_width: "fit_width", self.act_rotate_left: "rotate_left",
            self.act_rotate_right: "rotate_right", self.act_crop: "crop",
            self.act_delete: "trash", self.act_tool_select: "cursor", self.act_copy: "copy",
            self.act_highlight: "highlight", self.act_tool_pen: "pen",
            self.act_tool_rect: "rect", self.act_tool_line: "line",
            self.act_tool_arrow: "arrow", self.act_tool_text: "text",
            self.act_tool_link: "link",
            self.act_del_annots: "eraser",
        }

    def _apply_theme(self):
        t = theme.tokens()
        for action, name in self._icon_map().items():
            action.setIcon(icons.icon(name, t))
        if hasattr(self, "bg_button"):
            self.bg_button.setIcon(icons.icon("eye", t))
        self.view.viewport().update()
        self.thumbs.refresh()

    @staticmethod
    def _with_shortcut(action):
        """Tooltip "Name  (⌘K)" so icon-only buttons still teach their shortcut."""
        text = action.toolTip() or action.text()
        text = text.replace("&", "").rstrip("…")
        sc = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
        action.setToolTip(f"{text}  ({sc})" if sc else text)

    def _build_actions(self):
        K, S = QKeySequence.StandardKey, QStyle.StandardPixmap
        self.act_open = self._act("Open…", self.open_dialog, K.Open, S.SP_DialogOpenButton)
        self.act_images = self._act("Images to PDF…", self.images_to_pdf)
        self.act_merge = self._act("Merge PDFs…", self.merge_pdfs)
        self.act_save = self._act("Save", self.save, K.Save, S.SP_DialogSaveButton)
        self.act_save_as = self._act("Save As…", self.save_as, "Ctrl+Shift+S")
        self.act_extract = self._act("Export selected pages…", self.extract_pages)
        self.act_print = self._act("Print…", self.print_document, K.Print)
        self.act_flatten_pdf = self._act("Flatten PDF…", self.flatten_pdf)
        self.act_scan = self._act("Export as scanned PDF…", self.export_scanned)
        self.act_ocr = self._act("Make searchable (OCR)…", self.make_searchable)
        self.act_close = self._act("Close window", self.close, K.Close)
        self.act_quit = self._act("Quit", QApplication.closeAllWindows, "Ctrl+Q")

        self.act_undo = self._act("Undo", self.undo, K.Undo)
        self.act_redo = self._act("Redo", self.redo, K.Redo)
        self.act_select_all = self._act("Select all pages", self.select_all_pages)
        self.act_find = self._act("Find…", self.toggle_find, K.Find)
        self.act_find_next = self._act("Find next", self._find_next, K.FindNext)
        self.act_find_prev = self._act("Find previous", self._find_prev, K.FindPrevious)

        self.act_zoom_in = self._act("Zoom in", self.view.zoom_in, K.ZoomIn)
        self.act_zoom_out = self._act("Zoom out", self.view.zoom_out, K.ZoomOut)
        self.act_actual = self._act("Actual size", lambda: self.view.set_zoom(1.0), "Ctrl+0")
        self.act_fit_width = self._act("Fit width", lambda: self.view.set_zoom(None, "fit_width"),
                                       "Ctrl+1", checkable=True)
        self.act_fit_page = self._act("Fit page", lambda: self.view.set_zoom(None, "fit_page"),
                                      "Ctrl+2", checkable=True)
        self.act_prev = self._act("Previous page", lambda: self.view.go_to_page(self.view.current_page - 1),
                                  None, S.SP_ArrowUp)
        self.act_next = self._act("Next page", lambda: self.view.go_to_page(self.view.current_page + 1),
                                  None, S.SP_ArrowDown)
        self.act_first = self._act("First page", lambda: self.view.go_to_page(0))
        self.act_last = self._act("Last page", lambda: self.view.go_to_page(self.document.page_count - 1))
        self.act_thumbs = self._act("Sidebar", None, "F4", checkable=True)
        self.act_show_fields = self._act("Highlight form fields", self._toggle_show_fields, checkable=True)
        self.act_show_fields.setChecked(self.settings.value("show_fields", True, type=bool))
        self.act_thumbs.setChecked(True)
        self.act_thumbs.toggled.connect(self.sidebar.setVisible)

        # Reading background (eye-comfort) modes
        self.bg_group = QActionGroup(self)
        self.bg_group.setExclusive(True)

        def bgmode(text, name):
            a = QAction(text, self)
            a.setCheckable(True)
            a.setData(name)
            self.bg_group.addAction(a)
            return a

        self.act_bg_normal = bgmode("Normal", "normal")
        self.act_bg_sepia = bgmode("Sepia (eye comfort)", "sepia")
        self.act_bg_green = bgmode("Green (eye comfort)", "green")
        self.act_bg_dark = bgmode("Dark (night mode)", "dark")
        self.act_bg_normal.setChecked(True)
        self.bg_group.triggered.connect(lambda a: self._apply_bg_mode(a.data()))

        self.act_rotate_left = self._act("Rotate left", lambda: self.rotate(-90), "Ctrl+Shift+R")
        self.act_rotate_right = self._act("Rotate right", lambda: self.rotate(90), "Ctrl+R")
        self.act_delete = self._act("Delete pages…", self.delete_pages, None, S.SP_TrashIcon)
        self.act_insert_blank = self._act("Insert blank page…", self.insert_blank)
        self.act_insert_file = self._act("Insert pages from file…", self.insert_from_file)
        self.act_insert_images = self._act("Insert images…", self.insert_images)
        self.act_crop = self._act("Crop", None, "Ctrl+K", checkable=True)
        self.act_crop.toggled.connect(self._toggle_crop)
        self.act_apply_crop = self._act("Apply crop (Enter)", self.apply_crop)
        self.act_reset_crop = self._act("Restore original page size", self.reset_crop)

        # Text selection / annotations
        self._anno_color = QColor("#e03131")
        self.act_copy = self._act("Copy", self.copy_selection, QKeySequence.StandardKey.Copy)
        self.act_copy.setToolTip("Copy selected text (Ctrl+C)")
        self.act_highlight = self._act("Highlight", self.highlight_selection)
        self.act_highlight.setToolTip("Highlight selected text")

        self.tool_group = QActionGroup(self)
        # Exclusive, but the checked tool can be clicked again to turn it off (pointer mode)
        self.tool_group.setExclusionPolicy(
            QActionGroup.ExclusionPolicy.ExclusiveOptional)

        def tool(text, name, shortcut=None):
            a = QAction(text, self)
            a.setCheckable(True)
            a.setData(name)
            if shortcut:
                a.setShortcut(QKeySequence(shortcut))
            self.tool_group.addAction(a)
            return a

        self.act_tool_select = tool("Select text", "select")
        mod = "⌘" if sys.platform == "darwin" else "Ctrl"
        self.act_tool_select.setToolTip(
            f"Select text / annotations — {mod}- or Shift-click to select several, "
            f"{mod}-drag a box to select an area")
        self.act_tool_pen = tool("Pen", "pen")
        self.act_tool_rect = tool("Rectangle", "rect")
        self.act_tool_line = tool("Line", "line")
        self.act_tool_arrow = tool("Arrow", "arrow")
        self.act_tool_text = tool("Text box", "textbox")
        self.act_tool_link = tool("Link", "link")
        self.act_tool_link.setToolTip("Link — select text to link (or select text first, then click)")
        self.act_add_link = self._act("Add link…", self.add_link, "Ctrl+L")
        self.act_add_link.setToolTip("Turn the selected text into a link (or drag out a link area)")
        self.act_back = self._act("Back", self.navigate_back, "Alt+Left")
        self.act_back.setToolTip("Return to where you were before following a link")
        self._nav_history = []        # (page, fy) positions to return to after following links
        self.act_back.setEnabled(False)
        self.act_tool_select.setChecked(True)
        self.tool_group.triggered.connect(self._on_tool_triggered)
        # Esc leaves a drawing tool. Only enabled while one is active, so Esc keeps its
        # other jobs (cancel crop, clear annotation selection) in Select mode.
        self.act_exit_tool = QAction("Back to Select text", self)
        self.act_exit_tool.setShortcut(QKeySequence(Qt.Key.Key_Escape))
        self.act_exit_tool.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
        self.act_exit_tool.setEnabled(False)
        self.act_exit_tool.triggered.connect(self._reset_to_select)
        self.addAction(self.act_exit_tool)

        self.act_anno_color = self._act("Color…", self.choose_anno_color)
        self.act_anno_color.setIcon(self._color_icon(self._anno_color))
        self.act_del_annot = self._act("Delete selected annotation", self.delete_selected_annotation,
                                       QKeySequence.StandardKey.Delete)
        self.act_del_annots = self._act("Delete annotations", self.delete_annotations)

        self._tool_actions = [self.act_tool_select, self.act_tool_pen, self.act_tool_rect,
                              self.act_tool_line, self.act_tool_arrow, self.act_tool_text,
                              self.act_tool_link]

        # Actions that require an open document
        self._doc_actions = [
            self.act_save, self.act_save_as, self.act_extract, self.act_print, self.act_select_all,
            self.act_zoom_in, self.act_zoom_out, self.act_actual, self.act_fit_width,
            self.act_fit_page, self.act_prev, self.act_next, self.act_first, self.act_last,
            self.act_rotate_left, self.act_rotate_right, self.act_delete, self.act_insert_blank,
            self.act_insert_file, self.act_insert_images, self.act_crop, self.act_reset_crop,
            self.act_anno_color, self.act_del_annot, self.act_del_annots, self.act_flatten_pdf,
            self.act_scan, self.act_ocr, self.act_find, self.act_find_next, self.act_find_prev,
            self.act_add_link, *self._tool_actions,
        ]

    def _build_menus(self):
        mb = self.menuBar()
        m = mb.addMenu("File")
        m.addAction(self.act_open)
        self.recent_menu = m.addMenu("Open Recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent_menu)
        m.addAction(self.act_images)
        m.addAction(self.act_merge)
        m.addSeparator()
        m.addAction(self.act_save)
        m.addAction(self.act_save_as)
        m.addAction(self.act_extract)
        m.addAction(self.act_flatten_pdf)
        m.addAction(self.act_scan)
        m.addAction(self.act_ocr)
        m.addSeparator()
        m.addAction(self.act_print)
        m.addSeparator()
        m.addAction(self.act_close)
        m.addAction(self.act_quit)

        m = mb.addMenu("Edit")
        m.addAction(self.act_undo)
        m.addAction(self.act_redo)
        m.addSeparator()
        m.addAction(self.act_copy)
        m.addAction(self.act_select_all)
        m.addSeparator()
        m.addAction(self.act_find)
        m.addAction(self.act_find_next)
        m.addAction(self.act_find_prev)

        m = mb.addMenu("View")
        for a in (self.act_zoom_in, self.act_zoom_out, self.act_actual,
                  self.act_fit_width, self.act_fit_page):
            m.addAction(a)
        m.addSeparator()
        for a in (self.act_first, self.act_prev, self.act_next, self.act_last, self.act_back):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_thumbs)
        m.addAction(self.act_show_fields)
        bg = m.addMenu("Reading background")
        for a in (self.act_bg_normal, self.act_bg_sepia, self.act_bg_green, self.act_bg_dark):
            bg.addAction(a)

        m = mb.addMenu("Pages")
        m.addAction(self.act_rotate_left)
        m.addAction(self.act_rotate_right)
        m.addAction(self.act_delete)
        m.addSeparator()
        m.addAction(self.act_insert_blank)
        m.addAction(self.act_insert_file)
        m.addAction(self.act_insert_images)
        m.addSeparator()
        m.addAction(self.act_crop)
        m.addAction(self.act_apply_crop)
        m.addAction(self.act_reset_crop)

        m = mb.addMenu("Annotate")
        m.addAction(self.act_tool_select)
        m.addAction(self.act_copy)
        m.addAction(self.act_highlight)
        m.addSeparator()
        for a in (self.act_tool_pen, self.act_tool_rect, self.act_tool_line,
                  self.act_tool_arrow, self.act_tool_text):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_tool_link)
        m.addAction(self.act_add_link)
        m.addSeparator()
        m.addAction(self.act_anno_color)
        m.addAction(self.act_del_annot)
        m.addAction(self.act_del_annots)

    @staticmethod
    def _spacer():
        w = QWidget()
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        return w

    @staticmethod
    def _gap(width=6):
        w = QWidget()
        w.setFixedWidth(width)
        return w

    def _toolbar(self, title, name):
        tb = QToolBar(title)
        tb.setObjectName(name)
        tb.setMovable(False)
        tb.setFloatable(False)
        tb.setIconSize(QSize(18, 18))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        tb.toggleViewAction().setEnabled(False)       # no "hide toolbar" context menu
        self.addToolBar(tb)
        return tb

    def _build_toolbar(self):
        for a in (self.act_thumbs, self.act_open, self.act_save, self.act_print, self.act_undo,
                  self.act_redo, self.act_prev, self.act_next, self.act_zoom_in,
                  self.act_zoom_out, self.act_fit_width, self.act_rotate_left,
                  self.act_rotate_right, self.act_crop, self.act_delete, self.act_copy,
                  self.act_highlight, self.act_del_annots, *self._tool_actions):
            self._with_shortcut(a)
        self.act_thumbs.setToolTip(self.act_thumbs.toolTip().replace("Sidebar", "Show / hide sidebar"))

        # ---- Row 1: file · navigation · zoom · page tools
        tb = self._toolbar("Toolbar", "main_toolbar")
        tb.addAction(self.act_thumbs)
        tb.addSeparator()
        tb.addAction(self.act_open)
        tb.addAction(self.act_save)
        tb.addAction(self.act_print)
        tb.addSeparator()
        tb.addAction(self.act_undo)
        tb.addAction(self.act_redo)
        tb.addWidget(self._spacer())

        tb.addAction(self.act_prev)
        self.page_spin = QSpinBox()
        self.page_spin.setObjectName("page_spin")
        self.page_spin.setKeyboardTracking(False)
        self.page_spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.page_spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_spin.setFixedSize(52, 28)
        self.page_spin.setToolTip("Go to page")
        self.page_spin.valueChanged.connect(lambda v: self.view.go_to_page(v - 1))
        tb.addWidget(self.page_spin)
        self.page_total = QLabel(" / 0 ")
        self.page_total.setMinimumWidth(40)
        tb.addWidget(self.page_total)
        tb.addAction(self.act_next)
        tb.addWidget(self._gap(14))

        tb.addAction(self.act_zoom_out)
        self.zoom_combo = QComboBox()
        self.zoom_combo.setEditable(True)
        self.zoom_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.zoom_combo.addItems(["Fit width", "Fit page", "50%", "75%", "100%", "125%",
                                  "150%", "200%", "300%", "400%"])
        self.zoom_combo.setFixedSize(104, 28)
        self.zoom_combo.setToolTip("Zoom")
        self.zoom_combo.lineEdit().setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.zoom_combo.textActivated.connect(self._apply_zoom_text)
        self.zoom_combo.lineEdit().returnPressed.connect(
            lambda: self._apply_zoom_text(self.zoom_combo.currentText()))
        tb.addWidget(self.zoom_combo)
        tb.addAction(self.act_zoom_in)
        tb.addAction(self.act_fit_width)
        tb.addWidget(self._spacer())

        tb.addAction(self.act_rotate_left)
        tb.addAction(self.act_rotate_right)
        tb.addAction(self.act_crop)
        tb.addAction(self.act_delete)
        tb.addSeparator()

        # Reading background: an icon button with a menu of the existing mode actions
        self.bg_button = QToolButton()
        self.bg_button.setToolTip("Reading background")
        self.bg_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        bg_menu = QMenu(self.bg_button)
        for a in self.bg_group.actions():
            bg_menu.addAction(a)
        self.bg_button.setMenu(bg_menu)
        tb.addWidget(self.bg_button)

        # ---- Row 2: text & annotation tools
        self.addToolBarBreak()
        atb = self._toolbar("Annotation Tools", "annotation_toolbar")
        atb.addAction(self.act_tool_select)
        atb.addAction(self.act_copy)
        atb.addSeparator()
        atb.addAction(self.act_highlight)
        self.highlight_combo = QComboBox()
        self.highlight_combo.setToolTip("Highlight color")
        for name, hexc in (("Yellow", "#ffe14d"), ("Green", "#a6f07a"),
                           ("Pink", "#ff9ecb"), ("Blue", "#8ec9ff"), ("Orange", "#ffc078")):
            self.highlight_combo.addItem(self._color_icon(QColor(hexc)), name, QColor(hexc))
        atb.addWidget(self.highlight_combo)
        atb.addSeparator()
        for a in (self.act_tool_pen, self.act_tool_rect, self.act_tool_line,
                  self.act_tool_arrow, self.act_tool_text, self.act_tool_link):
            atb.addAction(a)
        atb.addSeparator()
        atb.addAction(self.act_anno_color)
        self.width_combo = QComboBox()
        self.width_combo.setToolTip("Line width")
        self.width_combo.addItem("Thin", 1.0)
        self.width_combo.addItem("Medium", 2.0)
        self.width_combo.addItem("Thick", 4.0)
        self.width_combo.setCurrentIndex(1)
        self.width_combo.currentIndexChanged.connect(
            lambda: self.view.set_draw_width(self.width_combo.currentData()))
        atb.addWidget(self.width_combo)
        atb.addWidget(self._gap(6))
        self.font_combo = QComboBox()
        for s in (8, 9, 10, 11, 12, 14, 16, 18, 20, 24, 28, 36, 48):
            self.font_combo.addItem(f"{s} pt", float(s))
        self.font_combo.setCurrentText("12 pt")
        self.font_combo.setToolTip("Text box font size")
        # Use `activated` (fires even when re-selecting the current item) so applying the
        # same size shown in the combo to a selected text box still works
        self.font_combo.activated.connect(self._on_font_size_changed)
        atb.addWidget(self.font_combo)
        atb.addWidget(self._spacer())
        atb.addAction(self.act_del_annots)
        self.anno_toolbar = atb

        self._apply_theme()
        theme.notifier.changed.connect(self._apply_theme)

    def _build_statusbar(self):
        sb = self.statusBar()
        self.lbl_page = QLabel()
        self.lbl_size = QLabel()
        sb.addPermanentWidget(self.lbl_page)
        sb.addPermanentWidget(self.lbl_size)

    def _connect(self):
        self.document.status_changed.connect(self._update_ui)
        self.document.changed.connect(lambda reset: self._on_current_page(self.view.current_page))
        self.view.current_page_changed.connect(self._on_current_page)
        self.view.zoom_changed.connect(self._on_zoom)
        self.view.crop_changed.connect(self._on_crop_changed)
        self.view.crop_apply_requested.connect(self.apply_crop)
        self.view.crop_cancel_requested.connect(lambda: self.act_crop.setChecked(False))
        self.view.selection_changed.connect(self._on_selection_changed)
        self.view.annotation_committed.connect(self._on_annotation_committed)
        self.view.annotation_moved.connect(self._on_annotation_moved)
        self.view.annotation_edit_requested.connect(self._on_annotation_edit_requested)
        self.view.field_value_committed.connect(self._on_field_committed)
        self.view.link_activated.connect(self._on_link_activated)
        self.document.changed.connect(self._on_document_reset_history)
        self.view.set_draw_color(self._anno_color)
        self.view.set_draw_width(2.0)
        self.view.set_show_fields(self.act_show_fields.isChecked())
        self.thumbs.page_clicked.connect(self.view.go_to_page)
        self.thumbs.reorder_requested.connect(self._reorder)
        self.thumbs.customContextMenuRequested.connect(self._thumb_context_menu)
        self.sidebar.outline.navigate.connect(self.view.go_to_location)
        self.sidebar.annotations.navigate.connect(self.view.go_to_location)
        self.sidebar.annotations.edit_requested.connect(self._on_annotation_edit_requested)
        self.sidebar.annotations.delete_requested.connect(
            lambda page, xref: self._run(self.document.delete_annotation, page, xref))
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._view_context_menu)

    # ============================================================ State updates
    def _update_ui(self):
        d = self.document
        has = d.is_open
        for a in self._doc_actions:
            a.setEnabled(has)
        self.act_undo.setEnabled(d.can_undo)
        self.act_undo.setText(f"Undo {d.undo_text}" if d.can_undo else "Undo")
        self.act_redo.setEnabled(d.can_redo)
        self.act_redo.setText(f"Redo {d.redo_text}" if d.can_redo else "Redo")
        self.act_apply_crop.setEnabled(self.view.crop_selection() is not None)
        has_sel = has and self.view.has_selection()
        self.act_copy.setEnabled(has_sel)
        self.act_highlight.setEnabled(has_sel)
        self.zoom_combo.setEnabled(has)
        self.page_spin.setEnabled(has)
        if has:
            self.setWindowTitle(f"{d.display_name}[*] — {APP_NAME}")
            self.setWindowModified(d.is_modified)
        else:
            self.setWindowTitle(APP_NAME)
            self.setWindowModified(False)

    def _on_current_page(self, i):
        d = self.document
        n = d.page_count
        self.page_spin.blockSignals(True)
        self.page_spin.setRange(1 if n else 0, max(n, 0))
        self.page_spin.setValue(i + 1 if n else 0)
        self.page_spin.blockSignals(False)
        self.page_total.setText(f" / {n} ")
        self.thumbs.set_current_page(i)
        if n:
            w, h = d.sizes[i]
            self.lbl_page.setText(f"Page {i + 1} / {n}")
            self.lbl_size.setText(f"  {w / PT_PER_MM:.0f} × {h / PT_PER_MM:.0f} mm  ")
        else:
            self.lbl_page.setText("")
            self.lbl_size.setText("")

    def _on_zoom(self, zoom):
        self.zoom_combo.lineEdit().setText(f"{round(zoom * 100)}%")
        self.act_fit_width.setChecked(self.view.zoom_mode == "fit_width")
        self.act_fit_page.setChecked(self.view.zoom_mode == "fit_page")

    def _apply_zoom_text(self, text):
        text = text.strip()
        if text == "Fit width":
            self.view.set_zoom(None, "fit_width")
        elif text == "Fit page":
            self.view.set_zoom(None, "fit_page")
        else:
            try:
                self.view.set_zoom(float(text.rstrip("%").strip()) / 100)
            except ValueError:
                self._on_zoom(self.view.zoom)

    # ============================================================ Helpers
    # ---- Find / search
    def toggle_find(self):
        if not self.document.is_open:
            return
        self.find_bar.open_bar()
        if self.find_bar.edit.text():
            self._find_run(self.find_bar.edit.text())

    def _find_run(self, text):
        matches = self.document.search(text) if text else []
        self.view.set_search_matches(matches)
        self.find_bar.set_count(self.view.current_match_index(), self.view.match_count())

    def _find_next(self):
        if self.view.match_count():
            self.view.next_match()
            self.find_bar.set_count(self.view.current_match_index(), self.view.match_count())

    def _find_prev(self):
        if self.view.match_count():
            self.view.prev_match()
            self.find_bar.set_count(self.view.current_match_index(), self.view.match_count())

    def _close_find(self):
        self.find_bar.hide()
        self.view.clear_search()
        self.view.setFocus()

    def _run(self, fn, *args):
        """Run an operation that may fail, showing a dialog on error. Returns (ok, result)."""
        try:
            with busy():
                return True, fn(*args)
        except OperationCancelled:
            return False, None
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Operation failed: {e}")
            return False, None

    def _ask_password(self, retry):
        QApplication.restoreOverrideCursor()
        try:
            text, ok = QInputDialog.getText(
                self, "Password required",
                "Wrong password, please try again:" if retry else "This file is encrypted, please enter the password:",
                QLineEdit.EchoMode.Password)
        finally:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        return text if ok else None

    def _selected_pages(self):
        return self.thumbs.selected_pages() or [self.view.current_page]

    def _last_dir(self):
        return self.settings.value("last_dir", os.path.expanduser("~"))

    def _remember_dir(self, path):
        self.settings.setValue("last_dir", os.path.dirname(os.path.abspath(path)))

    def _after_insert(self, at, count):
        pages = list(range(at, at + count))
        self.thumbs.select_pages(pages)
        self.view.go_to_page(at)

    # ============================================================ File
    def _maybe_save(self):
        if not self.document.is_modified:
            return True
        B = QMessageBox.StandardButton
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME,
                          f"\"{self.document.display_name}\" has unsaved changes. Save them?",
                          B.Save | B.Discard | B.Cancel, self)
        box.button(B.Save).setText("Save")
        box.button(B.Discard).setText("Don't Save")
        box.button(B.Cancel).setText("Cancel")
        box.setDefaultButton(B.Save)
        ret = box.exec()
        if ret == B.Save:
            return self.save()
        return ret == B.Discard

    def open_dialog(self):
        if not self._maybe_save():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open", self._last_dir(), OPEN_FILTER)
        if path:
            self.open_path(path, ask_save=False)

    def open_path(self, path, ask_save=True):
        kind = file_kind(path)
        if kind is None:
            QMessageBox.warning(self, APP_NAME, f"Unsupported file type: {os.path.basename(path)}")
            return
        if kind == "image":
            self.images_to_pdf([path])
            return
        if ask_save and not self._maybe_save():
            return
        if self.act_crop.isChecked():
            self.act_crop.setChecked(False)
        ok, _ = self._run(self.document.open, path, self._ask_password)
        if ok:
            self._remember_dir(path)
            if kind == "pdf":
                self._add_recent(path)
            else:
                self.statusBar().showMessage("Converted to PDF; choose a location when saving.", 5000)
            if self.document.has_form:
                self.statusBar().showMessage("This PDF has form fields: click a field to fill it in "
                                             "(Tab moves to the next one).", 8000)

    def images_to_pdf(self, paths=None):
        if not self._maybe_save():
            return
        dlg = ImagesDialog(self, "new", paths)
        if paths is None:
            QTimer.singleShot(0, dlg._choose_images)   # Pop up the image chooser right after the dialog opens
        if dlg.exec():
            if self.act_crop.isChecked():
                self.act_crop.setChecked(False)
            ok, _ = self._run(self.document.new_from_images, dlg.paths(), dlg.options())
            if ok:
                self.statusBar().showMessage(
                    f"Created a PDF from {len(dlg.paths())} image(s); remember to save.", 5000)

    def merge_pdfs(self, paths=None):
        if not self._maybe_save():
            return
        dlg = MergeDialog(self, paths)
        if dlg.exec():
            if self.act_crop.isChecked():
                self.act_crop.setChecked(False)
            ok, _ = self._run(self.document.new_from_pdfs, dlg.paths(), self._ask_password)
            if ok:
                self.statusBar().showMessage(
                    f"Merged {len(dlg.paths())} PDFs; remember to save.", 5000)

    def _apply_bg_mode(self, mode):
        self.document.set_bg_mode(mode)
        self.settings.setValue("bg_mode", mode)
        # Keep the menu actions in sync (setChecked emits toggled, not triggered, so
        # there is no feedback loop)
        for a in self.bg_group.actions():
            if a.data() == mode and not a.isChecked():
                a.setChecked(True)
        self.view.refresh_all()
        self.thumbs.refresh()

    def save(self):
        if not self.document.is_open:
            return False
        if self.document.path is None:
            return self.save_as()
        ok, _ = self._run(self.document.save)
        if ok:
            self.statusBar().showMessage("Saved", 3000)
        return ok

    def save_as(self):
        d = self.document
        default = d.path or os.path.join(self._last_dir(), d.display_name)
        path, _ = QFileDialog.getSaveFileName(self, "Save As", default, "PDF files (*.pdf)")
        if not path:
            return False
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        ok, _ = self._run(d.save, path)
        if ok:
            self._remember_dir(path)
            self._add_recent(path)
            self.statusBar().showMessage("Saved", 3000)
        return ok

    def extract_pages(self):
        pages = self._selected_pages()
        stem = os.path.splitext(self.document.display_name)[0]
        default = os.path.join(self._last_dir(), f"{stem}_export_{len(pages)}pages.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Export selected pages", default, "PDF files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        ok, _ = self._run(self.document.extract_pages, pages, path)
        if ok:
            self.statusBar().showMessage(f"Exported {len(pages)} page(s) to {path}", 5000)

    def flatten_pdf(self):
        if not self.document.is_open:
            return
        dlg = PageRangeDialog(self, self.document.page_count, "Flatten PDF", "Choose file…")
        if not dlg.exec():
            return
        pages = dlg.pages()
        if pages is None:
            pages = list(range(self.document.page_count))
        widgets = False
        if self.document.has_form:
            B = QMessageBox.StandardButton
            ans = QMessageBox.question(
                self, "Flatten PDF",
                "This PDF has form fields. Flatten them too?\n\n"
                "Yes: the filled-in values become a fixed part of the page (no longer editable).\n"
                "No: keep the form fields fillable.",
                B.Yes | B.No | B.Cancel, B.Yes)
            if ans == B.Cancel:
                return
            widgets = ans == B.Yes
        stem = os.path.splitext(self.document.display_name)[0]
        default = os.path.join(self._last_dir(), f"{stem}_flattened.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Save flattened PDF", default, "PDF files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        ok, _ = self._run(self.document.export_flattened, pages, path, widgets)
        if ok:
            self._remember_dir(path)
            self.statusBar().showMessage(f"Flattened {len(pages)} page(s) to {path}", 5000)

    def export_scanned(self):
        if not self.document.is_open:
            return
        dlg = ScanDialog(self, self.document.page_count)
        if not dlg.exec():
            return
        pages = dlg.pages()
        if not pages:
            return
        stem = os.path.splitext(self.document.display_name)[0]
        default = os.path.join(self._last_dir(), f"{stem}_scanned.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Save scanned PDF", default, "PDF files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        ok, _ = self._run(self.document.export_scanned, pages, path,
                          dlg.mode_value(), dlg.intensity(), dlg.deskew(), dlg.autocrop())
        if ok:
            self._remember_dir(path)
            self.statusBar().showMessage(f"Saved scanned PDF ({len(pages)} page(s)) to {path}", 5000)
            self._open_in_new_window(path)

    def make_searchable(self):
        """OCR the chosen pages into a new, searchable PDF and open it."""
        if not self.document.is_open:
            return
        import resources
        languages = resources.ocr_languages()
        if not languages:
            QMessageBox.information(
                self, APP_NAME,
                "OCR language data was not found.\n\n"
                "Run  python tools/get_tessdata.py  in the project folder to download it "
                "(it is bundled automatically in the built app).")
            return
        dlg = OcrDialog(self, self.document.page_count, languages)
        if not dlg.exec():
            return
        pages = dlg.pages()
        if not pages:
            return
        stem = os.path.splitext(self.document.display_name)[0]
        default = os.path.join(self._last_dir(), f"{stem}_ocr.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "Save searchable PDF", default, "PDF files (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        self.statusBar().showMessage(f"Running OCR on {len(pages)} page(s)…")
        QApplication.processEvents()
        ok, done = self._run(self.document.export_searchable, pages, path, dlg.language())
        if ok:
            self._remember_dir(path)
            kept = len(pages) - done
            msg = f"OCR'd {done} page(s)"
            if kept:
                msg += f", kept {kept} page(s) that already had text"
            self.statusBar().showMessage(f"{msg}. Saved to {path}", 8000)
            self._open_in_new_window(path)
        else:
            self.statusBar().clearMessage()

    def _open_in_new_window(self, path):
        """Open `path` in a new window of this application (leaves the current one as is)."""
        app = QApplication.instance()
        if hasattr(app, "new_window"):         # same process: one Dock/taskbar icon
            app.new_window().open_path(path)
            return
        try:
            if getattr(sys, "frozen", False):      # packaged: the executable opens the file
                subprocess.Popen([sys.executable, path])
            else:                                  # from source: python main.py <path>
                subprocess.Popen([sys.executable, sys.argv[0], path])
        except Exception as e:
            self.statusBar().showMessage(f"Could not open the new window: {e}", 4000)

    def print_document(self):
        if not self.document.is_open:
            return
        dlg = PrintDialog(self, self.document, self.view.current_page)
        if not dlg.exec():
            return
        pages = dlg.pages()
        if not pages:
            return
        if dlg.save_as_pdf():            # export a vector PDF instead of printing
            stem = os.path.splitext(self.document.display_name)[0]
            default = os.path.join(self._last_dir(), f"{stem}_print.pdf")
            path, _ = QFileDialog.getSaveFileName(self, "Save as PDF", default, "PDF files (*.pdf)")
            if not path:
                return
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            ok, _ = self._run(self.document.export_layout_pdf, pages, path,
                              dlg.nup(), dlg.orientation())
            if ok:
                self._remember_dir(path)
                self.statusBar().showMessage(f"Saved vector PDF ({len(pages)} page(s)) to {path}", 5000)
            return
        if dlg.printer_info() is None:
            QMessageBox.information(self, APP_NAME, "No printer is available.")
            return
        from PySide6.QtPrintSupport import QPrinter
        printer = dlg.printer()                     # already reflects Page Setup
        printer.setDocName(self.document.display_name)
        printer.setCopyCount(dlg.copy_count())
        if dlg.grayscale():
            printer.setColorMode(QPrinter.ColorMode.GrayScale)
        ok, _ = self._run(self._paint_pages, printer, pages,
                          dlg.scale_mode(), dlg.custom_scale(), dlg.orientation(),
                          dlg.grayscale(), dlg.nup())
        if ok:
            self.statusBar().showMessage(f"Sent {len(pages)} page(s) to the printer", 4000)

    def _paint_pages(self, printer, pages, scale_mode, custom_pct, orient, grayscale, nup=1):
        """Render pages and paint them onto the printer honoring scale, orientation,
        grayscale and N-up (multiple source pages per printed sheet)."""
        from PySide6.QtGui import QImage, QPageLayout
        O = QPageLayout.Orientation
        grid = {1: (1, 1), 2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[nup]
        cols, rows = grid
        sheets = [pages[i:i + nup] for i in range(0, len(pages), nup)]
        painter = None
        try:
            render_dpi = min(printer.resolution(), 600)   # cap to bound memory

            def _render(i):
                img = self.document.render(i, render_dpi / 72.0, apply_bg=False)
                if grayscale:
                    img = img.convertToFormat(QImage.Format.Format_Grayscale8)
                return img

            for sheet in sheets:
                # Orientation for this sheet
                if orient == "landscape":
                    o = O.Landscape
                elif orient == "portrait":
                    o = O.Portrait
                elif nup > 1:
                    o = O.Portrait
                else:
                    w_pt, h_pt = self.document.sizes[sheet[0]]
                    o = O.Landscape if w_pt > h_pt else O.Portrait
                printer.setPageOrientation(o)
                if painter is None:
                    painter = QPainter(printer)
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                else:
                    printer.newPage()
                target = painter.viewport()   # printable area in device pixels

                if nup == 1:
                    img = _render(sheet[0])
                    iw, ih = img.width(), img.height()
                    if iw == 0 or ih == 0:
                        continue
                    if scale_mode in ("actual", "custom"):
                        dpr = printer.resolution() / render_dpi
                        factor = 1.0 if scale_mode == "actual" else custom_pct / 100.0
                        dw, dh = iw * dpr * factor, ih * dpr * factor
                    else:
                        fit = min(target.width() / iw, target.height() / ih)
                        dw, dh = iw * fit, ih * fit
                    x = target.x() + (target.width() - dw) / 2
                    y = target.y() + (target.height() - dh) / 2
                    painter.drawImage(QRectF(x, y, dw, dh), img)
                else:
                    pad = target.width() * 0.01
                    cw = (target.width() - pad) / cols
                    ch = (target.height() - pad) / rows
                    for k, i in enumerate(sheet):
                        r, c = divmod(k, cols)
                        img = _render(i)
                        iw, ih = img.width(), img.height()
                        if iw == 0 or ih == 0:
                            continue
                        cell_w, cell_h = cw - pad, ch - pad
                        fit = min(cell_w / iw, cell_h / ih)
                        dw, dh = iw * fit, ih * fit
                        cx = target.x() + pad + c * cw
                        cy = target.y() + pad + r * ch
                        x = cx + (cell_w - dw) / 2
                        y = cy + (cell_h - dh) / 2
                        painter.drawImage(QRectF(x, y, dw, dh), img)
        finally:
            if painter is not None:
                painter.end()

    # ---- Recent files
    def _recent(self):
        value = self.settings.value("recent", [])
        if isinstance(value, str):
            value = [value]
        return [p for p in (value or []) if p]

    def _add_recent(self, path):
        path = os.path.abspath(path)
        items = [p for p in self._recent() if p != path]
        self.settings.setValue("recent", [path] + items[:MAX_RECENT - 1])

    def _fill_recent_menu(self):
        self.recent_menu.clear()
        items = self._recent()
        if not items:
            a = self.recent_menu.addAction("(None)")
            a.setEnabled(False)
            return
        for n, p in enumerate(items, 1):
            a = self.recent_menu.addAction(f"{n}. {os.path.basename(p)}")
            a.setToolTip(p)
            a.triggered.connect(lambda checked=False, p=p: self._open_recent(p))
        self.recent_menu.addSeparator()
        self.recent_menu.addAction("Clear list", lambda: self.settings.setValue("recent", []))

    def _open_recent(self, path):
        if not os.path.exists(path):
            QMessageBox.warning(self, APP_NAME, f"File not found:\n{path}")
            self.settings.setValue("recent", [p for p in self._recent() if p != path])
            return
        self.open_path(path)

    # ============================================================ Edit
    def undo(self):
        self._run(self.document.undo)

    def redo(self):
        self._run(self.document.redo)

    def select_all_pages(self):
        self.thumbs.select_pages(list(range(self.document.page_count)))

    # ============================================================ Page operations
    def rotate(self, delta):
        pages = self._selected_pages()
        ok, _ = self._run(self.document.rotate_pages, pages, delta)
        if ok:
            self.thumbs.select_pages(pages)

    def delete_selected_annotation(self):
        sel = self.view.selected_annotations()
        if sel is None:
            self.statusBar().showMessage(
                "No annotation selected: click the annotation you want to delete first", 3000)
            return
        page, xrefs = sel
        ok, _ = self._run(self.document.delete_annotation_list, page, xrefs)
        if ok:
            self.view.clear_annot_selection()
            n = len(xrefs)
            self.statusBar().showMessage(
                "Annotation deleted (undoable)" if n == 1 else f"{n} annotations deleted (undoable)", 3000)

    def delete_pages(self):
        pages = self._selected_pages()
        if len(pages) >= self.document.page_count:
            QMessageBox.information(self, APP_NAME, "Cannot delete all pages; a PDF must keep at least one page.")
            return
        B = QMessageBox.StandardButton
        box = QMessageBox(QMessageBox.Icon.Warning, APP_NAME,
                          f"Delete the {len(pages)} selected page(s)? (undoable)",
                          B.Yes | B.No, self)
        box.button(B.Yes).setText("Delete Pages")
        box.button(B.No).setText("Cancel")
        box.setDefaultButton(B.No)
        if box.exec() != B.Yes:
            return
        ok, _ = self._run(self.document.delete_pages, pages)
        if ok:
            cur = min(pages[0], self.document.page_count - 1)
            self.thumbs.select_pages([cur])
            self.view.go_to_page(cur)
            self.statusBar().showMessage(f"Deleted {len(pages)} page(s) (undoable)", 3000)

    def _reorder(self, order, new_positions):
        ok, _ = self._run(self.document.reorder, order)
        if ok:
            self.thumbs.select_pages(new_positions)
        else:
            self.thumbs.rebuild()

    def insert_blank(self):
        cur = self.view.current_page
        dlg = InsertBlankDialog(self, cur, self.document.page_count, self.document.sizes[cur])
        if dlg.exec():
            at, w, h, count = dlg.result_values()
            ok, _ = self._run(self.document.insert_blank, at, w, h, count)
            if ok:
                self._after_insert(at, count)

    def insert_from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a file to insert", self._last_dir(), OPEN_FILTER)
        if not path:
            return
        if file_kind(path) == "image":
            self.insert_images([path])
            return
        ok, src = self._run(PdfDocument.open_source, path, self._ask_password)
        if not ok:
            return
        try:
            dlg = InsertFileDialog(self, os.path.basename(path), src.page_count,
                                   self.view.current_page, self.document.page_count)
            if dlg.exec():
                pages, at = dlg.result_values()
                ok, n = self._run(self.document.insert_document, src, pages, at)
                if ok:
                    self._after_insert(at, n)
        finally:
            src.close()

    def insert_images(self, paths=None):
        dlg = ImagesDialog(self, "insert", paths, self.view.current_page, self.document.page_count)
        if paths is None:
            QTimer.singleShot(0, dlg._choose_images)
        if dlg.exec():
            at = dlg.insert_index()
            ok, n = self._run(self.document.insert_images, dlg.paths(), at, dlg.options())
            if ok:
                self._after_insert(at, n)

    # ---- Cropping
    def _toggle_crop(self, on):
        if on and not self.document.is_open:
            self.act_crop.setChecked(False)
            return
        self.view.set_crop_mode(on)
        if on:
            self.act_tool_select.setChecked(True)   # Return to "Select text" after leaving crop mode
            self.view.set_tool("select")
            self._sync_exit_tool()
            self.view.setFocus()
            self.statusBar().showMessage(
                "Crop mode: drag out the area to keep, drag the edges to adjust; "
                "press Enter or double-click to apply, Esc to exit")
        else:
            self.statusBar().clearMessage()

    def _on_crop_changed(self):
        self.act_apply_crop.setEnabled(self.view.crop_selection() is not None)

    def apply_crop(self):
        sel = self.view.crop_selection()
        if not sel:
            self.statusBar().showMessage("Drag out a crop area on the page first", 3000)
            return
        page, frac = sel
        dlg = CropScopeDialog(self, page, self.thumbs.selected_pages(),
                              self.document.page_count, self.document.sizes[page], frac)
        if not dlg.exec():
            return
        pages = dlg.pages()
        frac = dlg.frac()
        ok, _ = self._run(self.document.crop_pages, pages, frac)
        if ok:
            self.act_crop.setChecked(False)
            self.statusBar().showMessage(f"Cropped {len(pages)} page(s) (undoable)", 3000)

    def reset_crop(self):
        self._run(self.document.reset_crop, self._selected_pages())

    # ---- Text selection / annotations
    def _on_selection_changed(self):
        has_sel = self.document.is_open and self.view.has_selection()
        self.act_copy.setEnabled(has_sel)
        self.act_highlight.setEnabled(has_sel)

    def copy_selection(self):
        text = self.view.selected_text()
        if text:
            QApplication.clipboard().setText(text)
            self.statusBar().showMessage("Copied selected text", 2000)

    def highlight_selection(self):
        data = self.view.selection_quads()
        if not data:
            self.statusBar().showMessage("Select the text to highlight first", 3000)
            return
        page, quads = data
        c = self.highlight_combo.currentData() or QColor("#ffe14d")
        color = (c.redF(), c.greenF(), c.blueF())
        ok, _ = self._run(self.document.highlight, page, quads, color)
        if ok:
            self.view.clear_selection()
            self.statusBar().showMessage("Highlighted (undoable)", 3000)

    def _on_tool_triggered(self, action):
        if not action.isChecked():        # clicking the active tool again turns it off
            self.view.set_tool("none")
            self._sync_exit_tool()
            self.statusBar().showMessage("Pointer mode", 2000)
            return
        name = action.data()
        if name == "link" and self.view.tool == "select" and self.view.has_selection():
            # Text already selected: link it right away and stay in Select mode
            self.act_tool_select.setChecked(True)
            self.add_link()
            return
        if name != "select" and self.act_crop.isChecked():
            self.act_crop.setChecked(False)
        self.view.set_tool(name)
        self._sync_exit_tool()
        tips = {
            "select": "Select text/annotations: drag to select text; click an annotation to select "
                      "it (then Delete to remove, drag to move, double-click a text box to edit); "
                      "right-click an annotation for a menu.",
            "pen": "Pen: hold and drag on the page to draw freely.",
            "rect": "Rectangle: drag out a rectangle on the page.",
            "line": "Line: drag to draw a straight line.",
            "arrow": "Arrow: drag to draw an arrow annotation.",
            "textbox": "Text box: drag out a box (or single-click), then type.",
            "link": "Link: select the text to link (drag, or double-click a word), then choose "
                    "a web address or a page. Drag where there is no text to link an area "
                    "(e.g. an image).",
        }
        tip = tips.get(name, "")
        if name != "select":
            tip += "  Press Esc to return to Select text."
        self.statusBar().showMessage(tip, 5000)

    def choose_anno_color(self):
        color = QColorDialog.getColor(self._anno_color, self, "Choose annotation color")
        if color.isValid():
            self._anno_color = color
            self.view.set_draw_color(color)
            self.act_anno_color.setIcon(self._color_icon(color))

    def _reset_to_select(self):
        """Switch back to the Select tool (Esc while a drawing tool is active)."""
        self.act_tool_select.setChecked(True)
        self.view.set_tool("select")
        self._sync_exit_tool()

    def _sync_exit_tool(self):
        self.act_exit_tool.setEnabled(self.view.tool != "select")

    def _on_field_committed(self, page, xref, value):
        self._run(self.document.set_field_value, page, xref, value)

    def _toggle_show_fields(self):
        on = self.act_show_fields.isChecked()
        self.settings.setValue("show_fields", on)
        self.view.set_show_fields(on)

    def _on_annotation_committed(self, data):
        kind = data["kind"]
        page = data["page"]
        if kind == "ink":
            self._run(self.document.add_ink, page, data["strokes"], data["color"], data["width"])
        elif kind == "rect":
            self._run(self.document.add_rect, page, data["frac"], data["color"], data["width"])
        elif kind == "line":
            self._run(self.document.add_line, page, data["p1"], data["p2"],
                      data["color"], data["width"], data["arrow"])
        elif kind == "textbox":
            text, ok = QInputDialog.getMultiLineText(self, "Text box", "Enter text:", "")
            if not ok or not text.strip():
                return
            self._run(self.document.add_textbox, page, data["frac"], text, data["color"],
                      self.font_combo.currentData())
        elif kind == "link":
            self._create_link(page, data["fracs"])
            self.view.clear_selection()
        # Drawing tools stay active so several annotations can be drawn in a row;
        # Esc (or clicking Select text) returns to the Select tool.

    def _on_font_size_changed(self, _index=None):
        # If a text box is currently selected, apply the new font size to it
        sel = self.view.selected_annotation()
        if sel is not None and self.view.selected_is_textbox():
            page, xref = sel
            ok, _ = self._run(self.document.set_textbox_fontsize, page, xref,
                              self.font_combo.currentData())
            if ok:
                self.view.clear_annot_selection()
                self.statusBar().showMessage("Font size changed (undoable)", 3000)

    def _on_annotation_moved(self, data):
        ok, new_xrefs = self._run(self.document.move_annotations, data["page"], data["xrefs"],
                                  data["dx"], data["dy"])
        if ok and new_xrefs:
            # Keep the moved group selected so it can be dragged again right away
            self.view.set_annotation_selection(data["page"], new_xrefs)

    def _on_annotation_edit_requested(self, page, xref):
        old = self.document.annotation_text(page, xref)
        text, ok = QInputDialog.getMultiLineText(self, "Edit text", "Text content:", old)
        if not ok:
            return
        if not text.strip():
            QMessageBox.information(self, APP_NAME,
                                    "Text cannot be empty; use \"Delete annotations on this page\" to remove it.")
            return
        self._run(self.document.set_textbox_text, page, xref, text)

    def delete_annotations(self):
        page = self.view.current_page
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME,
                          f"Delete all annotations on page {page + 1}?",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.button(QMessageBox.StandardButton.Yes).setText("Delete")
        box.button(QMessageBox.StandardButton.No).setText("Cancel")
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        ok, _ = self._run(self.document.delete_annotations, page)
        if ok:
            self.statusBar().showMessage("Deleted annotations on this page (undoable)", 3000)

    # ---- Context menus
    def _page_menu(self):
        m = QMenu(self)
        for a in (self.act_rotate_left, self.act_rotate_right, self.act_delete):
            m.addAction(a)
        m.addSeparator()
        for a in (self.act_insert_blank, self.act_insert_file, self.act_insert_images):
            m.addAction(a)
        m.addSeparator()
        m.addAction(self.act_extract)
        m.addAction(self.act_reset_crop)
        return m

    def _thumb_context_menu(self, pos):
        if not self.document.is_open:
            return
        item = self.thumbs.itemAt(pos)
        if item is not None and not item.isSelected():
            self.thumbs.select_pages([self.thumbs.row(item)])
        self._page_menu().exec(self.thumbs.viewport().mapToGlobal(pos))

    def _view_context_menu(self, pos):
        if not self.document.is_open or self.act_crop.isChecked():
            return
        if self.view.tool == "select":
            if self.view.has_selection():        # Text is selected: Copy / Highlight
                m = QMenu(self)
                m.addAction(self.act_copy)
                m.addAction(self.act_highlight)
                m.exec(self.view.viewport().mapToGlobal(pos))
                return
            hit = self.view.annotation_at(pos)
            if hit is not None:
                page, xref, typ = hit
                sel = self.view.selected_annotations()
                if sel is not None and len(sel[1]) > 1 and self.view.is_annotation_selected(page, xref):
                    m = QMenu(self)           # Right-click inside a multi-selection
                    m.addAction(f"Delete {len(sel[1])} annotations", self.delete_selected_annotation)
                    m.exec(self.view.viewport().mapToGlobal(pos))
                    return
                self.view.select_annotation(page, xref)
                m = QMenu(self)
                if typ == "FreeText":
                    m.addAction("Edit text",
                                lambda: self._on_annotation_edit_requested(page, xref))
                m.addAction("Delete this annotation", lambda: self._delete_one_annotation(page, xref))
                m.exec(self.view.viewport().mapToGlobal(pos))
                return
            link_hit = self.view.link_at(pos)
            if link_hit is not None:
                self._link_menu(*link_hit).exec(self.view.viewport().mapToGlobal(pos))
                return
        self._page_menu().exec(self.view.viewport().mapToGlobal(pos))

    # ---- Hyperlinks
    def _link_menu(self, page, link):
        m = QMenu(self)
        m.addAction("Open link" if link["kind"] != "goto" else f"Go to page {link['page'] + 1}",
                    lambda: self._on_link_activated(link))
        if link["kind"] == "uri":
            m.addAction("Copy link address",
                        lambda: QApplication.clipboard().setText(link["uri"]))
        if link["kind"] in ("uri", "goto"):
            m.addAction("Edit link…", lambda: self._edit_link(page, link))
        m.addAction("Remove link", lambda: self._remove_link(page, link))
        return m

    def _on_link_activated(self, link):
        kind = link["kind"]
        if kind == "goto":
            self._nav_history.append(self.view.current_location())
            del self._nav_history[:-50]
            self.act_back.setEnabled(True)
            self.view.go_to_location(link["page"], link["fy"])
        elif kind == "uri":
            url = QUrl(link["uri"])
            if url.scheme().lower() not in ("http", "https", "mailto"):
                ans = QMessageBox.question(
                    self, APP_NAME, f"This link opens:\n\n{link['uri']}\n\nOpen it?")
                if ans != QMessageBox.StandardButton.Yes:
                    return
            if not QDesktopServices.openUrl(url):
                QMessageBox.warning(self, APP_NAME, f"Could not open the link:\n{link['uri']}")
        elif kind == "file":
            path = link["file"]
            if not os.path.isabs(path) and self.document.path:
                path = os.path.join(os.path.dirname(self.document.path), path)
            ans = QMessageBox.question(
                self, APP_NAME, f"This link opens a file on your computer:\n\n{path}\n\n"
                                "Only open files you trust. Open it?")
            if ans == QMessageBox.StandardButton.Yes and \
                    not QDesktopServices.openUrl(QUrl.fromLocalFile(path)):
                QMessageBox.warning(self, APP_NAME, f"Could not open:\n{path}")
        else:
            self.statusBar().showMessage("This kind of link is not supported", 3000)

    def navigate_back(self):
        if self._nav_history:
            self.view.go_to_location(*self._nav_history.pop())
        self.act_back.setEnabled(bool(self._nav_history))

    def _on_document_reset_history(self, reset):
        if reset:
            self._nav_history.clear()
            self.act_back.setEnabled(False)

    def add_link(self):
        """Link the selected text, or switch to the Link tool when nothing is selected."""
        data = self.view.selection_quads()
        if data:
            page, rects = data
            if self._create_link(page, rects):
                self.view.clear_selection()
            return
        self.act_tool_link.setChecked(True)
        self._on_tool_triggered(self.act_tool_link)

    def _create_link(self, page, fracs):
        dlg = LinkDialog(self, self.document.page_count, self.view.current_page)
        if dlg.exec() != LinkDialog.DialogCode.Accepted:
            return False
        ok, _ = self._run(self.document.add_links, page, fracs, dlg.target())
        if ok:
            self.statusBar().showMessage("Link added (undoable)", 3000)
        return ok

    def _edit_link(self, page, link):
        dlg = LinkDialog(self, self.document.page_count, self.view.current_page, link)
        if dlg.exec() == LinkDialog.DialogCode.Accepted:
            self._run(self.document.set_link_target, page, link["xref"], dlg.target())

    def _remove_link(self, page, link):
        ok, _ = self._run(self.document.delete_link, page, link["xref"])
        if ok:
            self.statusBar().showMessage("Link removed (undoable)", 3000)

    def _delete_one_annotation(self, page, xref):
        ok, _ = self._run(self.document.delete_annotation, page, xref)
        if ok:
            self.view.clear_annot_selection()
            self.statusBar().showMessage("Annotation deleted (undoable)", 3000)

    # ============================================================ Drag-and-drop / close
    def _dropped_files(self, event):
        md = event.mimeData()
        if not md.hasUrls():
            return []
        return [u.toLocalFile() for u in md.urls()
                if u.isLocalFile() and file_kind(u.toLocalFile())]

    def dragEnterEvent(self, event):
        if self._dropped_files(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if self._dropped_files(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = self._dropped_files(event)
        if not files:
            return
        event.acceptProposedAction()
        # Open the dialog after the drop finishes, to avoid opening a modal window inside the drop event
        QTimer.singleShot(0, lambda: self._handle_drop(files))

    def _handle_drop(self, files):
        docs = [f for f in files if file_kind(f) in ("pdf", "convertible")]
        images = [f for f in files if file_kind(f) == "image"]
        if docs:
            self.open_path(docs[0])
            return
        if not images:
            return
        if not self.document.is_open:
            self.images_to_pdf(images)
            return
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME,
                          f"How should these {len(images)} image(s) be handled?", parent=self)
        b_insert = box.addButton("Insert into current document", QMessageBox.ButtonRole.AcceptRole)
        b_new = box.addButton("Create a new PDF", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is b_insert:
            self.insert_images(images)
        elif box.clickedButton() is b_new:
            self.images_to_pdf(images)

    def closeEvent(self, event):
        if not self._maybe_save():
            event.ignore()
            return
        self.settings.setValue("geometry", self.saveGeometry())
        event.accept()
