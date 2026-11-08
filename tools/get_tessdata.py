"""Download the OCR language data into ../tessdata/ (skips files already present).

The OCR engine (Tesseract) is built into PyMuPDF; it only needs these .traineddata
files. They come from the official "tessdata_fast" models (small and quick):
https://github.com/tesseract-ocr/tessdata_fast

Usage:  python tools/get_tessdata.py [lang ...]     (default: eng chi_sim)
"""
import os
import sys
import urllib.request

URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{}.traineddata"
DEFAULT_LANGS = ["eng", "chi_sim"]


def main(langs):
    here = os.path.dirname(os.path.abspath(__file__))
    dest = os.path.join(os.path.dirname(here), "tessdata")
    os.makedirs(dest, exist_ok=True)
    for lang in langs:
        path = os.path.join(dest, f"{lang}.traineddata")
        if os.path.exists(path) and os.path.getsize(path) > 0:
            print(f"{lang}: already present")
            continue
        url = URL.format(lang)
        print(f"{lang}: downloading {url} ...")
        tmp = path + ".part"
        urllib.request.urlretrieve(url, tmp)
        os.replace(tmp, path)
        print(f"{lang}: {os.path.getsize(path) / 1e6:.1f} MB")
    print(f"OCR language data in {dest}")


if __name__ == "__main__":
    main(sys.argv[1:] or DEFAULT_LANGS)
