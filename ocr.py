"""
Чтение ников (Tesseract OCR) — чтобы различать одинаковых персонажей.

Ники сверяются при каждом снимке: аватарку на HUD часто закрывает значок крюка/смерти,
а у одинаковых персонажей аватарки совпадают. Ник уникален.
Tesseract лежит внутри программы (папка tesseract/), ставить ничего не нужно.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

_BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


TESS_VERSION = "5.5.5"
_lock = threading.Lock()


def _local_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "DBDPerkLayer", f"tesseract-{TESS_VERSION}")


def _bundle():
    p = os.path.join(_BASE, "tesseract_bundle.zip")
    return p if os.path.exists(p) else None


def _resolve():
    """Где взять tesseract: распакованный рядом, из архива внутри exe (распакуем один раз) или системный."""
    exe_name = "tesseract.exe"
    folder = os.path.join(_BASE, "tesseract")
    if sys.platform == "win32" and os.path.exists(os.path.join(folder, exe_name)):
        return os.path.join(folder, exe_name), os.path.join(folder, "tessdata")
    if sys.platform == "win32" and _bundle():
        d = _local_dir()
        exe = os.path.join(d, exe_name)
        with _lock:
            if not os.path.exists(os.path.join(d, ".ok")):
                os.makedirs(d, exist_ok=True)
                with zipfile.ZipFile(_bundle()) as z:
                    z.extractall(d)
                open(os.path.join(d, ".ok"), "w").close()
        return exe, os.path.join(d, "tessdata")
    sys_exe = shutil.which("tesseract")
    return (sys_exe, None) if sys_exe else (None, None)


TESS, TESSDATA = None, None


def available() -> bool:
    global TESS, TESSDATA
    if TESS is None:
        try:
            TESS, TESSDATA = _resolve()
        except Exception:
            TESS, TESSDATA = None, None
    return TESS is not None


def read_line(img_bgr_or_gray) -> str:
    """Одна строка текста. Картинка — через временный PNG (stdin у Tesseract на Windows ненадёжен)."""
    if not available() or img_bgr_or_gray is None or img_bgr_or_gray.size == 0:
        return ""
    ok, buf = cv2.imencode(".png", img_bgr_or_gray)
    if not ok:
        return ""
    fd, path = tempfile.mkstemp(prefix="dbdpl_", suffix=".png")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(buf.tobytes())
        cmd = [TESS, path, "stdout", "-l", "rus+eng", "--psm", "7"]
        if TESSDATA:
            cmd += ["--tessdata-dir", TESSDATA]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                           creationflags=0x08000000 if sys.platform == "win32" else 0)
        if r.returncode != 0:
            return ""
        text = r.stdout.decode("utf-8", "replace").strip()
        return text if len(text) <= 64 else ""          # мусор/сообщения об ошибках не считаем ником
    except Exception:
        return ""
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def read_many(images) -> list[str]:
    with ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(read_line, images))


# ------------------------------------------------------------------ подготовка картинок
def prep_tab_name(crop_bgr):
    """Ник в TAB — бежевый текст. Оставляем только его: чёрный текст на белом, увеличение ×3."""
    if crop_bgr is None or crop_bgr.size == 0:
        return None
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    beige = ((hsv[:, :, 0] >= 8) & (hsv[:, :, 0] <= 32) & (hsv[:, :, 1] > 35) &
             (hsv[:, :, 1] < 165) & (hsv[:, :, 2] > 130)).astype(np.uint8) * 255
    if beige.sum() < 255 * 30:          # бежевого почти нет — читаем как есть
        return cv2.resize(crop_bgr, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    return cv2.resize(255 - beige, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)


def prep_hud_name(crop_bgr):
    """Ник на HUD — светлый текст (белый, серый или красный) поверх игры.
    Берём самый яркий канал каждого пикселя и инвертируем: тёмный текст на светлом фоне читается лучше всего."""
    if crop_bgr is None or crop_bgr.size == 0:
        return None
    m = crop_bgr.max(axis=2)
    m = cv2.resize(m, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    return 255 - m


def prep_hud_name_mask(crop_bgr, s_max=45, v_min=160):
    """Ник на HUD — серый/белый (почти бесцветный) и светлый. Маска таких пикселей убирает траву и
    цветной фон: остаётся чёрный текст на белом, увеличение ×4."""
    if crop_bgr is None or crop_bgr.size == 0:
        return None
    hsv = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2HSV)
    m = ((hsv[:, :, 1] < s_max) & (hsv[:, :, 2] > v_min)).astype(np.uint8) * 255
    return 255 - cv2.resize(m, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)


def prep_hud_name_tophat(crop_bgr):
    """Ник на ярком цветном фоне (жёлтая разметка, огонь): у белого текста высокий минимальный канал,
    у жёлтого/оранжевого фона — низкий. Выделяем светлые штрихи «цилиндром» и бинаризуем."""
    if crop_bgr is None or crop_bgr.size == 0:
        return None
    mn = crop_bgr.min(axis=2)
    k = max(9, int(round(crop_bgr.shape[0] * 0.3)) | 1)
    th = cv2.morphologyEx(mn, cv2.MORPH_TOPHAT, np.ones((k, k), np.uint8))
    _, t = cv2.threshold(th, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return 255 - cv2.resize(t, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)


HUD_VARIANTS = [
    lambda c: prep_hud_name_tophat(c),
    lambda c: prep_hud_name_mask(c, 60, 140),
    lambda c: prep_hud_name_mask(c, 35, 180),
    lambda c: prep_hud_name(c),
    lambda c: prep_hud_name_bin(c),
]


def prep_hud_name_bin(crop_bgr):
    """Запасной вариант: цветная картинка, увеличенная ×3."""
    if crop_bgr is None or crop_bgr.size == 0:
        return None
    return cv2.resize(crop_bgr, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)


# ------------------------------------------------------------------ сравнение ников
_CONFUSE = str.maketrans({"a": "а", "e": "е", "o": "о", "p": "р", "c": "с", "x": "х", "y": "у", "k": "к",
                          "m": "м", "h": "н", "b": "в", "t": "т", "3": "з", "-": "_", "—": "_", "–": "_",
                          "ё": "е", "i": "і", "l": "і", "|": "і", "1": "1"})


def normalize(name: str) -> str:
    s = (name or "").lower().strip()
    s = re.split(r"\s+(?:bot|вот|b0t|в0т)\b|\s{2,}", s)[0]        # отрезаем значок BOT и мусор после него
    s = s.translate(_CONFUSE)
    return re.sub(r"[^\w]", "", s)


def _digits(s):
    m = re.findall(r"\d+", s or "")
    return m[-1] if m else None


def _partial(na, nb):
    """Лучшее совпадение короткой строки с куском длинной такой же длины (мусор по краям не мешает)."""
    sh, lg = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(sh) < 4 or len(lg) == len(sh):
        return 0.0
    best = 0.0
    for k in range(0, len(lg) - len(sh) + 1):
        best = max(best, difflib.SequenceMatcher(None, sh, lg[k:k + len(sh)]).ratio())
    return best * 0.95


def similarity(a: str, b: str) -> float:
    """0…1.5: похожесть ников с учётом ошибок распознавания; совпадение цифр в конце (_01, _03) — бонус."""
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    r = max(difflib.SequenceMatcher(None, na, nb).ratio(), _partial(na, nb))
    # частичное совпадение: короткий кусок целиком внутри длинного (HUD часто съедает первую букву)
    if min(len(na), len(nb)) >= 4 and (na[1:] in nb or nb[1:] in na):
        r = max(r, 0.85)
    da, db = _digits(a), _digits(b)
    if da and db:
        r += 0.5 if da == db else -0.4
    return max(0.0, r)


def clean_nick(name: str, ref: str | None = None) -> str:
    """Ник для показа в окне: без пинга в конце и без мусора от соседних надписей в начале.
    ref — тот же ник, прочитанный на HUD: по нему отрезаем лишние слова в начале."""
    s = re.sub(r"\s*\d+\s*(?:мс|ms|mc)\s*$", "", (name or "").strip(), flags=re.I)
    s = re.sub(r"\s+(?:bot|вот|b0t)\b.*$", "", s, flags=re.I)
    toks = s.split()
    while len(toks) > 1 and (len(toks[0]) <= 2 or not re.search(r"\w", toks[0])):
        toks.pop(0)
    while len(toks) > 1 and (len(toks[-1]) <= 1 or not re.search(r"\w", toks[-1])):
        toks.pop()
    if ref and len(toks) > 1:
        nr = normalize(ref)

        def score(k):
            cand = normalize(" ".join(toks[k:]))
            return difflib.SequenceMatcher(None, cand, nr).ratio() if cand else 0
        k = max(range(len(toks)), key=lambda k: (round(score(k), 3), -k))
        if score(k) >= 0.5:
            toks = toks[k:]
    s = " ".join(toks).strip(" |/\\'\"`«»-_.,:;")
    return s[:32]
