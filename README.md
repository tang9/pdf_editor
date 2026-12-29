# PDF Editor

A lightweight PDF reader, page editor and annotator built with Python + PySide6 + PyMuPDF. Runs on Windows and macOS.

## Screenshots

<!-- Add your images to docs/screenshots/ and they will show up here. -->

| Reading & annotating | Scan effect |
|---|---|
| ![Main window](docs/screenshots/main-window.png) | ![Export as scanned PDF](docs/screenshots/scan.png) |

## Download

Prebuilt Windows and macOS binaries are attached to each [GitHub Release](../../releases). Unzip and run — no Python needed. See [Building](#building) to build it yourself.

## Features

**Open & convert**
- Open PDF files, or drag a file onto the window.
- Convert images (PNG/JPG/…) to a PDF — order several images, choose paper size, orientation and margins; phone-photo orientation is corrected automatically.
- Convert other formats to PDF: XPS, EPUB, MOBI, FB2, CBZ, SVG, TXT.
- **Merge** several PDFs into one (reorderable list).

**Reading**
- Continuous scrolling, zoom (fit width / fit page / custom, Ctrl + wheel, macOS trackpad pinch), page jump.
- **Sidebar** (F4) with three views: **Pages** (thumbnails), **Bookmarks** (the PDF's outline — click to jump to the exact spot) and **Notes** (every annotation, grouped by page, with the highlighted text or text-box content; click to jump, double-click a text box to edit, right-click to delete).
- **Find text** (Ctrl+F): search the whole document, jump between matches (Enter / Shift+Enter), with every hit highlighted. Chinese / Japanese / Korean phrases match even when split across lines or broken up by OCR spaces, and full-width / half-width forms are treated alike. Searches the real text layer, so image-only scans need OCR first (see below).
- **Hyperlinks**: links in the PDF show a hand cursor and their destination on hover. Click to open a web address in your browser or jump to a page in the document. **Back** (Alt+←) returns to where you were. Links to files or unusual address types ask before opening.
- Pages render on demand and stay crisp on high-DPI / scaled displays.
- **Reading background** for eye comfort: Normal / Sepia / Green / Dark (night mode) — a view-only tint, the file is unchanged. The choice is remembered.

**Pages**
- Delete (with confirmation), rotate, insert blank pages, insert pages from another file, insert images.
- Reorder by dragging thumbnails; export selected pages as a new PDF.

**Crop**
- Drag a box on the page, adjust the edges or move it.
- The dialog shows the crop area as four margins (left / top / right / bottom) in millimeters, with width & height computed automatically.
- Apply to the current / selected / all / odd / even pages; restore the original size.

**Text**
- Character-level selection (column-aware for multi-column layouts), double-click to select a word, copy to the clipboard.

**Annotations** (saved into the PDF)
- Highlight selected text, with a choice of highlight color.
- Pen (freehand), rectangle, line and arrow, with a color picker and line width.
- Text boxes that auto-fit their content, with a selectable font size (Chinese / Japanese / Korean text included).
- **Links**: select text, then click the Link tool (or press Ctrl+L). Or pick the Link tool first, then drag over text or double-click a word. Then choose a web address / e-mail or a page in this document. To link an area with no text (e.g. an image), drag a box there with the Link tool. Right-click a link to open it, copy its address, edit it or remove it.
- Move an annotation by dragging, edit a text box's text or font size, delete a single annotation or all annotations on a page.
- **Flatten PDF…** (File menu): export a new PDF — for a chosen page range — with annotations baked into the page content (still vector, text stays selectable).

**Print**
- Custom print dialog with a live **preview**: printer, copies, page range (all / current / pages / odd / even / reverse), **pages per sheet (N-up)**, scaling (fit / actual / custom %), orientation, grayscale, and **Page Setup** (paper size / margins).
- **Save as PDF (vector)** from the same dialog — applies the layout (range, N-up, orientation) while keeping the output vector (text stays selectable).

**Scan effect** (File → Export as scanned PDF…)
- Turn a PDF (e.g. a phone photo of a document) into a clean scan: flat-field correction removes uneven lighting so the paper becomes uniform white while the text keeps its darkness.
- **Auto-straighten (deskew)**: detects a tilted page and rotates it level automatically.
- **Auto-crop**: detects the page inside a photographed background and trims the surroundings away. Both can be turned off in the dialog.
- Modes: Color / Grayscale / Black & white, each with Light / Medium / Strong intensity.
- Output is a compact image-based PDF (JPEG, or 1-bit PNG for B&W), chosen for the smallest size.

**Fillable forms**
- Fill in PDF forms (AcroForm) right on the page: text fields (single and multi-line), check boxes, radio buttons, drop-downs and list boxes. Fillable fields are tinted so they are easy to spot (View → Highlight form fields).
- Tab / Shift+Tab move between fields, Enter or clicking elsewhere keeps the value, Esc cancels. Every change can be undone.
- Values are saved as standard form data, so the PDF stays fillable in other readers. Chinese / Japanese / Korean text is supported.
- Flatten PDF can also flatten the form, turning the filled-in values into a fixed part of the page.
- Not supported: XFA (dynamic) forms, form JavaScript (calculations / validation), and signing signature fields.

**OCR** (File → Make searchable (OCR)…)
- Adds an invisible text layer to scanned / image-only pages so they can be searched, selected and copied. Saves a new PDF — the open file is not changed.
- Pages that already contain text are kept as they are (no rasterizing), so mixed documents stay sharp.
- Languages: English, Chinese (Simplified), or both. The engine is built into PyMuPDF; only the language data files are needed.

**General**
- Modern light and dark appearance that follows the system setting, with a compact icon toolbar (hover any button for its name and shortcut).
- Undo / redo for all editing operations.

## Running

```bash
pip install -r requirements.txt
python main.py            # or: python main.py file.pdf
```

Requirements: Python 3.9+, PySide6 ≥ 6.5 and < 6.10 (newer PySide6 builds require macOS 15+ / 26+, so the bundled app would not run on older Macs), PyMuPDF ≥ 1.24.

## Building

### Recommended: one command (clean venv + PyInstaller)

The build scripts create a **clean virtual environment** — so only PySide6 + PyMuPDF are bundled, not whatever else is in your global environment — then run PyInstaller.

Windows (PowerShell):
```bash
.\build.ps1
```

macOS / Linux:
```bash
./build.sh
```

Add `-OneFile` (Windows) / `--onefile` (macOS/Linux) for a single executable, or `-Clean` / `--clean` to rebuild the environment. Output lands in `dist/`.

> Building in a dirty global environment can make the bundle huge (unused libraries such as torch/scipy get pulled in). Always build in a clean venv — which is exactly what these scripts do.

### PyInstaller (manual)

Fast — it only bundles, it does not compile (source is easier to extract):
```bash
pip install pyinstaller pillow
python tools/make_icons.py      # (re)generate assets/icon.* from assets/icon.png
# Windows (';' separator). Use --onedir instead of --onefile for faster startup.
pyinstaller --noconsole --onefile --name "PDF Editor" --icon assets/icon.ico --add-data "assets;assets" --exclude-module PyQt5 --exclude-module PIL --exclude-module numpy main.py
# macOS (':' separator)
pyinstaller --windowed --onefile --name "PDF Editor" --icon assets/icon.icns --add-data "assets:assets" --exclude-module PyQt5 --exclude-module PIL --exclude-module numpy main.py
```

### Nuitka (compiles to native code — better source protection, slower build)

```bash
pip install nuitka
# Windows
python -m nuitka --standalone --mingw64 --enable-plugin=pyside6 --nofollow-import-to=PyQt5 --windows-console-mode=disable --windows-icon-from-ico=assets/icon.ico --include-data-dir=assets=assets --output-dir=build main.py
# macOS
python -m nuitka --standalone --enable-plugin=pyside6 --nofollow-import-to=PyQt5 --macos-create-app-bundle --macos-app-icon=assets/icon.icns --include-data-dir=assets=assets --output-dir=build main.py
```

Notes: add `--onefile` for a single executable. `--windows-icon-from-ico` / `--macos-app-icon` set the executable's icon; `--include-data-dir=assets=assets` bundles the runtime window/taskbar icons; `--nofollow-import-to=PyQt5` silences a harmless PyQt5-vs-PySide6 warning. On Windows, PyMuPDF's huge generated C file can exhaust MSVC's or GCC's memory — `--mingw64` (plus `--jobs=1 --lto=no` or `--low-memory` if needed) usually fixes it; otherwise prefer PyInstaller, which does not recompile PyMuPDF.

Icons: `icon.ico` (Windows) and `icon.icns` (macOS) are generated from `icon.png`.

OCR language data: `python tools/get_tessdata.py` downloads `eng` and `chi_sim` (Tesseract *tessdata_fast* models) into `tessdata/` (git-ignored). The build scripts and the release workflow run it and bundle the folder automatically; without it the OCR menu just reports that the data is missing. For Nuitka add `--include-data-dir=tessdata=tessdata`.

### macOS: make it the default PDF app

On macOS `build.sh` also declares PDF support in the app's `Info.plist` (bundle id `com.openpdftools.pdfeditor`), re-signs it ad-hoc and registers it with LaunchServices. Then:

1. Move `dist/PDF Editor.app` to `/Applications`.
2. In Finder, select any PDF → **Get Info** (⌘I) → **Open with** → choose **PDF Editor** → **Change All…**.

The first launch may be blocked by Gatekeeper (the app is not notarized): right-click the app → **Open**, or allow it in System Settings → Privacy & Security.

## Code structure

| File | Purpose |
|---|---|
| `main.py` | Entry point; shows the window first, then loads PyMuPDF |
| `main_window.py` | Main window, menus, toolbars, printing, and all actions |
| `document.py` | PyMuPDF wrapper; all PDF edits, annotations, flatten/export and undo logic |
| `page_view.py` | Main reading area; on-demand rendering, text selection, crop and annotation interaction |
| `sidebar.py` | Left sidebar: switches between thumbnails, bookmarks and the annotation list |
| `thumbnail_panel.py` | Thumbnail panel; multi-selection and drag-to-reorder |
| `theme.py` | Light / dark color tokens, palette and style sheet; follows the system appearance |
| `icons.py` | The app's line icons (inline SVG), tinted for the current theme |
| `dialogs.py` | Insert, images-to-PDF, merge, crop, page-range, scan, OCR and print dialogs |
| `resources.py` | Locates bundled files (assets, OCR language data) from source or a packaged app |

## Releasing

A GitHub Actions workflow ([`.github/workflows/release.yml`](.github/workflows/release.yml)) builds the Windows and macOS binaries and attaches them to a Release whenever you push a version tag:

```bash
git tag v1.0.0
git push origin v1.0.0
```

You can also trigger it manually from the repository's **Actions** tab.

## License

This project is licensed under the **GNU Affero General Public License v3.0** — see [LICENSE](LICENSE) for the full text.

PyMuPDF, the core PDF engine, is AGPL-3.0, which is why the whole project is AGPL-3.0. Bundled third-party components and their licenses are listed in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
