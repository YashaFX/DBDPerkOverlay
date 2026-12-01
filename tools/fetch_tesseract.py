"""
Скачивает Tesseract OCR для Windows (conda-forge) и складывает в папку tesseract/
только то, что нужно программе: tesseract.exe, его библиотеки и русский + английский языки.

Запуск (из папки проекта):  python tools/fetch_tesseract.py
Нужен пакет zstandard:      pip install zstandard
"""
import io
import os
import sys
import tarfile
import urllib.request
import zipfile

import zstandard

CHANNEL = "https://conda.anaconda.org/conda-forge/win-64/"
PACKAGES = [
    "tesseract-5.5.5-h02c1b1d_0.conda", "leptonica-1.87.0-h5b5c448_2.conda",
    "libcurl-8.23.0-hbbc124c_1.conda", "libarchive-3.8.11-gpl_hbd9c514_102.conda",
    "libtiff-4.7.2-hddd6eee_3.conda", "libpsl-0.23.1-h68b289e_3.conda", "libssh2-1.11.1-h734d217_2.conda",
    "openjpeg-2.5.4-h90fa87c_2.conda", "libjpeg-turbo-3.2.1-hfd05255_0.conda",
    "libwebp-base-1.6.0-h4d5522a_1.conda", "libpng-1.6.59-hdc8cecf_0.conda", "giflib-6.1.3-h918f4b6_2.conda",
    "libxml2-16-2.15.4-hff74698_2.conda", "lz4-c-1.11.1-h6a83c73_0.conda", "zstd-1.6.0-h49982e4_0.conda",
    "lerc-4.3.0-hd936e49_0.conda", "libdeflate-1.26-h1a1d4e4_0.conda", "icu-75.1-he0c23c2_0.conda",
    "icu-79.1-h5112557_0.conda", "libiconv-1.18-hc1393d2_3.conda", "libzlib-1.3.2-hfd05255_3.conda",
    "bzip2-1.0.8-h0ad9c76_10.conda", "liblzma-5.8.3-hfd05255_1.conda", "openssl-3.6.5-hf411b9b_0.conda",
]
BIN_FILES = {
    "Lerc.dll", "archive.dll", "charset.dll", "deflate.dll", "gif-7.dll", "iconv.dll", "icudt75.dll",
    "icudt79.dll", "icuuc75.dll", "icuuc79.dll", "jpeg8.dll", "leptonica-1.87.0.dll", "libbz2.dll",
    "libcrypto-3-x64.dll", "libcurl.dll", "liblzma.dll", "libpng16.dll", "libsharpyuv.dll", "libssh2.dll",
    "libwebp.dll", "libwebpmux.dll", "libxml2.dll", "lz4.dll", "openjp2.dll", "psl-5.dll", "tesseract.exe",
    "tesseract55.dll", "tiff.dll", "zlib.dll", "zstd.dll",
}
LANGS = {"rus.traineddata", "eng.traineddata"}


def main(out_dir="tesseract", cache_dir=".tess_cache"):
    os.makedirs(os.path.join(out_dir, "tessdata"), exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)
    got = set()
    for pkg in PACKAGES:
        path = os.path.join(cache_dir, pkg)
        if not os.path.exists(path):
            print("download", pkg)
            urllib.request.urlretrieve(CHANNEL + pkg, path)
        with zipfile.ZipFile(path) as z:
            for name in z.namelist():
                if not (name.startswith("pkg-") and name.endswith(".tar.zst")):
                    continue
                data = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(z.read(name))).read()
                with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                    for m in tar.getmembers():
                        base = os.path.basename(m.name)
                        if m.name.startswith("Library/bin/") and base in BIN_FILES:
                            dst = os.path.join(out_dir, base)
                        elif base in LANGS and "tessdata" in m.name:
                            dst = os.path.join(out_dir, "tessdata", base)
                        else:
                            continue
                        with open(dst, "wb") as f:
                            f.write(tar.extractfile(m).read())
                        got.add(base)
    missing = (BIN_FILES | LANGS) - got
    if missing:
        sys.exit("Не найдены файлы: " + ", ".join(sorted(missing)))
    bundle = "tesseract_bundle.zip"
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for root, _, files in os.walk(out_dir):
            for fn in files:
                p = os.path.join(root, fn)
                z.write(p, os.path.relpath(p, out_dir))
    print("Tesseract готов:", os.path.abspath(out_dir), "→", os.path.abspath(bundle))


if __name__ == "__main__":
    main()
