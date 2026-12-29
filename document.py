"""
PDF document model.

All reading and modifying of the PDF happens here; the UI code only touches the
document through this module.

Undo/redo uses a "snapshot" approach: before each change the whole document is
serialized and kept. This is simple and reliable - any operation can be undone;
the cost is extra memory for large files, so the number of undo steps is capped.
"""
from __future__ import annotations

import itertools
import os
import tempfile
import unicodedata
from dataclasses import dataclass

from PySide6.QtCore import Qt, QBuffer, QIODevice, QObject, QRect, Signal
from PySide6.QtGui import (QBrush, QColor, QImage, QImageIOHandler, QImageReader,
                           QPainter)

# PyMuPDF is large, so import it lazily only when actually needed to speed up startup
_pymupdf = None


def mupdf():
    global _pymupdf
    if _pymupdf is None:
        import pymupdf
        _pymupdf = pymupdf
    return _pymupdf


PDF_EXTS = {".pdf"}
CONVERTIBLE_EXTS = {".xps", ".oxps", ".epub", ".mobi", ".fb2", ".cbz", ".svg", ".txt"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}

PT_PER_MM = 72 / 25.4
PAPER_SIZES = {"A4": (595.28, 841.89), "Letter": (612.0, 792.0)}


def _cjk_language(text: str):
    """Language tag for CJK text, used so MuPDF picks the right fallback font when it draws
    a form field: Korean / Japanese / Chinese (Simplified), or None for other scripts."""
    if any("가" <= c <= "힯" or "ᄀ" <= c <= "ᇿ" for c in text):
        return "ko"
    if any("぀" <= c <= "ヿ" for c in text):
        return "ja"
    if any("一" <= c <= "鿿" or "㐀" <= c <= "䶿" or "　" <= c <= "〿"
           or "＀" <= c <= "￯" for c in text):
        return "zh-CN"
    return None


def _is_cjk(c: str) -> bool:
    """Chinese / Japanese / Korean character or full-width CJK punctuation."""
    o = ord(c)
    return (0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF
            or 0xFE30 <= o <= 0xFE4F or 0xFF00 <= o <= 0xFF60 or 0xFFE0 <= o <= 0xFFE6
            or 0x1100 <= o <= 0x11FF or 0x20000 <= o <= 0x2FA1F)


def _pdf_text(s: str) -> str:
    """Escape a string for a PDF content-stream literal (WinAnsi; unmappable -> '?')."""
    s = s.encode("cp1252", "replace").decode("cp1252")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def file_kind(path: str):
    """Return "pdf" / "convertible" / "image"; None for unsupported types."""
    ext = os.path.splitext(path)[1].lower()
    if ext in PDF_EXTS:
        return "pdf"
    if ext in CONVERTIBLE_EXTS:
        return "convertible"
    if ext in IMAGE_EXTS:
        return "image"
    return None


class OperationCancelled(Exception):
    """The user cancelled the operation (e.g. did not enter a password)."""


@dataclass
class ImageOptions:
    paper: str = "A4"            # "A4" / "Letter" / "fit" (page follows image aspect ratio)
    orientation: str = "auto"    # "auto" / "portrait" / "landscape"
    margin_mm: float = 0.0


# ---------------------------------------------------------------- Image handling

def _exif_rotation(reader: QImageReader):
    """
    Phone photos often store their orientation in EXIF, which MuPDF ignores when
    inserting an image. Return the rotate angle to pass to insert_image; return
    None for cases that cannot be expressed as a rotation (e.g. mirroring), in
    which case the caller falls back to a Qt-decoded image.
    """
    T = QImageIOHandler.Transformation
    mapping = {
        T.TransformationNone: 0,
        T.TransformationRotate90: 270,   # PyMuPDF's rotate is counter-clockwise
        T.TransformationRotate180: 180,
        T.TransformationRotate270: 90,
    }
    return mapping.get(reader.transformation())


def _decoded_image_bytes(path: str) -> bytes:
    """Decode the image with Qt (applying EXIF orientation) and re-encode as PNG/JPEG."""
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    img = reader.read()
    if img.isNull():
        raise ValueError(f"Cannot read image: {os.path.basename(path)}")
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    is_jpeg = os.path.splitext(path)[1].lower() in (".jpg", ".jpeg")
    img.save(buf, "JPEG" if is_jpeg else "PNG", 92 if is_jpeg else -1)
    return bytes(buf.data())


def _page_size_for_image(iw: float, ih: float, opts: ImageOptions):
    margin = opts.margin_mm * PT_PER_MM
    if opts.paper == "fit":
        scale = PAPER_SIZES["A4"][1] / max(iw, ih)   # long edge matches A4's long edge
        return iw * scale + 2 * margin, ih * scale + 2 * margin
    w, h = PAPER_SIZES[opts.paper]
    if opts.orientation == "auto":
        landscape = iw > ih
    else:
        landscape = opts.orientation == "landscape"
    return (h, w) if landscape else (w, h)


def _insert_image_page(doc, path: str, pno: int, opts: ImageOptions):
    """Insert a page at position pno containing an image. pno=-1 means append at the end."""
    pm = mupdf()
    reader = QImageReader(path)
    size = reader.size()
    if not size.isValid():
        raise ValueError(f"Cannot read image: {os.path.basename(path)}")
    rotate = _exif_rotation(reader)
    iw, ih = size.width(), size.height()
    if rotate in (90, 270) or rotate is None and reader.transformation() & \
            QImageIOHandler.Transformation.TransformationRotate90:
        iw, ih = ih, iw

    w, h = _page_size_for_image(iw, ih, opts)
    page = doc.new_page(pno=pno, width=w, height=h)
    m = opts.margin_mm * PT_PER_MM
    rect = pm.Rect(m, m, w - m, h - m)

    if rotate is not None:
        try:
            # Embed the original file data directly, without re-compression, for lossless quality
            page.insert_image(rect, filename=path, rotate=rotate, keep_proportion=True)
            return
        except Exception:
            pass  # Format MuPDF cannot handle (e.g. WebP); fall back to Qt decoding
    page.insert_image(rect, stream=_decoded_image_bytes(path), keep_proportion=True)


# ---------------------------------------------------------------- Document model

