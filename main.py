"""
Application entry point.

To make the window appear as fast as possible: first import only Qt and the UI
modules and show the window; the heavier dependencies such as PyMuPDF are loaded
in the background after the window is already visible.
"""
import os
import sys

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication


class App(QApplication):
    """Owns all document windows. On macOS, files double-clicked in Finder (or dropped on
    the Dock icon) arrive as FileOpen events to the running instance, so each one is
    opened in a window here instead of in a new process."""

    CASCADE = 28        # px offset of a new window relative to the active one

    def __init__(self, argv):
        super().__init__(argv)
        self.windows = []
        self.ready = False          # becomes True once PyMuPDF is loaded
        self.pending_files = []

    def event(self, e):
        if e.type() == QEvent.Type.FileOpen:
            self.open_file(e.file())
            return True
        return super().event(e)

    def new_window(self):
        from main_window import MainWindow
        ref = self.activeWindow() if self.activeWindow() in self.windows else (
            self.windows[-1] if self.windows else None)
        w = MainWindow()
        w.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        w.ready = self.ready
        w.destroyed.connect(lambda *_, w=w: self.windows.remove(w) if w in self.windows else None)
        self.windows.append(w)
        if ref is not None:
            w.resize(ref.size())
            w.move(ref.pos() + QPoint(self.CASCADE, self.CASCADE))
        w.show()
        return w

    def open_file(self, path):
        """Open `path` in an empty window if there is one, else in a new window."""
        if not self.ready:
            self.pending_files.append(path)
            return
        # Already open? Just bring that window to the front.
        target = os.path.abspath(path)
        for w in self.windows:
            if w.document.path and os.path.abspath(w.document.path) == target:
                w.raise_()
                w.activateWindow()
                return
        empty = [w for w in self.windows if not w.document.is_open]
        w = empty[0] if empty else self.new_window()
        w.raise_()
        w.activateWindow()
        w.open_path(path)


def main():
    app = App(sys.argv)
    app.setApplicationName("PDF Editor")
    app.setApplicationDisplayName("PDF Editor")   # shown in native dialog titles
    app.setOrganizationName("OpenPdfTools")
    # Window / taskbar icon. Resolve the bundled file so it works both when run from
    # source and when packaged (PyInstaller onefile extracts data under sys._MEIPASS).
    base_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    assets_dir = os.path.join(base_dir, "assets")
    # Prefer the transparent icons made by tools/make_icons.py: on macOS this also sets the
    # Dock icon while running (icon_mac.png follows Apple's icon grid); on Windows /
    # Linux it is the title-bar and taskbar icon. Fall back to the original icon.png.
    preferred = "icon_mac.png" if sys.platform == "darwin" else "icon_app.png"
    icon_path = os.path.join(assets_dir, preferred)
    if not os.path.exists(icon_path):
        icon_path = os.path.join(assets_dir, "icon.png")
    app.setWindowIcon(QIcon(icon_path))
    if sys.platform == "darwin":
        # Mac menus traditionally show no icons
        app.setAttribute(Qt.ApplicationAttribute.AA_DontShowIconsInMenus)
    import theme
    theme.apply(app)

    app.new_window()

    def warm_up():
        from document import mupdf
        mupdf()                     # Preload PyMuPDF so the first file opens without a wait
        app.ready = True
        for w in app.windows:
            w.ready = True
        files = app.pending_files + [a for a in sys.argv[1:] if not a.startswith("-")]
        app.pending_files = []
        for f in files:
            app.open_file(f)

    QTimer.singleShot(0, warm_up)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
