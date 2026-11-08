"""Locate files bundled with the app (works from source and when packaged).

PyInstaller extracts bundled data under ``sys._MEIPASS``; from source it is the folder
this file lives in.
"""
import glob
import os
import sys

BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))

# Display names for Tesseract language codes (anything else shows the raw code)
LANGUAGE_NAMES = {
    "eng": "English",
    "chi_sim": "Chinese (Simplified)",
    "chi_tra": "Chinese (Traditional)",
    "jpn": "Japanese",
    "kor": "Korean",
    "fra": "French",
    "deu": "German",
    "spa": "Spanish",
}


def resource_path(*parts):
    return os.path.join(BASE_DIR, *parts)


def tessdata_dir():
    """Folder holding Tesseract's *.traineddata language files, or None.

    Prefers the copy bundled with the app (``tessdata/``), then TESSDATA_PREFIX."""
    for d in (resource_path("tessdata"), os.environ.get("TESSDATA_PREFIX", "")):
        if d and glob.glob(os.path.join(d, "*.traineddata")):
            return d
    return None


def ocr_languages():
    """Language codes available for OCR (from the .traineddata files present)."""
    d = tessdata_dir()
    if not d:
        return []
    codes = sorted(os.path.splitext(os.path.basename(p))[0]
                   for p in glob.glob(os.path.join(d, "*.traineddata")))
    return [c for c in codes if c != "osd"]     # osd = orientation data, not a language