class PdfDocument(QObject):
    # Page content or structure changed; a True argument means a brand-new document
    changed = Signal(bool)
    # Only the rendering of some pages changed (e.g. annotation added), layout unchanged;
    # the argument is the list of page indices
    pages_rerendered = Signal(list)
    # File name, modified flag, or undo/redo state changed
    status_changed = Signal()

    MAX_UNDO = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.doc = None
        self.path = None          # Save path; None means new or converted from another format
        self.display_name = ""
        self.sizes = []           # Display size (width, height) per page in pt, after rotation/crop
        self._password = None
        self._undo = []           # [(snapshot, state_id, description)]
        self._redo = []
        self._state_id = 0
        self._saved_id = 0
        self._next_id = 1
        self._bg_tint = None       # QColor to multiply over the page (eye-comfort), or None
        self._bg_invert = False    # invert colors (night mode)
        self._search_cache = {}    # page -> normalized text index for CJK search

    def set_bg_mode(self, mode: str):
        """Reading background mode: 'normal', 'sepia', 'green', or 'dark' (inverted)."""
        self._bg_tint, self._bg_invert = None, False
        if mode == "sepia":
            self._bg_tint = QColor(243, 236, 214)
        elif mode == "green":
            self._bg_tint = QColor(215, 236, 212)
        elif mode == "dark":
            self._bg_invert = True

    # ------------------------------------------------------------ State queries
    @property
    def is_open(self):
        return self.doc is not None

    @property
    def page_count(self):
        return self.doc.page_count if self.doc else 0

    @property
    def is_modified(self):
        return self.doc is not None and self._state_id != self._saved_id

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    @property
    def undo_text(self):
        return self._undo[-1][2] if self._undo else ""

    @property
    def redo_text(self):
        return self._redo[-1][2] if self._redo else ""

    def render(self, index: int, scale: float, apply_bg: bool = True) -> QImage:
        """Render page `index` to an image; scale is pixels per pt.

        apply_bg=False renders the original colors (used for printing, which should
        ignore the eye-comfort / night-mode tint).
        """
        pm = mupdf()
        pix = self.doc[index].get_pixmap(matrix=pm.Matrix(scale, scale), alpha=False)
        samples = pix.samples
        img = QImage(samples, pix.width, pix.height, pix.stride, QImage.Format.Format_RGB888)
        img = img.copy()   # Copy so it outlives the `samples` buffer
        if not apply_bg:
            return img
        if self._bg_invert:
            img.invertPixels()                     # night mode: white bg -> black, text -> light
        elif self._bg_tint is not None:
            # Multiply the tint over the page: white bg -> tint color, dark text stays dark
            p = QPainter(img)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
            p.fillRect(img.rect(), self._bg_tint)
            p.end()
        return img

    # ------------------------------------------------------------ Open / new / save
    @staticmethod
    def open_source(path: str, ask_password=None):
        """Open a file and return a PyMuPDF document (non-PDF formats are converted first)."""
        pm = mupdf()
        kind = file_kind(path)
        if kind == "pdf":
            # Read into memory first so the file is not locked and can be saved back to
            with open(path, "rb") as f:
                doc = pm.open(stream=f.read(), filetype="pdf")
        elif kind in ("convertible", "image"):
            src = pm.open(path)
            doc = pm.open(stream=src.convert_to_pdf(), filetype="pdf")
            src.close()
        else:
            raise ValueError("Unsupported file type.")

        password = None
        if doc.needs_pass:
            retry = False
            while True:
                pw = ask_password(retry) if ask_password else None
                if pw is None:
                    raise OperationCancelled()
                if doc.authenticate(pw):
                    password = pw
                    break
                retry = True
        if doc.page_count == 0:
            raise ValueError("The file has no pages.")
        doc._editor_password = password
        return doc

    def open(self, path: str, ask_password=None):
        doc = self.open_source(path, ask_password)
        if file_kind(path) == "pdf":
            self._set_doc(doc, path, os.path.basename(path), modified=False)
        else:
            name = os.path.splitext(os.path.basename(path))[0] + ".pdf"
            self._set_doc(doc, None, name, modified=True)

    def new_from_pdfs(self, paths, ask_password=None):
        """Merge several PDF (or convertible) files into one new document, in order."""
        pm = mupdf()
        doc = pm.open()
        try:
            for p in paths:
                src = self.open_source(p, ask_password)
                try:
                    doc.insert_pdf(src)
                finally:
                    src.close()
        except Exception:
            doc.close()
            raise
        if doc.page_count == 0:
            doc.close()
            raise ValueError("No pages to merge.")
        doc._editor_password = None
        self._set_doc(doc, None, "merged.pdf", modified=True)

    def new_from_images(self, paths, opts: ImageOptions):
        pm = mupdf()
        doc = pm.open()
        for p in paths:
            _insert_image_page(doc, p, -1, opts)
        doc._editor_password = None
        name = os.path.splitext(os.path.basename(paths[0]))[0] + ".pdf"
        self._set_doc(doc, None, name, modified=True)

    def _set_doc(self, doc, path, name, modified):
        if self.doc is not None:
            self.doc.close()
        self.doc = doc
        self._password = getattr(doc, "_editor_password", None)
        self.path = path
        self.display_name = name
        self._undo.clear()
        self._redo.clear()
        self._state_id = 0
        self._next_id = 1
        self._saved_id = -1 if modified else 0
        self._notify(reset=True)

    def save(self, path: str | None = None):
        path = path or self.path
        if not path:
            raise ValueError("No save path specified.")
        folder = os.path.dirname(os.path.abspath(path))
        fd, tmp = tempfile.mkstemp(suffix=".pdf", dir=folder)
        os.close(fd)
        try:
            # Write to a temp file then replace, so a failure midway never corrupts the original
            self.doc.save(tmp, garbage=3, deflate=True)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        self.path = path
        self.display_name = os.path.basename(path)
        self._saved_id = self._state_id
        self.status_changed.emit()

    def extract_pages(self, indices, path: str):
        pm = mupdf()
        out = pm.open()
        for i in indices:
            out.insert_pdf(self.doc, from_page=i, to_page=i)
        out.save(path, garbage=3, deflate=True)
        out.close()

    # ------------------------------------------------------------ Undo / redo
    def _snapshot(self) -> bytes:
        return self.doc.tobytes()

    def _restore(self, data: bytes):
        pm = mupdf()
        doc = pm.open(stream=data, filetype="pdf")
        if doc.needs_pass and self._password:
            doc.authenticate(self._password)
        return doc

    def _modify(self, description: str, fn, rerender=None):
        """Run one modifying operation and record an undo snapshot for it.

        When `rerender` is a list of page indices, the change does not affect layout
        (only the rendering of some pages changed, e.g. adding/moving annotations); in
        that case only those pages are repainted, avoiding the flicker of clearing the
        whole page cache.
        """
        snapshot = self._snapshot()
        try:
            result = fn(self.doc)
        except Exception:
            self.doc.close()
            self.doc = self._restore(snapshot)   # Operation failed; roll back to before the change
            self._notify()
            raise
        self._undo.append((snapshot, self._state_id, description))
        if len(self._undo) > self.MAX_UNDO:
            self._undo.pop(0)
        self._redo.clear()
        self._state_id = self._next_id
        self._next_id += 1
        if rerender is None:
            self._notify()
        else:
            self.sizes = [(p.rect.width, p.rect.height) for p in self.doc]
            self._search_cache.clear()
            self.pages_rerendered.emit(rerender)
            self.status_changed.emit()
        return result

    def undo(self):
        if not self._undo:
            return
        data, state_id, desc = self._undo.pop()
        self._redo.append((self._snapshot(), self._state_id, desc))
        self.doc.close()
        self.doc = self._restore(data)
        self._state_id = state_id
        self._notify()

    def redo(self):
        if not self._redo:
            return
        data, state_id, desc = self._redo.pop()
        self._undo.append((self._snapshot(), self._state_id, desc))
        self.doc.close()
        self.doc = self._restore(data)
        self._state_id = state_id
        self._notify()

    def _notify(self, reset=False):
        self.sizes = [(p.rect.width, p.rect.height) for p in self.doc] if self.doc else []
        self._search_cache.clear()
        self.changed.emit(reset)
        self.status_changed.emit()

    # ------------------------------------------------------------ Page operations
    def delete_pages(self, indices):
        drop = set(indices)
        if len(drop) >= self.page_count:
            raise ValueError("Cannot delete all pages; a PDF must keep at least one page.")

        def op(doc):
            doc.select([i for i in range(doc.page_count) if i not in drop])
        self._modify(f"Delete {len(drop)} page(s)", op)

    def rotate_pages(self, indices, delta: int):
        def op(doc):
            for i in indices:
                page = doc[i]
                page.set_rotation((page.rotation + delta) % 360)
        self._modify("Rotate pages", op)

    def reorder(self, order):
        self._modify("Reorder pages", lambda doc: doc.select(order))

    def insert_blank(self, at: int, width: float, height: float, count: int = 1):
        def op(doc):
            for k in range(count):
                pos = at + k
                doc.new_page(pno=pos if pos < doc.page_count else -1, width=width, height=height)
        self._modify(f"Insert {count} blank page(s)", op)

    def insert_document(self, src, pages, at: int):
        """Insert `pages` from `src` (returned by open_source) at `at`; pages=None means all."""
        if pages is not None:
            src.select(pages)
        n = src.page_count

        def op(doc):
            doc.insert_pdf(src, start_at=at if at < doc.page_count else -1)
        self._modify(f"Insert {n} page(s)", op)
        return n

    def insert_images(self, paths, at: int, opts: ImageOptions):
        def op(doc):
            for k, p in enumerate(paths):
                pos = at + k
                _insert_image_page(doc, p, pos if pos < doc.page_count else -1, opts)
        self._modify(f"Insert {len(paths)} image(s)", op)
        return len(paths)

    def crop_pages(self, indices, frac):
        """
        Crop pages by ratio. frac = (x0, y0, x1, y1) are fractional coordinates relative
        to the page's "displayed" appearance (already rotated and cropped), so the same
        box can be applied to pages of different sizes. Cropping is done by changing the
        CropBox; the original content is not removed.
        """
        pm = mupdf()
        fx0, fy0, fx1, fy1 = frac

        def op(doc):
            for i in indices:
                page = doc[i]
                r = page.rect
                shown = pm.Rect(r.x0 + fx0 * r.width, r.y0 + fy0 * r.height,
                                r.x0 + fx1 * r.width, r.y0 + fy1 * r.height)
                unrotated = shown * page.derotation_matrix
                cb = page.cropbox
                new = pm.Rect(unrotated.x0 + cb.x0, unrotated.y0 + cb.y0,
                              unrotated.x1 + cb.x0, unrotated.y1 + cb.y0) & page.mediabox
                if new.width < 1 or new.height < 1:
                    raise ValueError(f"The crop area on page {i + 1} is too small.")
                page.set_cropbox(new)
        self._modify(f"Crop {len(indices)} page(s)", op)

    def reset_crop(self, indices):
        def op(doc):
            for i in indices:
                page = doc[i]
                page.set_cropbox(page.mediabox)
        self._modify("Restore original page size", op)

    # ------------------------------------------------------------ Text / annotations
    def search(self, query: str):
        """Find every occurrence of `query` across the document (case-insensitive).

        Returns [(page_index, [(fx0, fy0, fx1, fy1), ...]), ...]: one entry per hit, with one
        rect per line it covers, as fractions of the page (0-1), in page then reading order.
        Only the real text layer is searched - image-only (scanned) pages yield nothing.

        Queries containing CJK characters use our own character-level matching, which
        ignores spaces and line breaks next to CJK characters (Chinese is written without
        spaces, so a phrase split over two lines - or OCR text with stray gaps - still
        matches) and unifies full-width / half-width forms. Other queries use MuPDF's
        native search.
        """
        if not query or not self.is_open:
            return []
        cjk = any(_is_cjk(c) for c in query)
        needle = self._normalize_for_search([(c, None) for c in query])[0] if cjk else query
        if not needle.strip():
            return []
        out = []
        for i in range(self.page_count):
            if cjk:
                out.extend((i, rects) for rects in self._search_page_chars(i, needle))
                continue
            page = self.doc[i]
            r = page.rect
            w = r.width or 1
            h = r.height or 1
            try:
                hits = page.search_for(query)
            except Exception:
                hits = []
            for m in hits:
                out.append((i, [((m.x0 - r.x0) / w, (m.y0 - r.y0) / h,
                                 (m.x1 - r.x0) / w, (m.y1 - r.y0) / h)]))
        return out

    @staticmethod
    def _normalize_for_search(items):
        """[(char, ref)] -> (text, refs): NFKC (full-width -> half-width) and lower case,
        whitespace runs collapsed to one space, and spaces next to CJK characters dropped.
        refs[k] is the ref of the source character behind text[k] (None for a space)."""
        chars, refs = [], []
        for c, ref in items:
            for ch in unicodedata.normalize("NFKC", c).lower():
                if ch.isspace():
                    if chars and chars[-1] != " ":
                        chars.append(" ")
                        refs.append(None)
                else:
                    chars.append(ch)
                    refs.append(ref)
        text, out_refs = [], []
        for k, ch in enumerate(chars):
            if ch == " ":
                prev = chars[k - 1] if k > 0 else ""
                nxt = chars[k + 1] if k + 1 < len(chars) else ""
                if not nxt or _is_cjk(prev) or _is_cjk(nxt):
                    continue
            text.append(ch)
            out_refs.append(refs[k])
        return "".join(text), out_refs

    def _search_index(self, index: int):
        """Normalized text of page `index` for CJK search, with a map back to characters."""
        cached = self._search_cache.get(index)
        if cached is None:
            chars = self.page_chars(index)
            items, line = [], None
            for k, ch in enumerate(chars):
                key = (ch[5], ch[6])
                if line is not None and key != line:
                    items.append((" ", None))            # a line break separates like a space
                line = key
                items.append((ch[4], k))
            text, refs = self._normalize_for_search(items)
            cached = (text, refs, chars)
            self._search_cache[index] = cached
        return cached

    def _search_page_chars(self, index: int, needle: str):
        """All hits of the (normalized) `needle` on page `index`: [[rect per line], ...]."""
        text, refs, chars = self._search_index(index)
        hits, start = [], 0
        while True:
            pos = text.find(needle, start)
            if pos < 0:
                break
            start = pos + len(needle)
            lines = {}                                   # (block, line) -> merged rect
            for ref in refs[pos:pos + len(needle)]:
                if ref is None:
                    continue
                x0, y0, x1, y1, _c, b, ln = chars[ref]
                m = lines.get((b, ln))
                lines[(b, ln)] = ((min(m[0], x0), min(m[1], y0), max(m[2], x1), max(m[3], y1))
                                  if m else (x0, y0, x1, y1))
            if lines:
                hits.append(list(lines.values()))
        return hits

    def page_words(self, index: int):
        """Return the words on page `index`, coordinates as fractions of the page (0-1).

        Each item is (fx0, fy0, fx1, fy1, text, block, line, word_no), sorted in reading order.
        """
        page = self.doc[index]
        r = page.rect
        w = r.width or 1
        h = r.height or 1
        out = []
        for word in page.get_text("words"):
            x0, y0, x1, y1, text = word[0], word[1], word[2], word[3], word[4]
            out.append(((x0 - r.x0) / w, (y0 - r.y0) / h,
                        (x1 - r.x0) / w, (y1 - r.y0) / h,
                        text, word[5], word[6], word[7]))
        out.sort(key=lambda t: (t[5], t[6], t[7]))
        return out

    def page_chars(self, index: int):
        """Return the characters on page `index`, coordinates as fractions of the page (0-1).

        Each item is (fx0, fy0, fx1, fy1, char, block, line), in reading order. Used for
        character-level text selection.
        """
        page = self.doc[index]
        r = page.rect
        w = r.width or 1
        h = r.height or 1
        out = []
        data = page.get_text("rawdict")
        for b_i, block in enumerate(data.get("blocks", [])):
            if block.get("type", 0) != 0:          # text blocks only
                continue
            for l_i, line in enumerate(block.get("lines", [])):
                for span in line.get("spans", []):
                    for ch in span.get("chars", []):
                        x0, y0, x1, y1 = ch["bbox"]
                        out.append(((x0 - r.x0) / w, (y0 - r.y0) / h,
                                    (x1 - r.x0) / w, (y1 - r.y0) / h,
                                    ch["c"], b_i, l_i))
        return out

    @staticmethod
    def _rect_from_frac(page, frac):
        pm = mupdf()
        r = page.rect
        x0, y0, x1, y1 = frac
        return pm.Rect(r.x0 + x0 * r.width, r.y0 + y0 * r.height,
                       r.x0 + x1 * r.width, r.y0 + y1 * r.height)

    @staticmethod
    def _point_from_frac(page, fx, fy):
        r = page.rect
        return (r.x0 + fx * r.width, r.y0 + fy * r.height)

    def highlight(self, index: int, quads_frac, color=(1.0, 0.86, 0.18)):
        """Add a highlight on page `index` over the fractional rectangles `quads_frac`."""
        def op(doc):
            page = doc[index]
            quads = [self._rect_from_frac(page, q) for q in quads_frac]
            annot = page.add_highlight_annot(quads)
            annot.set_colors(stroke=color)
            annot.update()
        self._modify("Highlight", op, rerender=[index])

    def add_ink(self, index: int, strokes_frac, color, width: float):
        """Freehand drawing. strokes_frac is a list of strokes, each a list of (fx, fy)."""
        def op(doc):
            page = doc[index]
            strokes = [[self._point_from_frac(page, fx, fy) for fx, fy in s]
                       for s in strokes_frac if len(s) >= 2]
            if not strokes:
                raise ValueError("Stroke is too short.")
            annot = page.add_ink_annot(strokes)
            annot.set_colors(stroke=color)
            annot.set_border(width=width)
            annot.update()
        self._modify("Pen", op, rerender=[index])

    def add_rect(self, index: int, frac, color, width: float):
        def op(doc):
            page = doc[index]
            annot = page.add_rect_annot(self._rect_from_frac(page, frac))
            annot.set_colors(stroke=color)
            annot.set_border(width=width)
            annot.update()
        self._modify("Rectangle", op, rerender=[index])

    @staticmethod
    def arrow_head(ax, ay, bx, by, width):
        """Return the endpoints of the two slanted lines of the arrowhead at (bx, by);
        moderate, controllable size."""
        import math
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy) or 1.0
        ux, uy = dx / length, dy / length
        head = min(max(width * 4.0, 9.0), length * 0.4, 22.0)   # arrowhead length (pt)
        ang = math.radians(26)
        cos_a, sin_a = math.cos(ang), math.sin(ang)
        # From the tip backwards (-u direction), rotated by ±ang
        w1 = (-ux * cos_a + uy * sin_a, -ux * sin_a - uy * cos_a)
        w2 = (-ux * cos_a - uy * sin_a, ux * sin_a - uy * cos_a)
        return ((bx + w1[0] * head, by + w1[1] * head),
                (bx + w2[0] * head, by + w2[1] * head))

    def add_line(self, index: int, p1, p2, color, width: float, arrow=False):
        def op(doc):
            page = doc[index]
            ax, ay = self._point_from_frac(page, *p1)
            bx, by = self._point_from_frac(page, *p2)
            if arrow:
                # Draw the arrow ourselves: shaft + two slanted lines (open head), controllable size
                w1, w2 = self.arrow_head(ax, ay, bx, by, width)
                annot = page.add_ink_annot([[(ax, ay), (bx, by)],
                                            [w1, (bx, by), w2]])
            else:
                annot = page.add_line_annot((ax, ay), (bx, by))
            annot.set_colors(stroke=color)
            annot.set_border(width=width)
            annot.update()
        self._modify("Arrow" if arrow else "Line", op, rerender=[index])

    @staticmethod
    def _text_width(line: str, fontsize: float) -> float:
        """Width of one line as MuPDF draws a text box: Latin runs in Helvetica, CJK characters
        in a CJK font (one em each). Measuring everything with Helvetica made Chinese boxes
        far too narrow, so the text wrapped and was cut off."""
        pm = mupdf()
        width, run = 0.0, []
        for c in line + "\0":
            if c != "\0" and not _is_cjk(c):
                run.append(c)
                continue
            if run:
                try:
                    width += pm.get_text_length("".join(run), fontname="helv", fontsize=fontsize)
                except Exception:
                    width += fontsize * 0.55 * len(run)
                run = []
            if c != "\0":
                width += fontsize                     # full-width CJK glyph
        return width * 1.04                           # small slack for font differences

    @staticmethod
    def _fit_textbox_rect(page, frac, text, fontsize):
        """Build a FreeText rectangle that fits the text, anchored at the top-left of `frac`."""
        pm = mupdf()
        r = page.rect
        x0 = r.x0 + frac[0] * r.width
        y0 = r.y0 + frac[1] * r.height
        lines = text.split("\n") or [""]
        widths = [PdfDocument._text_width(ln or " ", fontsize) for ln in lines]
        pad_x, pad_y = fontsize * 0.25, fontsize * 0.12
        w = max(widths) + 2 * pad_x
        h = len(lines) * fontsize * 1.16 + 2 * pad_y
        w = min(w, r.x1 - x0)          # keep within the page
        h = min(h, r.y1 - y0)
        return pm.Rect(x0, y0, x0 + w, y0 + h)

    def add_textbox(self, index: int, frac, text: str, color, fontsize: float = 12):
        def op(doc):
            page = doc[index]
            rect = self._fit_textbox_rect(page, frac, text, fontsize)
            annot = page.add_freetext_annot(rect, text, fontsize=fontsize, text_color=color)
            self._update_with_lang(doc, annot, text)
        self._modify("Text box", op, rerender=[index])

    def delete_annotation(self, index: int, xref: int):
        """Delete one specific annotation on page `index`."""
        def op(doc):
            page = doc[index]
            annot = next((a for a in page.annots() if a.xref == xref), None)
            if annot is None:
                raise ValueError("The annotation does not exist.")
            page.delete_annot(annot)
        self._modify("Delete annotation", op, rerender=[index])

    def export_layout_pdf(self, pages, path: str, nup: int = 1, orient: str = "auto"):
        """Save the given pages as a NEW, still-vector PDF applying the print layout
        (page order/reverse/subset via `pages`, and N-up via show_pdf_page). Annotations
        are baked in so they appear and the text stays selectable."""
        pm = mupdf()
        work = pm.open()
        try:
            work.insert_pdf(self.doc)
            work.bake(annots=True, widgets=True)    # annotations + filled form fields become content (vector)
            if nup <= 1:
                work.select(pages)
                work.save(path, garbage=3, deflate=True)
                return
            grid = {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[nup]
            cols, rows = grid
            a4 = pm.paper_rect("a4")
            pw, ph = a4.width, a4.height
            if orient == "landscape":
                pw, ph = max(pw, ph), min(pw, ph)
            elif orient == "portrait":
                pw, ph = min(pw, ph), max(pw, ph)
            margin = 20.0
            out = pm.open()
            try:
                for s in range(0, len(pages), nup):
                    sheet = pages[s:s + nup]
                    page = out.new_page(width=pw, height=ph)
                    cw = (pw - 2 * margin) / cols
                    ch = (ph - 2 * margin) / rows
                    for k, i in enumerate(sheet):
                        r, c = divmod(k, cols)
                        sr = work[i].rect
                        fit = min(cw / sr.width, ch / sr.height)
                        dw, dh = sr.width * fit, sr.height * fit
                        x0 = margin + c * cw + (cw - dw) / 2
                        y0 = margin + r * ch + (ch - dh) / 2
                        page.show_pdf_page(pm.Rect(x0, y0, x0 + dw, y0 + dh), work, i)
                out.save(path, garbage=3, deflate=True)
            finally:
                out.close()
        finally:
            work.close()

    # ---- Scanned-look export
    #   A real scanner app (Adobe Scan / CamScanner) does not "age" the page - it cleans it:
    #   flattens the lighting so the paper goes uniform white, boosts contrast so the text is
    #   crisp (keeping colour), auto-straightens and crops the page, and stores JPEG.
    #   Division whitens the paper; the curve then deepens the text and `bold` thickens the
    #   dark strokes so they read like Adobe Scan. `thr` is the B&W threshold.
    _SCAN_PARAMS = {   # intensity -> bp, wp, gamma, bw threshold, grain, bold(px)
        "light": {"bp": 10, "wp": 238, "gamma": 0.95, "thr": 160, "grain": 0.0, "bold": 0},
        "medium": {"bp": 26, "wp": 230, "gamma": 0.88, "thr": 170, "grain": 0.0, "bold": 0},
        "strong": {"bp": 50, "wp": 222, "gamma": 0.80, "thr": 182, "grain": 0.0, "bold": 1},
    }

    def _noise_image(self):
        if getattr(self, "_noise_cache", None) is None:
            n = 128
            data = bytes(os.urandom(n * n))   # random grey bytes, centered ~128
            self._noise_cache = QImage(data, n, n, n, QImage.Format.Format_Grayscale8).copy()
        return self._noise_cache

    @staticmethod
    def _levels_lut(bp, wp, gamma):
        """256-byte tone curve: map [bp, wp] -> [0, 255] with a gamma (whitens background,
        deepens text)."""
        span = max(1, wp - bp)
        out = bytearray(256)
        for v in range(256):
            x = (v - bp) / span
            x = 0.0 if x < 0 else (1.0 if x > 1 else x)
            out[v] = int((x ** gamma) * 255 + 0.5)
        return bytes(out)

    @staticmethod
    def _estimate_bg(img):
        """Estimate the paper/illumination: first remove dark text with a max-filter
        (Lighten with shifted copies replaces strokes by the surrounding paper), then
        smooth. This keeps the text out of the background so the later division is even."""
        w, h = img.width(), img.height()
        r = max(2, round(min(w, h) / 200))      # ~ stroke scale
        lit = img.copy()
        p = QPainter(lit)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Lighten)
        for rr in (r, 2 * r, 3 * r):
            for dx, dy in ((-rr, 0), (rr, 0), (0, -rr), (0, rr),
                           (-rr, -rr), (rr, rr), (-rr, rr), (rr, -rr)):
                p.drawImage(dx, dy, img)
        p.end()
        sw, sh = max(1, w // 16), max(1, h // 16)
        small = lit.scaled(sw, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        return small.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation).convertToFormat(
                                QImage.Format.Format_RGB888)

    def _flatten_illumination(self, img):
        """Flat-field correction: divide the image by the estimated paper/illumination, so
        the paper becomes uniform white while text keeps its darkness (ratio preserved).
        ColorDodge computes dst / (1 - src); feeding the inverted background gives
        img / background. Per channel, so colour is preserved."""
        bg = self._estimate_bg(img)
        bg.invertPixels()                       # 255 - background
        out = img.copy()
        p = QPainter(out)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_ColorDodge)  # img / bg
        p.drawImage(0, 0, bg)
        p.end()
        return out

    @staticmethod
    def _detect_skew(img, max_angle=8.0):
        """Estimate the rotation (degrees) that best straightens the text, using the
        projection-profile method: rotate a small ink-mask through a range of angles and
        keep the one with the sharpest row profile - straight text alternates between dense
        lines and blank gaps, which maximises the energy of the profile's differences.
        (Using differences, not raw sums, keeps solid dark areas - borders, photos - from
        swamping the text signal.) The returned angle straightens the page via
        QPainter.rotate()."""
        w, h = img.width(), img.height()
        if w < 16 or h < 16:
            return 0.0
        scale = 1000.0 / max(w, h)
        sw, sh = max(16, round(w * scale)), max(16, round(h * scale))
        g = img.scaled(sw, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation).convertToFormat(
                           QImage.Format.Format_Grayscale8)
        # Ink mask: dark text -> 255, paper -> 0, so row sums measure ink and the rotation
        # canvas can be filled with 0 (= paper).
        raw = g.constBits().tobytes().translate(bytes(255 if v < 120 else 0 for v in range(256)))
        mask = QImage(raw, sw, sh, g.bytesPerLine(), QImage.Format.Format_Grayscale8).copy()

        def score(angle):
            canvas = QImage(sw, sh, QImage.Format.Format_Grayscale8)
            canvas.fill(0)
            p = QPainter(canvas)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.translate(sw / 2, sh / 2)
            p.rotate(angle)
            p.translate(-sw / 2, -sh / 2)
            p.drawImage(0, 0, mask)
            p.end()
            # Collapse each row to one pixel (its average ink) in a single shrink, then
            # measure how sharply the profile alternates (line vs. gap) via the energy of
            # its row-to-row differences - crisp, aligned text scores highest.
            col = canvas.scaled(1, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                                Qt.TransformationMode.SmoothTransformation)
            data, bpl = col.constBits().tobytes(), col.bytesPerLine()
            prof = [data[y * bpl] for y in range(sh)]
            return sum((prof[y + 1] - prof[y]) ** 2 for y in range(sh - 1))

        def search(lo, hi, step, best, best_s):
            a = lo
            while a <= hi + 1e-6:
                s = score(a)
                if s > best_s:
                    best_s, best = s, a
                a += step
            return best, best_s

        best, best_s = search(-max_angle, max_angle, 1.0, 0.0, -1.0)   # coarse (1 deg)
        best, _ = search(best - 1.0, best + 1.0, 0.2, best, best_s)     # refine (0.2 deg)
        return best

    @staticmethod
    def _rotate_on(img, angle, fill):
        """Return `img` rotated by `angle` degrees about its centre, on a `fill`-coloured
        canvas of the same size."""
        w, h = img.width(), img.height()
        canvas = QImage(w, h, QImage.Format.Format_RGB888)
        canvas.fill(fill)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(w / 2, h / 2)
        p.rotate(angle)
        p.translate(-w / 2, -h / 2)
        p.drawImage(0, 0, img)
        p.end()
        return canvas

    @staticmethod
    def _detect_content_bbox(img):
        """Find the page rectangle inside a photographed sheet (a bright page on a darker
        background) and return it as a QRect in `img` coordinates, trimmed a little to drop
        the page's dark rim. Returns the full image rect when there is no distinct page -
        e.g. an already-clean, edge-to-edge render - so clean PDFs are never cropped."""
        w, h = img.width(), img.height()
        if w < 40 or h < 40:
            return QRect(0, 0, w, h)
        scale = 400.0 / max(w, h)
        sw, sh = max(40, round(w * scale)), max(40, round(h * scale))
        g = img.scaled(sw, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation).convertToFormat(
                           QImage.Format.Format_Grayscale8)
        # Average brightness of each row / column (one shrink each): the page is the bright
        # band, the surrounding desk is dark.
        rows_img = g.scaled(1, sh, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        cols_img = g.scaled(sw, 1, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
        rd, rbpl = rows_img.constBits().tobytes(), rows_img.bytesPerLine()
        cd = cols_img.constBits().tobytes()
        rows = [rd[y * rbpl] for y in range(sh)]
        cols = [cd[x] for x in range(sw)]
        lo = min(min(rows), min(cols))
        hi = max(max(rows), max(cols))
        if hi - lo < 45:                       # low contrast -> no distinct page
            return QRect(0, 0, w, h)
        thr = lo + (hi - lo) * 0.5
        def span(vals):
            on = [i for i, v in enumerate(vals) if v >= thr]
            return (on[0], on[-1]) if on else None
        rspan, cspan = span(rows), span(cols)
        if not rspan or not cspan:
            return QRect(0, 0, w, h)
        inset = 1                              # trim the dark edge line (downscaled px)
        y0, y1 = rspan[0] + inset, rspan[1] - inset
        x0, x1 = cspan[0] + inset, cspan[1] - inset
        if y1 <= y0 or x1 <= x0:
            return QRect(0, 0, w, h)
        X0, Y0 = round(x0 / scale), round(y0 / scale)
        X1, Y1 = round((x1 + 1) / scale), round((y1 + 1) / scale)
        rect = QRect(X0, Y0, X1 - X0, Y1 - Y0).intersected(QRect(0, 0, w, h))
        # Keep the whole page for implausibly small, or near-full, detections.
        if rect.width() < 0.25 * w or rect.height() < 0.25 * h:
            return QRect(0, 0, w, h)
        if rect.width() >= 0.98 * w and rect.height() >= 0.98 * h:
            return QRect(0, 0, w, h)
        return rect

    @staticmethod
    def _darken_dilate(img, radius):
        """Thicken dark strokes (bolder text) by setting each pixel to the darkest of its
        neighbours - drawing the image shifted with the Darken (min) composition."""
        if radius <= 0:
            return img
        out = img.copy()
        p = QPainter(out)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Darken)
        # only the 4 orthogonal neighbours (no diagonals) -> a lighter, less heavy thicken
        for dx, dy in ((-radius, 0), (radius, 0), (0, -radius), (0, radius)):
            p.drawImage(dx, dy, img)
        p.end()
        return out

    def _scan_process(self, img, mode, intensity, deskew=True, autocrop=True):
        """Apply a clean scanned-document look to a QImage and return it (RGB888).
        `deskew` auto-straightens a tilted page; `autocrop` trims the page out of a
        photographed background. Both run first, while the paper still contrasts with the
        (darker) surroundings - the later lighting flatten erases that contrast."""
        prm = self._SCAN_PARAMS.get(intensity, self._SCAN_PARAMS["medium"])
        if mode in ("gray", "bw"):
            img = img.convertToFormat(QImage.Format.Format_Grayscale8)
            img = img.convertToFormat(QImage.Format.Format_RGB888)
        else:
            img = img.convertToFormat(QImage.Format.Format_RGB888)

        # 0) geometry: straighten the page, then crop it out of the background. When
        #    cropping, straighten onto BLACK so the page stands out for detection and the
        #    fill is cropped away; otherwise straighten onto white so any exposed corners
        #    look like paper.
        angle = self._detect_skew(img) if deskew else 0.0
        rot = abs(angle) >= 0.1
        if autocrop:
            probe = self._rotate_on(img, angle, QColor(0, 0, 0)) if rot else img
            bbox = self._detect_content_bbox(probe)
            if bbox.width() < probe.width() or bbox.height() < probe.height():
                img = probe.copy(bbox)
            elif rot:
                img = self._rotate_on(img, angle, QColor(255, 255, 255))
        elif rot:
            img = self._rotate_on(img, angle, QColor(255, 255, 255))

        # 1) normalize lighting so the paper is uniform white (this is the key step)
        img = self._flatten_illumination(img)
        w, h, bpl = img.width(), img.height(), img.bytesPerLine()

        # 2) tone curve / threshold via a fast whole-buffer byte translate
        if mode == "bw":
            t = prm["thr"]
            lut = bytes((255 if v >= t else 0) for v in range(256))
        else:
            lut = self._levels_lut(prm["bp"], prm["wp"], prm["gamma"])
        raw = img.constBits().tobytes().translate(lut)
        img = QImage(raw, w, h, bpl, QImage.Format.Format_RGB888).copy()

        # 3) thicken dark strokes so text reads bolder / deeper
        img = self._darken_dilate(img, prm["bold"])

        # faint grain (skip for B&W to keep it crisp and tiny)
        if mode != "bw" and prm["grain"] > 0:
            p = QPainter(img)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Overlay)
            p.setOpacity(prm["grain"])
            p.fillRect(img.rect(), QBrush(self._noise_image()))
            p.end()

        return img

    def _encode_scan(self, img, mode):
        """Encode the processed image compactly: 1-bit PNG for B&W, otherwise the smaller
        of PNG / JPEG."""
        def enc(fmt, q=-1, image=img):
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.WriteOnly)
            image.save(buf, fmt, q)
            return bytes(buf.data())

        if mode == "bw":
            mono = img.convertToFormat(QImage.Format.Format_Mono,
                                       Qt.ImageConversionFlag.ThresholdDither)
            return enc("PNG", image=mono)
        png = enc("PNG")
        jpg = enc("JPEG", 88)
        return png if len(png) <= len(jpg) else jpg

    def export_scanned(self, pages, path: str, mode="color", intensity="medium",
                       deskew=True, autocrop=True, dpi=200):
        """Render the given pages, apply a clean scanned-document look, and save as a new
        PDF (each page becomes an image, like a real scan)."""
        pm = mupdf()
        out = pm.open()
        try:
            for i in pages:
                rect = self.doc[i].rect           # page size in points
                img = self.render(i, dpi / 72.0, apply_bg=False)
                img = self._scan_process(img, mode, intensity, deskew, autocrop)
                # Keep the width; follow the processed image's aspect so a cropped page is
                # not stretched (an uncropped page keeps its original proportions).
                pw = rect.width
                ph = pw * img.height() / img.width()
                page = out.new_page(width=pw, height=ph)
                page.insert_image(page.rect, stream=self._encode_scan(img, mode))
            out.save(path, garbage=3, deflate=True)
        finally:
            out.close()

    def export_searchable(self, pages, path: str, language="eng", dpi=300):
        """Save the given pages as a NEW, searchable PDF (OCR). The current document is
        not changed.

        Pages that already have a text layer are copied unchanged (so born-digital pages
        keep their vector text). Image-only pages are rendered and OCR'd: each becomes the
        page image with an invisible text layer on top, so it can be searched and copied.
        Returns the number of pages that were OCR'd."""
        import resources
        tessdata = resources.tessdata_dir()
        if not tessdata:
            raise RuntimeError("OCR language data not found (tessdata folder is missing).")
        pm = mupdf()
        out = pm.open()
        done = 0
        try:
            for i in pages:
                page = self.doc[i]
                if page.get_text("text").strip():
                    out.insert_pdf(self.doc, from_page=i, to_page=i)   # already searchable
                    continue
                pix = page.get_pixmap(dpi=dpi)          # carries its dpi -> correct page size
                if pix.alpha:
                    pix = pm.Pixmap(pix, 0)             # OCR wants no alpha channel
                data = pix.pdfocr_tobytes(language=language, tessdata=tessdata)
                ocr = pm.open(stream=data, filetype="pdf")
                try:
                    out.insert_pdf(ocr)
                finally:
                    ocr.close()
                done += 1
            out.save(path, garbage=3, deflate=True)
        finally:
            out.close()
        return done

    def export_flattened(self, pages, path: str, widgets: bool = False):
        """Save the given pages as a NEW PDF with annotations baked into the page content
        (flattened). With `widgets`, filled-in form fields are baked in too (they stop being
        editable). The current document is not changed. Text/vector content is kept."""
        pm = mupdf()
        out = pm.open()
        try:
            out.insert_pdf(self.doc)        # copies pages with their annotations
            out.select(pages)               # keep only the chosen pages, in that order
            out.bake(annots=True, widgets=widgets)
            out.save(path, garbage=3, deflate=True)
        finally:
            out.close()

    def delete_annotations(self, index: int):
        """Delete all annotations on page `index`."""
        def op(doc):
            page = doc[index]
            annots = list(page.annots())
            if not annots:
                raise ValueError("This page has no annotations.")
            for annot in annots:
                page.delete_annot(annot)
        self._modify("Delete annotations", op, rerender=[index])

    # ---- Querying / moving / editing annotations
    MOVABLE_ANNOTS = ("Square", "Circle", "FreeText", "Line", "Ink", "PolyLine", "Polygon")

    def page_annotations(self, index: int):
        """Return the annotations on page `index`: [(xref, type_name, (fx0, fy0, fx1, fy1)), ...]."""
        page = self.doc[index]
        r = page.rect
        w = r.width or 1
        h = r.height or 1
        out = []
        for a in page.annots():
            ar = a.rect
            out.append((a.xref, a.type[1],
                        ((ar.x0 - r.x0) / w, (ar.y0 - r.y0) / h,
                         (ar.x1 - r.x0) / w, (ar.y1 - r.y0) / h)))
        return out

    # ---- Hyperlinks
    def page_links(self, index: int):
        """Links on page `index`, as dicts: xref, frac (display coords 0-1), kind
        ("uri" / "goto" / "file" / "other"), uri, page (0-based target or None),
        fy (vertical target position 0..1 or None), file (for "file")."""
        pm = mupdf()
        page = self.doc[index]
        r = page.rect
        w = r.width or 1
        h = r.height or 1
        n = self.doc.page_count
        out = []
        for lk in page.get_links():
            fr = lk.get("from")
            if fr is None:
                continue
            kind_id = lk.get("kind")
            item = {"xref": lk.get("xref", 0), "kind": "other", "uri": "", "page": None,
                    "fy": None, "file": "",
                    "frac": ((fr.x0 - r.x0) / w, (fr.y0 - r.y0) / h,
                             (fr.x1 - r.x0) / w, (fr.y1 - r.y0) / h)}
            target = lk.get("page", -1)
            if kind_id == pm.LINK_URI and lk.get("uri"):
                item["kind"], item["uri"] = "uri", lk["uri"]
            elif kind_id in (pm.LINK_GOTO, pm.LINK_NAMED) and isinstance(target, int) \
                    and 0 <= target < n:
                item["kind"], item["page"] = "goto", target
                to = lk.get("to")
                if to is not None:
                    try:
                        tp = self.doc[target]
                        p = pm.Point(to) * tp.rotation_matrix
                        item["fy"] = max(0.0, min(1.0, (p.y - tp.rect.y0) / (tp.rect.height or 1)))
                    except Exception:
                        pass
            elif kind_id in (pm.LINK_LAUNCH, pm.LINK_GOTOR) and lk.get("file"):
                item["kind"], item["file"] = "file", lk["file"]
            out.append(item)
        return out

    @staticmethod
    def _insert_link(page, frac, target):
        """Insert one link. `frac` is in display (rotated) coordinates; target is
        {"uri": str} or {"page": int}."""
        pm = mupdf()
        rect = PdfDocument._rect_from_frac(page, frac) * page.derotation_matrix
        rect.normalize()
        if target.get("uri"):
            link = {"kind": pm.LINK_URI, "from": rect, "uri": target["uri"]}
        else:
            link = {"kind": pm.LINK_GOTO, "from": rect, "page": int(target["page"]),
                    "to": pm.Point(0, 0)}
        page.insert_link(link)

    @staticmethod
    def _delete_link(page, xref):
        for lk in page.get_links():
            if lk.get("xref") == xref:
                page.delete_link(lk)
                return
        raise ValueError("Link not found.")

    def add_links(self, index: int, fracs, target):
        """Add a link (one hot area per rect in `fracs`) on page `index` pointing to target."""
        def op(doc):
            page = doc[index]
            for f in fracs:
                self._insert_link(page, f, target)
        self._modify("Add link", op, rerender=[index])

    def set_link_target(self, index: int, xref: int, target):
        """Change where an existing link points (delete + re-insert at the same spot)."""
        link = next((l for l in self.page_links(index) if l["xref"] == xref), None)
        if link is None:
            raise ValueError("Link not found.")

        def op(doc):
            page = doc[index]
            self._delete_link(page, xref)
            self._insert_link(page, link["frac"], target)
        self._modify("Edit link", op, rerender=[index])

    def delete_link(self, index: int, xref: int):
        def op(doc):
            self._delete_link(doc[index], xref)
        self._modify("Remove link", op, rerender=[index])

    def annotation_text(self, index: int, xref: int):
        for a in self.doc[index].annots():
            if a.xref == xref:
                return a.info.get("content", "")
        return ""

    def _freetext_style(self, xref: int):
        """Parse text color and font size from the annotation's DA string; fall back to
        black, size 12 if it cannot be parsed."""
        import re
        color, fontsize = (0.0, 0.0, 0.0), 12.0
        da = self.doc.xref_get_key(xref, "DA")
        if da and da[0] == "string":
            s = da[1]
            m = re.search(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg", s)
            if m:
                color = tuple(float(g) for g in m.groups())
            else:
                m = re.search(r"([\d.]+)\s+g\b", s)
                if m:
                    v = float(m.group(1))
                    color = (v, v, v)
            m = re.search(r"([\d.]+)\s+Tf", s)
            if m:
                fontsize = float(m.group(1))
        return color, fontsize

    @staticmethod
    def _move_one(pm, page, annot, dx, dy):
        """Move one annotation by (dx, dy) pt. Returns its xref afterwards (lines and ink
        are re-created, so they get a new xref)."""
        t = annot.type[1]
        if t in ("Square", "Circle", "FreeText", "Text"):
            ar = annot.rect
            annot.set_rect(pm.Rect(ar.x0 + dx, ar.y0 + dy, ar.x1 + dx, ar.y1 + dy))
            annot.update()
            return annot.xref
        if t == "Line":
            (x0, y0), (x1, y1) = annot.vertices[0], annot.vertices[1]
            color = annot.colors.get("stroke") or None
            width = annot.border.get("width", 1) or 1
            ends = annot.line_ends
            page.delete_annot(annot)
            na = page.add_line_annot((x0 + dx, y0 + dy), (x1 + dx, y1 + dy))
            if color:
                na.set_colors(stroke=color)
            na.set_border(width=width)
            if ends:
                na.set_line_ends(ends[0], ends[1])
            na.update()
            return na.xref
        if t == "Ink":
            strokes = [[(x + dx, y + dy) for (x, y) in s] for s in annot.vertices]
            color = annot.colors.get("stroke") or None
            width = annot.border.get("width", 1) or 1
            page.delete_annot(annot)
            na = page.add_ink_annot(strokes)
            if color:
                na.set_colors(stroke=color)
            na.set_border(width=width)
            na.update()
            return na.xref
        return annot.xref

    def move_annotations(self, index: int, xrefs, dxf: float, dyf: float):
        """Move several annotations on page `index` by the same fractional offset, as one
        undo step. Returns the annotations' xrefs after the move (same order)."""
        pm = mupdf()

        def op(doc):
            page = doc[index]
            r = page.rect
            dx, dy = dxf * r.width, dyf * r.height
            out = []
            for xref in xrefs:
                annot = next((a for a in page.annots() if a.xref == xref), None)
                if annot is not None:
                    out.append(self._move_one(pm, page, annot, dx, dy))
            return out
        desc = "Move annotation" if len(xrefs) == 1 else "Move annotations"
        return self._modify(desc, op, rerender=[index])

    def move_annotation(self, index: int, xref: int, dxf: float, dyf: float):
        """Move the annotation with `xref` on page `index` by the fractional offset (dxf, dyf)."""
        return self.move_annotations(index, [xref], dxf, dyf)

    def delete_annotation_list(self, index: int, xrefs):
        """Delete the given annotations on page `index`, as one undo step."""
        wanted = set(xrefs)

        def op(doc):
            page = doc[index]
            annots = [a for a in page.annots() if a.xref in wanted]
            if not annots:
                raise ValueError("The annotations do not exist.")
            for a in annots:
                page.delete_annot(a)
        self._modify("Delete annotation" if len(wanted) == 1 else "Delete annotations",
                     op, rerender=[index])

    def set_textbox_text(self, index: int, xref: int, text: str):
        """Change the text of a text box (FreeText), keeping its position, color and size."""
        pm = mupdf()

        def op(doc):
            page = doc[index]
            annot = next((a for a in page.annots() if a.xref == xref), None)
            if annot is None or annot.type[1] != "FreeText":
                raise ValueError("This is not a text box.")
            old = pm.Rect(annot.rect)
            color, fontsize = self._freetext_style(xref)
            r = page.rect
            frac = ((old.x0 - r.x0) / (r.width or 1), (old.y0 - r.y0) / (r.height or 1))
            rect = self._fit_textbox_rect(page, frac, text, fontsize)   # refit to the new text
            page.delete_annot(annot)
            na = page.add_freetext_annot(rect, text, fontsize=fontsize, text_color=color)
            self._update_with_lang(doc, na, text)
        self._modify("Edit text", op, rerender=[index])

    def set_textbox_fontsize(self, index: int, xref: int, fontsize: float):
        """Change the font size of a text box (FreeText), keeping its text, color and position."""
        pm = mupdf()

        def op(doc):
            page = doc[index]
            annot = next((a for a in page.annots() if a.xref == xref), None)
            if annot is None or annot.type[1] != "FreeText":
                raise ValueError("This is not a text box.")
            text = annot.info.get("content", "")
            color, _ = self._freetext_style(xref)
            old = pm.Rect(annot.rect)
            r = page.rect
            frac = ((old.x0 - r.x0) / (r.width or 1), (old.y0 - r.y0) / (r.height or 1))
            rect = self._fit_textbox_rect(page, frac, text, fontsize)
            page.delete_annot(annot)
            na = page.add_freetext_annot(rect, text, fontsize=fontsize, text_color=color)
            self._update_with_lang(doc, na, text)
        self._modify("Change font size", op, rerender=[index])

    # ------------------------------------------------------------ Form fields (AcroForm)
    @property
    def has_form(self):
        return self.doc is not None and bool(self.doc.is_form_pdf)

    @staticmethod
    def _field_options(widget):
        """Choice options as [(export value, label)]; items may be plain strings or pairs."""
        out = []
        for item in widget.choice_values or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                out.append((str(item[0]), str(item[1])))
            else:
                out.append((str(item), str(item)))
        return out

    def page_fields(self, index: int):
        """Form fields on page `index`, as dicts with the rect in fractional display
        coordinates (0-1, after rotation): xref, name, kind (text / checkbox / radio /
        combobox / listbox / signature / button), frac, value, checked, options,
        readonly, multiline, password, editable (combo accepts typed text), maxlen, fontsize."""
        pm = mupdf()
        kinds = {pm.PDF_WIDGET_TYPE_TEXT: "text", pm.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
                 pm.PDF_WIDGET_TYPE_RADIOBUTTON: "radio", pm.PDF_WIDGET_TYPE_COMBOBOX: "combobox",
                 pm.PDF_WIDGET_TYPE_LISTBOX: "listbox", pm.PDF_WIDGET_TYPE_SIGNATURE: "signature",
                 pm.PDF_WIDGET_TYPE_BUTTON: "button"}
        page = self.doc[index]
        r = page.rect
        w = r.width or 1
        h = r.height or 1
        out = []
        for wd in page.widgets():
            kind = kinds.get(wd.field_type, "other")
            rr = wd.rect * page.rotation_matrix
            rr.normalize()
            flags = wd.field_flags or 0
            value = wd.field_value
            on = wd.on_state() if kind in ("checkbox", "radio") else None
            out.append({
                "xref": wd.xref,
                "name": wd.field_name or "",
                "kind": kind,
                "frac": ((rr.x0 - r.x0) / w, (rr.y0 - r.y0) / h,
                         (rr.x1 - r.x0) / w, (rr.y1 - r.y0) / h),
                "value": value,
                "checked": kind in ("checkbox", "radio") and value not in (None, False, "", "Off")
                           and (on is None or str(value) == str(on) or value is True),
                "options": self._field_options(wd),
                "readonly": bool(flags & pm.PDF_FIELD_IS_READ_ONLY),
                "multiline": kind == "text" and bool(flags & pm.PDF_TX_FIELD_IS_MULTILINE),
                "password": kind == "text" and bool(flags & pm.PDF_TX_FIELD_IS_PASSWORD),
                "editable": kind == "combobox" and bool(flags & pm.PDF_CH_FIELD_IS_EDIT),
                "maxlen": wd.text_maxlen or 0,
                "fontsize": wd.text_fontsize or 0,
            })
        return out

    @staticmethod
    def _update_with_lang(doc, obj, text):
        """obj.update() for a widget or annotation, with the document language temporarily set
        for CJK text: MuPDF picks its fallback font by language, and the default (Japanese)
        font lacks many Simplified-Chinese characters. The PDF's own /Lang is restored afterwards."""
        lang = _cjk_language(text) if isinstance(text, str) else None
        if not lang:
            obj.update()
            return
        pm = mupdf()
        cat = doc.pdf_catalog()
        kind, old = doc.xref_get_key(cat, "Lang")
        doc.xref_set_key(cat, "Lang", pm.get_pdf_str(lang))
        try:
            obj.update()
        finally:
            if kind == "string":
                doc.xref_set_key(cat, "Lang", pm.get_pdf_str(old))
            elif kind == "null":
                doc.xref_set_key(cat, "Lang", "null")
            else:
                doc.xref_set_key(cat, "Lang", old)

    def _write_listbox_appearance(self, doc, widget, page):
        """MuPDF leaves list boxes blank, so draw the options ourselves, with the selected
        one highlighted (as other PDF viewers do). Options Helvetica cannot show (Chinese /
        Japanese / Korean) are drawn with the standard, non-embedded CJK font - the same kind
        MuPDF uses for text fields."""
        kind, ref = doc.xref_get_key(widget.xref, "AP/N")
        if kind != "xref":
            return
        x = int(ref.split()[0])
        w, h = widget.rect.width, widget.rect.height
        fs = widget.text_fontsize or 11
        lh = fs * 1.2
        value = widget.field_value
        chosen = set(value) if isinstance(value, (list, tuple)) else {value}
        options = self._field_options(widget)

        def latin(s):
            try:
                s.encode("cp1252")
                return True
            except UnicodeEncodeError:
                return False

        cjk_ref = None
        if not all(latin(label) for _, label in options):
            lang = _cjk_language("".join(label for _, label in options))
            builtin = {"ko": "korea", "ja": "japan"}.get(lang, "china-s")
            cjk_ref = page.insert_font(fontname=builtin)     # Type0 font, UTF-16 encoding
        ops = ["/Tx BMC", "q", f"1 1 {w - 2:.2f} {h - 2:.2f} re W n"]
        top = h - 1
        for export, label in options:
            if top - lh < -lh / 2:
                break
            if export in chosen or label in chosen:
                ops.append(f"0.6 0.75 0.85 rg 1 {top - lh:.2f} {w - 2:.2f} {lh:.2f} re f")
            base = top - lh + (lh - fs) / 2 + fs * 0.22
            # Latin runs in Helvetica, CJK runs in the CJK font (whose glyphs are 1 em wide)
            xpos = 3.0
            for is_cjk, grp in itertools.groupby(label, key=lambda c: not latin(c)):
                run = "".join(grp)
                if is_cjk and cjk_ref:
                    ops.append(f"BT /CJK {fs:g} Tf 0 g {xpos:.2f} {base:.2f} Td "
                               f"<{run.encode('utf-16-be').hex()}> Tj ET")
                    xpos += fs * len(run)
                else:
                    ops.append(f"BT /Helv {fs:g} Tf 0 g {xpos:.2f} {base:.2f} Td "
                               f"({_pdf_text(run)}) Tj ET")
                    xpos += mupdf().get_text_length(run, fontname="helv", fontsize=fs)
            top -= lh
        ops += ["Q", "EMC"]
        doc.update_stream(x, "\n".join(ops).encode("latin-1"))
        fonts = ("/Helv<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"
                 + (f"/CJK {cjk_ref} 0 R" if cjk_ref else ""))
        doc.xref_set_key(x, "Resources", f"<</Font<<{fonts}>>>>")

    def set_field_value(self, index: int, xref: int, value):
        """Fill in one form field: a string for text / combo / list fields, True / False for
        check boxes, True to pick a radio button. Undoable like any other edit."""
        pm = mupdf()

        def op(doc):
            page = doc[index]
            wd = next((x for x in page.widgets() if x.xref == xref), None)
            if wd is None:
                raise ValueError("Form field not found.")
            if (wd.field_flags or 0) & pm.PDF_FIELD_IS_READ_ONLY:
                raise ValueError("This form field is read-only.")
            if wd.field_type == pm.PDF_WIDGET_TYPE_CHECKBOX:
                wd.field_value = bool(value)
            elif wd.field_type == pm.PDF_WIDGET_TYPE_RADIOBUTTON:
                wd.field_value = True          # picking one turns the others in the group off
            else:
                wd.field_value = "" if value is None else str(value)
            self._update_with_lang(doc, wd, value)
            if wd.field_type == pm.PDF_WIDGET_TYPE_LISTBOX:
                self._write_listbox_appearance(doc, wd, page)
        self._modify("Fill form field", op, rerender=[index])
