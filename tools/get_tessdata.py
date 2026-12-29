"""Download the OCR language data into ../tessdata/ (skips files already present).

The OCR engine (Tesseract) is built into PyMuPDF; it only needs these .traineddata
files. They come from the official "tessdata_fast" models (small and quick):
https://github.com/tesseract-ocr/tessdata_fast

Usage:  python tools/get_tessdata.py [lang ...]     (default: eng chi_sim)
"""
import os
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/main/{}.traineddata"
DEFAULT_LANGS = ["eng", "chi_sim"]


def download(url, dest):
    """Fetch url to dest. Falls back to curl when Python lacks CA certificates
    (common with python.org macOS installs that never ran 'Install Certificates')."""
    try:
        urllib.request.urlretrieve(url, dest)
        return
    except urllib.error.URLError as e:
        if not isinstance(e.reason, ssl.SSLError) or not shutil.which("curl"):
            raise
        print("  Python has no CA certificates; retrying with curl ...")
    subprocess.run(["curl", "-fL", "--retry", "2", "-o", dest, url], check=True)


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
        download(url, tmp)
        os.replace(tmp, path)
        print(f"{lang}: {os.path.getsize(path) / 1e6:.1f} MB")
    print(f"OCR language data in {dest}")


if __name__ == "__main__":
    main(sys.argv[1:] or DEFAULT_LANGS)
