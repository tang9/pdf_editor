# Third-Party Notices

This application bundles or depends on the following third-party components.
Each remains under its own license; the terms below apply to those components,
not to this project as a whole (which is licensed under AGPL-3.0 — see
[LICENSE](LICENSE)).

---

## PyMuPDF (`pymupdf`)

- **Role:** PDF rendering, page editing, annotations and export (the core PDF engine).
- **License:** GNU Affero General Public License v3.0 (AGPL-3.0).
- **Project:** https://github.com/pymupdf/PyMuPDF
- **Note:** PyMuPDF is AGPL-3.0, and this is the reason the whole project is
  released under AGPL-3.0. PyMuPDF wraps the **MuPDF** library
  (https://mupdf.com/), © Artifex Software, Inc., also under AGPL-3.0.
  A commercial license for MuPDF / PyMuPDF is available from Artifex for
  projects that cannot comply with the AGPL.

## PySide6 / Qt

- **Role:** Graphical user interface (windows, widgets, painting, printing).
- **License:** GNU Lesser General Public License v3.0 (LGPL-3.0). Qt itself is
  available under LGPL-3.0 and under a commercial license from The Qt Company.
- **Projects:** https://www.qt.io/qt-for-python  ·  https://www.qt.io/
- **Note:** Qt is used as an unmodified shared library via the official PySide6
  bindings. Under the LGPL you may replace the bundled Qt libraries with your
  own compatible build.

## Pillow (`PIL`) — build-time only

- **Role:** Generates the application icons (`tools/make_icons.py`) during the
  build. It is **not** imported or bundled at runtime.
- **License:** MIT-CMU / HPND (permissive).
- **Project:** https://github.com/python-pillow/Pillow

## Python standard library and interpreter

- **Role:** Runtime.
- **License:** Python Software Foundation License (PSF).
- **Project:** https://www.python.org/

---

### How to obtain source

Because this project is distributed under AGPL-3.0, the complete corresponding
source code is available at the project repository. The licenses for the
AGPL/LGPL components above likewise entitle you to their source code from the
respective projects.
