"""Dialogs: insert blank page, insert from file, images to PDF, crop scope."""
from __future__ import annotations

import os
import re

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QImageReader, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGroupBox, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QRadioButton, QSpinBox, QVBoxLayout, QWidget)

from document import IMAGE_EXTS, PAPER_SIZES, PT_PER_MM, ImageOptions

IMAGE_FILTER = "Images (" + " ".join("*" + e for e in sorted(IMAGE_EXTS)) + ");;All files (*)"


def parse_page_ranges(text: str, count: int):
    """Parse "1-3, 5, 8-10" into a 0-based list of page numbers. Raises ValueError on bad input."""
    pages = []
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[-~—]\s*(\d+)|(\d+)", part)
        if not m:
            raise ValueError(f"Cannot parse '{part}'")
        if m.group(3):
            a = b = int(m.group(3))
        else:
            a, b = int(m.group(1)), int(m.group(2))
        if not (1 <= a <= count and 1 <= b <= count):
            raise ValueError(f"Page number out of range (1-{count}): {part}")
        step = 1 if b >= a else -1
        pages.extend(range(a - 1, b - 1 + step, step))
    if not pages:
        raise ValueError("Please enter page numbers")
    return pages


class PositionCombo(QComboBox):
    """Insert position: after / before the current page, or document start / end."""

    def __init__(self, current: int, page_count: int, parent=None):
        super().__init__(parent)
        self._current, self._count = current, page_count
        self.addItem(f"After page {current + 1}", "after")
        self.addItem(f"Before page {current + 1}", "before")
        self.addItem("Start of document", "start")
        self.addItem("End of document", "end")

    def insert_index(self):
        return {"after": self._current + 1, "before": self._current,
                "start": 0, "end": self._count}[self.currentData()]


# ---------------------------------------------------------------- Insert blank page

class InsertBlankDialog(QDialog):
    def __init__(self, parent, current: int, page_count: int, current_size):
        super().__init__(parent)
        self.setWindowTitle("Insert Blank Page")
        self._current_size = current_size
        cw, ch = current_size

        self.position = PositionCombo(current, page_count)
        self.paper = QComboBox()
        self.paper.addItem(f"Same as current page ({cw / PT_PER_MM:.0f} × {ch / PT_PER_MM:.0f} mm)", "same")
        self.paper.addItem("A4 (210 × 297 mm)", "A4")
        self.paper.addItem("Letter (216 × 279 mm)", "Letter")
        self.orientation = QComboBox()
        self.orientation.addItem("Portrait", "portrait")
        self.orientation.addItem("Landscape", "landscape")
        self.orientation.setEnabled(False)
        self.paper.currentIndexChanged.connect(
            lambda: self.orientation.setEnabled(self.paper.currentData() != "same"))
        self.count = QSpinBox()
        self.count.setRange(1, 100)

        form = QFormLayout()
        form.addRow("Position:", self.position)
        form.addRow("Page size:", self.paper)
        form.addRow("Orientation:", self.orientation)
        form.addRow("Count:", self.count)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Insert")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def result_values(self):
        """Return (position, width, height, count)."""
        if self.paper.currentData() == "same":
            w, h = self._current_size
        else:
            w, h = PAPER_SIZES[self.paper.currentData()]
            if self.orientation.currentData() == "landscape":
                w, h = h, w
        return self.position.insert_index(), w, h, self.count.value()


# ---------------------------------------------------------------- Insert from file

class LinkDialog(QDialog):
    """Choose where a link points: a web address (or e-mail) or a page in this document."""

    def __init__(self, parent, page_count: int, current: int, link=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Link" if link else "Add Link")
        self.setMinimumWidth(420)
        self.web = QRadioButton("Web address:")
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://example.com  or  name@example.com")
        self.goto = QRadioButton("Page in this document:")
        self.page = QSpinBox()
        self.page.setRange(1, max(1, page_count))
        self.page.setValue(current + 1)
        self.page.setSuffix(f" / {page_count}")

        if link and link.get("kind") == "goto":
            self.goto.setChecked(True)
            self.page.setValue(link["page"] + 1)
        else:
            self.web.setChecked(True)
            if link and link.get("kind") == "uri":
                self.url.setText(link["uri"])

        def sync():
            self.url.setEnabled(self.web.isChecked())
            self.page.setEnabled(self.goto.isChecked())
            self._ok.setEnabled(self.goto.isChecked() or bool(self.url.text().strip()))

        grid = QFormLayout()
        grid.addRow(self.web, self.url)
        grid.addRow(self.goto, self.page)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        self._ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(grid)
        layout.addWidget(buttons)
        self.web.toggled.connect(sync)
        self.url.textChanged.connect(sync)
        self.url.textChanged.connect(lambda: self.web.setChecked(True) if self.url.hasFocus() else None)
        sync()
        (self.url if self.web.isChecked() else self.page).setFocus()

    @staticmethod
    def normalize_url(text: str) -> str:
        """Add a scheme when the user typed a bare address ("example.com", "a@b.com")."""
        text = text.strip()
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", text):
            return text
        if re.match(r"^[^@\s/]+@[^@\s/]+\.[^@\s/]+$", text):
            return "mailto:" + text
        return "https://" + text

    def target(self):
        """{"uri": str} or {"page": int (0-based)}."""
        if self.goto.isChecked():
            return {"page": self.page.value() - 1}
        return {"uri": self.normalize_url(self.url.text())}


class InsertFileDialog(QDialog):
    def __init__(self, parent, filename: str, src_count: int, current: int, page_count: int):
        super().__init__(parent)
        self.setWindowTitle("Insert Pages from File")
        self._src_count = src_count
        self._pages = None

        info = QLabel(f"File: {filename} ({src_count} pages)")
        self.all_pages = QRadioButton("All pages")
        self.some_pages = QRadioButton("Specific pages:")
        self.all_pages.setChecked(True)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText(f"e.g. 1-3, 5, 8-{src_count}")
        self.range_edit.setEnabled(False)
        self.some_pages.toggled.connect(self.range_edit.setEnabled)
        self.range_edit.textEdited.connect(lambda: self.some_pages.setChecked(True))
        group = QButtonGroup(self)
        group.addButton(self.all_pages)
        group.addButton(self.some_pages)

        row = QHBoxLayout()
        row.addWidget(self.some_pages)
        row.addWidget(self.range_edit, 1)
        self.position = PositionCombo(current, page_count)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Insert")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(info)
        layout.addWidget(self.all_pages)
        layout.addLayout(row)
        form = QFormLayout()
        form.addRow("Position:", self.position)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.resize(420, self.sizeHint().height())

    def accept(self):
        if self.some_pages.isChecked():
            try:
                self._pages = parse_page_ranges(self.range_edit.text(), self._src_count)
            except ValueError as e:
                QMessageBox.warning(self, "Invalid page numbers", str(e))
                return
        else:
            self._pages = None
        super().accept()

    def result_values(self):
        """Return (list of pages or None, insert position)."""
        return self._pages, self.position.insert_index()


# ---------------------------------------------------------------- Crop scope

class CropScopeDialog(QDialog):
    def __init__(self, parent, crop_page: int, selected, page_count: int,
                 page_size_pt, frac):
        super().__init__(parent)
        self.setWindowTitle("Apply Crop")
        self._crop_page, self._selected, self._count = crop_page, selected, page_count
        self._pw = page_size_pt[0] / PT_PER_MM
        self._ph = page_size_pt[1] / PT_PER_MM
        self._syncing = False

        layout = QVBoxLayout(self)

        # ---- Crop area as four margins (mm); width/height are computed automatically
        x0, y0, x1, y1 = frac
        self.sp_left = self._mm_spin(x0 * self._pw, self._pw)
        self.sp_top = self._mm_spin(y0 * self._ph, self._ph)
        self.sp_right = self._mm_spin((1 - x1) * self._pw, self._pw)
        self.sp_bottom = self._mm_spin((1 - y1) * self._ph, self._ph)
        self.lbl_w = QLabel()
        self.lbl_h = QLabel()
        range_box = QGroupBox("Crop area (mm)")
        rform = QFormLayout(range_box)
        rform.addRow("From left:", self.sp_left)
        rform.addRow("From top:", self.sp_top)
        rform.addRow("From right:", self.sp_right)
        rform.addRow("From bottom:", self.sp_bottom)
        rform.addRow("Width:", self.lbl_w)
        rform.addRow("Height:", self.lbl_h)
        for sp in (self.sp_left, self.sp_top, self.sp_right, self.sp_bottom):
            sp.valueChanged.connect(self._sync_limits)
        self._sync_limits()
        layout.addWidget(range_box)

        layout.addWidget(QLabel("Apply to:"))
        self.options = []
        self._add("this", f"Page {crop_page + 1} only", layout)
        if len(selected) > 1:
            self._add("selected", f"The {len(selected)} selected pages", layout)
        self._add("all", f"All pages ({page_count})", layout)
        if page_count > 1:
            self._add("odd", "All odd pages", layout)
            self._add("even", "All even pages", layout)
        self.options[0][1].setChecked(True)
        note = QLabel("Tip: the crop box is applied proportionally to other pages; it can be "
                      "undone at any time, or restored via \"Restore original page size\".")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")
        layout.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Crop")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _mm_spin(self, value, maximum, minimum=0.0):
        sp = QDoubleSpinBox()
        sp.setDecimals(1)
        sp.setSingleStep(1.0)
        sp.setSuffix(" mm")
        sp.setRange(minimum, maximum)
        sp.setValue(max(minimum, min(value, maximum)))
        return sp

    def _sync_limits(self):
        """Opposite margins may not overlap; recompute the resulting width/height."""
        if self._syncing:
            return
        self._syncing = True
        # each margin capped so at least 1 mm of page remains against the opposite one
        self.sp_left.setMaximum(max(0.0, self._pw - self.sp_right.value() - 1.0))
        self.sp_right.setMaximum(max(0.0, self._pw - self.sp_left.value() - 1.0))
        self.sp_top.setMaximum(max(0.0, self._ph - self.sp_bottom.value() - 1.0))
        self.sp_bottom.setMaximum(max(0.0, self._ph - self.sp_top.value() - 1.0))
        w = self._pw - self.sp_left.value() - self.sp_right.value()
        h = self._ph - self.sp_top.value() - self.sp_bottom.value()
        self.lbl_w.setText(f"{w:.1f} mm")
        self.lbl_h.setText(f"{h:.1f} mm")
        self._syncing = False

    def _add(self, key, text, layout):
        rb = QRadioButton(text)
        self.options.append((key, rb))
        layout.addWidget(rb)

    def frac(self):
        """Convert the four margins back to (x0, y0, x1, y1) fractional coordinates."""
        x0 = self.sp_left.value() / self._pw
        y0 = self.sp_top.value() / self._ph
        x1 = 1.0 - self.sp_right.value() / self._pw
        y1 = 1.0 - self.sp_bottom.value() / self._ph
        x1 = min(1.0, max(x0 + 1e-4, x1))
        y1 = min(1.0, max(y0 + 1e-4, y1))
        return x0, y0, x1, y1

    def pages(self):
        key = next(k for k, rb in self.options if rb.isChecked())
        n = self._count
        return {
            "this": [self._crop_page],
            "selected": self._selected,
            "all": list(range(n)),
            "odd": list(range(0, n, 2)),
            "even": list(range(1, n, 2)),
        }[key]


# ---------------------------------------------------------------- Page range picker

class PageRangeDialog(QDialog):
    """Choose all pages or a specific range. pages() returns a 0-based list, or None = all."""

    def __init__(self, parent, page_count: int, title="Select Pages", ok_text="OK"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self._count = page_count
        self._pages = None

        self.all_pages = QRadioButton(f"All pages ({page_count})")
        self.some_pages = QRadioButton("Pages:")
        self.all_pages.setChecked(True)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText(f"e.g. 1-3, 5, 8-{page_count}")
        self.range_edit.setEnabled(False)
        self.some_pages.toggled.connect(self.range_edit.setEnabled)
        self.range_edit.textEdited.connect(lambda: self.some_pages.setChecked(True))
        group = QButtonGroup(self)
        group.addButton(self.all_pages)
        group.addButton(self.some_pages)

        row = QHBoxLayout()
        row.addWidget(self.some_pages)
        row.addWidget(self.range_edit, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.all_pages)
        layout.addLayout(row)
        layout.addWidget(buttons)
        self.resize(360, self.sizeHint().height())

    def accept(self):
        if self.some_pages.isChecked():
            try:
                self._pages = parse_page_ranges(self.range_edit.text(), self._count)
            except ValueError as e:
                QMessageBox.warning(self, "Invalid page numbers", str(e))
                return
        else:
            self._pages = None
        super().accept()

    def pages(self):
        """0-based page list, or None for all pages."""
        return self._pages


# ---------------------------------------------------------------- Scanned export

class ScanDialog(QDialog):
    """Choose page range, color mode and intensity for the scanned-look export."""

    def __init__(self, parent, page_count: int):
        super().__init__(parent)
        self.setWindowTitle("Export as Scanned PDF")
        self._count = page_count
        self._pages = None

        self.all_pages = QRadioButton(f"All pages ({page_count})")
        self.some_pages = QRadioButton("Pages:")
        self.all_pages.setChecked(True)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText(f"e.g. 1-3, 5, 8-{page_count}")
        self.range_edit.setEnabled(False)
        self.some_pages.toggled.connect(self.range_edit.setEnabled)
        self.range_edit.textEdited.connect(lambda: self.some_pages.setChecked(True))
        group = QButtonGroup(self)
        group.addButton(self.all_pages)
        group.addButton(self.some_pages)
        prow = QHBoxLayout()
        prow.addWidget(self.some_pages)
        prow.addWidget(self.range_edit, 1)

        self.mode = QComboBox()
        self.mode.addItem("Color", "color")
        self.mode.addItem("Grayscale", "gray")
        self.mode.addItem("Black & white", "bw")
        self.strength = QComboBox()
        self.strength.addItem("Light", "light")
        self.strength.addItem("Medium", "medium")
        self.strength.addItem("Strong", "strong")
        self.strength.setCurrentIndex(1)

        form = QFormLayout()
        form.addRow("Mode:", self.mode)
        form.addRow("Intensity:", self.strength)

        self.chk_deskew = QCheckBox("Auto-straighten (deskew tilted pages)")
        self.chk_deskew.setChecked(True)
        self.chk_autocrop = QCheckBox("Auto-crop (trim the page from its background)")
        self.chk_autocrop.setChecked(True)

        note = QLabel("Each page becomes an image (like a real scan), so text in the "
                      "output is no longer selectable.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose file…")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.all_pages)
        layout.addLayout(prow)
        layout.addLayout(form)
        layout.addWidget(self.chk_deskew)
        layout.addWidget(self.chk_autocrop)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.resize(380, self.sizeHint().height())

    def accept(self):
        if self.some_pages.isChecked():
            try:
                self._pages = parse_page_ranges(self.range_edit.text(), self._count)
            except ValueError as e:
                QMessageBox.warning(self, "Invalid page numbers", str(e))
                return
        else:
            self._pages = list(range(self._count))
        super().accept()

    def pages(self):
        return self._pages

    def mode_value(self):
        return self.mode.currentData()

    def intensity(self):
        return self.strength.currentData()

    def deskew(self):
        return self.chk_deskew.isChecked()

    def autocrop(self):
        return self.chk_autocrop.isChecked()


class OcrDialog(QDialog):
    """Choose the page range and language for 'Make searchable (OCR)'."""

    def __init__(self, parent, page_count: int, languages):
        super().__init__(parent)
        from resources import LANGUAGE_NAMES
        self.setWindowTitle("Make Searchable (OCR)")
        self._count = page_count
        self._pages = None

        self.all_pages = QRadioButton(f"All pages ({page_count})")
        self.some_pages = QRadioButton("Pages:")
        self.all_pages.setChecked(True)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText(f"e.g. 1-3, 5, 8-{page_count}")
        self.range_edit.setEnabled(False)
        self.some_pages.toggled.connect(self.range_edit.setEnabled)
        self.range_edit.textEdited.connect(lambda: self.some_pages.setChecked(True))
        group = QButtonGroup(self)
        group.addButton(self.all_pages)
        group.addButton(self.some_pages)
        prow = QHBoxLayout()
        prow.addWidget(self.some_pages)
        prow.addWidget(self.range_edit, 1)

        self.lang = QComboBox()
        for code in languages:
            self.lang.addItem(LANGUAGE_NAMES.get(code, code), code)
        # Mixed documents: offer the combination when both are available
        if "eng" in languages and "chi_sim" in languages:
            self.lang.addItem("English + Chinese (Simplified)", "eng+chi_sim")
        if "eng" in languages:
            self.lang.setCurrentIndex(self.lang.findData("eng"))
        form = QFormLayout()
        form.addRow("Language:", self.lang)

        note = QLabel("Saves a new PDF; the open file is not changed. Pages that already "
                      "contain text are kept as they are; image-only (scanned) pages get an "
                      "invisible text layer so they can be searched and copied. OCR takes a "
                      "few seconds per page and may misread some words.")
        note.setWordWrap(True)
        note.setStyleSheet("color: gray;")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Choose file…")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.all_pages)
        layout.addLayout(prow)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.resize(400, self.sizeHint().height())

    def accept(self):
        if self.some_pages.isChecked():
            try:
                self._pages = parse_page_ranges(self.range_edit.text(), self._count)
            except ValueError as e:
                QMessageBox.warning(self, "Invalid page numbers", str(e))
                return
        else:
            self._pages = list(range(self._count))
        super().accept()

    def pages(self):
        return self._pages

    def language(self):
        return self.lang.currentData()


# ---------------------------------------------------------------- Print

class _PrintPreview(QWidget):
    """Previews one printed sheet (supports N-up: several source pages per sheet)."""

    def __init__(self, dialog):
        super().__init__()
        self.dlg = dialog
        self.setMinimumSize(360, 460)
        self._cache = {}        # (page, cell_w, cell_h) -> QImage

    def clear_cache(self):
        self._cache.clear()
        self.update()

    def _image(self, page, cell_w, cell_h):
        key = (page, cell_w, cell_h)
        if key in self._cache:
            return self._cache[key]
        try:
            w_pt, h_pt = self.dlg.doc.sizes[page]
            scale = min(cell_w / w_pt, cell_h / h_pt)
            img = self.dlg.doc.render(page, scale, apply_bg=False)
            if self.dlg.grayscale():
                img = img.convertToFormat(QImage.Format.Format_Grayscale8)
        except Exception:
            img = None
        self._cache[key] = img
        return img

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#d9d9d9"))
        sheet = self.dlg.current_sheet()        # list of page indices on this sheet
        if not sheet:
            return
        nup = self.dlg.nup()
        pw_pt, ph_pt = self.dlg.paper_size_pt()  # paper size in points
        margin = 14
        box_w = max(10, self.width() - 2 * margin)
        box_h = max(10, self.height() - 2 * margin)
        ppx = min(box_w / pw_pt, box_h / ph_pt)  # preview pixels per paper point
        sw, sh = pw_pt * ppx, ph_pt * ppx
        sx = (self.width() - sw) / 2
        sy = (self.height() - sh) / 2
        p.fillRect(QRectF(sx, sy, sw, sh), Qt.GlobalColor.white)
        p.setPen(QColor(0, 0, 0, 90))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(sx, sy, sw, sh))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        if nup == 1:
            page = sheet[0]
            try:
                w_pt, h_pt = self.dlg.doc.sizes[page]
            except Exception:
                return
            mode = self.dlg.scale_mode()
            if mode == "actual":
                f = 1.0
            elif mode == "custom":
                f = self.dlg.custom_scale() / 100.0
            else:   # fit into the paper
                f = min(pw_pt / w_pt, ph_pt / h_pt)
            dw = w_pt * f * ppx
            dh = h_pt * f * ppx
            img = self._image(page, max(10, dw), max(10, dh))
            if img is None or img.isNull():
                return
            x = sx + (sw - dw) / 2
            y = sy + (sh - dh) / 2
            p.save()
            p.setClipRect(QRectF(sx, sy, sw, sh))   # clip overflow, like real printing
            p.drawImage(QRectF(x, y, dw, dh), img)
            p.restore()
            return

        # N-up: divide the paper into a grid, fit each page into its cell
        cols, rows = self.dlg.nup_grid()
        pad = 3
        cw, ch = sw / cols, sh / rows
        for k, page in enumerate(sheet):
            r, c = divmod(k, cols)
            cell_x = sx + c * cw + pad
            cell_y = sy + r * ch + pad
            cell_w = cw - 2 * pad
            cell_h = ch - 2 * pad
            img = self._image(page, cell_w, cell_h)
            if img is None or img.isNull():
                continue
            iw, ih = img.width(), img.height()
            f = min(cell_w / iw, cell_h / ih)
            dw, dh = iw * f, ih * f
            x = cell_x + (cell_w - dw) / 2
            y = cell_y + (cell_h - dh) / 2
            p.drawImage(QRectF(x, y, dw, dh), img)


class PrintDialog(QDialog):
    """A custom print dialog with an embedded preview (printer, copies, page range,
    scale, orientation, grayscale)."""

    def __init__(self, parent, document, current_page=0):
        super().__init__(parent)
        from PySide6.QtPrintSupport import QPrinterInfo
        self.setWindowTitle("Print")
        self.doc = document
        self._count = document.page_count
        self._current = current_page
        self.preview_index = min(current_page, self._count - 1) if self._count else None
        self._pages = None

        # ---- printer
        self._printers = QPrinterInfo.availablePrinters()
        self.printer_combo = QComboBox()
        default = QPrinterInfo.defaultPrinter()
        default_idx = 0
        for i, pi in enumerate(self._printers):
            self.printer_combo.addItem(pi.printerName(), i)
            if default and pi.printerName() == default.printerName():
                default_idx = i
        if self._printers:
            self.printer_combo.setCurrentIndex(default_idx)

        # A QPrinter we own, so "Page Setup…" (paper size / margins) has something to edit
        from PySide6.QtPrintSupport import QPrinter
        if self._printers:
            self._printer = QPrinter(self._printers[default_idx], QPrinter.PrinterMode.HighResolution)
        else:
            self._printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        self.printer_combo.currentIndexChanged.connect(self._on_printer_changed)

        self.copies = QSpinBox()
        self.copies.setRange(1, 999)

        # ---- pages to print
        self.r_all = QRadioButton(f"All ({self._count})")
        self.r_current = QRadioButton(f"Current page ({current_page + 1})")
        self.r_pages = QRadioButton("Pages:")
        self.r_all.setChecked(True)
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText(f"e.g. 1-3, 5, 8-{self._count}")
        self.range_edit.setEnabled(False)
        self.r_pages.toggled.connect(self.range_edit.setEnabled)
        self.range_edit.textEdited.connect(lambda: self.r_pages.setChecked(True))
        g1 = QButtonGroup(self)
        for b in (self.r_all, self.r_current, self.r_pages):
            g1.addButton(b)
        prow = QHBoxLayout()
        prow.addWidget(self.r_pages)
        prow.addWidget(self.range_edit, 1)

        # subset (all / odd / even) + reverse order
        self.subset = QComboBox()
        self.subset.addItem("All pages in range", "all")
        self.subset.addItem("Odd pages only", "odd")
        self.subset.addItem("Even pages only", "even")
        self.subset.currentIndexChanged.connect(self._refresh_preview)
        self.chk_reverse = QCheckBox("Reverse (print last page first)")
        self.chk_reverse.toggled.connect(self._refresh_preview)
        for b in (self.r_all, self.r_current):
            b.toggled.connect(self._refresh_preview)
        self.range_edit.textChanged.connect(self._refresh_preview)

        # ---- layout: pages per sheet (N-up) + page setup
        self.nup_combo = QComboBox()
        for n in (1, 2, 4, 6, 9):
            self.nup_combo.addItem(str(n), n)
        self.nup_combo.currentIndexChanged.connect(self._refresh_preview)
        self.btn_pagesetup = QPushButton("Page Setup…")
        self.btn_pagesetup.clicked.connect(self._page_setup)

        # ---- scaling
        self.s_fit = QRadioButton("Fit to page")
        self.s_actual = QRadioButton("Actual size")
        self.s_custom = QRadioButton("Custom scale:")
        self.s_fit.setChecked(True)
        self.custom_pct = QSpinBox()
        self.custom_pct.setRange(10, 400)
        self.custom_pct.setValue(100)
        self.custom_pct.setSuffix(" %")
        self.custom_pct.setEnabled(False)
        self.s_custom.toggled.connect(self.custom_pct.setEnabled)
        g2 = QButtonGroup(self)
        for b in (self.s_fit, self.s_actual, self.s_custom):
            g2.addButton(b)
            b.toggled.connect(self._refresh_preview)
        self.custom_pct.valueChanged.connect(self._refresh_preview)
        srow = QHBoxLayout()
        srow.addWidget(self.s_custom)
        srow.addWidget(self.custom_pct)
        srow.addStretch(1)

        # ---- orientation + grayscale
        self.o_auto = QRadioButton("Auto")
        self.o_portrait = QRadioButton("Portrait")
        self.o_landscape = QRadioButton("Landscape")
        self.o_auto.setChecked(True)
        g3 = QButtonGroup(self)
        orow = QHBoxLayout()
        for b in (self.o_auto, self.o_portrait, self.o_landscape):
            g3.addButton(b)
            orow.addWidget(b)
            b.toggled.connect(self._refresh_preview)
        orow.addStretch(1)
        self.chk_gray = QCheckBox("Print in grayscale")
        self.chk_gray.toggled.connect(self._refresh_preview)

        # ---- left column
        left = QVBoxLayout()
        pf = QFormLayout()
        pf.addRow("Printer:", self.printer_combo)
        pf.addRow("Copies:", self.copies)
        left.addLayout(pf)

        box_pages = QGroupBox("Pages to print")
        bl = QVBoxLayout(box_pages)
        bl.addWidget(self.r_all)
        bl.addWidget(self.r_current)
        bl.addLayout(prow)
        bl.addWidget(self.subset)
        bl.addWidget(self.chk_reverse)
        left.addWidget(box_pages)

        box_scale = QGroupBox("Page sizing")
        sl = QVBoxLayout(box_scale)
        sl.addWidget(self.s_fit)
        sl.addWidget(self.s_actual)
        sl.addLayout(srow)
        nup_row = QHBoxLayout()
        nup_row.addWidget(QLabel("Pages per sheet:"))
        nup_row.addWidget(self.nup_combo)
        nup_row.addStretch(1)
        nup_row.addWidget(self.btn_pagesetup)
        sl.addLayout(nup_row)
        left.addWidget(box_scale)

        box_or = QGroupBox("Orientation")
        ol = QVBoxLayout(box_or)
        ol.addLayout(orow)
        ol.addWidget(self.chk_gray)
        left.addWidget(box_or)
        left.addStretch(1)

        # ---- right column (preview)
        self.preview = _PrintPreview(self)
        self.lbl_page = QLabel()
        btn_prev = QPushButton("<")
        btn_next = QPushButton(">")
        btn_prev.setFixedWidth(40)
        btn_next.setFixedWidth(40)
        btn_prev.clicked.connect(lambda: self._nav(-1))
        btn_next.clicked.connect(lambda: self._nav(1))
        nav = QHBoxLayout()
        nav.addWidget(btn_prev)
        nav.addStretch(1)
        nav.addWidget(self.lbl_page)
        nav.addStretch(1)
        nav.addWidget(btn_next)
        right = QVBoxLayout()
        right.addWidget(self.preview, 1)
        right.addLayout(nav)

        # ---- buttons
        self._save_pdf = False
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Print")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        self.btn_savepdf = buttons.addButton("Save as PDF (vector)…",
                                             QDialogButtonBox.ButtonRole.ActionRole)
        self.btn_savepdf.setToolTip("Export a vector PDF with these layout settings "
                                    "(text stays selectable)")
        self.btn_savepdf.clicked.connect(self._on_save_pdf)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        if not self._printers:
            buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

        top = QHBoxLayout()
        lw = QWidget()
        lw.setLayout(left)
        lw.setFixedWidth(300)
        top.addWidget(lw)
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        top.addWidget(line)
        top.addLayout(right, 1)

        layout = QVBoxLayout(self)
        layout.addLayout(top, 1)
        layout.addWidget(buttons)
        self.resize(840, 580)
        self.preview_index = 0        # now a SHEET index
        self._refresh_preview()

    # ---- printer / page setup
    def _on_printer_changed(self):
        from PySide6.QtPrintSupport import QPrinter
        info = self.printer_info()
        if info is not None:
            self._printer = QPrinter(info, QPrinter.PrinterMode.HighResolution)
        self._refresh_preview()

    def _page_setup(self):
        from PySide6.QtPrintSupport import QPageSetupDialog
        QPageSetupDialog(self._printer, self).exec()
        self._refresh_preview()

    # ---- page math
    def _base_pages(self):
        """Pages chosen by the radios, in natural order (lenient: [] on a bad range)."""
        if self.r_pages.isChecked():
            try:
                return parse_page_ranges(self.range_edit.text(), self._count)
            except ValueError:
                return []
        if self.r_current.isChecked():
            return [self._current]
        return list(range(self._count))

    def effective_pages(self):
        """Final ordered page list: base -> odd/even subset -> reverse."""
        pages = self._base_pages()
        sub = self.subset.currentData()
        if sub == "odd":
            pages = [p for p in pages if (p + 1) % 2 == 1]
        elif sub == "even":
            pages = [p for p in pages if (p + 1) % 2 == 0]
        if self.chk_reverse.isChecked():
            pages = list(reversed(pages))
        return pages

    def nup(self):
        return self.nup_combo.currentData()

    def nup_grid(self):
        return {1: (1, 1), 2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[self.nup()]

    def sheets(self):
        pages = self.effective_pages()
        n = self.nup()
        return [pages[i:i + n] for i in range(0, len(pages), n)] or []

    def current_sheet(self):
        s = self.sheets()
        if not s:
            return []
        self.preview_index = max(0, min(len(s) - 1, self.preview_index))
        return s[self.preview_index]

    def paper_size_pt(self):
        """Paper size (w, h) in points from the (Page-Setup-configured) printer, oriented
        per the Orientation choice. Falls back to the current page size / A4."""
        from PySide6.QtGui import QPageLayout
        try:
            r = self._printer.pageLayout().fullRect(QPageLayout.Unit.Point)
            pw, ph = r.width(), r.height()
        except Exception:
            pw, ph = 595.0, 842.0
        w, h = min(pw, ph), max(pw, ph)          # portrait base
        o = self.orientation()
        if o == "landscape":
            return (h, w)
        if o == "portrait":
            return (w, h)
        if self.nup() > 1:                        # auto + N-up -> portrait
            return (w, h)
        sheet = self.sheets()                     # auto + single -> follow page
        page = sheet[self.preview_index][0] if sheet else 0
        try:
            pw2, ph2 = self.doc.sizes[page]
            return (h, w) if pw2 > ph2 else (w, h)
        except Exception:
            return (w, h)

    def sheet_aspect(self):
        return self.paper_size_pt()

    # ---- preview navigation
    def _nav(self, delta):
        total = len(self.sheets())
        if total == 0:
            return
        self.preview_index = max(0, min(total - 1, self.preview_index + delta))
        self._update_page_label()
        self.preview.update()

    def _update_page_label(self):
        total = len(self.sheets())
        if total == 0:
            self.lbl_page.setText("No pages")
        else:
            self.preview_index = max(0, min(total - 1, self.preview_index))
            self.lbl_page.setText(f"Sheet {self.preview_index + 1} of {total}")

    def _refresh_preview(self):
        self.preview.clear_cache()
        self._update_page_label()

    # ---- results
    def printer(self):
        """The configured QPrinter (reflects Page Setup paper size / margins)."""
        return self._printer

    def printer_info(self):
        i = self.printer_combo.currentData()
        return self._printers[i] if self._printers and i is not None else None

    def copy_count(self):
        return self.copies.value()

    def grayscale(self):
        return self.chk_gray.isChecked()

    def scale_mode(self):
        if self.s_actual.isChecked():
            return "actual"
        if self.s_custom.isChecked():
            return "custom"
        return "fit"

    def custom_scale(self):
        return self.custom_pct.value()

    def orientation(self):
        if self.o_portrait.isChecked():
            return "portrait"
        if self.o_landscape.isChecked():
            return "landscape"
        return "auto"

    def pages(self):
        return self._pages

    def save_as_pdf(self):
        """True when the user chose 'Save as PDF (vector)' instead of printing."""
        return self._save_pdf

    def _on_save_pdf(self):
        self._save_pdf = True
        self.accept()

    def accept(self):
        if self.r_pages.isChecked():
            try:
                parse_page_ranges(self.range_edit.text(), self._count)
            except ValueError as e:
                QMessageBox.warning(self, "Invalid page numbers", str(e))
                return
        self._pages = self.effective_pages()
        if not self._pages:
            QMessageBox.information(self, "Print", "No pages match the current selection.")
            return
        super().accept()


# ---------------------------------------------------------------- Merge PDFs

PDF_FILTER = "PDF files (*.pdf);;All files (*)"


class MergeDialog(QDialog):
    """Pick and order several PDF files to merge into one."""

    def __init__(self, parent, paths=None):
        super().__init__(parent)
        self.setWindowTitle("Merge PDFs")
        self._last_dir = os.path.dirname(paths[0]) if paths else ""

        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.list.setDefaultDropAction(Qt.DropAction.MoveAction)
        hint = QLabel("Files are merged from top to bottom. Drag to reorder.")
        hint.setStyleSheet("color: gray;")

        btn_add = QPushButton("Add PDFs…")
        btn_remove = QPushButton("Remove")
        btn_up = QPushButton("Move up")
        btn_down = QPushButton("Move down")
        btn_sort = QPushButton("Sort by name")
        btn_add.clicked.connect(self._choose_files)
        btn_remove.clicked.connect(self._remove_selected)
        btn_up.clicked.connect(lambda: self._move(-1))
        btn_down.clicked.connect(lambda: self._move(1))
        btn_sort.clicked.connect(self._sort_by_name)
        side = QVBoxLayout()
        for b in (btn_add, btn_remove, btn_up, btn_down, btn_sort):
            side.addWidget(b)
        side.addStretch(1)

        top = QHBoxLayout()
        top.addWidget(self.list, 1)
        top.addLayout(side)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Merge")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top, 1)
        layout.addWidget(hint)
        layout.addWidget(buttons)
        self.resize(460, 420)

        if paths:
            self.add_files(paths)

    def add_files(self, paths):
        for p in paths:
            item = QListWidgetItem(os.path.basename(p))
            item.setData(Qt.ItemDataRole.UserRole, p)
            item.setToolTip(p)
            self.list.addItem(item)
        if paths:
            self._last_dir = os.path.dirname(paths[-1])

    def _choose_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose PDF files", self._last_dir, PDF_FILTER)
        self.add_files(paths)

    def _remove_selected(self):
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def _move(self, delta):
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        if not rows:
            return
        if delta < 0 and rows[0] == 0 or delta > 0 and rows[-1] == self.list.count() - 1:
            return
        items = []
        for r in (rows if delta < 0 else reversed(rows)):
            item = self.list.takeItem(r)
            self.list.insertItem(r + delta, item)
            items.append(item)
        for item in items:
            item.setSelected(True)

    def _sort_by_name(self):
        paths = sorted(self.paths(), key=_natural_key)
        self.list.clear()
        self.add_files(paths)

    def paths(self):
        return [self.list.item(r).data(Qt.ItemDataRole.UserRole) for r in range(self.list.count())]

    def accept(self):
        if len(self.paths()) < 2:
            QMessageBox.information(self, self.windowTitle(), "Please add at least two PDF files.")
            return
        super().accept()


# ---------------------------------------------------------------- Images to PDF

def _natural_key(path):
    name = os.path.basename(path).lower()
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def _image_icon(path, size=64):
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    s = reader.size()
    if s.isValid() and s.width() > 0 and s.height() > 0:
        # Decode directly at the reduced size, so even large photos are fast
        s.scale(size * 2, size * 2, Qt.AspectRatioMode.KeepAspectRatio)
        reader.setScaledSize(s)
    img = reader.read()
    return QIcon(QPixmap.fromImage(img)) if not img.isNull() else QIcon()


class _ImageList(QListWidget):
    """Image list: reorder by dragging within it, or drag in image files from outside."""

    def __init__(self, add_callback, parent=None):
        super().__init__(parent)
        self._add = add_callback
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setIconSize(QSize(64, 64))
        self.setAcceptDrops(True)

    def _external_images(self, event):
        if event.source() is self or not event.mimeData().hasUrls():
            return []
        return [u.toLocalFile() for u in event.mimeData().urls()
                if os.path.splitext(u.toLocalFile())[1].lower() in IMAGE_EXTS]

    def dragEnterEvent(self, event):
        if self._external_images(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._external_images(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        files = self._external_images(event)
        if files:
            event.acceptProposedAction()
            self._add(files)
        else:
            super().dropEvent(event)


class ImagesDialog(QDialog):
    """mode="new": create a new PDF; mode="insert": insert into the current document."""

    def __init__(self, parent, mode="new", paths=None, current=0, page_count=0):
        super().__init__(parent)
        self.mode = mode
        self.setWindowTitle("Images to PDF" if mode == "new" else "Insert Images")
        self._last_dir = os.path.dirname(paths[0]) if paths else ""

        self.list = _ImageList(self.add_images)
        hint = QLabel("Drag images in the list to reorder, or drop image files here.")
        hint.setStyleSheet("color: gray;")

        btn_add = QPushButton("Add images…")
        btn_remove = QPushButton("Remove")
        btn_up = QPushButton("Move up")
        btn_down = QPushButton("Move down")
        btn_sort = QPushButton("Sort by name")
        btn_add.clicked.connect(self._choose_images)
        btn_remove.clicked.connect(self._remove_selected)
        btn_up.clicked.connect(lambda: self._move(-1))
        btn_down.clicked.connect(lambda: self._move(1))
        btn_sort.clicked.connect(self._sort_by_name)
        side = QVBoxLayout()
        for b in (btn_add, btn_remove, btn_up, btn_down, btn_sort):
            side.addWidget(b)
        side.addStretch(1)

        top = QHBoxLayout()
        top.addWidget(self.list, 1)
        top.addLayout(side)

        self.paper = QComboBox()
        self.paper.addItem("Same as image aspect ratio", "fit")
        self.paper.addItem("A4", "A4")
        self.paper.addItem("Letter", "Letter")
        self.orientation = QComboBox()
        self.orientation.addItem("Auto (from image orientation)", "auto")
        self.orientation.addItem("Portrait", "portrait")
        self.orientation.addItem("Landscape", "landscape")
        self.paper.currentIndexChanged.connect(
            lambda: self.orientation.setEnabled(self.paper.currentData() != "fit"))
        self.margin = QComboBox()
        self.margin.addItem("None", 0.0)
        self.margin.addItem("Narrow (10 mm)", 10.0)
        self.margin.addItem("Standard (20 mm)", 20.0)

        box = QGroupBox("Page settings")
        form = QFormLayout(box)
        form.addRow("Page size:", self.paper)
        form.addRow("Orientation:", self.orientation)
        form.addRow("Margin:", self.margin)
        self.position = None
        if mode == "insert":
            self.position = PositionCombo(current, page_count)
            form.addRow("Position:", self.position)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            "Create PDF" if mode == "new" else "Insert")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancel")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(top, 1)
        layout.addWidget(hint)
        layout.addWidget(box)
        layout.addWidget(buttons)
        self.resize(560, 560)

        if paths:
            self.add_images(paths)

    # ---- List operations
    def add_images(self, paths):
        for p in paths:
            item = QListWidgetItem(_image_icon(p), os.path.basename(p))
            item.setData(Qt.ItemDataRole.UserRole, p)
            item.setToolTip(p)
            self.list.addItem(item)
        if paths:
            self._last_dir = os.path.dirname(paths[-1])

    def _choose_images(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose images", self._last_dir, IMAGE_FILTER)
        self.add_images(paths)

    def _remove_selected(self):
        for item in self.list.selectedItems():
            self.list.takeItem(self.list.row(item))

    def _move(self, delta):
        rows = sorted(self.list.row(i) for i in self.list.selectedItems())
        if not rows:
            return
        if delta < 0 and rows[0] == 0 or delta > 0 and rows[-1] == self.list.count() - 1:
            return
        items = []
        for r in (rows if delta < 0 else reversed(rows)):
            item = self.list.takeItem(r)
            self.list.insertItem(r + delta, item)
            items.append(item)
        for item in items:
            item.setSelected(True)

    def _sort_by_name(self):
        paths = sorted(self.paths(), key=_natural_key)
        self.list.clear()
        self.add_images(paths)

    # ---- Results
    def paths(self):
        return [self.list.item(r).data(Qt.ItemDataRole.UserRole) for r in range(self.list.count())]

    def options(self):
        return ImageOptions(paper=self.paper.currentData(),
                            orientation=self.orientation.currentData(),
                            margin_mm=self.margin.currentData())

    def insert_index(self):
        return self.position.insert_index() if self.position else 0

    def accept(self):
        if not self.paths():
            QMessageBox.information(self, self.windowTitle(), "Please add at least one image first.")
            return
        super().accept()
