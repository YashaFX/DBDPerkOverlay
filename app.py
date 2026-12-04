"""
DBD Perk Layer — программа с хоткеем.

Два способа снять перки:
  * по хоткею — программа сама открывает и закрывает TAB, снимая экран до и во время меню;
  * пассивно — программа ничего не нажимает, а ловит момент, когда игрок сам открыл TAB.
Дальше: сопоставляет аватарки и ники TAB <-> HUD, собирает прозрачный слой и показывает его
через ReShade (DBDPerkLayer.png + перезагрузка эффекта) или прозрачным окном поверх игры.
"""
from __future__ import annotations

import os
import sys


def _clean_child_env():
    """Окружение для запуска нашего exe как отдельной, самостоятельной программы.
    Без этого новый exe думает, что он «дочерний» процесс старого, берёт файлы из его временной
    папки _MEI…, а старая версия при выходе эту папку удаляет — отсюда ошибки вроде
    «cannot import name '_umath_linalg'» после обновления."""
    mei = (getattr(sys, "_MEIPASS", "") or "").lower()
    env = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if ku.startswith("_PYI_") or ku == "_MEIPASS2":
            continue
        if mei and mei in v.lower():
            if ku != "PATH":
                continue                       # TCL_LIBRARY и т.п. из чужой временной папки
            v = os.pathsep.join(p for p in v.split(os.pathsep) if mei not in p.lower())
        env[k] = v
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"   # загрузчик PyInstaller: «ты самостоятельная программа»
    env[_CLEAN_MARK] = "1"                       # а это — для нас: запустили правильно, перезапуск не нужен
    return env


_CLEAN_MARK = "DBDPL_CLEAN_SPAWN"


def _restart_if_inherited_env():
    """Версии до 1.6.2 запускали скачанное обновление, не сбросив переменные PyInstaller. Тогда эта
    копия работает из временной папки СТАРОЙ версии, которую та вот-вот удалит. Пока ещё ничего
    тяжёлого не загружено — перезапускаемся начисто и сразу выходим. Новые версии (1.6.2+) ставят
    метку _CLEAN_MARK, и тогда перезапуск не нужен."""
    clean = os.environ.pop(_CLEAN_MARK, None) == "1"
    if clean or not getattr(sys, "frozen", False) or os.name != "nt" or "--updated" not in sys.argv:
        return
    try:
        import subprocess
        subprocess.Popen([sys.executable] + sys.argv[1:], env=_clean_child_env(), close_fds=True,
                         creationflags=0x00000200)          # CREATE_NEW_PROCESS_GROUP
    except Exception:
        return                                 # не вышло — пробуем работать как есть
    os._exit(0)


_restart_if_inherited_env()

import copy
import ctypes
import json
import queue
import re
import shutil
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2
import numpy as np

import core
import gamepaths as gp
import report
import matchwatch
import obs_server
import sound
import winutil
from overlay import Overlay
from i18n import L, LANGS, set_lang

APP_NAME = "DBD Perk Layer"
APP_VERSION = "1.6.2"
# Куда игроки шлют отзывы: "владелец/репозиторий" на GitHub. Пусто — отчёт просто сохраняется в папку.
FEEDBACK_REPO = "YashaFX/DBDPerkOverlay"
BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
RES_DIR = getattr(sys, "_MEIPASS", BASE_DIR)          # где лежит .fx внутри exe


def _data_dir():
    """Настройки, отладочные снимки и отчёты — в %APPDATA%/DBDPerkLayer: не теряются при скачивании
    новой версии в другую папку и пишутся даже если exe лежит в защищённой папке."""
    base = os.environ.get("APPDATA") if sys.platform == "win32" else os.path.expanduser("~/.config")
    for d in ([os.path.join(base, "DBDPerkLayer")] if base else []) + [BASE_DIR]:
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except OSError:
            continue
    return BASE_DIR


DATA_DIR = _data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
OLD_CONFIG_PATH = os.path.join(BASE_DIR, "config.json")      # до 1.5.0 настройки лежали рядом с exe
DEBUG_DIR = os.path.join(DATA_DIR, "debug")
OBS_PATH = os.path.join(DATA_DIR, "obs", "DBDPerkLayer_OBS.png")
RELEASES_API = f"https://api.github.com/repos/{FEEDBACK_REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{FEEDBACK_REPO}/releases/latest"
FX_NAME = "DBDPerkLayer.fx"
PREVIEW_W, PREVIEW_H = 448, 432          # превью: область HUD 560x540 (эталон) в масштабе 0.8
PREVIEW_REF = (0, 520, 560, 1060)       # какая часть HUD (в эталонных координатах) видна в превью
PNG_NAME = "DBDPerkLayer.png"

DEFAULTS = {
    "game_dir": "",
    "hotkey_capture": "f8",
    "hotkey_layout": "f7",
    "layout": "diamond",
    "resolution": "auto",
    "live_push": False,
    "tab_key": "tab",
    "tab_mode": "toggle",       # toggle: нажать-отпустить; hold: держать пока снимаем
    "tab_delay_ms": 250,
    "reload_key": "f9",         # Effect reload key ReShade — программа сама пропишет её в ReShade.ini
    "menu_scale": 1.0,
    "hud_scale": 1.0,
    "monitor": "auto",          # "auto" — монитор, где открыта игра; или номер 1, 2, …
    "save_debug": True,
    "tray_minimize": True,      # «свернуть» прячет в трей
    "tray_close": False,        # крестик прячет в трей, а не закрывает
    "tray_start": False,        # запускаться сразу в трее
    "auto_scale": True,         # определять масштаб интерфейса игры автоматически
    "scale_hint": None,         # последний найденный масштаб HUD (ускоряет повторные снимки)
    "hide_self": True,          # не показывать свои перки, когда играешь за выжившего
    "sound": True,
    "sound_volume": 60,
    "lang": "ru",
    "wizard_done": False,
    "lang_chosen": False,
    "output": "reshade",            # reshade | overlay (окно поверх игры, без ReShade)
    "overlay_hide_capture": False,  # скрывать окно с перками от записи и стрима
    "overlay_opacity": 100,
    "layer_visible": True,          # кнопка «Выключить / Включить оверлей»
    "hotkey_toggle": "f5",
    "trigger": "hotkey",            # hotkey — программа сама жмёт TAB; passive — ловим, когда игрок открыл TAB
    "hotkeys_game_only": True,      # хоткеи работают, только когда игра — активное окно
    "toast": True,                  # надпись «перки обновлены» в углу экрана
    "check_updates": True,
    "window_geometry": "",            # размер и место окна, как оставил пользователь
    "window_zoomed": False,
    "obs_output": False,            # слой с перками для OBS (источник «Браузер» и картинка)
    "obs_port": 47821,              # порт источника «Браузер» (только 127.0.0.1)
    "auto_hide": True,              # прятать перки, когда матч закончился (по никам в HUD)
    "auto_hide_sec": 20,            # сколько секунд ников не должно быть видно
}
HOTKEY_DEFAULTS = {"hotkey_capture": "f8", "hotkey_layout": "f7", "hotkey_toggle": "f5", "reload_key": "f9"}
MIN_WIN = (700, 400)                 # самое маленькое окно (при масштабе 100%)
TAB_DELAY_RANGE = (50, 2000)

AUTHOR = "Who_Yasha"
AUTHOR_URL = "https://twitch.tv/who_yasha"

# ---------------------------------------------------------------- палитра под логотип
C = {
    "bg": "#0e0b0c", "panel": "#161112", "panel2": "#1e1718", "field": "#0a0809",
    "border": "#3b2a2d", "accent": "#7c0725", "accent_hi": "#a3103a", "accent_lo": "#4a0517",
    "text": "#e6e0e1", "bone": "#e1e1df", "muted": "#8d8183", "ok": "#7fbf7a", "warn": "#e0a63a",
    "bad": "#d2344f",
}
F_HEAD = ("Bahnschrift SemiBold SemiConden", 20)
F_SUB = ("Bahnschrift Light", 10)
F_TAB = ("Bahnschrift SemiBold", 10)
F_BODY = ("Segoe UI", 9)
F_BOLD = ("Segoe UI Semibold", 9)
F_SMALL = ("Segoe UI", 8)

# ---------------------------------------------------------------- ввод (SendInput, скан-коды)
SCAN = {
    "esc": 0x01, "1": 0x02, "2": 0x03, "3": 0x04, "4": 0x05, "5": 0x06, "6": 0x07, "7": 0x08,
    "8": 0x09, "9": 0x0A, "0": 0x0B, "tab": 0x0F, "q": 0x10, "w": 0x11, "e": 0x12, "r": 0x13,
    "t": 0x14, "y": 0x15, "u": 0x16, "i": 0x17, "o": 0x18, "p": 0x19, "enter": 0x1C,
    "a": 0x1E, "s": 0x1F, "d": 0x20, "f": 0x21, "g": 0x22, "h": 0x23, "j": 0x24, "k": 0x25,
    "l": 0x26, "z": 0x2C, "x": 0x2D, "c": 0x2E, "v": 0x2F, "b": 0x30, "n": 0x31, "m": 0x32,
    "space": 0x39, "f1": 0x3B, "f2": 0x3C, "f3": 0x3D, "f4": 0x3E, "f5": 0x3F, "f6": 0x40,
    "f7": 0x41, "f8": 0x42, "f9": 0x43, "f10": 0x44, "f11": 0x57, "f12": 0x58,
    "scroll lock": 0x46, "pause": 0x45,
    # расширенные клавиши (E0)
    "home": 0xE047, "end": 0xE04F, "insert": 0xE052, "delete": 0xE053,
    "page up": 0xE049, "page down": 0xE051,
    # NumPad (без префикса E0, кроме «/»)
    "num 0": 0x52, "num 1": 0x4F, "num 2": 0x50, "num 3": 0x51, "num 4": 0x4B, "num 5": 0x4C,
    "num 6": 0x4D, "num 7": 0x47, "num 8": 0x48, "num 9": 0x49, "num decimal": 0x53,
    "num multiply": 0x37, "num minus": 0x4A, "num plus": 0x4E, "num divide": 0xE035,
}
MODS = {"ctrl": 0x1D, "shift": 0x2A, "alt": 0x38}

if sys.platform == "win32":
    from ctypes import wintypes

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class _INPUTunion(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTunion)]

    def _send_scan(code: int, up: bool):
        flags = 0x0008  # KEYEVENTF_SCANCODE
        if code > 0xFF:
            flags |= 0x0001  # EXTENDEDKEY
            code &= 0xFF
        if up:
            flags |= 0x0002
        inp = INPUT(type=1, u=_INPUTunion(ki=KEYBDINPUT(0, code, flags, 0, 0)))
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
else:  # для тестов на другой ОС
    def _send_scan(code: int, up: bool):
        pass


def parse_combo(text: str):
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    mods = [MODS[p] for p in parts[:-1] if p in MODS]
    key = SCAN.get(parts[-1]) if parts else None
    return mods, key


def key_down(name):
    mods, key = parse_combo(name)
    for m in mods:
        _send_scan(m, False)
    if key:
        _send_scan(key, False)


def key_up(name):
    mods, key = parse_combo(name)
    if key:
        _send_scan(key, True)
    for m in reversed(mods):
        _send_scan(m, True)


def tap(name, hold=0.04):
    key_down(name)
    time.sleep(hold)
    key_up(name)


# ---------------------------------------------------------------- захват экрана
def _mss():
    import mss
    return getattr(mss, "MSS", None) or mss.mss


def list_monitors():
    """[(номер для mss, left, top, width, height), …] — без «всех мониторов сразу» (индекс 0)."""
    try:
        with _mss()() as sct:
            return [(i, m["left"], m["top"], m["width"], m["height"]) for i, m in enumerate(sct.monitors) if i > 0]
    except Exception:
        return []


def _pick_monitor(mons, monitor):
    """monitor: "auto" — монитор с активным окном игры (если не нашли — основной), или номер 1, 2, …"""
    if str(monitor) != "auto":
        try:
            i = int(monitor)
            if 1 <= i < len(mons):
                return mons[i]
        except (TypeError, ValueError):
            pass
        return mons[1]
    r = winutil.game_monitor_rect()
    if r:
        for m in mons[1:]:
            if (m["left"], m["top"], m["width"], m["height"]) == tuple(r):
                return m
        for m in mons[1:]:                      # DPI-масштаб мог исказить размер — ищем по углу
            if (m["left"], m["top"]) == tuple(r[:2]):
                return m
    return mons[1]


def monitor_rect(monitor):
    with _mss()() as sct:
        m = _pick_monitor(sct.monitors, monitor)
        return m["left"], m["top"], m["width"], m["height"]


def grab(monitor) -> np.ndarray:
    with _mss()() as sct:
        mon = _pick_monitor(sct.monitors, monitor)
        shot = np.array(sct.grab(mon))
    return cv2.cvtColor(shot, cv2.COLOR_BGRA2BGR)


# ---------------------------------------------------------------- ReShade-пути
VK = {**{f"f{i}": 0x6F + i for i in range(1, 13)},
      **{chr(c): ord(chr(c).upper()) for c in range(ord("a"), ord("z") + 1)},
      **{str(d): 0x30 + d for d in range(10)},
      "tab": 0x09, "enter": 0x0D, "space": 0x20, "esc": 0x1B, "page up": 0x21, "page down": 0x22,
      "end": 0x23, "home": 0x24, "insert": 0x2D, "delete": 0x2E, "scroll lock": 0x91, "pause": 0x13,
      **{f"num {d}": 0x60 + d for d in range(10)},
      "num multiply": 0x6A, "num plus": 0x6B, "num minus": 0x6D, "num decimal": 0x6E, "num divide": 0x6F}

# Windows VK-код NumPad -> наше имя (для назначения хоткея в окне программы)
VK_NUMPAD = {**{0x60 + d: f"num {d}" for d in range(10)},
             0x6A: "num multiply", 0x6B: "num plus", 0x6D: "num minus", 0x6E: "num decimal", 0x6F: "num divide"}
# Скан-код NumPad -> наше имя (для глобальных хоткеев; работает и с выключенным NumLock)
SCAN_NUMPAD = {0x52: "num 0", 0x4F: "num 1", 0x50: "num 2", 0x51: "num 3", 0x4B: "num 4", 0x4C: "num 5",
               0x4D: "num 6", 0x47: "num 7", 0x48: "num 8", 0x49: "num 9", 0x53: "num decimal",
               0x37: "num multiply", 0x4A: "num minus", 0x4E: "num plus", 0x35: "num divide"}
KB_NAME_FIX = {"pgup": "page up", "pgdn": "page down", "prior": "page up", "next": "page down",
               "escape": "esc", "return": "enter", "ins": "insert", "del": "delete", "scrolllock": "scroll lock"}


def reshade_ini_path(game_dir: str) -> str | None:
    """ReShade.ini лежит рядом с exe игры (и dxgi.dll / d3d12.dll)."""
    for d in (game_dir, os.path.dirname(game_dir)):
        p = os.path.join(d, "ReShade.ini")
        if d and os.path.isfile(p):
            return p
    return None


def set_reshade_reload_key(ini_path: str, combo: str) -> str:
    """Прописывает [INPUT] KeyReload=vk,ctrl,shift,alt в ReShade.ini.
    Возвращает строку, которая была записана."""
    parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
    if not parts or parts[-1] not in VK:
        raise ValueError(f"Клавишу '{combo}' нельзя назначить в ReShade")
    value = "%d,%d,%d,%d" % (VK[parts[-1]], "ctrl" in parts, "shift" in parts, "alt" in parts)

    with open(ini_path, "r", encoding="utf-8-sig", errors="replace") as f:
        lines = f.read().splitlines()
    out, in_input, done, has_input = [], False, False, False
    for line in lines:
        st = line.strip()
        if st.startswith("[") and st.endswith("]"):
            if in_input and not done:           # секция кончилась, а ключа не было
                out.append("KeyReload=" + value); done = True
            in_input = st.upper() == "[INPUT]"
            has_input |= in_input
        elif in_input and st.split("=", 1)[0].strip() == "KeyReload":
            out.append("KeyReload=" + value); done = True
            continue
        out.append(line)
    if in_input and not done:
        out.append("KeyReload=" + value); done = True
    if not has_input:
        out += ["", "[INPUT]", "KeyReload=" + value]
    shutil.copyfile(ini_path, ini_path + ".bak")
    with open(ini_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return value


def apply_theme(root: tk.Tk):
    st = ttk.Style(root)
    st.theme_use("clam")
    root.configure(bg=C["bg"])
    st.configure(".", background=C["bg"], foreground=C["text"], fieldbackground=C["field"],
                 bordercolor=C["border"], lightcolor=C["border"], darkcolor=C["border"],
                 troughcolor=C["field"], focuscolor=C["accent"], font=F_BODY,
                 selectbackground=C["accent"], selectforeground=C["bone"], insertcolor=C["bone"])
    st.configure("TFrame", background=C["bg"])
    st.configure("Panel.TFrame", background=C["panel"])
    st.configure("TLabel", background=C["bg"], foreground=C["text"])
    st.configure("Panel.TLabel", background=C["panel"])
    st.configure("Muted.TLabel", background=C["panel"], foreground=C["muted"], font=F_SMALL)
    st.configure("Head.TLabel", background=C["bg"], foreground=C["bone"], font=F_HEAD)
    st.configure("Sub.TLabel", background=C["bg"], foreground=C["muted"], font=F_SUB)
    st.configure("Section.TLabel", background=C["panel"], foreground=C["bone"], font=F_TAB)
    st.configure("TLabelframe", background=C["panel"], bordercolor=C["border"], relief="solid")
    st.configure("TLabelframe.Label", background=C["panel"], foreground=C["bone"], font=F_TAB)

    st.configure("TNotebook", background=C["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
    st.configure("TNotebook.Tab", background=C["panel"], foreground=C["muted"], font=F_TAB,
                 padding=(16, 7), borderwidth=0, lightcolor=C["panel"], darkcolor=C["panel"])
    st.map("TNotebook.Tab",
           background=[("selected", C["accent"]), ("active", C["panel2"])],
           foreground=[("selected", C["bone"]), ("active", C["text"])],
           lightcolor=[("selected", C["accent"])], darkcolor=[("selected", C["accent"])],
           expand=[("selected", (0, 0, 0, 0))], padding=[("selected", (16, 7))])

    st.configure("TButton", background=C["panel2"], foreground=C["text"], bordercolor=C["border"],
                 lightcolor=C["panel2"], darkcolor=C["panel2"], padding=(12, 5), font=F_BOLD)
    st.map("TButton", background=[("pressed", C["accent_lo"]), ("active", C["accent"])],
           foreground=[("active", C["bone"])], bordercolor=[("active", C["accent_hi"])])
    st.configure("Accent.TButton", background=C["accent"], foreground=C["bone"],
                 bordercolor=C["accent_hi"], lightcolor=C["accent"], darkcolor=C["accent"])
    st.map("Accent.TButton", background=[("pressed", C["accent_lo"]), ("active", C["accent_hi"])])
    st.configure("Small.TButton", padding=(4, 1), font=F_BOLD, width=2)

    for w in ("TCheckbutton", "TRadiobutton"):
        st.configure(w, background=C["panel"], foreground=C["text"], indicatorbackground=C["field"],
                     indicatorforeground=C["bone"], upperbordercolor=C["border"], lowerbordercolor=C["border"])
        st.map(w, background=[("active", C["panel"])], foreground=[("active", C["bone"])],
               indicatorbackground=[("selected", C["accent"]), ("active", C["panel2"])])
    _checkbox_images(root, st)
    st.configure("TEntry", fieldbackground=C["field"], foreground=C["bone"], padding=4)
    st.configure("TSpinbox", fieldbackground=C["field"], foreground=C["bone"], arrowcolor=C["bone"],
                 background=C["panel2"], padding=2)
    st.configure("TCombobox", fieldbackground=C["field"], foreground=C["bone"], arrowcolor=C["bone"],
                 background=C["panel2"], padding=3)
    st.map("TCombobox", fieldbackground=[("readonly", C["field"])], foreground=[("readonly", C["bone"])],
           selectbackground=[("readonly", C["field"])])
    root.option_add("*TCombobox*Listbox.background", C["field"])
    root.option_add("*TCombobox*Listbox.foreground", C["bone"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
    root.option_add("*TCombobox*Listbox.font", F_BODY)
    for sb in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        st.configure(sb, background=C["panel2"], troughcolor=C["field"], arrowcolor=C["muted"],
                     bordercolor=C["border"], lightcolor=C["panel2"], darkcolor=C["panel2"], gripcount=0)
        st.map(sb, background=[("pressed", C["accent_lo"]), ("active", C["accent"])],
               arrowcolor=[("active", C["bone"])])


def _checkbox_images(root, st):
    """В теме clam включённая галочка рисуется крестиком — путается с «выключено». Рисуем свою: ✓."""
    try:
        from PIL import Image, ImageDraw, ImageTk
        k = float(root.tk.call("tk", "scaling")) / 1.3333
        n = max(14, int(round(15 * k)))
        ss = 4                                   # рисуем крупно и уменьшаем — ровные края

        gap = max(5, int(round(6 * k)))         # отступ до текста — прозрачные пиксели справа

        def make(fill, border, check, alpha=255):
            im = Image.new("RGBA", ((n + gap) * ss, n * ss), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.rounded_rectangle((ss, ss, n * ss - ss - 1, n * ss - ss - 1), radius=3 * ss,
                                fill=fill, outline=border, width=ss)
            if check:
                pts = [(0.25, 0.52), (0.43, 0.70), (0.76, 0.32)]
                d.line([(x * n * ss, y * n * ss) for x, y in pts], fill=check, width=int(2.2 * ss), joint="curve")
            im = im.resize((n + gap, n), Image.LANCZOS)
            if alpha < 255:
                im.putalpha(im.getchannel("A").point(lambda v: v * alpha // 255))
            return ImageTk.PhotoImage(im)
        imgs = {
            "off": make(C["field"], C["border"], None),
            "off_hover": make(C["panel2"], C["accent_hi"], None),
            "on": make(C["accent"], C["accent_hi"], C["bone"]),
            "on_dis": make(C["accent"], C["accent_hi"], C["bone"], 110),
            "off_dis": make(C["field"], C["border"], None, 110),
        }
        root._dbd_check_imgs = imgs              # держим ссылки, иначе картинки исчезнут
        st.element_create("DBD.Checkbutton.indicator", "image", imgs["off"],
                          ("disabled", "selected", imgs["on_dis"]), ("disabled", imgs["off_dis"]),
                          ("selected", imgs["on"]), ("active", imgs["off_hover"]),
                          border=0, sticky="")
        st.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("DBD.Checkbutton.indicator", {"side": "left", "sticky": ""}),
            ("Checkbutton.focus", {"side": "left", "sticky": "w", "children": [
                ("Checkbutton.label", {"sticky": "nswe"})]})]})])
        st.configure("TCheckbutton", padding=(0, 1, 0, 1))
    except Exception as e:
        print("checkbox images:", e)


def card(parent, title=None):
    """Тёмная карточка с красной полоской слева."""
    outer = tk.Frame(parent, bg=C["border"])
    stripe = tk.Frame(outer, bg=C["accent"], width=3)
    stripe.pack(side="left", fill="y")
    inner = ttk.Frame(outer, style="Panel.TFrame", padding=(10, 8))
    inner.pack(side="left", fill="both", expand=True, padx=(0, 1), pady=1)
    if title:
        ttk.Label(inner, text=title.upper(), style="Section.TLabel").pack(anchor="w", pady=(0, 6))
    return outer, inner


class ScrollPage(ttk.Frame):
    """Страница вкладки с прокруткой: окно можно сделать меньше содержимого — появятся полосы прокрутки.
    Содержимое строится в self.body."""

    def __init__(self, master, padding=10):
        super().__init__(master)
        self.canvas = tk.Canvas(self, bg=C["bg"], highlightthickness=0, bd=0,
                                yscrollincrement=16, xscrollincrement=16)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.hsb = ttk.Scrollbar(self, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.vsb.set, xscrollcommand=self.hsb.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vsb.grid(row=0, column=1, sticky="ns")
        self.hsb.grid(row=1, column=0, sticky="we")
        self.vsb.grid_remove()
        self.hsb.grid_remove()
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.body = ttk.Frame(self.canvas, padding=padding)
        self._item = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self._req = None
        self._state = None
        self._job = None
        self._acc = 0
        self.bind("<Configure>", self._later, add="+")
        self.body.bind("<Configure>", self._later, add="+")
        self.after(500, self._poll)

    def _later(self, _e=None):
        if self._job is None:
            try:
                self._job = self.after_idle(self.sync)
            except tk.TclError:
                pass

    def _poll(self):
        """Содержимое могло вырасти (например, на «Главной» появилась последняя запись)."""
        try:
            if self.winfo_ismapped() and (self.body.winfo_reqwidth(), self.body.winfo_reqheight()) != self._req:
                self.sync()
            self.after(500, self._poll)
        except tk.TclError:
            pass                                   # страницу пересоздали — опрос больше не нужен

    def sync(self):
        self._job = None
        try:
            rw, rh = self.body.winfo_reqwidth(), self.body.winfo_reqheight()
            if (rw, rh) != self._req:
                self._req = (rw, rh)
                self.canvas.configure(width=rw, height=rh)     # «естественный» размер окна — как без прокрутки
            W, H = self.winfo_width(), self.winfo_height()
            if W <= 1 or H <= 1:
                return
            sv, sh = self.vsb.winfo_reqwidth(), self.hsb.winfo_reqheight()
            need_v = rh > H
            need_h = rw > W - (sv if need_v else 0)
            if need_h and not need_v:
                need_v = rh > H - sh
            cw, ch = W - (sv if need_v else 0), H - (sh if need_h else 0)
            bw, bh = max(cw, rw), max(ch, rh)
            state = (need_v, need_h, bw, bh)
            if state == self._state:
                return
            self._state = state
            (self.vsb.grid if need_v else self.vsb.grid_remove)()
            (self.hsb.grid if need_h else self.hsb.grid_remove)()
            self.canvas.itemconfigure(self._item, width=bw, height=bh)
            self.canvas.configure(scrollregion=(0, 0, bw, bh))
            if not need_v:
                self.canvas.yview_moveto(0)
            if not need_h:
                self.canvas.xview_moveto(0)
        except tk.TclError:
            pass

    def wheel(self, delta, horizontal=False):
        self._acc += delta
        if abs(self._acc) < 40:                    # тачпады шлют мелкие шаги — копим
            return
        steps = max(1, abs(self._acc) // 120) * (1 if self._acc > 0 else -1)
        self._acc = 0
        first, last = (self.canvas.xview if horizontal else self.canvas.yview)()
        if first <= 0 and last >= 1:
            return
        (self.canvas.xview_scroll if horizontal else self.canvas.yview_scroll)(-3 * steps, "units")


def _parse_geometry(g):
    m = re.fullmatch(r"\s*(\d+)x(\d+)\+(-?\d+)\+(-?\d+)\s*", str(g or ""))
    return tuple(int(v) for v in m.groups()) if m else None


class Tooltip:
    """Всплывающая подсказка: появляется при наведении на виджет (и по клику — для тачпадов)."""
    _current = None

    def __init__(self, widget, text):
        self.widget, self.text, self.win, self._job = widget, text, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<Button-1>", self.toggle, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self._job = self.widget.after(250, self.show)

    def _cancel(self):
        if self._job:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def toggle(self, _e=None):
        if self.win:
            self.hide()
        else:
            self.show()

    def show(self):
        self._cancel()
        if self.win or not self.text:
            return
        if Tooltip._current and Tooltip._current is not self:
            Tooltip._current.hide()
        Tooltip._current = self
        w = tk.Toplevel(self.widget)
        w.overrideredirect(True)
        try:
            w.attributes("-topmost", True)
        except tk.TclError:
            pass
        box = tk.Frame(w, bg=C["accent"], padx=1, pady=1)
        box.pack()
        tk.Label(box, text=self.text, bg=C["panel2"], fg=C["text"], font=F_BODY, justify="left",
                 wraplength=360, padx=10, pady=8).pack()
        w.update_idletasks()
        x = self.widget.winfo_rootx() + self.widget.winfo_width() + 6
        y = self.widget.winfo_rooty() - 4
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        x = min(x, sw - w.winfo_reqwidth() - 8)
        y = min(y, sh - w.winfo_reqheight() - 40)
        w.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.win = w

    def hide(self, _e=None):
        self._cancel()
        if self.win:
            try:
                self.win.destroy()
            except tk.TclError:
                pass
            self.win = None
        if Tooltip._current is self:
            Tooltip._current = None


def help_icon(parent, text, bg=None):
    """Значок «?» с подсказкой при наведении."""
    b = tk.Label(parent, text="?", width=2, bg=C["panel2"] if bg is None else bg, fg=C["muted"],
                 font=("Segoe UI", 8, "bold"), cursor="question_arrow", relief="flat", bd=0,
                 highlightthickness=1, highlightbackground=C["border"])
    b.bind("<Enter>", lambda e: b.configure(fg=C["bone"], highlightbackground=C["accent_hi"]), add="+")
    b.bind("<Leave>", lambda e: b.configure(fg=C["muted"], highlightbackground=C["border"]), add="+")
    Tooltip(b, text)
    return b


def red_scale(parent, var, lo, hi, cmd, length=220):
    # у tk.Scale цвет бегунка = background, поэтому оборачиваем в рамку цвета панели
    holder = tk.Frame(parent, bg=C["panel"])
    tk.Scale(holder, from_=lo, to=hi, orient="horizontal", variable=var, length=length,
             showvalue=False, command=cmd, bg=C["accent"], troughcolor=C["field"],
             activebackground=C["accent_hi"], highlightthickness=0, bd=1, relief="flat",
             sliderrelief="flat", sliderlength=18, width=12).pack(pady=3)
    return holder


# ======================================================================
KEYSYM_MAP = {"prior": "page up", "next": "page down", "scroll_lock": "scroll lock", "return": "enter",
              "escape": "esc", "space": "space", "tab": "tab", "insert": "insert", "delete": "delete",
              "home": "home", "end": "end", "pause": "pause"}
MOD_KEYSYMS = {"control_l", "control_r", "shift_l", "shift_r", "alt_l", "alt_r", "win_l", "win_r",
               "super_l", "super_r", "meta_l", "meta_r"}


def system_lang() -> str:
    """Язык интерфейса Windows → ru / es / pt / en (русский также для украинского, белорусского, казахского)."""
    if sys.platform != "win32":
        return "ru"
    try:
        prim = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
    except Exception:
        return "en"
    if prim in (0x19, 0x22, 0x23, 0x3F):
        return "ru"
    return {0x0A: "es", 0x16: "pt"}.get(prim, "en")


def keysym_to_name(keysym: str) -> str | None:
    k = keysym.lower()
    if k in MOD_KEYSYMS:
        return None
    if k in KEYSYM_MAP:
        return KEYSYM_MAP[k]
    if (k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 12) or (len(k) == 1 and k.isalnum()):
        return k
    return ""          # клавиша не поддерживается


NUM_PRETTY = {"num multiply": "Num *", "num plus": "Num +", "num minus": "Num −", "num decimal": "Num .",
              "num divide": "Num /"}


def pretty_key(combo: str) -> str:
    if not combo:
        return L("— нет —", "— none —")
    out = []
    for p in combo.split("+"):
        p = p.strip()
        if p in NUM_PRETTY:
            out.append(NUM_PRETTY[p])
        elif p.startswith("num "):
            out.append("Num " + p[4:])
        else:
            out.append(p.upper() if len(p) <= 3 else p.title())
    return " + ".join(out)


def _font(size, bold=True):
    from PIL import ImageFont
    names = (["segoeuib.ttf", "arialbd.ttf", "bahnschrift.ttf"] if bold else ["segoeui.ttf", "arial.ttf"])
    windir = os.environ.get("WINDIR", r"C:\Windows")
    for n in names:
        for p in (os.path.join(windir, "Fonts", n), n):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            pass
    return ImageFont.load_default()


TOAST_COLORS = {"ok": (127, 191, 122), "warn": (224, 166, 58), "error": (210, 52, 79), "info": (120, 160, 220)}


def render_toast(kind: str, title: str, hint: str, screen_h: int) -> np.ndarray:
    """Плашка в углу экрана: значок + заголовок + (необязательно) подсказка, как исправить.
    kind: ok / warn / error / info. Возвращает BGRA с обычной (не премультиплицированной) альфой."""
    from PIL import Image, ImageDraw
    if kind is True or kind is False:
        kind = "ok" if kind else "error"
    k = max(0.6, screen_h / 1080)
    ss = 2
    f1, f2 = _font(int(20 * k) * ss), _font(int(15 * k) * ss, bold=False)
    tmp = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    pad, icon, gap = int(12 * k) * ss, int(22 * k) * ss, int(4 * k) * ss
    maxw = int(560 * k) * ss

    def wrap(text, font):
        lines = []
        for para in (text or "").split("\n"):
            cur = ""
            for word in para.split():
                t = (cur + " " + word).strip()
                if tmp.textlength(t, font=font) > maxw and cur:
                    lines.append(cur)
                    cur = word
                else:
                    cur = t
            if cur:
                lines.append(cur)
        return lines
    tl, hl = wrap(title, f1), wrap(hint, f2)
    lh1 = tmp.textbbox((0, 0), "Ag", font=f1)[3] + gap
    lh2 = tmp.textbbox((0, 0), "Ag", font=f2)[3] + gap
    tw = max([tmp.textlength(t, font=f1) for t in tl] + [tmp.textlength(t, font=f2) for t in hl] + [1])
    text_h = lh1 * len(tl) + (lh2 * len(hl) + gap if hl else 0)
    W = int(pad * 3 + icon + tw + 6 * k * ss)
    H = int(max(icon, text_h) + pad * 2)
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, W - 1, H - 1), radius=int(8 * k) * ss, fill=(12, 9, 10, 230))
    acc = TOAST_COLORS.get(kind, TOAST_COLORS["info"])
    d.rounded_rectangle((0, 0, int(5 * k) * ss, H - 1), radius=int(3 * k) * ss, fill=acc + (255,))
    cx, r = pad + int(4 * k) * ss + icon // 2, icon // 2
    cy = pad + r if hl else H // 2
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=acc + (255,))
    w = max(2, int(3 * k)) * ss
    dark = (14, 11, 12, 255)
    if kind == "ok":
        d.line([(cx - r * 0.45, cy + r * 0.02), (cx - r * 0.1, cy + r * 0.38), (cx + r * 0.5, cy - r * 0.35)],
               fill=dark, width=w, joint="curve")
    elif kind == "error":
        q = r * 0.4
        d.line([(cx - q, cy - q), (cx + q, cy + q)], fill=dark, width=w)
        d.line([(cx - q, cy + q), (cx + q, cy - q)], fill=dark, width=w)
    else:                                           # warn / info — восклицательный знак
        d.line([(cx, cy - r * 0.5), (cx, cy + r * 0.12)], fill=dark, width=w)
        d.ellipse((cx - w * 0.6, cy + r * 0.32, cx + w * 0.6, cy + r * 0.32 + w * 1.2), fill=dark)
    x = cx + r + pad
    y = (H - text_h) // 2 if not hl else pad - int(2 * k) * ss
    for t in tl:
        d.text((x, y), t, font=f1, fill=(236, 230, 231, 255))
        y += lh1
    if hl:
        y += gap
        for t in hl:
            d.text((x, y), t, font=f2, fill=(190, 182, 184, 255))
            y += lh2
    im = im.resize((max(1, W // ss), max(1, H // ss)), Image.LANCZOS)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGBA2BGRA)


def _ver(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


# ======================================================================
class App:
    def __init__(self, root: tk.Tk, updated_from=None):
        self.root = root
        self.cfg = self.load_config()
        set_lang(self.cfg.get("lang", "ru"))
        self.busy = threading.Lock()          # запись перков и прочие долгие действия
        self.vis_lock = threading.Lock()      # вкл/выкл и смена вида — работают даже во время записи
        self._out_lock = threading.RLock()    # запись в ReShade/окно — по одному потоку за раз
        self._attempt_no = 0                  # растёт с каждым итогом записи (report_result)
        self._judged_same = False             # последняя запись — тот же матч, что и предыдущая
        self._last_diag = {}
        self._names_warned = False            # про скрытые ники говорим плашкой один раз за запуск
        self.watch = None                     # автоскрытие после матча (matchwatch.MatchWatch)
        self.analysis = None          # (geometry, survivors, mapping, hud_bgr)
        self.preview_src = ""
        self.fx_rev = 0
        self.hotkey_handles = []
        self._hotkey_map = {}
        self._kb_hook = None
        self._kb_down = set()
        self._kb_seen = {}                    # когда клавиша последний раз приходила «вниз» (автоповтор)
        self._synthetic_until = 0.0           # до какого времени игнорировать свои же нажатия
        self._synthetic_keys = set()
        self._reload_pending = False
        self._preview_job = None
        self._push_job = None
        self._uiq = queue.Queue()
        self._log_lines = []
        self.tray = None
        self._tray_hint_shown = False
        self._capturing_key = None
        self._capture_timeout = None
        self._last_alpha = None       # где на экране сейчас наш слой ReShade — чтобы не мешал новому снимку
        self.last_capture = None      # для вкладки «Главная»: время, выжившие, расстановка
        self.update_info = None       # (версия, ссылка), если на GitHub есть новее
        self._toast_timer = None
        self._thumbs = []
        self.last_good = None          # отпечаток последнего удачного снимка: тот же ли сейчас матч
        self.last_attempt = None       # итог последней попытки записи (для «Главной»)
        self._keep_until = 0.0         # до какого времени повторное нажатие = «обновить принудительно»
        self._last_why = {}
        root.title(APP_NAME)
        root.resizable(True, True)
        root.rowconfigure(0, weight=1)
        root.columnconfigure(0, weight=1)
        apply_theme(root)
        self.load_images()
        self.outer = None
        self.overlay = None
        self.toast = None
        self.pages = []
        self._was_zoomed = False
        self.obs = obs_server.ObsServer()     # источник «Браузер» для OBS
        if self.cfg.get("obs_output"):
            self.obs.start(self.cfg.get("obs_port", obs_server.DEFAULT_PORT))
        self.build_ui()
        self._apply_initial_geometry()
        root.bind_all("<MouseWheel>", self._on_wheel, add="+")
        root.bind_all("<Shift-MouseWheel>", lambda e: self._on_wheel(e, True), add="+")
        for cls in ("TCombobox", "TSpinbox"):
            root.bind_class(cls, "<MouseWheel>", lambda e: None)   # колесо листает страницу, а не меняет значение
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Unmap>", self.on_unmap)
        root.bind_all("<KeyPress>", self._on_keypress, add="+")
        root.bind("<FocusOut>", self._on_focus_out, add="+")
        root.after(50, self._pump_ui)
        if not os.path.exists(CONFIG_PATH) and os.path.exists(OLD_CONFIG_PATH):
            self.save_config_quiet()                  # перенесли настройки из папки exe в AppData
            self.log(L("Настройки перенесены в ", "Settings moved to ") + DATA_DIR)
        self.apply_hotkeys()
        self.start_tray()
        winutil.listen_show_requests(lambda: self.ui(self.show_window))
        threading.Thread(target=self._reload_watcher, name="reshade-reload", daemon=True).start()
        threading.Thread(target=self._match_watch_loop, name="match-watch", daemon=True).start()
        self.overlay = Overlay(visible_check=self.overlay_allowed)
        self.toast = Overlay(class_name="DBDPerkLayerToast", always_hide_capture=True,
                             visible_check=self.overlay_allowed)
        if self.cfg["output"] == "overlay":
            self.overlay.start()
            self.overlay.set_hide_from_capture(self.cfg["overlay_hide_capture"])
            self.overlay.set_opacity(self.cfg["overlay_opacity"] / 100)
        self.init_game_dir()
        threading.Thread(target=self._startup_clear, daemon=True).start()
        self.load_demo()
        self._remove_stale_old_exe()
        if updated_from:
            self._cleanup_after_update(updated_from)
        elif self.cfg.get("check_updates", True):
            threading.Thread(target=self.check_updates, daemon=True).start()
        if not self.cfg.get("lang_chosen"):
            root.after(400, self.ask_language)
        elif not self.cfg.get("wizard_done"):
            root.after(600, self.open_wizard)
        elif self.cfg["tray_start"] and self.tray:
            root.after(300, self.hide_to_tray)

    @staticmethod
    def overlay_allowed() -> bool:
        """Окно с перками и надпись видны, только когда активна игра или наша программа
        (не висят поверх браузера, рабочего стола и т.п.)."""
        if sys.platform != "win32":
            return True
        return winutil.game_active() or winutil.own_active()

    # ------------------------------------------------------------ потокобезопасный вызов UI
    def ui(self, fn):
        self._uiq.put(fn)

    def _pump_ui(self):
        try:
            while True:
                self._uiq.get_nowait()()
        except queue.Empty:
            pass
        except Exception as e:
            print("ui error:", e)
        self.root.after(50, self._pump_ui)

    # ------------------------------------------------------------ конфиг
    def load_config(self):
        cfg = copy.deepcopy(DEFAULTS)
        src = CONFIG_PATH if os.path.exists(CONFIG_PATH) else OLD_CONFIG_PATH    # переезд из папки exe
        try:
            with open(src, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except FileNotFoundError:
            pass
        except Exception as e:
            print("config error:", e)
        version = tuple(int(x) for x in str(cfg.get("config_version", "0")).split(".") if x.isdigit())
        if version < (1, 5):
            if cfg.get("monitor") in (1, "1"):
                cfg["monitor"] = "auto"           # раньше «1» стоял по умолчанию, теперь — монитор с игрой
            cfg.pop("hotkey_clear", None)
        cfg["config_version"] = APP_VERSION
        try:
            cfg["tab_delay_ms"] = max(TAB_DELAY_RANGE[0], min(TAB_DELAY_RANGE[1], int(cfg["tab_delay_ms"])))
        except (TypeError, ValueError):
            cfg["tab_delay_ms"] = DEFAULTS["tab_delay_ms"]
        for k, v in HOTKEY_DEFAULTS.items():      # TAB/Esc хоткеем быть не могут
            if self.split_combo(str(cfg.get(k) or ""))[1] in ("tab", "esc", str(cfg.get("tab_key", "tab"))):
                cfg[k] = v
        if cfg.get("trigger") not in ("hotkey", "passive"):
            cfg["trigger"] = "hotkey"
        style = copy.deepcopy(core.DEFAULT_STYLE)
        for lay, vals in (cfg.get("style") or {}).items():
            if lay in style:
                style[lay].update({k: v for k, v in vals.items() if k in style[lay]})
        cfg["style"] = style
        if not core.parse_resolution(str(cfg.get("resolution", ""))):
            cfg["resolution"] = "auto"
        if not cfg.get("lang_chosen"):
            cfg["lang"] = system_lang()
        return cfg

    def save_config(self):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, ensure_ascii=False, indent=2)

    def save_config_quiet(self):
        try:
            self.save_config()
        except Exception as e:
            self.log(L("Настройки не сохранены: ", "Settings not saved: ") + str(e))

    def bind_cfg(self, var, key, cast=None, after=None):
        """Переменная виджета сразу пишет значение в конфиг."""
        def on_change(*_):
            try:
                v = var.get()
                self.cfg[key] = cast(v) if cast else v
            except (tk.TclError, ValueError):
                return
            self.save_config_quiet()
            if after:
                after()
        var.trace_add("write", on_change)
        return var

    # ------------------------------------------------------------ картинки
    def load_images(self):
        from PIL import Image, ImageTk
        p = os.path.join(RES_DIR, "assets", "logo.png")
        self.logo_pil = Image.open(p).convert("RGBA") if os.path.exists(p) else None
        if self.logo_pil:
            self._logo_head = ImageTk.PhotoImage(self.logo_pil.resize((58, 58), Image.LANCZOS))
            self._logo_icon = ImageTk.PhotoImage(self.logo_pil.resize((64, 64), Image.LANCZOS))
            self._logo_wiz = ImageTk.PhotoImage(self.logo_pil.resize((88, 88), Image.LANCZOS))
            self.root.iconphoto(True, self._logo_icon)
        ico = os.path.join(RES_DIR, "icon.ico")
        if sys.platform == "win32" and os.path.exists(ico):
            try:
                self.root.iconbitmap(default=ico)
            except Exception:
                pass

    # ------------------------------------------------------------ мелкие виджеты
    def reset_btn(self, parent, cmd):
        b = tk.Label(parent, text="↺", bg=C["panel"], fg=C["muted"], font=("Segoe UI", 11), cursor="hand2")
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.configure(fg=C["accent_hi"]))
        b.bind("<Leave>", lambda e: b.configure(fg=C["muted"]))
        return b

    def hotkey_row(self, parent, row, key, title, note=None, help_text=None):
        ttk.Label(parent, text=title, style="Panel.TLabel").grid(row=row, column=0, sticky="w", pady=3)
        btn = tk.Label(parent, text=pretty_key(self.cfg[key]), bg=C["field"], fg=C["bone"], font=F_BOLD,
                       width=14, relief="flat", bd=0, padx=6, pady=4, cursor="hand2",
                       highlightthickness=1, highlightbackground=C["border"], highlightcolor=C["accent"])
        btn.grid(row=row, column=1, sticky="w", padx=8, pady=3)
        btn.bind("<Button-1>", lambda e: self.start_key_capture(key, btn))
        self.reset_btn(parent, lambda: self.set_hotkey(key, HOTKEY_DEFAULTS[key], btn)).grid(row=row, column=2, padx=(0, 6))
        if help_text:
            help_icon(parent, help_text).grid(row=row, column=3, padx=(0, 6))
        if note:
            ttk.Label(parent, text=note, style="Muted.TLabel").grid(row=row, column=4, sticky="w")
        self.hotkey_widgets[key] = btn

    def check(self, parent, text, key, help_text=None, after=None, pady=1):
        """Галочка, сразу связанная с настройкой, и (по желанию) значок «?» с объяснением."""
        row = ttk.Frame(parent, style="Panel.TFrame")
        row.pack(anchor="w", fill="x", pady=pady)
        var = self.bind_cfg(tk.BooleanVar(value=self.cfg[key]), key, bool, after=after)
        ttk.Checkbutton(row, text=text, variable=var).pack(side="left")
        if help_text:
            help_icon(row, help_text).pack(side="left", padx=(6, 0))
        return var

    def start_key_capture(self, key, btn):
        if self._capturing_key:
            k0, b0 = self._capturing_key
            b0.configure(text=pretty_key(self.cfg[k0]), highlightbackground=C["border"], bg=C["field"])
        self._capturing_key = (key, btn)
        self.remove_hotkeys()        # чтобы нажатие не сработало как хоткей
        btn.configure(text=L("нажмите клавишу…", "press a key…"), highlightbackground=C["accent_hi"], bg=C["accent_lo"])
        btn.focus_set()
        if self._capture_timeout:
            self.root.after_cancel(self._capture_timeout)
        # не нажали ничего за 10 секунд — отменяем, иначе хоткеи так и останутся выключенными
        self._capture_timeout = self.root.after(10000, self.cancel_key_capture)
        self.status(L("Нажмите нужную клавишу (можно с Ctrl/Shift/Alt). Esc — отмена, Backspace — убрать.",
                      "Press the key (Ctrl/Shift/Alt allowed). Esc — cancel, Backspace — clear."))

    def _on_keypress(self, e):
        if not self._capturing_key:
            return
        key, btn = self._capturing_key
        name = keysym_to_name(e.keysym)
        if sys.platform == "win32" and getattr(e, "keycode", None) in VK_NUMPAD:
            name = VK_NUMPAD[e.keycode]          # NumPad отличаем от цифр верхнего ряда
        elif e.keysym.startswith("KP_"):          # NumPad по имени (в т.ч. с выключенным NumLock)
            kp = e.keysym[3:].lower()
            name = {"multiply": "num multiply", "add": "num plus", "subtract": "num minus",
                    "decimal": "num decimal", "delete": "num decimal", "divide": "num divide",
                    "insert": "num 0", "end": "num 1", "down": "num 2", "next": "num 3", "left": "num 4",
                    "begin": "num 5", "right": "num 6", "home": "num 7", "up": "num 8", "prior": "num 9",
                    "enter": ""}.get(kp, f"num {kp}" if kp.isdigit() else name)
        if name is None:            # нажали только модификатор — ждём основную клавишу
            return "break"
        if name == "esc":
            self._finish_capture(None)
            return "break"
        if name in ("tab", self.cfg.get("tab_key", "tab")):
            self.status(L("TAB открывает меню в игре — его нельзя сделать хоткеем.",
                          "TAB opens the in-game menu — it can't be a hotkey."))
            return "break"
        if e.keysym.lower() == "backspace":
            self._finish_capture("" if key != "hotkey_capture" else None)
            return "break"
        if name == "":
            self.status(L("Эту клавишу назначить нельзя — выберите другую.", "This key can't be used — pick another one."))
            return "break"
        mods = []
        if e.state & 0x4:
            mods.append("ctrl")
        if e.state & 0x1:
            mods.append("shift")
        if e.state & (0x20000 if sys.platform == "win32" else 0x8):
            mods.append("alt")
        self._finish_capture("+".join(mods + [name]))
        return "break"

    def cancel_key_capture(self):
        if self._capturing_key:
            self._finish_capture(None)

    def _on_focus_out(self, _e=None):
        # ушли из окна программы (например, в игру), не нажав клавишу, — отменяем назначение
        if self._capturing_key:
            self.root.after(150, lambda: self.root.focus_get() is None and self.cancel_key_capture())

    def _finish_capture(self, combo):
        key, btn = self._capturing_key
        self._capturing_key = None
        if self._capture_timeout:
            self.root.after_cancel(self._capture_timeout)
            self._capture_timeout = None
        try:
            btn.configure(highlightbackground=C["border"], bg=C["field"])
        except tk.TclError:          # кнопку уже пересоздали (смена языка и т.п.)
            btn = self.hotkey_widgets.get(key)
        if combo is not None:
            others = {k: self.cfg[k] for k in HOTKEY_DEFAULTS if k != key}
            if combo and combo in others.values():
                self.status(L("Эта клавиша уже занята другим действием.", "That key is already used by another action."))
                sound.play("error", self.cfg["sound_volume"], self.cfg["sound"])
                combo = None
        if combo is not None and btn is not None:
            self.set_hotkey(key, combo, btn)
        else:
            if btn is not None:
                try:
                    btn.configure(text=pretty_key(self.cfg[key]))
                except tk.TclError:
                    pass
            self.apply_hotkeys()

    def set_hotkey(self, key, combo, btn):
        self.cfg[key] = combo
        btn.configure(text=pretty_key(combo))
        self.save_config_quiet()
        self.apply_hotkeys()
        self.update_keys_label()
        if key == "reload_key":
            self.install(force=False, announce=False)
        self.status(L("Сохранено: ", "Saved: ") + pretty_key(combo))

    # ------------------------------------------------------------ UI
    def build_ui(self):
        if self._capturing_key:
            self._capturing_key = None
            if self._capture_timeout:
                self.root.after_cancel(self._capture_timeout)
                self._capture_timeout = None
            self.apply_hotkeys()
        self._was_wide = False                 # окно было не уже содержимого — после пересборки можно подрасти
        if self.outer is not None:
            try:
                self._was_wide = self.root.winfo_width() >= self.root.winfo_reqwidth() - 4
            except tk.TclError:
                pass
            self.outer.destroy()
        c = self.cfg
        self.hotkey_widgets = {}
        outer = ttk.Frame(self.root, padding=(14, 10, 14, 6))
        outer.grid(row=0, column=0, sticky="nsew")
        outer.rowconfigure(1, weight=1)
        outer.columnconfigure(0, weight=1)
        self.outer = outer

        # --- шапка
        head = ttk.Frame(outer)
        head.grid(row=0, column=0, sticky="we", pady=(0, 10))
        if self.logo_pil:
            tk.Label(head, image=self._logo_head, bg=C["bg"]).pack(side="left", padx=(0, 12))
        tbox = ttk.Frame(head); tbox.pack(side="left")
        ttk.Label(tbox, text="DBD PERK LAYER", style="Head.TLabel").pack(anchor="w")
        ttk.Label(tbox, text=L("перки выживших рядом с их аватарками", "survivor perks next to their portraits"),
                  style="Sub.TLabel").pack(anchor="w")
        hk = ttk.Frame(head); hk.pack(side="right", anchor="e")
        self.lbl_keys = tk.Label(hk, bg=C["bg"], fg=C["muted"], font=F_SMALL, justify="right")
        self.lbl_keys.pack(anchor="e")
        hb = ttk.Frame(hk); hb.pack(anchor="e", pady=(6, 0))
        lang_box = tk.Frame(hb, bg=C["border"], padx=1, pady=1)
        lang_box.pack(side="left", padx=(0, 8))
        for code, _name, short in LANGS:
            on = self.cfg["lang"] == code
            b = tk.Label(lang_box, text=short, width=3, pady=5, font=F_TAB, cursor="hand2",
                         bg=C["accent"] if on else C["panel2"], fg=C["bone"] if on else C["muted"])
            b.pack(side="left")
            b.bind("<Button-1>", lambda e, c=code: self.set_language(c))
            if not on:
                b.bind("<Enter>", lambda e, w=b: w.configure(fg=C["bone"]))
                b.bind("<Leave>", lambda e, w=b: w.configure(fg=C["muted"]))
        self.btn_update = ttk.Button(hb, style="Accent.TButton", command=self.start_update)
        if self.update_info:
            self.btn_update.configure(text="⬆ " + L(f"Обновить до {self.update_info[0]}", f"Update to {self.update_info[0]}"))
            self.btn_update.pack(side="left", padx=(0, 8))
        self.btn_tray = ttk.Button(hb, text=L("Свернуть в трей", "Minimize to tray"), command=self.hide_to_tray)
        self.btn_tray.pack(side="left")
        if not self.tray and getattr(self, "_tray_failed", False):
            self.btn_tray.state(["disabled"])

        self.var_lang = tk.StringVar(value=c["lang"])
        nb = ttk.Notebook(outer)
        nb.grid(row=1, column=0, sticky="nsew")
        self.pages = [ScrollPage(nb) for _ in range(4)]
        home, look, game, sett = (p.body for p in self.pages)
        logf = ttk.Frame(nb, padding=10)
        for page, text in zip(self.pages + [logf], (L("ГЛАВНАЯ", "HOME"), L("ВНЕШНИЙ ВИД", "LAYOUT"), L("ИГРА", "GAME"),
                                                    L("НАСТРОЙКИ", "SETTINGS"), L("ЖУРНАЛ", "LOG"))):
            nb.add(page, text=text)
        self.nb = nb
        nb.bind("<<NotebookTabChanged>>", lambda e: (self.cancel_key_capture(), self.refresh_home()))

        self._build_home(home)
        self._build_look(look)
        self._build_game(game)
        self._build_settings(sett)

        lw = tk.Frame(logf, bg=C["border"], padx=1, pady=1); lw.pack(fill="both", expand=True)
        self.txt = tk.Text(lw, height=20, width=96, font=("Consolas", 9), bg=C["field"], fg=C["text"],
                           insertbackground=C["bone"], relief="flat", bd=6, selectbackground=C["accent"])
        sb = ttk.Scrollbar(lw, command=self.txt.yview)
        self.txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.txt.pack(side="left", fill="both", expand=True)
        self.txt.insert("end", "".join(self._log_lines))
        self.txt.see("end")

        # --- подвал
        foot = ttk.Frame(outer)
        foot.grid(row=2, column=0, sticky="we", pady=(8, 0))
        self.lbl_status = tk.Label(foot, text="", bg=C["bg"], fg=C["muted"], font=F_SMALL, anchor="w")
        self.lbl_status.pack(side="left")
        link = tk.Label(foot, text="twitch.tv/who_yasha", bg=C["bg"], fg=C["muted"], font=F_SMALL, cursor="hand2")
        link.pack(side="right")
        tk.Label(foot, text=f"v{APP_VERSION}  ·  by {AUTHOR}  ·", bg=C["bg"], fg="#5e5355", font=F_SMALL).pack(side="right", padx=(0, 4))
        link.bind("<Button-1>", lambda e: webbrowser.open(AUTHOR_URL))
        link.bind("<Enter>", lambda e: link.configure(fg=C["accent_hi"], font=F_SMALL + ("underline",)))
        link.bind("<Leave>", lambda e: link.configure(fg=C["muted"], font=F_SMALL))
        self.update_keys_label()
        self.refresh_status()
        self.refresh_presets()

    # ======================= ГЛАВНАЯ
    def _build_home(self, home):
        c = self.cfg
        o, f = card(home, L("Состояние", "Status"))
        o.pack(fill="x", pady=(0, 8))
        r = ttk.Frame(f, style="Panel.TFrame"); r.pack(fill="x")
        self.home_dot = tk.Label(r, text="●", bg=C["panel"], fg=C["muted"], font=("Segoe UI", 18))
        self.home_dot.pack(side="left", padx=(0, 8))
        tb = ttk.Frame(r, style="Panel.TFrame"); tb.pack(side="left", fill="x", expand=True)
        self.home_state = tk.Label(tb, text="", bg=C["panel"], fg=C["bone"], font=("Bahnschrift SemiBold", 13), anchor="w")
        self.home_state.pack(anchor="w")
        self.home_detail = tk.Label(tb, text="", bg=C["panel"], fg=C["muted"], font=F_BODY, anchor="w", justify="left",
                                    wraplength=760)
        self.home_detail.pack(anchor="w")
        self.home_fix = ttk.Frame(f, style="Panel.TFrame"); self.home_fix.pack(anchor="w")

        row = ttk.Frame(home); row.pack(fill="x", pady=(0, 8))
        o, f = card(row, L("Как записывать перки", "How to capture perks"))
        o.pack(side="left", fill="both", expand=True, padx=(0, 8))
        self.var_trigger = tk.StringVar(value=c["trigger"])
        for value, text, tip in (
                ("hotkey", L(f"По хоткею {pretty_key(c['hotkey_capture'])} — программа сама жмёт TAB",
                             f"With {pretty_key(c['hotkey_capture'])} — the app presses TAB itself"),
                 L(f"Нажимаете {pretty_key(c['hotkey_capture'])} в матче — программа открывает TAB, делает снимок и "
                   "закрывает меню. Перки обновляются, только когда вы этого хотите.",
                   f"Press {pretty_key(c['hotkey_capture'])} in a match — the app opens TAB, takes a shot and closes the "
                   "menu. Perks update only when you want them to.")),
                ("passive", L("Сам открываю TAB — программа ничего не жмёт", "I open TAB myself — the app presses nothing"),
                 L("Программа ничего не нажимает за вас. Она замечает, что вы открыли TAB, и делает снимки до и во время "
                   "меню. Перки обновляются каждый раз, когда вы смотрите TAB. Неудачные снимки (рано открыли, аватарки "
                   "закрыты значками) ничего не меняют.",
                   "The app presses nothing for you. It notices when you open TAB and takes shots before and during the "
                   "menu. Perks update every time you look at TAB. Bad shots (too early, portraits covered by icons) "
                   "change nothing."))):
            rr = ttk.Frame(f, style="Panel.TFrame"); rr.pack(anchor="w", pady=1)
            ttk.Radiobutton(rr, text=text, value=value, variable=self.var_trigger,
                            command=self.on_trigger_changed).pack(side="left")
            help_icon(rr, tip).pack(side="left", padx=(6, 0))
        ttk.Label(f, style="Muted.TLabel", justify="left", wraplength=700, text=L(
            "Во втором режиме откройте TAB в матче, как обычно, — перки запишутся сами.",
            "In the second mode just open TAB in a match as usual — the perks are captured by themselves.") + " " + (
            L("Программа не отправляет игре никаких нажатий, кроме клавиши перезагрузки ReShade.",
              "The app sends no key presses to the game except the ReShade reload key.") if c["output"] == "reshade" else
            L("Программа не отправляет игре никаких нажатий.", "The app sends no key presses to the game."))
                  ).pack(anchor="w", pady=(4, 0))

        o, f = card(row, L("Перки в игре", "Perks in game"))
        o.pack(side="left", fill="both")
        self.home_vis = tk.Label(f, text="", bg=C["panel"], fg=C["ok"], font=F_BOLD, anchor="w")
        self.home_vis.pack(anchor="w", pady=(0, 4))
        self.btn_vis = ttk.Button(f, command=lambda: self.run_quick(self.toggle_visibility), width=20)
        self.btn_vis.pack(anchor="w", ipady=3)
        self.btn_layout = ttk.Button(f, command=lambda: self.run_quick(self.toggle_layout), width=20)
        self.btn_layout.pack(anchor="w", pady=(6, 0))
        self.home_keys = ttk.Label(f, style="Muted.TLabel", justify="left")
        self.home_keys.pack(anchor="w", pady=(6, 0))

        o, f = card(home, L("Последняя запись", "Last capture"))
        o.pack(fill="both", expand=True)
        self.home_last = ttk.Frame(f, style="Panel.TFrame")
        self.home_last.pack(fill="both", expand=True)
        self.update_vis_button()           # заодно заполняет всю вкладку

    def on_trigger_changed(self):
        mode = self.var_trigger.get()
        if mode == self.cfg["trigger"]:
            return
        self.cfg["trigger"] = mode
        self.save_config_quiet()
        self.apply_hotkeys()
        self.log(L("Записывать перки: ", "Capture: ") + (L("когда открываю TAB сам", "when I open TAB myself") if mode == "passive"
                                                      else L("по хоткею ", "with hotkey ") + pretty_key(self.cfg["hotkey_capture"])))
        tab = self.nb.index("current")
        self.build_ui()
        self.nb.select(tab)
        self._grow_to_fit()

    def home_issues(self):
        """[(уровень bad/warn, текст, [(кнопка, действие)])] — что мешает работе."""
        c, out = self.cfg, []
        if self._kb_hook is None:
            out.append(("bad", L("Хоткеи не работают: не удалось перехватить клавиатуру. Запустите программу ещё раз.",
                                 "Hotkeys don't work: keyboard hook failed. Restart the app."), []))
        if c["output"] == "reshade":
            g = c.get("game_dir", "")
            go_game = (L("Вкладка «Игра»", "“Game” tab"), lambda: self.nb.select(2))
            if not g or not gp.game_exe_in(g):
                out.append(("bad", L("Игра не найдена — укажите папку «Dead by Daylight».",
                                     "Game not found — pick the “Dead by Daylight” folder."),
                            [(L("Найти автоматически", "Auto-detect"), lambda: self.auto_find()), go_game]))
            elif not gp.reshade_installed(g):
                out.append(("bad", L("ReShade не установлен в папке игры. Установите его или выберите режим «Окном поверх игры».",
                                     "ReShade is not installed in the game folder. Install it or switch to the overlay window mode."),
                            [(L("Сайт ReShade", "ReShade website"), lambda: webbrowser.open("https://reshade.me")), go_game]))
            else:
                sd, _ = gp.reshade_dirs(g)
                ini, cur = self.ini_reload_value()
                presets = gp.find_presets(g)
                missing = [p for p in presets if not gp.preset_has_effect(p)]
                if (not os.path.exists(os.path.join(sd, FX_NAME)) or (ini and cur != self.wanted_reload_value())
                        or missing):
                    out.append(("warn", L("Шейдер или пресеты ReShade настроены не до конца.",
                                          "The ReShade shader or presets are not fully set up."),
                                [(L("Исправить", "Fix it"), lambda: self.install(force=True, announce=True)), go_game]))
                elif not ini:
                    out.append(("warn", L("ReShade.ini ещё нет — запустите игру с ReShade один раз.",
                                          "No ReShade.ini yet — run the game with ReShade once."), []))
        if winutil.dbd_fullscreen_mode() == 0 and (c["output"] == "overlay" or c["toast"]):
            out.append(("warn" if c["output"] == "overlay" else "info",
                        (L("В настройках DBD стоит «Полноэкранный» режим — окно с перками не будет видно. "
                           "Переключите на «Оконный без рамки».",
                           "DBD is set to exclusive “Fullscreen” — the perk window won't be visible. "
                           "Switch to “Borderless windowed”.") if c["output"] == "overlay" else
                         L("В настройках DBD стоит «Полноэкранный» режим — надпись после записи не будет видна. "
                           "Переключите на «Оконный без рамки».",
                           "DBD is set to exclusive “Fullscreen” — the on-screen note won't be visible. "
                           "Switch to “Borderless windowed”.")),
                        []))
        if not c.get("layer_visible", True):
            out.append(("warn", L(f"Перки выключены — включите кнопкой справа или {pretty_key(c['hotkey_toggle'])}.",
                                  f"Perks are turned off — turn them on with the button or {pretty_key(c['hotkey_toggle'])}."), []))
        return out

    def refresh_home(self):
        try:
            if not (getattr(self, "home_last", None) and self.home_last.winfo_exists()):
                return
        except tk.TclError:
            return
        c = self.cfg
        issues = self.home_issues()
        bad = [i for i in issues if i[0] == "bad"]
        warn = [i for i in issues if i[0] == "warn"]
        how = (L("Зайдите в матч и откройте TAB — перки запишутся сами.", "Join a match and open TAB — perks are captured by themselves.")
               if c["trigger"] == "passive" else
               L(f"Зайдите в матч и нажмите {pretty_key(c['hotkey_capture'])} — перки появятся у аватарок.",
                 f"Join a match and press {pretty_key(c['hotkey_capture'])} — perks appear next to the portraits."))
        if bad:
            self.home_dot.configure(fg=C["bad"])
            self.home_state.configure(text=L("Нужна настройка", "Setup needed"))
        elif warn:
            self.home_dot.configure(fg=C["warn"])
            self.home_state.configure(text=L("Почти готово", "Almost ready"))
        else:
            self.home_dot.configure(fg=C["ok"])
            self.home_state.configure(text=L("Готово к работе", "Ready"))
        lines = [t for _, t, _ in issues] or [how]
        mode = L("Режим: ReShade", "Mode: ReShade") if c["output"] == "reshade" else L("Режим: окно поверх игры", "Mode: overlay window")
        self.home_detail.configure(text="\n".join(lines) + "\n" + mode + ".")
        for w in self.home_fix.winfo_children():
            w.destroy()
        btns = [b for _, _, bl in issues for b in bl]
        seen = set()
        for text, fn in btns:
            if text in seen:
                continue
            seen.add(text)
            ttk.Button(self.home_fix, text=text, command=lambda f=fn: (f(), self.root.after(300, self.refresh_home))).pack(
                side="left", padx=(0, 6), pady=(6, 0))
        self.btn_layout.configure(text=L("Вид: ", "Layout: ") + (L("ромб", "diamond") if c["layout"] == "diamond" else L("строка", "row")))
        keys = []
        if c["hotkey_toggle"]:
            keys.append(f"{pretty_key(c['hotkey_toggle'])} — " + L("вкл / выкл", "on / off"))
        if c["hotkey_layout"]:
            keys.append(f"{pretty_key(c['hotkey_layout'])} — " + L("сменить вид", "switch layout"))
        self.home_keys.configure(text="\n".join(keys))
        self._fill_last_capture()

    def _fill_last_capture(self):
        from PIL import Image, ImageTk
        import ocr
        box = self.home_last
        for w in box.winfo_children():
            w.destroy()
        self._thumbs = []
        lc = self.last_capture
        la = self.last_attempt
        if la and la["kind"] != "ok":
            col = {"error": C["bad"], "warn": C["warn"]}.get(la["kind"], C["muted"])
            tk.Label(box, text=f"{la['time']} · {la['title']}" + (f"\n{la['hint']}" if la["hint"] else ""),
                     bg=C["panel"], fg=col, font=F_BODY, justify="left", anchor="w", wraplength=820).pack(anchor="w", pady=(0, 6))
        if not lc:
            ttk.Label(box, style="Panel.TLabel", text=L("Перки ещё не записывались. Здесь появится, кто какие перки взял.",
                                                        "No capture yet. You'll see who took which perks here.")).pack(anchor="w")
            return
        src = {"capture": L("в игре", "in game"), "files": L("ваши скриншоты", "your screenshots")}.get(lc["src"], lc["src"])
        ttk.Label(box, style="Muted.TLabel", text=f"{lc['time']} · {src}").pack(anchor="w", pady=(0, 4))
        bg = np.array([int(C["panel"][i:i + 2], 16) for i in (5, 3, 1)], np.float32)     # BGR панели
        n = 34
        for j, (i, sc, _) in enumerate(lc["mapping"]):
            sv = lc["survivors"][i]
            r = ttk.Frame(box, style="Panel.TFrame"); r.pack(fill="x", pady=1)
            tk.Label(r, text=f"{j + 1}", width=2, bg=C["panel"], fg=C["muted"], font=F_BOLD).pack(side="left")
            for k in range(4):
                p = sv["perks"][k]
                if p is None:
                    tk.Label(r, text="·", width=4, bg=C["panel"], fg=C["border"], font=F_BOLD).pack(side="left")
                    continue
                a = p[:, :, 3:4].astype(np.float32) / 255
                rgb = (p[:, :, :3].astype(np.float32) * a + bg * (1 - a)).astype(np.uint8)
                im = Image.fromarray(cv2.cvtColor(cv2.resize(rgb, (n, n), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB))
                ph = ImageTk.PhotoImage(im)
                self._thumbs.append(ph)
                tk.Label(r, image=ph, bg=C["panel"]).pack(side="left", padx=1)
            name = ocr.clean_nick(sv.get("name", ""), sv.get("hud_name")) or L(f"Игрок {j + 1}", f"Player {j + 1}")
            extra = ""
            if j in lc.get("weak", []):
                extra = L("  · не уверен, чей это слот", "  · not sure whose slot this is")
            if sv.get("self"):
                extra = (L("  · это вы (перки скрыты)", "  · you (perks hidden)") if self.cfg["hide_self"]
                         else L("  · это вы", "  · you"))
            tk.Label(r, text=name, bg=C["panel"], fg=C["bone"], font=F_BOLD).pack(side="left", padx=(10, 0))
            tk.Label(r, text=extra, bg=C["panel"], fg=C["muted"], font=F_BODY).pack(side="left")

    # ======================= ВНЕШНИЙ ВИД
    def _build_look(self, look):
        c = self.cfg
        left = ttk.Frame(look); left.grid(row=0, column=0, sticky="n", padx=(0, 12))
        right = ttk.Frame(look); right.grid(row=0, column=1, sticky="n")

        o, f = card(left, L("Расположение", "Placement"))
        o.pack(fill="x", pady=(0, 8))
        self.var_layout = tk.StringVar(value=c["layout"])
        names = {"diamond": L("Ромб слева от аватарки", "Diamond left of portrait"),
                 "row": L("Строка под ником", "Row under the name")}
        for key in core.LAYOUT_NAMES:
            ttk.Radiobutton(f, text=names[key], value=key, variable=self.var_layout,
                            command=self.on_layout_changed).pack(anchor="w", pady=1)

        o, f = card(left, L("Разрешение экрана в игре", "In-game screen resolution"))
        o.pack(fill="x", pady=(0, 8))
        auto_lbl = L("Авто (по снимку экрана)", "Auto (from screenshot)")
        self._res_auto_lbl = auto_lbl
        self.var_res = tk.StringVar(value=auto_lbl if c["resolution"] == "auto" else c["resolution"])
        cb = ttk.Combobox(f, textvariable=self.var_res, values=[auto_lbl] + core.RESOLUTIONS[1:], width=28)
        cb.pack(anchor="w")
        cb.bind("<<ComboboxSelected>>", lambda e: self.on_resolution_changed())
        cb.bind("<Return>", lambda e: self.on_resolution_changed())
        ttk.Label(f, text=L("«Авто» берёт размер снимка экрана. Укажите вручную,\nесли игра идёт не в разрешении монитора.",
                            "“Auto” uses the screenshot size. Set it manually if the\ngame doesn't run at the monitor resolution."),
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(4, 0))

        o, f = card(left, L("Размер и положение перков", "Perk size and position"))
        o.pack(fill="x", pady=(0, 8))
        self.style_vars = {}
        labels = [("size", L("Размер перков", "Perk size")), ("gap", L("Расстояние между перками", "Spacing")),
                  ("dx", L("Сдвиг  ←  влево / вправо  →", "Offset  ←  left / right  →")),
                  ("dy", L("Сдвиг  ↑  вверх / вниз  ↓", "Offset  ↑  up / down  ↓"))]
        st = c["style"][c["layout"]]
        grid = ttk.Frame(f, style="Panel.TFrame"); grid.pack(fill="x")
        for r, (key, text) in enumerate(labels):
            lo, hi = core.STYLE_LIMITS[key]
            v = tk.IntVar(value=int(round(st[key])))
            self.style_vars[key] = v
            ttk.Label(grid, text=text, style="Panel.TLabel").grid(row=r * 2, column=0, columnspan=5, sticky="w", pady=(4 if r else 0, 0))
            red_scale(grid, v, lo, hi, lambda _v, k=key: self.on_style_changed(k), length=200).grid(row=r * 2 + 1, column=0, sticky="w")
            ttk.Button(grid, text="−", style="Small.TButton", command=lambda k=key: self.nudge(k, -1)).grid(row=r * 2 + 1, column=1, padx=(6, 2))
            ttk.Button(grid, text="+", style="Small.TButton", command=lambda k=key: self.nudge(k, +1)).grid(row=r * 2 + 1, column=2)
            tk.Label(grid, textvariable=v, width=5, anchor="e", bg=C["panel"], fg=C["bone"], font=F_BOLD).grid(row=r * 2 + 1, column=3)
            self.reset_btn(grid, lambda k=key: self.reset_style_key(k)).grid(row=r * 2 + 1, column=4, padx=(6, 0))
        ttk.Label(f, text=L("↺ — вернуть значение по умолчанию. Значения в пикселях\nдля 2560×1440, под другое разрешение пересчитываются сами.",
                            "↺ — reset to default. Values are pixels at 2560×1440\nand are rescaled automatically for other resolutions."),
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(6, 0))

        bf = ttk.Frame(left); bf.pack(fill="x")
        ttk.Button(bf, text=L("Сбросить всё", "Reset all"), command=self.reset_style).pack(side="left", padx=(0, 6))
        ttk.Button(bf, text=L("Отправить в игру", "Send to game"), style="Accent.TButton",
                   command=lambda: self.run_bg(self.push_to_game)).pack(side="left")
        self.var_live = self.bind_cfg(tk.BooleanVar(value=c.get("live_push", False)), "live_push", bool)
        if c["output"] == "reshade":      # в режиме окна слой и так обновляется мгновенно
            lv = ttk.Frame(left, style="Panel.TFrame", padding=(8, 4)); lv.pack(fill="x", pady=(8, 0))
            ttk.Checkbutton(lv, text=L("Сразу обновлять слой в игре при изменении", "Update the in-game layer live"),
                            variable=self.var_live).pack(anchor="w")

        tr = ttk.Frame(right); tr.pack(fill="x", pady=(0, 4))
        self.preview_title = ttk.Label(tr, text=L("ПРЕВЬЮ", "PREVIEW"), font=F_TAB, foreground=C["muted"])
        self.preview_title.pack(side="left")
        full = tk.Label(tr, text=L("открыть в полном размере ⤢", "open full size ⤢"), bg=C["bg"], fg=C["muted"],
                        font=F_SMALL, cursor="hand2")
        full.pack(side="right")
        full.bind("<Button-1>", lambda e: self.open_full_preview())
        full.bind("<Enter>", lambda e: full.configure(fg=C["accent_hi"]))
        full.bind("<Leave>", lambda e: full.configure(fg=C["muted"]))
        pv = tk.Frame(right, bg=C["accent"], padx=2, pady=2); pv.pack()
        self.preview = tk.Label(pv, bg=C["field"], fg=C["muted"], text=L("Загрузка превью…", "Loading preview…"),
                                width=60, height=26, font=F_BODY)
        self.preview.pack()
        self.lbl_scale = ttk.Label(right, text="", style="Sub.TLabel")
        self.lbl_scale.pack(anchor="w", pady=(4, 0))
        if self.analysis:
            self.root.after(100, self.refresh_preview)

    # ======================= ИГРА
    def _build_game(self, game):
        c = self.cfg
        self.status_rows = None
        self.presets_box = None
        o, f = card(game, L("Как показывать перки", "How to show the perks"))
        o.pack(fill="x", pady=(0, 8))
        self.var_output = tk.StringVar(value=c["output"])
        mr = ttk.Frame(f, style="Panel.TFrame"); mr.pack(fill="x")
        ttk.Radiobutton(mr, text=L("Через ReShade", "Via ReShade"), value="reshade", variable=self.var_output,
                        command=self.on_output_changed).pack(side="left", padx=(0, 24))
        ttk.Radiobutton(mr, text=L("Окном поверх игры (без ReShade)", "Overlay window (no ReShade)"), value="overlay",
                        variable=self.var_output, command=self.on_output_changed).pack(side="left")
        ttk.Label(f, style="Muted.TLabel", justify="left", text=L(
            "ReShade — перки рисуются внутри игры, видны в любом режиме экрана с ReShade.\n"
            "Окно поверх игры — ничего ставить не нужно, слой обновляется мгновенно; нужен режим «Оконный без рамки».",
            "ReShade — perks are drawn inside the game by ReShade.\n"
            "Overlay window — nothing to install, updates instantly; needs “Borderless windowed” mode.")).pack(anchor="w", pady=(6, 0))
        if c["output"] == "overlay":
            self._build_game_overlay(game)
            return
        o, f = card(game, L("Папка с игрой", "Game folder"))
        o.pack(fill="x", pady=(0, 8))
        row = ttk.Frame(f, style="Panel.TFrame"); row.pack(fill="x")
        self.var_dir = tk.StringVar(value=c["game_dir"])
        ent = ttk.Entry(row, textvariable=self.var_dir, width=60)
        ent.pack(side="left", fill="x", expand=True)
        ent.bind("<Return>", lambda e: self.set_game_dir(self.var_dir.get(), announce=True))
        ttk.Button(row, text=L("Обзор…", "Browse…"), command=self.pick_dir).pack(side="left", padx=(6, 0))
        ttk.Button(row, text=L("Найти автоматически", "Auto-detect"), command=self.auto_find).pack(side="left", padx=(6, 0))
        help_icon(row, L("Достаточно указать папку «Dead by Daylight» (например, A:\\SteamLibrary\\steamapps\\common\\Dead by Daylight) —\n"
                         "программа сама найдёт Binaries\\Win64, ReShade и папку шейдеров.",
                         "Just pick the “Dead by Daylight” folder (e.g. A:\\SteamLibrary\\steamapps\\common\\Dead by Daylight) —\n"
                         "the app finds Binaries\\Win64, ReShade and the shader folder by itself.")).pack(side="left", padx=(6, 0))

        o, f = card(game, L("Состояние", "Status"))
        o.pack(fill="x", pady=(0, 8))
        self.status_rows = {}
        grid = ttk.Frame(f, style="Panel.TFrame"); grid.pack(fill="x")
        grid.columnconfigure(2, weight=1)
        grid.columnconfigure(5, weight=1)
        cells = [("game", L("Игра", "Game"), 0, 0, 5), ("reshade", "ReShade", 1, 0, 1),
                 ("shader", L("Шейдер DBD Perk Layer", "DBD Perk Layer shader"), 1, 3, 1),
                 ("reload", L("Клавиша перезагрузки ReShade", "ReShade reload key"), 2, 0, 1)]
        for key, text, r, col, span in cells:
            dot = tk.Label(grid, text="●", bg=C["panel"], fg=C["muted"], font=("Segoe UI", 10))
            dot.grid(row=r, column=col, sticky="w", pady=1)
            tk.Label(grid, text=text, bg=C["panel"], fg=C["bone"], font=F_BOLD, anchor="w").grid(
                row=r, column=col + 1, sticky="w", padx=(4, 10))
            val = tk.Label(grid, text="—", bg=C["panel"], fg=C["muted"], font=F_BODY, anchor="w", justify="left",
                           wraplength=620 if span > 1 else 230)
            val.grid(row=r, column=col + 2, columnspan=span, sticky="w", padx=(0, 14))
            self.status_rows[key] = (dot, val)
        ttk.Button(grid, text=L("Переустановить шейдер", "Reinstall shader"),
                   command=lambda: self.install(force=True, announce=True)).grid(row=2, column=3, columnspan=3, sticky="w")

        o, f = card(game, L("Пресеты ReShade", "ReShade presets"))
        o.pack(fill="x", pady=(0, 8))
        self.presets_box = ttk.Frame(f, style="Panel.TFrame")
        self.presets_box.pack(fill="x", pady=(0, 4))
        pr = ttk.Frame(f, style="Panel.TFrame"); pr.pack(fill="x")
        ttk.Button(pr, text=L("Включить во всех пресетах", "Enable in all presets"), style="Accent.TButton",
                   command=lambda: self.enable_presets(announce=True)).pack(side="left")
        help_icon(pr, L("Эффект должен быть включён в КАЖДОМ пресете, которым вы пользуетесь. Программа включает его сама\n"
                        "и ставит последним в списке (чтобы цветокоррекция не перекрашивала перки).",
                        "The effect must be enabled in EVERY preset you use. The app enables it for you and puts it\n"
                        "last in the list (so colour grading doesn't tint the perks).")).pack(side="left", padx=(6, 0))
        ttk.Label(pr, text=L("  Делайте это при закрытой игре: ReShade с Auto Save может перезаписать пресет.",
                             "  Do this with the game closed: ReShade with Auto Save may overwrite the preset."),
                  style="Muted.TLabel").pack(side="left")

        self._build_obs_card(game)

    def _build_obs_card(self, game):
        c = self.cfg
        o, f = card(game, L("Перки для OBS", "Perks for OBS"))
        o.pack(fill="x", pady=(8, 0) if c["output"] == "overlay" else 0)
        self.var_obs_flag = self.check(f, L("Показывать перки зрителям через OBS", "Show the perks to viewers via OBS"), "obs_output",
                   L("Отдельный слой с перками для OBS — поверх захвата игры. Зрители видят перки, даже если окно "
                     "с перками скрыто от стрима или OBS снимает игру через «Захват игры». Слой сам реагирует на "
                     "запись перков, хоткей вкл/выкл и смену вида.",
                     "A separate perk layer for OBS, above the game capture. Viewers see the perks even if the perk "
                     "window is hidden from the stream or OBS uses “Game Capture”. The layer follows captures, "
                     "the on/off hotkey and layout switches by itself.")
                   + (" " + L("В режиме ReShade перки и так видны на стриме — включайте, только если нужен отдельный слой.",
                              "In ReShade mode the perks are already on stream — enable only if you want a separate layer.")
                      if c["output"] == "reshade" else ""),
                   after=self._obs_toggled)
        ttk.Label(f, text=L("Источник «Браузер» — удобнее всего:", "“Browser” source — the easiest way:"),
                  style="Panel.TLabel").pack(anchor="w", pady=(6, 0))
        r = ttk.Frame(f, style="Panel.TFrame"); r.pack(fill="x", pady=(2, 0))
        self.var_obs_url = tk.StringVar(value=self._obs_url())
        e = ttk.Entry(r, width=40, textvariable=self.var_obs_url)
        e.state(["readonly"])
        e.pack(side="left", fill="x", expand=True)
        ttk.Button(r, text=L("Копировать адрес", "Copy address"), command=self._copy_obs_url).pack(side="left", padx=(6, 0))
        ttk.Label(f, style="Muted.TLabel", justify="left", wraplength=760, text=L(
            "В OBS: Источники → + → Браузер → вставьте адрес; ширина и высота — как у сцены (например 1920×1080). "
            "Перки появляются, прячутся и меняют вид сразу, вместе с хоткеями.",
            "In OBS: Sources → + → Browser → paste the address; width and height = your canvas (e.g. 1920×1080). "
            "The perks appear, hide and change layout instantly, together with the hotkeys.")).pack(anchor="w", pady=(4, 0))
        ttk.Label(f, text=L("Или картинкой (источник «Изображение», обновляется примерно через секунду):",
                            "Or as a picture (“Image” source, updates within about a second):"),
                  style="Panel.TLabel").pack(anchor="w", pady=(8, 0))
        r = ttk.Frame(f, style="Panel.TFrame"); r.pack(fill="x", pady=(2, 0))
        e = ttk.Entry(r, width=70)
        e.insert(0, OBS_PATH)
        e.state(["readonly"])
        e.pack(side="left", fill="x", expand=True)
        ttk.Button(r, text=L("Копировать путь", "Copy path"), command=self._copy_obs_path).pack(side="left", padx=(6, 0))
        ttk.Button(r, text=L("Открыть папку", "Open folder"), command=self._open_obs_folder).pack(side="left", padx=(6, 0))

    def _obs_url(self):
        return self.obs.url or f"http://127.0.0.1:{self.cfg.get('obs_port', obs_server.DEFAULT_PORT)}/"

    def _start_obs_server(self):
        url = self.obs.start(self.cfg.get("obs_port", obs_server.DEFAULT_PORT))
        if not url:
            self.log(L("Не удалось запустить источник для OBS: все порты заняты.",
                       "Could not start the OBS source: all ports are busy."))
        try:
            self.var_obs_url.set(self._obs_url())
        except (AttributeError, tk.TclError):
            pass

    def _copy_obs_url(self):
        if not self.cfg.get("obs_output"):
            self.var_obs_flag.set(True)          # скопировали адрес — значит, слой для OBS нужен (галочка сама всё включит)
        url = self._obs_url()
        self.root.clipboard_clear()
        self.root.clipboard_append(url)
        self.status(L("Адрес скопирован: ", "Address copied: ") + url)

    def _copy_obs_path(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(OBS_PATH)
        self.status(L("Путь скопирован: ", "Path copied: ") + OBS_PATH)

    def _open_obs_folder(self):
        os.makedirs(os.path.dirname(OBS_PATH), exist_ok=True)
        if not os.path.exists(OBS_PATH):
            self.write_obs(None)
        try:
            os.startfile(os.path.dirname(OBS_PATH))
        except Exception:
            webbrowser.open("file:///" + os.path.dirname(OBS_PATH).replace("\\", "/"))

    def _obs_toggled(self):
        if self.cfg["obs_output"]:
            self._start_obs_server()
            layer = self.current_layer() if (self.analysis and self.preview_src != "demo"
                                             and self.cfg.get("layer_visible", True)) else None
            threading.Thread(target=lambda: self.write_obs(layer), daemon=True).start()
        else:
            threading.Thread(target=lambda: self.write_obs(None), daemon=True).start()

    def write_obs(self, layer_bgra):
        """Прозрачная картинка с перками для OBS (источник «Изображение» сам перечитывает файл при изменении)."""
        try:
            os.makedirs(os.path.dirname(OBS_PATH), exist_ok=True)
            if layer_bgra is None:
                g = self.analysis[0] if self.analysis else None
                w, h = (g.width, g.height) if g else (1920, 1080)
                layer_bgra = np.zeros((h, w, 4), np.uint8)
            tmp = OBS_PATH + ".tmp.png"
            ok, buf = cv2.imencode(".png", layer_bgra, [cv2.IMWRITE_PNG_COMPRESSION, 1])
            if ok:
                empty = not bool((layer_bgra[:, :, 3] > 8).any())
                self.obs.set_png(None if empty else buf.tobytes())     # источник «Браузер» — сразу
                buf.tofile(tmp)
                os.replace(tmp, OBS_PATH)
        except Exception as e:
            self.log(L("Картинка для OBS не записана: ", "OBS picture not written: ") + str(e))

    def _build_game_overlay(self, game):
        c = self.cfg
        o, f = card(game, L("Окно поверх игры", "Overlay window"))
        o.pack(fill="x", pady=(0, 8))
        self.check(f, L("Скрывать перки от записи и стрима (OBS, Discord) — их увидите только вы",
                        "Hide the perks from recording and streaming (OBS, Discord) — only you see them"),
                   "overlay_hide_capture",
                   L("Окно с перками не попадёт в OBS, Discord, запись экрана и скриншоты — его видите только вы. "
                     "Если хотите показать перки зрителям в таком режиме, включите ниже «Картинка для OBS».",
                     "The perk window won't show up in OBS, Discord, screen recordings or screenshots — only you see it. "
                     "To show perks to viewers in this mode, enable “Picture for OBS” below."),
                   after=lambda: self.overlay and self.overlay.set_hide_from_capture(self.cfg["overlay_hide_capture"]))
        ttk.Label(f, text=L("Работает в Windows 10 (версия 2004 и новее) и Windows 11.",
                            "Works on Windows 10 (version 2004 or newer) and Windows 11."),
                  style="Muted.TLabel").pack(anchor="w", padx=(22, 0))
        vr = ttk.Frame(f, style="Panel.TFrame"); vr.pack(fill="x", pady=(8, 0))
        ttk.Label(vr, text=L("Непрозрачность перков", "Perk opacity"), style="Panel.TLabel").pack(side="left")
        self.var_opacity = self.bind_cfg(tk.IntVar(value=c["overlay_opacity"]), "overlay_opacity", int,
                                         after=lambda: self.overlay and self.overlay.set_opacity(self.cfg["overlay_opacity"] / 100))
        red_scale(vr, self.var_opacity, 20, 100, None, length=200).pack(side="left", padx=8)
        tk.Label(vr, textvariable=self.var_opacity, width=3, bg=C["panel"], fg=C["bone"], font=F_BOLD).pack(side="left")
        tk.Label(vr, text="%", bg=C["panel"], fg=C["muted"], font=F_BODY).pack(side="left")
        self.reset_btn(vr, lambda: self.var_opacity.set(100)).pack(side="left", padx=(8, 0))

        o, f = card(game, L("В игре", "In game"))
        o.pack(fill="x")
        ttk.Label(f, style="Panel.TLabel", justify="left", text="\n".join([
            "1. " + L("Включите в настройках DBD режим экрана «Оконный без рамки» (Borderless).",
                      "Set DBD's display mode to “Borderless windowed”."),
            "    " + L("В полноэкранном режиме Windows не даёт окнам рисоваться поверх игры.",
                       "In exclusive fullscreen Windows doesn't let windows draw over the game."),
            "2. " + self.how_step(),
            "3. " + L("Окно не мешает игре: клики и клавиши проходят сквозь него.",
                      "The window never gets in the way: clicks and keys pass through it."),
            "4. " + L("ReShade и папка игры для этого режима не нужны.",
                      "Neither ReShade nor the game folder is needed in this mode.")])).pack(anchor="w")
        self._build_obs_card(game)

    def how_step(self):
        if self.cfg["trigger"] == "passive":
            return L("Откройте TAB в матче — перки появятся у аватарок.", "Open TAB in a match — perks appear next to the portraits.")
        return L(f"Нажмите {pretty_key(self.cfg['hotkey_capture'])} в матче — перки появятся у аватарок.",
                 f"Press {pretty_key(self.cfg['hotkey_capture'])} in a match — perks appear next to the portraits.")

    def on_output_changed(self):
        mode = self.var_output.get()
        if mode == self.cfg["output"]:
            return
        self.cfg["output"] = mode
        self.save_config_quiet()
        tab = self.nb.index("current")
        if mode == "overlay":
            self.overlay.start()
            self.overlay.set_hide_from_capture(self.cfg["overlay_hide_capture"])
            self.overlay.set_opacity(self.cfg["overlay_opacity"] / 100)
            # перки из ReShade убираем всегда (не через run_bg — тот молча пропускает, если занят)
            threading.Thread(target=self._clear_reshade_layer, kwargs={"only_if_dirty": True}, daemon=True).start()
            self.log(L("Режим: окно поверх игры.", "Mode: overlay window."))
        else:
            self.overlay.clear()
            self.install(force=False, announce=False)
            self.log(L("Режим: ReShade.", "Mode: ReShade."))
        self.build_ui()
        self.nb.select(tab)
        self._grow_to_fit()
        if self.analysis and self.preview_src != "demo":
            self.run_bg(self.push_to_game)

    def _clear_all_outputs(self):
        """Скрыть перки везде, где они могут висеть, — независимо от текущего режима."""
        with self._out_lock:
            self._clear_all_outputs_locked()

    def _clear_all_outputs_locked(self):
        if self.overlay:
            self.overlay.clear()
        self._clear_reshade_layer(only_if_dirty=self.cfg["output"] != "reshade")
        if self.cfg.get("obs_output"):
            self.write_obs(None)

    def _reshade_png_has_content(self):
        try:
            _sd, td = gp.reshade_dirs(self.cfg["game_dir"])
            png = os.path.join(td, PNG_NAME)
            if not os.path.exists(png):
                return False
            img = cv2.imdecode(np.fromfile(png, np.uint8), cv2.IMREAD_UNCHANGED)
            return img is not None and img.ndim == 3 and img.shape[2] == 4 and bool((img[:, :, 3] > 8).any())
        except Exception:
            return False

    def _clear_reshade_layer(self, only_if_dirty=False):
        """Пустая текстура в ReShade + перезагрузка эффекта (сразу или, если игра не активна, когда в неё вернутся).
        only_if_dirty — трогаем, только если в картинке что-то нарисовано (режим окна, запуск программы)."""
        if not self.game_ready():
            return
        if only_if_dirty and not self._reshade_png_has_content():
            return
        h, w = self._last_alpha.shape if self._last_alpha is not None else (8, 8)
        self.publish_reshade(np.zeros((h, w, 4), np.uint8), quiet=True)
        if self.cfg["output"] != "reshade":
            self.log(L("Перки из ReShade убраны.", "Perks removed from ReShade."))

    def _startup_clear(self):
        """Перки прошлого сеанса в ReShade: в режиме окна или при выключенных перках им там не место."""
        try:
            if self.cfg["output"] != "reshade" or not self.cfg.get("layer_visible", True):
                self._clear_reshade_layer(only_if_dirty=True)
        except Exception:
            pass

    # ======================= НАСТРОЙКИ
    def _build_settings(self, sett):
        c = self.cfg
        passive = c["trigger"] == "passive"
        top = ttk.Frame(sett); top.pack(fill="x")
        o, f = card(top, L("Хоткеи", "Hotkeys"))
        o.pack(side="left", fill="both", expand=True, padx=(0, 8))
        g = ttk.Frame(f, style="Panel.TFrame"); g.pack(fill="x")
        self.hotkey_row(g, 0, "hotkey_capture", L("Записать перки", "Capture perks"),
                        note=L("не нужен: TAB", "unused: TAB") if passive else None, help_text=L("Программа сама откроет меню TAB, сделает снимок экрана и закроет меню. Потом разберётся, чьи перки чьи "
                          "(по аватаркам и никам), и покажет их рядом с аватарками.\n\n"
                          "Нажимайте в матче, когда слева видны аватарки тиммейтов. Если снимок неудачный (рано нажали, "
                          "аватарки закрыты значками), перки не изменятся, а в углу экрана появится причина и что сделать.\n\n"
                          "Если появилось «Оставил прежние перки» — нажмите ещё раз в течение 8 секунд, чтобы обновить всё равно.",
                          "The app opens the TAB menu, takes a screenshot and closes the menu. Then it works out whose perks are "
                          "whose (by portraits and nicknames) and shows them next to the portraits.\n\n"
                          "Press it in a match while the teammates' portraits are visible on the left. If the shot is bad "
                          "(pressed too early, portraits covered by icons), nothing changes and the corner of the screen tells "
                          "you why and what to do.\n\n"
                          "If you see “Kept the previous perks”, press again within 8 seconds to update anyway."))
        self.hotkey_row(g, 1, "hotkey_layout", L("Сменить вид", "Switch layout"), help_text=L("Переключает вид: ромб слева от аватарки ↔ строка под ником. Перерисовывает уже записанные перки — "
                          "TAB не нажимается, работает мгновенно.",
                          "Switches the layout: diamond left of the portrait ↔ row under the name. Redraws the perks already "
                          "captured — TAB isn't pressed, it's instant."))
        self.hotkey_row(g, 2, "hotkey_toggle", L("Вкл / выкл перки", "Perks on / off"), help_text=L("Прячет и снова показывает перки. Записанные перки не теряются — можно спрятать на время и вернуть.",
                          "Hides and shows the perks again. Captured perks aren't lost — hide them for a while and bring them back."))
        if c["output"] == "reshade":
            self.hotkey_row(g, 3, "reload_key", L("Перезагрузка ReShade", "ReShade reload"), help_text=L("Клавиша, по которой ReShade перезагружает эффекты. Программа нажимает её сама после записи перков, "
                          "чтобы ReShade показал новую картинку, и сама прописывает её в ReShade.ini. "
                          "Выберите клавишу, которая не используется в игре.",
                          "The key ReShade uses to reload effects. The app presses it after capturing so ReShade shows the new "
                          "picture, and writes it into ReShade.ini by itself. Pick a key the game doesn't use."))
        self.check(f, L("Хоткеи работают, только когда игра на переднем плане",
                        "Hotkeys work only while the game is in the foreground"), "hotkeys_game_only",
                   L("Хоткеи срабатывают, только когда активно окно игры. Тогда F5–F8 в браузере, Discord и других "
                     "программах ничего не нажимают за вас. В окне самой программы можно переключать вид и вкл/выкл.",
                     "Hotkeys fire only while the game window is active, so F5–F8 in a browser, Discord and other apps "
                     "don't trigger anything. In the app's own window you can still switch layout and turn perks on/off."),
                   pady=(6, 0))
        ttk.Label(f, text=L("Нажмите на кнопку, затем нужную клавишу. ↺ — по умолчанию, Backspace — убрать.",
                            "Click a button, then press the key. ↺ — default, Backspace — clear.")
                  + ("\n" + L("Клавиша перезагрузки сама прописывается в ReShade.ini.",
                               "The reload key is written to ReShade.ini automatically.") if c["output"] == "reshade" else ""),
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(4, 0))

        col = ttk.Frame(top); col.pack(side="left", fill="both", expand=True)
        o, f = card(col, L("Трей", "Tray"))
        o.pack(fill="x", pady=(0, 8))
        for text, key in [(L("Сворачивать в трей", "Minimize to tray"), "tray_minimize"),
                          (L("Крестик сворачивает в трей, а не закрывает", "Close button hides to tray"), "tray_close"),
                          (L("Запускаться сразу в трее", "Start minimized to tray"), "tray_start")]:
            ttk.Checkbutton(f, text=text, variable=self.bind_cfg(tk.BooleanVar(value=c[key]), key, bool)).pack(anchor="w", pady=1)

        o, f = card(col, L("Звук и подсказки", "Sound and hints"))
        o.pack(fill="x")
        self.check(f, L("Звук после записи перков (готово / ошибка)", "Sound after capture (done / error)"), "sound",
                   L("Короткий звук после каждой попытки: высокий — перки записаны, двойной — записаны не у всех точно "
                     "или оставлены прежние, низкий — не получилось (причина — в надписи на экране).",
                     "A short sound after each attempt: high — perks captured, double — not all for sure or the previous "
                     "ones were kept, low — failed (the on-screen note says why)."))
        vr = ttk.Frame(f, style="Panel.TFrame"); vr.pack(fill="x", pady=(4, 4))
        ttk.Label(vr, text=L("Громкость", "Volume"), style="Panel.TLabel").pack(side="left")
        self.var_vol = self.bind_cfg(tk.IntVar(value=c["sound_volume"]), "sound_volume", int)
        red_scale(vr, self.var_vol, 0, 100, None, length=150).pack(side="left", padx=6)
        tk.Label(vr, textvariable=self.var_vol, width=3, bg=C["panel"], fg=C["bone"], font=F_BOLD).pack(side="left")
        ttk.Button(vr, text="▶ " + L("ОК", "OK"), command=lambda: sound.play("ok", self.cfg["sound_volume"], True)).pack(side="left", padx=(8, 2))
        ttk.Button(vr, text="▶ " + L("Ошибка", "Error"), command=lambda: sound.play("error", self.cfg["sound_volume"], True)).pack(side="left")
        tr = ttk.Frame(f, style="Panel.TFrame"); tr.pack(fill="x")
        ttk.Checkbutton(tr, text=L("Надпись в углу экрана: «перки записаны» / причина ошибки", "On-screen note: “perks captured” / why it failed"),
                        variable=self.bind_cfg(tk.BooleanVar(value=c["toast"]), "toast", bool)).pack(side="left")
        help_icon(tr, L("После каждой записи в левом верхнем углу экрана на пару секунд появляется надпись: «Перки записаны», "
                        "предупреждение или причина ошибки и как её исправить. Её видите только вы — на запись и стрим она "
                        "не попадает.",
                        "After each capture a note appears in the top-left corner for a few seconds: “Perks captured”, a "
                        "warning, or why it failed and how to fix it. Only you see it — it isn't recorded or streamed.")
                  ).pack(side="left", padx=(6, 0))
        ttk.Button(tr, text="▶", style="Small.TButton",
                   command=lambda: self.show_toast("ok", L("Перки записаны", "Perks captured"), force=True)).pack(side="left", padx=(6, 0))
        ttk.Label(f, text=L("Видна только вам (скрыта от записи и стрима), нужен режим «Оконный без рамки».",
                            "Only you see it (hidden from recording/stream); needs “Borderless windowed”."),
                  style="Muted.TLabel").pack(anchor="w", padx=(22, 0))

        mid = ttk.Frame(sett); mid.pack(fill="x", pady=(8, 8))
        o, f = card(mid, L("Запись перков", "Capture"))
        o.pack(side="left", fill="both", expand=True, padx=(0, 8))
        g = ttk.Frame(f, style="Panel.TFrame"); g.pack(fill="x")
        self.var_tab_mode = self.bind_cfg(tk.StringVar(value=c["tab_mode"]), "tab_mode")
        r = 0
        if not passive:
            ttk.Label(g, text=L("Меню TAB в игре", "In-game TAB menu"), style="Panel.TLabel").grid(row=r, column=0, sticky="w", pady=2)
            ttk.Radiobutton(g, text=L("нажать", "press"), value="toggle", variable=self.var_tab_mode).grid(row=r, column=1, sticky="w", padx=8)
            ttk.Radiobutton(g, text=L("удерживать", "hold"), value="hold", variable=self.var_tab_mode).grid(row=r, column=2, sticky="w")
            help_icon(g, L("Как программа открывает меню TAB. «Нажать» — нажимает TAB один раз, снимает экран и нажимает "
                           "ещё раз, чтобы закрыть. «Удерживать» — держит TAB, пока снимает. Если часто пишет «Меню TAB "
                           "не найдено» — попробуйте другой вариант.",
                           "How the app opens the TAB menu. “Press” taps TAB, takes the shot and taps again to close. "
                           "“Hold” keeps TAB held while shooting. If you often get “TAB menu not found”, try the other one.")
                      ).grid(row=r, column=3, padx=(8, 0))
            r += 1
        ttk.Label(g, text=L("Ждать открытия меню, мс", "Wait for menu, ms"), style="Panel.TLabel").grid(row=r, column=0, sticky="w", pady=2)
        self.var_delay = tk.IntVar(value=c["tab_delay_ms"])
        sp = ttk.Spinbox(g, from_=TAB_DELAY_RANGE[0], to=TAB_DELAY_RANGE[1], increment=25, width=7,
                         textvariable=self.bind_cfg(self.var_delay, "tab_delay_ms", self._clamp_delay))
        sp.grid(row=r, column=1, sticky="w", padx=8)
        sp.bind("<FocusOut>", lambda e: self.var_delay.set(self.cfg["tab_delay_ms"]))
        help_icon(g, L("Сколько ждать после нажатия TAB, прежде чем сделать снимок. Если меню не успевает появиться "
                       "(«Меню TAB не найдено») — увеличьте до 400–600 мс.",
                       "How long to wait after TAB before taking the shot. If the menu doesn't appear in time "
                       "(“TAB menu not found”), raise it to 400–600 ms.")).grid(row=r, column=2, sticky="w")
        r += 1
        ttk.Label(g, text=L("Монитор", "Monitor"), style="Panel.TLabel").grid(row=r, column=0, sticky="w", pady=2)
        mons = list_monitors()
        self._mon_values = [("auto", L("Авто — где открыта игра", "Auto — where the game is"))] + [
            (str(i), f"{i}: {w}×{h}" + (L("  (основной)", "  (primary)") if (x, y) == (0, 0) else ""))
            for i, x, y, w, h in mons]
        cur = str(c["monitor"])
        if cur not in [v for v, _ in self._mon_values]:
            self._mon_values.append((cur, f"{cur}: " + L("нет такого", "not found")))
        self.var_mon = tk.StringVar(value=dict(self._mon_values)[cur])
        cb = ttk.Combobox(g, textvariable=self.var_mon, values=[t for _, t in self._mon_values], state="readonly", width=26)
        cb.grid(row=r, column=1, columnspan=2, sticky="w", padx=8)
        cb.bind("<<ComboboxSelected>>", lambda e: self._on_monitor())
        help_icon(g, L("Какой экран снимать. «Авто» — тот, на котором сейчас открыта игра. Выберите вручную, только если "
                       "у вас несколько мониторов и «Авто» ошибается.",
                       "Which screen to capture. “Auto” is the one the game is on. Pick one manually only if you have "
                       "several monitors and “Auto” gets it wrong.")).grid(row=r, column=3, padx=(8, 0))
        self.check(f, L("Не показывать свои перки (когда играю за выжившего)", "Hide my own perks (when playing survivor)"),
                   "hide_self",
                   L("Когда вы играете за выжившего, ваша строка в TAB подсвечена — свои перки вы и так знаете. "
                     "Снимите галочку, если хотите видеть и их.",
                     "When you play survivor your TAB row is highlighted — you know your own perks anyway. "
                     "Untick to show them too."),
                   after=lambda: self.schedule_preview(push=self.analysis is not None and self.preview_src != "demo"),
                   pady=(6, 0))
        self.check(f, L("Прятать перки, когда матч закончился", "Hide the perks when the match is over"), "auto_hide",
                   L("Программа раз в пару секунд читает ники тиммейтов внизу слева. Пока хоть один ник на месте — "
                     "матч идёт (смерть, крюк и наблюдение не мешают; если игрока заменил бот, его новое имя "
                     "запоминается). Ников нет 20 секунд — экран итогов или лобби: перки прячутся. Если ники быстро "
                     "вернулись (например, долго было открыто меню) — перки возвращаются сами. Игре ничего не нажимается. "
                     "Не работает, если в игре включено скрытие ников.",
                     "Every couple of seconds the app reads the teammates' nicknames at the bottom left. While at least "
                     "one is there, the match is on (death, hooks and spectating don't matter; if a bot replaces a "
                     "player, its new name is remembered). No nicknames for 20 seconds means the scoreboard or lobby: "
                     "the perks hide. If the nicknames come back soon (e.g. a menu was open for long), the perks come "
                     "back by themselves. Nothing is pressed in the game. Doesn't work if name hiding is on in the game."),
                   after=lambda: None if self.cfg["auto_hide"] else setattr(self, "watch", None), pady=(6, 0))
        self.check(f, L("Сохранять отладочные скриншоты (для отчёта)", "Keep debug screenshots (for reports)"), "save_debug",
                   L("Программа хранит последние два снимка (игра и меню TAB). Они попадают в «Отчёт для автора» и "
                     "помогают понять, почему перки встали не туда.",
                     "The app keeps the last two shots (game and TAB menu). They go into the “Report for the author” and "
                     "help figure out why perks ended up in the wrong place."))

        o, f = card(mid, L("Масштаб интерфейса игры", "Game UI scale"))
        o.pack(side="left", fill="both", expand=True)
        self.var_auto_scale = self.bind_cfg(tk.BooleanVar(value=c["auto_scale"]), "auto_scale", bool, after=self._sync_scale_state)
        ar = ttk.Frame(f, style="Panel.TFrame"); ar.pack(anchor="w", fill="x")
        ttk.Checkbutton(ar, text=L("Определять автоматически (рекомендуется)", "Detect automatically (recommended)"),
                        variable=self.var_auto_scale).pack(side="left")
        help_icon(ar, L("Программа сама узнаёт «Масштаб интерфейса» из настроек DBD (70–100%). Снимите галочку, "
                        "только если перки стабильно встают не туда, и введите масштаб вручную (1.0 = 100%).",
                        "The app detects DBD's UI scale (70–100%) by itself. Untick only if the perks keep landing in "
                        "the wrong place, and enter the scale manually (1.0 = 100%).")).pack(side="left", padx=(6, 0))
        g = ttk.Frame(f, style="Panel.TFrame"); g.pack(fill="x", pady=(4, 0))
        ttk.Label(g, text=L("Вручную: меню / HUD", "Manual: menu / HUD"), style="Panel.TLabel").pack(side="left")
        self.sp_menu = ttk.Spinbox(g, from_=0.5, to=1.2, increment=0.05, width=5,
                                   textvariable=self.bind_cfg(tk.DoubleVar(value=c["menu_scale"]), "menu_scale", float))
        self.sp_menu.pack(side="left", padx=(8, 4))
        self.sp_hud = ttk.Spinbox(g, from_=0.5, to=1.2, increment=0.05, width=5,
                                  textvariable=self.bind_cfg(tk.DoubleVar(value=c["hud_scale"]), "hud_scale", float))
        self.sp_hud.pack(side="left")
        ttk.Label(f, text=L("Соответствует «Масштабу интерфейса» в настройках DBD (70–100%).",
                            "Matches the UI scale setting in DBD (70–100%)."), style="Muted.TLabel").pack(anchor="w", pady=(4, 0))
        self._sync_scale_state()

        bot = ttk.Frame(sett); bot.pack(fill="x")
        o, f = card(bot, L("Помощь, отзывы и обновления", "Help, feedback and updates"))
        o.pack(fill="both", expand=True)
        b = ttk.Frame(f, style="Panel.TFrame"); b.pack(fill="x")
        ttk.Button(b, text=L("Мастер настройки", "Setup wizard"), command=self.open_wizard).pack(side="left", padx=(0, 6))
        ttk.Button(b, text=L("Тест на своих скриншотах…", "Test on screenshots…"), command=self.test_from_files).pack(side="left", padx=(0, 6))
        ttk.Button(b, text=L("Отчёт для автора", "Report for the author"), command=self.make_report).pack(side="left", padx=(0, 6))
        ttk.Button(b, text=L("Сообщить о проблеме / идея", "Report a bug / idea"), style="Accent.TButton",
                   command=self.send_feedback).pack(side="left")
        b2 = ttk.Frame(f, style="Panel.TFrame"); b2.pack(fill="x", pady=(6, 0))
        ttk.Checkbutton(b2, text=L("Проверять обновления при запуске", "Check for updates on start"),
                        variable=self.bind_cfg(tk.BooleanVar(value=c["check_updates"]), "check_updates", bool)).pack(side="left")
        ttk.Button(b2, text=L("Проверить сейчас", "Check now"),
                   command=lambda: threading.Thread(target=lambda: self.check_updates(manual=True), daemon=True).start()
                   ).pack(side="left", padx=(10, 0))
        ttk.Label(f, text=L("Отчёт — один zip со скриншотами, журналом и настройками.",
                            "The report is one zip with capture screenshots, the log and settings."),
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

    @staticmethod
    def _clamp_delay(v):
        return max(TAB_DELAY_RANGE[0], min(TAB_DELAY_RANGE[1], int(v)))

    def _on_monitor(self):
        txt = self.var_mon.get()
        for v, t in self._mon_values:
            if t == txt:
                self.cfg["monitor"] = v if v == "auto" else int(v)
        self.save_config_quiet()

    def _sync_scale_state(self):
        state = ["disabled"] if self.cfg["auto_scale"] else ["!disabled"]
        for w in (self.sp_menu, self.sp_hud):
            w.state(state)

    def on_lang(self):
        self.set_language(self.var_lang.get())

    def set_language(self, code):
        if code == self.cfg.get("lang") and getattr(self, "outer", None) is not None:
            return
        self.cfg["lang"] = code
        set_lang(code)
        self.save_config_quiet()
        tab = self.nb.index("current") if hasattr(self, "nb") else 0
        self.build_ui()
        self.nb.select(tab)
        self._grow_to_fit()
        self.update_tray_menu()
        for cb in list(getattr(self, "_lang_listeners", [])):
            try:
                cb()
            except Exception:
                pass

    def update_keys_label(self):
        c = self.cfg
        first = (f"TAB  {L('записать перки (сами)', 'capture (auto)')}" if c["trigger"] == "passive"
                 else f"{pretty_key(c['hotkey_capture'])}  {L('записать перки', 'capture')}")
        parts = [first]
        if c["hotkey_layout"]:
            parts.append(f"{pretty_key(c['hotkey_layout'])}  {L('сменить вид', 'layout')}")
        if c["hotkey_toggle"]:
            parts.append(f"{pretty_key(c['hotkey_toggle'])}  {L('вкл/выкл', 'on/off')}")
        self.lbl_keys.configure(text="     ".join(parts))

    def status(self, text):
        self.ui(lambda: self.lbl_status.configure(text=text))

    def log(self, msg: str):
        line = time.strftime("[%H:%M:%S] ") + msg + "\n"
        self._log_lines.append(line)
        self._log_lines = self._log_lines[-2000:]

        def _do():
            self.txt.insert("end", line)
            self.txt.see("end")
        self.ui(_do)
        first = msg.strip().splitlines()[0] if msg.strip() else ""
        if first and not first.startswith(("Матрица", "Match", "TAB", "  ")):
            self.status(first)

    # ------------------------------------------------------------ папка игры, ReShade, пресеты
    def init_game_dir(self):
        g = self.cfg.get("game_dir", "")
        if g and gp.game_exe_in(g):
            self.install(force=False, announce=False)
            return
        if g:
            r = gp.resolve_game_dir(g)
            if r:
                self.set_game_dir(r, announce=False)
                return

        def job():
            found = gp.find_game_installs()
            if found:
                self.ui(lambda: self.set_game_dir(found[0], announce=False))
                self.log(L("Игра найдена автоматически: ", "Game found automatically: ") + found[0])
            else:
                self.ui(self.refresh_status)
                if self.cfg["output"] == "reshade":
                    self.log(L("Игра не найдена автоматически — укажите папку на вкладке «Игра».",
                               "Game not found automatically — pick the folder on the “Game” tab."))
        threading.Thread(target=job, daemon=True).start()

    def pick_dir(self, parent=None):
        init = self.cfg.get("game_dir") or None
        d = filedialog.askdirectory(parent=parent or self.root, initialdir=init,
                                    title=L("Папка «Dead by Daylight» (или любая папка внутри неё)",
                                            "“Dead by Daylight” folder (or any folder inside it)"))
        if d:
            self.set_game_dir(d, announce=parent is None)
        return bool(d)

    def auto_find(self, done=None):
        self.status(L("Ищу игру на дисках…", "Searching drives for the game…"))

        def job():
            found = gp.find_game_installs()
            if not found:
                self.log(L("Игра не найдена. Укажите папку «Dead by Daylight» вручную.",
                           "Game not found. Please pick the “Dead by Daylight” folder manually."))
            else:
                self.ui(lambda: self.set_game_dir(found[0], announce=done is None))
            if done:
                self.ui(done)
        threading.Thread(target=job, daemon=True).start()

    def set_game_dir(self, path, announce=False):
        resolved = gp.resolve_game_dir(path)
        var_dir = getattr(self, "var_dir", None)       # в режиме окна поля с папкой нет
        if not resolved:
            if var_dir is not None:
                var_dir.set(path)
            self.refresh_status(bad_path=path)
            if announce:
                messagebox.showwarning(APP_NAME, L("В этой папке не найдена Dead by Daylight.\n\nУкажите папку «Dead by Daylight» из steamapps\\common\n"
                                                   "или папку DeadByDaylight\\Binaries\\Win64.",
                                                   "Dead by Daylight was not found in this folder.\n\nPick the “Dead by Daylight” folder from steamapps\\common\n"
                                                   "or DeadByDaylight\\Binaries\\Win64."))
            return
        if var_dir is not None:
            var_dir.set(resolved)
        self.cfg["game_dir"] = resolved
        self.save_config_quiet()
        self.install(force=False, announce=announce)

    def ini_reload_value(self):
        ini = reshade_ini_path(self.cfg["game_dir"])
        if not ini:
            return None, None
        cur, sec = None, ""
        with open(ini, "r", encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                s = line.strip()
                if s.startswith("["):
                    sec = s.upper()
                elif sec == "[INPUT]" and s.split("=", 1)[0].strip() == "KeyReload":
                    cur = s.split("=", 1)[1].strip()
        return ini, cur

    def wanted_reload_value(self):
        parts = [p.strip().lower() for p in self.cfg["reload_key"].split("+") if p.strip()]
        if not parts or parts[-1] not in VK:
            return None
        return "%d,%d,%d,%d" % (VK[parts[-1]], "ctrl" in parts, "shift" in parts, "alt" in parts)

    def game_ready(self):
        g = self.cfg.get("game_dir", "")
        return bool(g) and gp.game_exe_in(g) is not None and gp.reshade_installed(g)

    def install(self, force=False, announce=False):
        """Шейдер, пустая текстура, клавиша перезагрузки и эффект во всех пресетах. Можно вызывать сколько угодно."""
        if self.cfg["output"] != "reshade":
            return
        g = self.cfg.get("game_dir", "")
        if not g or not gp.game_exe_in(g):
            self.ui(self.refresh_status)
            return
        if not gp.reshade_installed(g):
            self.ui(self.refresh_status)
            if announce:
                messagebox.showwarning(APP_NAME, L("Игра найдена, но ReShade в ней не установлен.\n\nУстановите ReShade (без поддержки аддонов) в\n",
                                                   "The game was found, but ReShade is not installed there.\n\nInstall ReShade (without add-on support) into\n")
                                       + g + L("\nи нажмите «Переустановить шейдер».", "\nand press “Reinstall shader”."))
            return
        msgs = []
        try:
            sd, td = gp.reshade_dirs(g)
            os.makedirs(sd, exist_ok=True)
            os.makedirs(td, exist_ok=True)
            src = os.path.join(RES_DIR, "shaders", FX_NAME)
            dst = os.path.join(sd, FX_NAME)

            def body(p):
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    return [l for l in f.read().splitlines() if not l.startswith("// rev")]
            if force or not os.path.exists(dst) or body(dst) != body(src):
                shutil.copyfile(src, dst)
                msgs.append(L("шейдер установлен", "shader installed"))
            png = os.path.join(td, PNG_NAME)
            if not os.path.exists(png):
                core.imwrite_unicode(png, np.zeros((8, 8, 4), np.uint8))
            ini, cur = self.ini_reload_value()
            want = self.wanted_reload_value()
            if ini and want and cur != want:
                set_reshade_reload_key(ini, self.cfg["reload_key"])
                msgs.append(L(f"клавиша {pretty_key(self.cfg['reload_key'])} прописана в ReShade.ini",
                              f"{pretty_key(self.cfg['reload_key'])} written to ReShade.ini"))
            n = self.enable_presets(announce=False, quiet=True)
            if n:
                msgs.append(L(f"эффект включён в пресетах: {n}", f"effect enabled in presets: {n}"))
            if msgs and gp.game_running():
                msgs.append(L("перезапустите игру, чтобы ReShade всё подхватил", "restart the game so ReShade picks it up"))
        except Exception as e:
            self.log(L("Ошибка установки: ", "Install error: ") + str(e))
        if msgs:
            self.log(L("Установка: ", "Setup: ") + ", ".join(msgs) + ".")
        self.ui(self.refresh_status)
        self.ui(self.refresh_presets)
        self.ui(self.refresh_home)
        if announce:
            messagebox.showinfo(APP_NAME, L("Готово, всё настроено.\n\n", "Done, everything is set up.\n\n") +
                                ("\n".join("• " + m for m in msgs) if msgs else L("Всё уже было настроено.", "Everything was already set up.")))

    def enable_presets(self, announce=False, quiet=False):
        g = self.cfg.get("game_dir", "")
        if not self.game_ready():
            if announce:
                messagebox.showwarning(APP_NAME, L("Сначала укажите папку игры с ReShade.", "Pick the game folder with ReShade first."))
            return 0
        changed, errors = 0, []
        for p in gp.find_presets(g):
            try:
                if gp.enable_in_preset(p) == "added":
                    changed += 1
                    self.log(L("Эффект включён в пресете: ", "Effect enabled in preset: ") + os.path.basename(p))
            except Exception as e:
                errors.append(f"{os.path.basename(p)}: {e}")
        for e in errors:
            self.log(L("Не удалось изменить пресет ", "Could not edit preset ") + e)
        self.ui(self.refresh_presets)
        if announce:
            txt = (L(f"Эффект включён в пресетах: {changed}.", f"Effect enabled in presets: {changed}.") if changed
                   else L("Эффект уже включён во всех найденных пресетах.", "The effect is already enabled in all presets found."))
            if changed and gp.game_running():
                txt += L("\n\nИгра запущена — перезапустите её, иначе ReShade может перезаписать пресет.",
                         "\n\nThe game is running — restart it, otherwise ReShade may overwrite the preset.")
            messagebox.showinfo(APP_NAME, txt)
        return changed

    def refresh_presets(self):
        if not getattr(self, "presets_box", None):
            return
        for w in self.presets_box.winfo_children():
            w.destroy()
        g = self.cfg.get("game_dir", "")
        presets = gp.find_presets(g) if self.game_ready() else []
        act = gp.active_preset(g) if presets else None
        if not presets:
            tk.Label(self.presets_box, text=L("пресеты не найдены", "no presets found"), bg=C["panel"], fg=C["muted"],
                     font=F_BODY).pack(anchor="w")
            return
        for p in presets[:8]:
            ok = gp.preset_has_effect(p)
            r = ttk.Frame(self.presets_box, style="Panel.TFrame"); r.pack(fill="x")
            tk.Label(r, text="✔" if ok else "✖", bg=C["panel"], fg=C["ok"] if ok else C["bad"], font=F_BOLD, width=2).pack(side="left")
            name = os.path.relpath(p, g) if p.lower().startswith(g.lower()) else p
            extra = L("  (активный)", "  (active)") if act and os.path.normcase(p) == os.path.normcase(act) else ""
            tk.Label(r, text=name + extra, bg=C["panel"], fg=C["text"], font=F_BODY).pack(side="left")
        if len(presets) > 8:
            tk.Label(self.presets_box, text=L(f"…и ещё {len(presets) - 8}", f"…and {len(presets) - 8} more"),
                     bg=C["panel"], fg=C["muted"], font=F_SMALL).pack(anchor="w")

    def refresh_status(self, bad_path=None):
        if not getattr(self, "status_rows", None):
            return

        def put(key, state, text):
            dot, val = self.status_rows[key]
            color = {"ok": C["ok"], "warn": C["warn"], "bad": C["bad"], "off": C["muted"]}[state]
            dot.configure(fg=color)
            val.configure(text=text, fg=C["text"] if state == "ok" else color)
        g = self.cfg.get("game_dir", "")
        if bad_path or not g or not gp.game_exe_in(g):
            put("game", "bad", L("не найдена — укажите папку «Dead by Daylight»", "not found — pick the “Dead by Daylight” folder"))
            for k in ("reshade", "shader", "reload"):
                put(k, "off", "—")
            return
        put("game", "ok", g if len(g) < 70 else "…" + g[-68:])
        if not gp.reshade_installed(g):
            put("reshade", "bad", L("не установлен в этой папке", "not installed in this folder"))
            put("shader", "off", "—"); put("reload", "off", "—")
            return
        put("reshade", "ok", L("установлен", "installed"))
        sd, _ = gp.reshade_dirs(g)
        ok = os.path.exists(os.path.join(sd, FX_NAME))
        put("shader", "ok" if ok else "warn", L("установлен", "installed") if ok else L("не установлен", "not installed"))
        ini, cur = self.ini_reload_value()
        want = self.wanted_reload_value()
        if not ini:
            put("reload", "warn", L("ReShade.ini ещё нет — запустите игру с ReShade один раз", "no ReShade.ini yet — run the game with ReShade once"))
        elif cur == want:
            put("reload", "ok", pretty_key(self.cfg["reload_key"]))
        else:
            put("reload", "warn", L("не совпадает — нажмите «Переустановить шейдер»", "mismatch — press “Reinstall shader”"))

    # ------------------------------------------------------------ трей
    def tray_menu(self):
        import pystray
        M = pystray.MenuItem
        return pystray.Menu(
            M(L("Открыть", "Open"), lambda *_: self.ui(self.show_window), default=True),
            M(L("Сменить вид", "Switch layout"), lambda *_: self.run_quick(self.toggle_layout)),
            M(lambda *_: L("Выключить перки", "Turn perks off") if self.cfg["layer_visible"] else L("Включить перки", "Turn perks on"),
              lambda *_: self.run_quick(self.toggle_visibility)),
            pystray.Menu.SEPARATOR,
            M(L(f"Автор: {AUTHOR} (Twitch)", f"Author: {AUTHOR} (Twitch)"), lambda *_: webbrowser.open(AUTHOR_URL)),
            M(L("Выход", "Quit"), lambda *_: self.ui(self.quit)),
        )

    def update_tray_menu(self):
        if self.tray:
            try:
                self.tray.menu = self.tray_menu()
                self.tray.update_menu()
            except Exception:
                pass

    def start_tray(self):
        try:
            import pystray
            img = self.logo_pil.resize((64, 64)) if self.logo_pil else None
            self.tray = pystray.Icon("DBDPerkLayer", img, APP_NAME, self.tray_menu())
            self.tray.run_detached()
        except Exception as e:
            self.tray = None
            self._tray_failed = True
            self.btn_tray.state(["disabled"])
            self.log(L("Трей недоступен: ", "Tray unavailable: ") + str(e))

    def hide_to_tray(self):
        if not self.tray:
            self.root.iconify()
            return
        self._remember_geometry()
        self._was_zoomed = self.cfg.get("window_zoomed", False)
        self.root.withdraw()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            try:
                self.tray.notify(L(f"Работаю в трее. {pretty_key(self.cfg['hotkey_capture'])} — записать перки.",
                                   f"Running in the tray. {pretty_key(self.cfg['hotkey_capture'])} — capture perks."), APP_NAME)
            except Exception:
                pass

    def show_window(self):
        self.root.deiconify()
        self.root.state("zoomed" if self._was_zoomed else "normal")
        self.root.lift()
        self.root.focus_force()

    # ------------------------------------------------------------ размер окна
    def _scale(self):
        try:
            return max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        except tk.TclError:
            return 1.0

    def _screen_limits(self):
        """(рабочая область основного монитора, все мониторы) — в пикселях."""
        r = self.root
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        wa = winutil.work_area() or (0, 0, sw, sh - 40)
        vs = winutil.virtual_screen() or (0, 0, sw, sh)
        return wa, vs

    def _sync_pages(self):
        for p in self.pages:
            p.sync()
        self.root.update_idletasks()

    def _apply_initial_geometry(self):
        """Окно не больше экрана; дальше пользователь меняет размер сам, и мы его запоминаем."""
        r = self.root
        r.update_idletasks()
        self._sync_pages()
        s = self._scale()
        (wx, wy, ww, wh), (vx, vy, vw, vh) = self._screen_limits()
        title = int(40 * s)                                   # заголовок и рамка окна
        max_w, max_h = max(320, ww - int(16 * s)), max(240, wh - title - int(8 * s))
        min_w, min_h = min(int(MIN_WIN[0] * s), max_w), min(int(MIN_WIN[1] * s), max_h)
        r.minsize(min_w, min_h)
        nat_w, nat_h = r.winfo_reqwidth(), r.winfo_reqheight()
        saved = _parse_geometry(self.cfg.get("window_geometry"))
        if saved:
            w, h, x, y = saved
            w, h = min(max(w, min_w), vw), min(max(h, min_h), vh)
            if vx - w + 120 <= x <= vx + vw - 120 and vy - 10 <= y <= vy + vh - 80:
                r.geometry(f"{w}x{h}+{x}+{y}")
                if self.cfg.get("window_zoomed"):
                    r.after(50, lambda: r.state("zoomed"))
                return
        w, h = min(nat_w, max_w), min(nat_h, max_h)
        x = wx + max(0, (ww - w) // 2)
        y = wy + max(0, (wh - title - h) // 2)
        r.geometry(f"{w}x{h}+{x}+{y}")

    def _grow_to_fit(self):
        """После смены языка/режима содержимое могло стать шире — подрастаем, если влезает на экран."""
        r = self.root
        try:
            if r.state() != "normal" or not getattr(self, "_was_wide", False):
                return                         # пользователь сам сделал окно узким — не трогаем
            self._sync_pages()
            g = _parse_geometry(r.geometry())
            if not g:
                return
            w, h, x, y = g
            (wx, wy, ww, wh), _vs = self._screen_limits()
            s = self._scale()
            max_w = max(320, ww - int(16 * s))
            nw = max(w, min(r.winfo_reqwidth(), max_w))
            if nw != w:
                x = max(wx, min(x, wx + ww - nw))
                r.geometry(f"{nw}x{h}+{x}+{y}")
        except tk.TclError:
            pass

    def _remember_geometry(self):
        try:
            st = self.root.state()
            if st == "zoomed":
                self.cfg["window_zoomed"] = True
            elif st == "normal":
                self.cfg["window_zoomed"] = False
                self.cfg["window_geometry"] = self.root.geometry()
        except tk.TclError:
            pass

    def _on_wheel(self, e, horizontal=False):
        w = e.widget
        if isinstance(w, str):
            try:
                w = self.root.nametowidget(w)
            except Exception:
                return
        if isinstance(w, tk.Text):
            return                                   # журнал крутится сам
        while w is not None and not isinstance(w, ScrollPage):
            w = getattr(w, "master", None)
        if w is not None:
            w.wheel(e.delta, horizontal or bool(e.state & 0x1))

    def on_unmap(self, event):
        if event.widget is self.root and self.root.state() == "iconic" and self.cfg["tray_minimize"] and self.tray:
            self.root.after(10, self.hide_to_tray)

    def on_close(self):
        if self.cfg["tray_close"] and self.tray:
            self.hide_to_tray()
        else:
            self.quit()

    def quit(self):
        self._remember_geometry()
        self.save_config_quiet()
        for ov in (self.overlay, self.toast):
            try:
                if ov:
                    ov.stop()
            except Exception:
                pass
        try:
            if self.tray:
                self.tray.stop()
        except Exception:
            pass
        self.root.destroy()

    # ------------------------------------------------------------ панель «Внешний вид»
    def load_style_vars(self):
        st = self.cfg["style"][self.cfg["layout"]]
        for k, v in self.style_vars.items():
            v.set(int(round(st[k])))

    def on_layout_changed(self):
        self.cfg["layout"] = self.var_layout.get()
        self.load_style_vars()
        self.save_config_quiet()
        self.refresh_home()
        self.schedule_preview(push=True)

    def on_style_changed(self, key):
        self.cfg["style"][self.cfg["layout"]][key] = int(self.style_vars[key].get())
        self.schedule_preview(push=self.cfg["live_push"])

    def nudge(self, key, d):
        lo, hi = core.STYLE_LIMITS[key]
        v = self.style_vars[key]
        v.set(max(lo, min(hi, v.get() + d)))
        self.on_style_changed(key)

    def reset_style_key(self, key):
        self.style_vars[key].set(int(core.DEFAULT_STYLE[self.cfg["layout"]][key]))
        self.on_style_changed(key)

    def reset_style(self):
        lay = self.cfg["layout"]
        self.cfg["style"][lay] = copy.deepcopy(core.DEFAULT_STYLE[lay])
        self.load_style_vars()
        self.schedule_preview(push=self.cfg["live_push"])

    def on_resolution_changed(self):
        v = self.var_res.get()
        self.cfg["resolution"] = v if core.parse_resolution(v) else "auto"
        self.save_config_quiet()
        self.log(L("Разрешение игры: ", "Game resolution: ") + (v if self.cfg["resolution"] != "auto" else self._res_auto_lbl))
        if self.preview_src == "demo":
            self.load_demo()

    def schedule_preview(self, push=False):
        if self._preview_job:
            self.root.after_cancel(self._preview_job)
        self._preview_job = self.root.after(40, self.refresh_preview)
        if self._push_job:
            self.root.after_cancel(self._push_job)
        overlay_mode = self.cfg["output"] == "overlay"
        do_push = (push or overlay_mode) and self.analysis is not None and self.preview_src != "demo"
        self._push_job = self.root.after(120 if overlay_mode else 700, lambda: (self._clear_push(), self.save_config_quiet(),
                                                       self.run_bg(self.push_to_game) if do_push else None))

    def _clear_push(self):
        self._push_job = None

    def current_layer(self):
        if not self.analysis:
            return None
        g, sv, mp, _ = self.analysis
        return core.render_layer(sv, mp, g, self.cfg["layout"], self.cfg["style"], hide_self=self.cfg["hide_self"])

    def refresh_preview(self):
        self._preview_job = None
        layer = self.current_layer()
        if layer is not None:
            self.show_preview(core.composite_preview(self.analysis[3], layer))

    def show_preview(self, bgr: np.ndarray):
        from PIL import Image, ImageTk
        h, w = bgr.shape[:2]
        g = self.analysis[0] if self.analysis else core.Geometry(w, h)
        x0, y0 = g.hud(PREVIEW_REF[0], PREVIEW_REF[1])
        x1, y1 = g.hud(PREVIEW_REF[2], PREVIEW_REF[3])
        crop = bgr[max(0, int(y0)):int(y1), max(0, int(x0)):int(x1)]
        crop = cv2.resize(crop, (PREVIEW_W, PREVIEW_H), interpolation=cv2.INTER_AREA)
        img = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))
        src = {"demo": L("демо", "demo"), "capture": L("последняя запись", "last capture"),
               "files": L("ваши скриншоты", "your screenshots")}.get(self.preview_src, self.preview_src)
        title = f"{L('ПРЕВЬЮ', 'PREVIEW')}  ·  {src}, {w}×{h}"
        scale = (L(f"Масштаб интерфейса: меню {round(g.menu_scale * 100)}%, HUD {round(g.hud_scale * 100)}%",
                   f"UI scale: menu {round(g.menu_scale * 100)}%, HUD {round(g.hud_scale * 100)}%"))
        self._last_composite = bgr

        def _do():
            self._tkimg = ImageTk.PhotoImage(img)
            self.preview.configure(image=self._tkimg, text="", width=PREVIEW_W, height=PREVIEW_H)
            self.preview_title.configure(text=title)
            self.lbl_scale.configure(text=scale)
        self.ui(_do)

    def open_full_preview(self):
        img = getattr(self, "_last_composite", None)
        if img is None:
            return
        p = os.path.join(DEBUG_DIR, "preview_full.png")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        core.imwrite_unicode(p, img)
        try:
            os.startfile(p)          # откроется в стандартном просмотрщике Windows
        except Exception:
            webbrowser.open("file:///" + p.replace("\\", "/"))

    def load_demo(self):
        hud_p = os.path.join(RES_DIR, "demo", "hud.jpg")
        tab_p = os.path.join(RES_DIR, "demo", "tab.jpg")
        if not (os.path.exists(hud_p) and os.path.exists(tab_p)):
            return
        self.run_bg(lambda: self.process(core.imread_unicode(hud_p), core.imread_unicode(tab_p),
                                         "demo", publish=False, quiet=True))

    # ------------------------------------------------------------ хоткеи
    def remove_hotkeys(self):
        self._hotkey_map = {}

    @staticmethod
    def event_key_name(ev) -> str:
        """Имя клавиши из события keyboard. NumPad определяется по скан-коду — не путается с цифрами."""
        if getattr(ev, "is_keypad", False) and ev.scan_code in SCAN_NUMPAD:
            return SCAN_NUMPAD[ev.scan_code]
        name = (ev.name or "").lower()
        return KB_NAME_FIX.get(name, name)

    @staticmethod
    def split_combo(combo: str):
        parts = [p.strip().lower() for p in combo.split("+") if p.strip()]
        return frozenset(p for p in parts[:-1] if p in ("ctrl", "shift", "alt")), (parts[-1] if parts else "")

    def apply_hotkeys(self):
        try:
            import keyboard
        except ImportError:
            self.log(L("Модуль keyboard не установлен — хоткеи не работают.", "keyboard module missing — hotkeys disabled."))
            return
        self._hotkey_map = {}
        pairs = [(self.cfg["hotkey_layout"], self.toggle_layout),
                 (self.cfg["hotkey_toggle"], self.toggle_visibility)]
        if self.cfg["trigger"] == "hotkey":
            pairs.insert(0, (self.cfg["hotkey_capture"], self.capture))
        for combo, fn in pairs:
            if combo:
                self._hotkey_map[self.split_combo(combo)] = fn
        if getattr(self, "_kb_hook", None) is None:
            self._kb_down = set()
            try:
                self._kb_hook = keyboard.hook(self._on_global_key)
            except Exception as e:
                self._kb_hook = None
                self.log(L("Не удалось включить хоткеи: ", "Could not enable hotkeys: ") + str(e))

    def _on_global_key(self, ev):
        try:
            import keyboard
            name = self.event_key_name(ev)
            now = time.monotonic()
            if ev.event_type == "up":
                self._kb_down.discard(name)
                self._kb_seen.pop(name, None)
                return
            if self._capturing_key:                              # идёт назначение клавиши
                return
            if name in self._kb_down and now - self._kb_seen.get(name, 0.0) < 1.2:
                self._kb_seen[name] = now                        # автоповтор при удержании
                return
            # если «отпускание» когда-то потерялось, клавиша не залипает навсегда: через 1,2 с — новое нажатие
            self._kb_down.add(name)
            self._kb_seen[name] = now
            if self._synthetic_until > time.monotonic() and name in self._synthetic_keys:
                return                                           # это мы сами нажали (TAB / перезагрузка ReShade)
            if (self.cfg["trigger"] == "passive" and name == self.cfg.get("tab_key", "tab")
                    and winutil.game_active()):
                threading.Thread(target=self.passive_tab, daemon=True).start()
                return
            mods = frozenset(m for m in ("ctrl", "shift", "alt") if keyboard.is_pressed(m))
            fn = self._hotkey_map.get((mods, name))
            if not fn:
                return
            if self.cfg.get("hotkeys_game_only", True) and not winutil.game_active():
                # в окне самой программы можно переключать вид и вкл/выкл (удобно настраивать), но не снимать
                if not (fn != self.capture and winutil.own_active()):
                    return
            if fn == self.capture:
                if self.busy.locked():
                    self.log(L("Хоткей записи нажат, пока предыдущая запись ещё идёт — пропускаю.",
                               "Capture hotkey pressed while the previous capture is still running — skipped."))
                    return
                self.run_bg(fn)
            else:
                self.run_quick(fn)
        except Exception:
            pass

    def press(self, combo, hold=0.04):
        """Нажать клавишу за игрока (TAB, перезагрузка ReShade) так, чтобы наш же хук её не подхватил."""
        self._synthetic_keys = {self.split_combo(combo)[1]}
        self._synthetic_until = time.monotonic() + 0.6
        tap(combo, hold)

    def wait_modifiers_released(self, timeout=1.0):
        """Хоткей с Ctrl/Shift/Alt: ждём, пока их отпустят, иначе TAB уйдёт в игру как Alt+Tab / Ctrl+Tab."""
        try:
            import keyboard
        except ImportError:
            return
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end and any(keyboard.is_pressed(m) for m in ("ctrl", "shift", "alt")):
            time.sleep(0.02)

    def run_bg(self, fn):
        def wrapper():
            if not self.busy.acquire(blocking=False):
                return
            try:
                fn()
            except Exception as e:
                import traceback
                self.log(L("ОШИБКА: ", "ERROR: ") + "".join(traceback.format_exception_only(type(e), e)).strip())
            finally:
                self.busy.release()
        threading.Thread(target=wrapper, daemon=True).start()

    def run_quick(self, fn):
        """Вкл/выкл перков и смена вида: не зависят от идущей записи, нажатия не теряются, а выполняются по очереди."""
        def wrapper():
            if not self.vis_lock.acquire(timeout=5):
                return
            try:
                fn()
            except Exception as e:
                import traceback
                self.log(L("ОШИБКА: ", "ERROR: ") + "".join(traceback.format_exception_only(type(e), e)).strip())
            finally:
                self.vis_lock.release()
        threading.Thread(target=wrapper, daemon=True).start()

    # ------------------------------------------------------------ основное
    def beep(self, kind):
        sound.play(kind, self.cfg["sound_volume"], self.cfg["sound"])

    def capture(self):
        """Хоткей: программа сама открывает TAB, записывает перки и закрывает меню."""
        force = time.monotonic() < self._keep_until      # второе нажатие сразу после «оставил прежние»
        self._keep_until = 0.0
        was_hidden = not self.cfg.get("layer_visible", True)
        if was_hidden:
            # нажали «записать» — значит, перки снова нужны; новый слой покажет сама запись
            self.cfg["layer_visible"] = True
            self.save_config_quiet()
            self.ui(self.update_vis_button)
            self.update_tray_menu()
        self.wait_modifiers_released()
        if self.overlay:
            self.overlay.begin_own_capture()
        n0 = self._attempt_no
        try:
            self._capture(force)
        finally:
            if self.overlay:
                self.overlay.end_own_capture()
            if was_hidden:
                kind = self.last_attempt["kind"] if self.last_attempt and self._attempt_no != n0 else "error"
                if kind == "info" and self.analysis and self.preview_src != "demo":
                    self.publish(self.current_layer())     # тот же матч — прежние перки и есть нужные
                elif kind == "error":
                    # не записалось — не показываем перки прошлого матча, остаёмся скрытыми (плашка скажет почему)
                    self.cfg["layer_visible"] = False
                    self.save_config_quiet()
                    self.ui(self.update_vis_button)
                    self.update_tray_menu()

    def _delay(self):
        return self._clamp_delay(self.cfg.get("tab_delay_ms", 250)) / 1000

    def _capture(self, force=False):
        c = self.cfg
        t0 = time.perf_counter()
        time.sleep(0.03)
        hud = grab(c["monitor"])
        key = c["tab_key"]
        delay = self._delay()
        if c["tab_mode"] == "hold":
            self._synthetic_keys, self._synthetic_until = {key}, time.monotonic() + delay + 1.0
            key_down(key)
            time.sleep(delay)
            tab = grab(c["monitor"])
            key_up(key)
        else:
            self.press(key)
            time.sleep(delay)
            tab = grab(c["monitor"])
        opened = core.tab_open_any(tab, hud)
        if c["tab_mode"] == "toggle":
            if not opened:
                time.sleep(delay)
                tab = grab(c["monitor"])
                opened = core.tab_open_any(tab, hud)
            if opened or core.tab_probably_open(tab):
                self.press(key)                 # закрываем меню (и когда распознать до конца не вышло)
        self.save_debug(hud, tab)
        if not opened:
            self.report_result("error", L("Меню TAB не найдено", "TAB menu not found"),
                               L("Нажимайте во время матча. Если меню открывается медленно — увеличьте задержку "
                                 "на вкладке «Настройки» или выберите там «удерживать».",
                                 "Press it during a match. If the menu opens slowly, increase the delay on the "
                                 "“Settings” tab or switch TAB to “hold” there."))
            return
        self.finish_capture(hud, tab, t0, force=force)

    def passive_tab(self):
        """Пассивный режим: игрок сам нажал TAB. Снимаем кадр сразу и ещё раз через задержку —
        один из них с открытым меню, другой без. Ничего не нажимаем."""
        if not self.busy.acquire(blocking=False):
            return
        try:
            t0 = time.perf_counter()
            if self.overlay:
                self.overlay.begin_own_capture()
            try:
                f0 = grab(self.cfg["monitor"])
                time.sleep(self._delay())
                f1 = grab(self.cfg["monitor"])
            finally:
                if self.overlay:
                    self.overlay.end_own_capture()
            open0 = core.tab_open_any(f0)
            open1 = core.tab_open_any(f1, None if open0 else f0)
            if open1 and not open0:
                hud, tab = f0, f1                 # TAB открыли
            elif open0 and not open1:
                hud, tab = f1, f0                 # TAB закрыли
            else:
                return                            # не матч / меню не менялось — молча пропускаем
            self.save_debug(hud, tab)
            self.finish_capture(hud, tab, t0, passive=True)
        except Exception as e:
            import traceback
            self.log(L("ОШИБКА: ", "ERROR: ") + "".join(traceback.format_exception_only(type(e), e)).strip())
        finally:
            self.busy.release()

    def save_debug(self, hud, tab):
        if not self.cfg["save_debug"]:
            return
        try:
            os.makedirs(DEBUG_DIR, exist_ok=True)
            core.imwrite_unicode(os.path.join(DEBUG_DIR, "last_hud.png"), hud)
            core.imwrite_unicode(os.path.join(DEBUG_DIR, "last_tab.png"), tab)
        except Exception as e:
            self.log(L("Не удалось сохранить отладочные снимки: ", "Could not save debug screenshots: ") + str(e))

    def report_result(self, kind, title, hint="", quiet=False):
        """Итог попытки записи: звук, плашка в углу экрана, журнал и строка на «Главной»."""
        self.last_attempt = {"time": time.strftime("%H:%M:%S"), "kind": kind, "title": title, "hint": hint}
        self._attempt_no += 1
        self.log(title + (" — " + hint if hint else ""))
        self.ui(self.refresh_home)
        if quiet:
            return
        self.beep({"ok": "ok", "error": "error"}.get(kind, "warn"))
        self.show_toast(kind, title, hint)

    def finish_capture(self, hud, tab, t0, force=False, passive=False):
        verdict = self.process(hud, tab, "capture", force=force)
        if verdict is None:
            return
        kind, title, hint = verdict
        if kind in ("ok", "warn"):
            self._start_match_watch()
            kind, title, hint = self._names_hidden_note(kind, title, hint)
        # пассивный режим: TAB открывают постоянно; если перки скрыли в этом же матче — не включаем их обратно сами
        if (kind in ("ok", "warn") and not self.cfg.get("layer_visible", True)
                and not (passive and self._judged_same)):
            self.cfg["layer_visible"] = True
            self.save_config_quiet()
            self.ui(self.update_vis_button)
            self.update_tray_menu()
            if self.analysis:
                self.publish(self.current_layer())
        # в пассивном режиме TAB открывают часто — про «оставил прежние» молчим, только журнал
        self.report_result(kind, title, hint, quiet=passive and kind == "info")
        if kind in ("ok", "warn"):
            self.log(L(f"Перки записаны за {int((time.perf_counter() - t0) * 1000)} мс.",
                       f"Perks captured in {int((time.perf_counter() - t0) * 1000)} ms."))

    # ------------------------------------------------------------ проверка снимка
    def judge_capture(self, diag, sv, mp, force=False):
        """Можно ли применять новый снимок. Возвращает (вид, заголовок, подсказка):
        error — ничего не меняем (причина и как исправить), info — оставили прежние перки этого матча,
        warn — применили, но часть расстановки неуверенная, ok — всё хорошо.
        Персонажи в проверке не участвуют — только качество снимка, ники и перки."""
        key = pretty_key(self.cfg["hotkey_capture"])
        if not diag.get("tab_loaded", True):
            return ("error", L("Перки в меню TAB ещё не прогрузились", "Perks in the TAB menu haven't loaded yet"),
                    L("Откройте TAB ещё раз через пару секунд.", "Open TAB again in a couple of seconds."))
        why, rel = diag.get("why", []), diag.get("reliable", [])
        others = [j for j in range(len(why)) if why[j] != "self"]
        if others and not any(rel[j] for j in others):
            if not diag.get("hud_ready", True):
                return ("error", L("Аватарки тиммейтов ещё не загрузились", "Teammates' portraits haven't loaded yet"),
                        L("Подождите 2–3 секунды после начала матча, пока слева появятся аватарки, и запишите перки снова.",
                          "Wait 2–3 seconds after the match starts until the portraits appear on the left, then capture again."))
            return ("error", L("Не удалось узнать тиммейтов на экране", "Couldn't recognise the teammates on screen"),
                    L("Аватарки закрыты значками (крюк, смерть, побег), а ники не читаются. Перки не менялись — "
                      "запишите их, когда аватарки будут видны, например в начале следующего матча.",
                      "Portraits are covered by icons (hook, death, escape) and nicknames can't be read. Nothing was "
                      "changed — capture again when the portraits are visible, e.g. at the start of the next match."))
        weak = [j for j in others if not rel[j]]
        sig = core.tab_signature(sv)
        old = self.last_good
        same = (old is not None and time.time() - old["time"] < 3600 and core.same_match(old["sig"], sig))
        self._judged_same = bool(same)
        quality = (diag.get("quality", 0), diag.get("confidence", 0.0))
        if same and not force and quality[0] < old["quality"][0]:
            self._keep_until = time.monotonic() + 8
            return ("info", L("Оставил прежние перки", "Kept the previous perks"),
                    L(f"Это тот же матч, а новый снимок хуже прежнего ({self._weak_text(weak, sv, mp)}). "
                      f"Нажмите {key} ещё раз в течение 8 секунд, чтобы всё равно обновить.",
                      f"Same match, and the new shot is worse than the previous one ({self._weak_text(weak, sv, mp)}). "
                      f"Press {key} again within 8 seconds to update anyway."))
        self.last_good = {"sig": sig, "quality": quality, "time": time.time()}
        if weak:
            return ("warn", L("Перки записаны, но не у всех точно", "Perks captured, but not all for sure"),
                    L(f"Не уверен: {self._weak_text(weak, sv, mp)}. Лучше записать, когда аватарки видны, — "
                      "например в начале матча.",
                      f"Not sure about: {self._weak_text(weak, sv, mp)}. Better capture while the portraits are visible — "
                      "e.g. at the start of a match."))
        return ("ok", L("Перки записаны", "Perks captured") + (L(" (принудительно)", " (forced)") if force else ""), "")

    def _names_hidden_note(self, kind, title, hint):
        """На HUD не прочитан ни один ник — скорее всего, в игре включено скрытие ников."""
        if self._last_diag.get("hud_names_seen", 1) != 0:
            return kind, title, hint
        text = L("Ники на экране не найдены. Если в настройках игры включено скрытие ников — выключите его: "
                 "без ников одинаковых персонажей программа может перепутать, а перки не спрячутся сами после матча.",
                 "No nicknames found on screen. If name hiding is on in the game settings, turn it off: without "
                 "nicknames the app may mix up identical characters, and the perks won't hide by themselves after the match.")
        self.log(text)
        if self._names_warned:
            return kind, title, hint
        self._names_warned = True
        return "warn", L("Перки записаны, но ники не видны", "Perks captured, but nicknames aren't visible"), text

    # ------------------------------------------------------------ автоскрытие после матча
    def _start_match_watch(self):
        self.watch = None
        if not self.cfg.get("auto_hide", True) or not self.analysis:
            return
        if self._last_diag.get("hud_names_seen", 1) == 0:
            return                       # ники скрыты в игре — без них конец матча не определить, не гадаем
        try:
            import ocr
            if not ocr.available():
                return
            g, sv, mp, _hud = self.analysis
            w = matchwatch.MatchWatch(sv, mp, g, self.cfg.get("auto_hide_sec", 20))
            self.watch = w if w.active else None
        except Exception as e:
            self.log(L("Автоскрытие не запущено: ", "Auto-hide not started: ") + str(e))

    def _match_watch_loop(self):
        while True:
            time.sleep(2.5)
            w = self.watch
            try:
                if (w is None or not self.cfg.get("auto_hide", True) or self.preview_src != "capture"
                        or self.busy.locked()):
                    continue
                if not winutil.game_active():
                    w.absent_since = None              # свернули игру — отсчёт заново, когда вернутся
                    continue
                visible = self.cfg.get("layer_visible", True)
                if not visible and w.hidden_at is None:
                    continue                           # скрыто вручную — ничего не читаем
                if self.overlay:
                    self.overlay.begin_own_capture()
                try:
                    img = grab(self.cfg["monitor"])
                finally:
                    if self.overlay:
                        self.overlay.end_own_capture()
                img = core.normalize_capture(img, self.cfg["resolution"])
                if img.shape[1] != w.g.width or img.shape[0] != w.g.height:
                    continue                           # сменили разрешение — ждём новой записи
                if self.cfg["output"] == "reshade":
                    img = self._remove_old_layer(img)  # наш же слой в кадре не должен мешать читать ники
                act = w.tick(img, visible)
                if act == "hide":
                    self.run_quick(self._auto_hide)
                elif act == "show":
                    self.run_quick(self._auto_show)
            except Exception as e:
                print("match-watch:", e)

    def _auto_hide(self):
        if not self.cfg.get("layer_visible", True):
            return
        self.set_visibility(False, quiet=True)
        self.beep("off")
        key = pretty_key(self.cfg["hotkey_toggle"]) if self.cfg.get("hotkey_toggle") else ""
        self.log(L("Ников тиммейтов на экране нет — матч закончился, перки скрыты.",
                   "Teammates' nicknames are gone — the match is over, perks hidden."))
        self.show_toast("info", L("Матч закончился — перки скрыты", "Match over — perks hidden"),
                        L(f"{key} — показать снова.", f"Press {key} to show them again.") if key else "", duration=3.0)

    def _auto_show(self):
        if self.cfg.get("layer_visible", True):
            return
        self.set_visibility(True, quiet=True)
        self.beep("on")
        self.log(L("Ники снова на экране — это тот же матч, перки показаны обратно.",
                   "Nicknames are back — same match, perks shown again."))
        self.show_toast("ok", L("Перки снова показаны", "Perks are shown again"), "", duration=2.5)

    def _weak_text(self, weak, sv, mp):
        import ocr
        parts = []
        for j in weak:
            i = mp[j][0]
            name = ocr.clean_nick(sv[i].get("name", ""), sv[i].get("hud_name")) or L(f"слот {j + 1}", f"slot {j + 1}")
            reason = (L("одинаковые персонажи, ник не прочитан", "identical characters, nickname not read")
                      if self._last_why.get(j) == "twin" else
                      L("аватарка закрыта значком, ник не прочитан", "portrait covered by an icon, nickname not read"))
            parts.append(f"{name} — {reason}")
        return "; ".join(parts) if parts else L("часть аватарок не видна", "some portraits aren't visible")

    # ------------------------------------------------------------ надпись в углу экрана
    def show_toast(self, kind, title: str, hint: str = "", force=False, duration=None):
        if not self.toast or not (self.cfg.get("toast", True) or force):
            return
        try:
            x, y, w, h = monitor_rect(self.cfg["monitor"])
            img = render_toast(kind, title, hint, h)
            m = int(h * 0.03)
            self.toast.show(img, x + m, y + m)
            if self._toast_timer:
                self._toast_timer.cancel()
            if duration is None:
                duration = 2.2 if kind in ("ok", True) else 6.0
            self._toast_timer = threading.Timer(duration, self.toast.clear)
            self._toast_timer.daemon = True
            self._toast_timer.start()
        except Exception as e:
            print("toast:", e)

    def process(self, hud, tab, label, publish=True, quiet=False, force=False):
        """Распознать пару снимков. Для настоящего захвата (label="capture") сначала проверяем качество:
        плохой снимок ничего не меняет. Возвращает (вид, заголовок, подсказка) или None."""
        c = self.cfg
        hud = core.normalize_capture(hud, c["resolution"])
        tab = core.normalize_capture(tab, c["resolution"])
        if hud.shape != tab.shape:
            tab = cv2.resize(tab, (hud.shape[1], hud.shape[0]), interpolation=cv2.INTER_AREA)
        if label == "capture" and c["output"] == "reshade":
            hud = self._remove_old_layer(hud)
        lg = (lambda *a: None) if quiet else self.log
        diag = {}
        self._last_diag = diag
        if c["auto_scale"]:
            g, sv, mp = core.analyze(hud, tab, log=lg, auto=True, hint=c.get("scale_hint"), diag=diag)
        else:
            g, sv, mp = core.analyze(hud, tab, c["menu_scale"], c["hud_scale"], log=lg, diag=diag)
        verdict = None
        if label == "capture":
            self._last_why = dict(enumerate(diag.get("why", [])))
            verdict = self.judge_capture(diag, sv, mp, force)
            if verdict[0] in ("error", "info"):
                return verdict                       # ничего не меняем: ни слой, ни превью
        if c["auto_scale"] and label != "demo" and diag.get("quality", 0) >= 2:
            c["scale_hint"] = g.hud_scale            # запоминаем масштаб только по хорошему снимку
            self.save_config_quiet()
        if sv[0].get("self") and not quiet and c["hide_self"]:
            lg(L("Вы играете за выжившего — свои перки скрыты.", "You're playing survivor — your own perks are hidden."))
        self.analysis = (g, sv, mp, hud)
        self.preview_src = label
        if label in ("capture", "files"):
            self.last_capture = {"time": time.strftime("%H:%M:%S"), "src": label, "survivors": sv, "mapping": mp,
                                 "weak": [j for j, r in enumerate(diag.get("reliable", [])) if not r]}
            self.ui(self.refresh_home)
        layer = self.current_layer()
        if publish:
            self.publish(layer)
        self.show_preview(core.composite_preview(hud, layer))
        return verdict

    def _remove_old_layer(self, hud):
        """В режиме ReShade наш прошлый слой виден на снимке игры — затираем его, чтобы не мешал
        узнавать аватарки и читать ники."""
        a = self._last_alpha
        if a is None or a.shape != hud.shape[:2]:
            return hud
        mask = (a > 8).astype(np.uint8)
        ys, xs = np.nonzero(mask)
        if len(xs) == 0:
            return hud
        pad = 6
        x0, x1 = max(0, xs.min() - pad), min(hud.shape[1], xs.max() + pad + 1)
        y0, y1 = max(0, ys.min() - pad), min(hud.shape[0], ys.max() + pad + 1)
        out = hud.copy()
        m = cv2.dilate(mask[y0:y1, x0:x1], np.ones((3, 3), np.uint8)) * 255
        out[y0:y1, x0:x1] = cv2.inpaint(np.ascontiguousarray(hud[y0:y1, x0:x1]), m, 3, cv2.INPAINT_TELEA)
        return out

    def push_to_game(self):
        if not self.cfg.get("layer_visible", True) and self.preview_src != "demo":
            self.set_visibility(True)
            return
        if self.preview_src == "demo":
            self.log(L("В игру отправляется только настоящая запись или тест на своих скриншотах.",
                       "Only a real capture or your own screenshots can be sent to the game."))
            return
        layer = self.current_layer()
        if layer is not None:
            self.publish(layer)

    def toggle_layout(self):
        keys = list(core.LAYOUT_NAMES)
        nxt = keys[(keys.index(self.cfg["layout"]) + 1) % len(keys)]
        self.cfg["layout"] = nxt
        self.save_config_quiet()

        def ui():
            try:
                self.var_layout.set(nxt)
                self.load_style_vars()
            except tk.TclError:
                pass
            self.refresh_preview()
            self.refresh_home()
        self.ui(ui)
        self.beep("switch")
        if self.analysis and self.preview_src != "demo":
            self.publish(self.current_layer())

    def publish(self, layer_bgra: np.ndarray):
        with self._out_lock:
            self._publish(layer_bgra)

    def _publish(self, layer_bgra: np.ndarray):
        if not self.cfg.get("layer_visible", True):
            return                       # оверлей выключен — новый слой покажем при включении
        if self.cfg["output"] == "overlay":
            self.publish_overlay(layer_bgra)
        else:
            self.publish_reshade(layer_bgra)
        if self.cfg.get("obs_output"):
            self.write_obs(layer_bgra if layer_bgra.shape[0] > 8 else None)

    def update_vis_button(self):
        if not getattr(self, "btn_vis", None):
            return
        on = self.cfg.get("layer_visible", True)
        try:
            self.btn_vis.configure(text=L("Выключить перки", "Turn perks off") if on else L("Включить перки", "Turn perks on"),
                                   style="TButton" if on else "Accent.TButton")
            self.home_vis.configure(text=("● " + L("Перки показываются", "Perks are shown")) if on
                                    else ("○ " + L("Перки скрыты", "Perks are hidden")),
                                    fg=C["ok"] if on else C["warn"])
        except tk.TclError:
            return
        self.refresh_home()

    def set_visibility(self, visible: bool, quiet=False):
        self.cfg["layer_visible"] = bool(visible)
        self.save_config_quiet()
        self.ui(self.update_vis_button)
        self.update_tray_menu()
        if visible:
            layer = self.current_layer() if self.analysis and self.preview_src != "demo" else None
            if layer is not None:
                self.publish(layer)
        else:
            self._clear_all_outputs()
        if not quiet:
            self.log(L("Перки включены.", "Perks on.") if visible else L("Перки выключены.", "Perks off."))

    def toggle_visibility(self):
        if self.watch:
            self.watch.manual_change()
        on = not self.cfg.get("layer_visible", True)
        self.set_visibility(on)
        self.beep("on" if on else "off")
        key = pretty_key(self.cfg["hotkey_toggle"]) if self.cfg.get("hotkey_toggle") else ""
        if on:
            self.show_toast("ok", L("Перки показаны", "Perks are shown"),
                            L(f"{key} — скрыть", f"Press {key} to hide them.") if key else "", duration=2.5)
        else:
            self.show_toast("info", L("Перки скрыты", "Perks are hidden"),
                            L(f"{key} — показать снова. Записанные перки сохранены.",
                              f"Press {key} to show them again. Captured perks are kept.") if key else "",
                            duration=3.0)

    def publish_overlay(self, layer_bgra: np.ndarray):
        x, y, w, h = monitor_rect(self.cfg["monitor"])
        if layer_bgra.shape[1] != w or layer_bgra.shape[0] != h:
            # слой посчитан для разрешения игры — растягиваем на монитор (игра в «без рамки» занимает весь экран)
            layer_bgra = cv2.resize(layer_bgra, (w, h), interpolation=cv2.INTER_LINEAR)
        self.overlay.show(layer_bgra, x, y)
        self.log(L("Перки показаны поверх игры.", "Perks shown over the game."))

    def publish_reshade(self, layer_bgra: np.ndarray, quiet=False):
        with self._out_lock:
            self._publish_reshade(layer_bgra, quiet)

    def _publish_reshade(self, layer_bgra: np.ndarray, quiet=False):
        if not self.game_ready():
            self.log(L("Папка игры с ReShade не указана — слой не записан (только превью).",
                       "Game folder with ReShade not set — layer not written (preview only)."))
            return
        g = self.cfg["game_dir"]
        sd, td = gp.reshade_dirs(g)
        os.makedirs(td, exist_ok=True)
        png = os.path.join(td, PNG_NAME)
        tmp = png + ".tmp.png"
        core.imwrite_unicode(tmp, layer_bgra)
        os.replace(tmp, png)
        self._last_alpha = layer_bgra[:, :, 3].copy() if layer_bgra.shape[0] > 8 else None
        fx = os.path.join(sd, FX_NAME)
        if not os.path.exists(fx):
            self.install(force=True)
        if os.path.exists(fx):
            with open(fx, "r", encoding="utf-8") as f:
                lines = f.read().split("\n")
            self.fx_rev += 1
            lines = [f"// rev {self.fx_rev} {time.time():.0f}" if l.startswith("// rev") else l for l in lines]
            with open(fx, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        if self.cfg["reload_key"]:
            if winutil.game_active():
                time.sleep(0.05)
                self.press(self.cfg["reload_key"])
            else:
                # ReShade слышит клавишу, только когда игра активна — нажмём, как только переключитесь в неё
                self._reload_pending = True
                if not quiet:
                    self.log(L("Слой записан — ReShade обновит его, когда вы переключитесь в игру.",
                               "Layer written — ReShade will update it when you switch to the game."))
                return
        if not quiet:
            self.log(L("Слой обновлён в игре.", "Layer updated in game."))

    def _reload_watcher(self):
        while True:
            time.sleep(0.3)
            try:
                if self._reload_pending and winutil.game_active():
                    time.sleep(0.4)                   # даём игре принять фокус
                    if winutil.game_active() and self.cfg["reload_key"]:
                        self._reload_pending = False
                        self.press(self.cfg["reload_key"])
            except Exception:
                pass

    # ------------------------------------------------------------ обновления
    def check_updates(self, manual=False):
        import urllib.request
        try:
            req = urllib.request.Request(RELEASES_API, headers={"User-Agent": f"DBDPerkLayer/{APP_VERSION}",
                                                                "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.loads(r.read().decode("utf-8"))
            tag = str(data.get("tag_name", "")).strip()
            url = data.get("html_url") or RELEASES_URL
            assets = [(a.get("name", ""), a.get("browser_download_url", "")) for a in data.get("assets", [])]
            pick = ([a for a in assets if a[0].lower().endswith(".exe")] +
                    [a for a in assets if a[0].lower().endswith(".zip") and "win" in a[0].lower()] +
                    [a for a in assets if a[0].lower().endswith(".zip")])
            if _ver(tag) > _ver(APP_VERSION):
                self.update_info = (tag.lstrip("vV"), url, pick[0][1] if pick else None, pick[0][0] if pick else None)
                self.log(L(f"Вышла новая версия {self.update_info[0]} — нажмите «Обновить» вверху окна.",
                           f"Version {self.update_info[0]} is out — press “Update” at the top of the window."))
                self.ui(self._show_update)
            elif manual:
                self.log(L(f"У вас последняя версия ({APP_VERSION}).", f"You have the latest version ({APP_VERSION})."))
        except Exception as e:
            if manual:
                self.log(L("Не удалось проверить обновления: ", "Could not check for updates: ") + str(e))

    def start_update(self):
        """Обновление в один клик: скачать новую версию с GitHub, заменить exe и перезапуститься."""
        info = self.update_info
        if not info:
            return
        ver, page, asset_url = info[0], info[1], info[2]
        if not getattr(sys, "frozen", False) or not asset_url:
            webbrowser.open(page)
            return
        if not messagebox.askyesno(APP_NAME, L(f"Скачать и установить версию {ver}?\n\nПрограмма закроется и через пару "
                                               "секунд откроется уже новая. Настройки сохранятся.",
                                               f"Download and install version {ver}?\n\nThe app will close and the new one "
                                               "will open in a couple of seconds. Settings are kept.")):
            return
        try:
            self.btn_update.state(["disabled"])
        except tk.TclError:
            pass
        threading.Thread(target=self._do_update, args=(ver, page, asset_url, info[3] or ""), daemon=True).start()

    def _do_update(self, ver, page, url, name):
        import urllib.request
        import zipfile
        work = os.path.join(DATA_DIR, "update")
        try:
            shutil.rmtree(work, ignore_errors=True)
            os.makedirs(work, exist_ok=True)
            dl = os.path.join(work, name or "download.bin")
            req = urllib.request.Request(url, headers={"User-Agent": f"DBDPerkLayer/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=30) as r, open(dl, "wb") as f:
                total = int(r.headers.get("Content-Length") or 0)
                got, last = 0, -1
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    pct = int(got * 100 / total) if total else -1
                    if pct != last:
                        last = pct
                        self.status(L("Скачиваю обновление… ", "Downloading the update… ") +
                                    (f"{pct}%" if pct >= 0 else f"{got >> 20} MB"))
            new_exe = dl
            if dl.lower().endswith(".zip"):
                with zipfile.ZipFile(dl) as z:
                    members = [m for m in z.namelist() if m.lower().endswith(".exe")]
                    members.sort(key=lambda m: "dbdperklayer" not in m.lower())
                    if not members:
                        raise IOError(L("в архиве нет exe", "no exe in the archive"))
                    new_exe = os.path.join(work, "DBDPerkLayer_new.exe")
                    with z.open(members[0]) as src, open(new_exe, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            with open(new_exe, "rb") as f:
                head = f.read(2)
            if head != b"MZ" or os.path.getsize(new_exe) < 5 * 1024 * 1024:
                raise IOError(L("скачанный файл повреждён", "the downloaded file is damaged"))
            exe = sys.executable
            old = exe + ".old"
            try:
                if os.path.exists(old):
                    os.remove(old)
            except OSError:
                old = exe + f".{int(time.time())}.old"
            os.rename(exe, old)                 # запущенный exe переименовать можно, перезаписать — нет
            try:
                shutil.copyfile(new_exe, exe)
            except Exception:
                os.rename(old, exe)             # не вышло — возвращаем как было
                raise
            self.status(L("Запускаю новую версию…", "Starting the new version…"))
            ready = winutil.update_ready_event()
            try:
                try:
                    proc = self._spawn_independent([exe, "--updated", old], os.path.dirname(exe))
                except Exception:
                    os.replace(old, exe)
                    raise
                # ждём, пока новая версия отметится «запустилась»; упала сразу — возвращаем старую
                started, t_end = False, time.monotonic() + 60
                while time.monotonic() < t_end:
                    if winutil.wait_handle(ready, 400):
                        started = True
                        break
                    if ready is None:
                        time.sleep(0.4)
                    if proc.poll() is not None:
                        break
                if not started and proc.poll() is not None:
                    try:
                        os.replace(old, exe)
                    except OSError:
                        pass
                    code = proc.returncode
                    raise IOError(L(f"новая версия не запустилась (код {code}) — оставил старую",
                                    f"the new version did not start (code {code}) — kept the old one"))
            finally:
                winutil.close_handle(ready)
            self.log(L(f"Версия {ver} установлена — перезапускаюсь.", f"Version {ver} installed — restarting."))
            self.ui(self.quit)
        except Exception as e:
            err = str(e)
            self.log(L("Не удалось обновиться автоматически: ", "Automatic update failed: ") + err)

            def fallback():
                try:
                    self.btn_update.state(["!disabled"])
                except tk.TclError:
                    pass
                if messagebox.askyesno(APP_NAME, L("Не получилось обновиться автоматически:\n", "Automatic update failed:\n")
                                       + err + L("\n\nОткрыть страницу загрузки?", "\n\nOpen the download page?")):
                    webbrowser.open(page)
            self.ui(fallback)

    @staticmethod
    def _spawn_independent(args, cwd):
        """Запуск нашего же exe как отдельной программы: чистое окружение PyInstaller и сброшенный
        каталог DLL (иначе новая версия цепляется за временную папку старой)."""
        import subprocess
        frozen = getattr(sys, "frozen", False) and sys.platform == "win32"
        if frozen:
            try:
                ctypes.windll.kernel32.SetDllDirectoryW(None)
            except Exception:
                frozen = False
        try:
            return subprocess.Popen(args, cwd=cwd, env=_clean_child_env(), close_fds=True,
                                    creationflags=0x00000200 if sys.platform == "win32" else 0)
        finally:
            if frozen:
                try:
                    ctypes.windll.kernel32.SetDllDirectoryW(sys._MEIPASS)
                except Exception:
                    pass

    @staticmethod
    def _remove_stale_old_exe():
        """Остатки прошлых обновлений (DBDPerkLayer.exe.old) рядом с exe — удаляем тихо."""
        if not getattr(sys, "frozen", False):
            return

        def job():
            exe = sys.executable
            folder, base = os.path.dirname(exe), os.path.basename(exe).lower()
            try:
                names = os.listdir(folder)
            except OSError:
                return
            for n in names:
                nl = n.lower()
                if nl.startswith(base + ".") and nl.endswith(".old"):
                    for _ in range(20):
                        try:
                            os.remove(os.path.join(folder, n))
                            break
                        except FileNotFoundError:
                            break
                        except OSError:
                            time.sleep(0.5)
        threading.Thread(target=job, daemon=True).start()

    def _cleanup_after_update(self, old_path):
        """Новая версия запущена — удаляем старый exe (он мог ещё закрываться)."""
        def job():
            for _ in range(40):
                try:
                    if not os.path.exists(old_path):
                        break
                    os.remove(old_path)
                    break
                except OSError:
                    time.sleep(0.5)
            shutil.rmtree(os.path.join(DATA_DIR, "update"), ignore_errors=True)
        threading.Thread(target=job, daemon=True).start()
        self.log(L(f"Программа обновлена до версии {APP_VERSION}.", f"Updated to version {APP_VERSION}."))
        self.root.after(1500, lambda: self.show_toast("ok", L(f"DBD Perk Layer обновлён до {APP_VERSION}",
                                                              f"DBD Perk Layer updated to {APP_VERSION}"), force=True))

    def _show_update(self):
        if not self.update_info:
            return
        try:
            self.btn_update.configure(text="⬆ " + L(f"Обновить до {self.update_info[0]}", f"Update to {self.update_info[0]}"))
            if not self.btn_update.winfo_ismapped():
                self.btn_update.pack(side="left", padx=(0, 8), before=self.btn_tray)
        except tk.TclError:
            pass
        if self.tray:
            try:
                self.tray.notify(L(f"Доступна версия {self.update_info[0]}", f"Version {self.update_info[0]} is available"), APP_NAME)
            except Exception:
                pass

    # ------------------------------------------------------------ тест, отчёт, отзывы
    def test_from_files(self):
        hud_p = filedialog.askopenfilename(title=L("1/2: скриншот ИГРЫ (видны аватарки слева)", "1/2: GAME screenshot (portraits on the left)"),
                                           filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp")])
        if not hud_p:
            return
        tab_p = filedialog.askopenfilename(title=L("2/2: скриншот меню TAB", "2/2: TAB menu screenshot"),
                                           filetypes=[("Images", "*.png *.jpg *.jpeg *.bmp")])
        if not tab_p:
            return
        self.nb.select(0)
        self.run_bg(lambda: self.process(core.imread_unicode(hud_p), core.imread_unicode(tab_p), "files"))

    def _report_extra(self):
        g = self.analysis[0] if self.analysis else None
        return {"game_dir": self.cfg.get("game_dir"), "game_ready": self.game_ready(),
                "last_scale_menu": g.menu_scale if g else None, "last_scale_hud": g.hud_scale if g else None,
                "last_size": [g.width, g.height] if g else None,
                "presets": [(p, gp.preset_has_effect(p)) for p in (gp.find_presets(self.cfg["game_dir"]) if self.game_ready() else [])]}

    def make_report(self, open_folder=True):
        try:
            path = report.make_report(DATA_DIR, DEBUG_DIR, self.cfg, "".join(self._log_lines), APP_VERSION, self._report_extra())
        except Exception as e:
            messagebox.showerror(APP_NAME, L("Не удалось создать отчёт: ", "Could not create the report: ") + str(e))
            return None
        self.log(L("Отчёт сохранён: ", "Report saved: ") + path)
        if open_folder and sys.platform == "win32":
            import subprocess
            subprocess.Popen(["explorer", "/select,", path])
        return path

    def send_feedback(self):
        path = self.make_report(open_folder=True)
        if not path:
            return
        if FEEDBACK_REPO:
            body = L(
                "**Что случилось / что предлагаете:**\n\n\n**Что ожидали увидеть:**\n\n\n"
                f"---\nВерсия: {APP_VERSION}\nПеретащите сюда файл отчёта: `{os.path.basename(path)}` (он уже открыт в проводнике)\n",
                "**What happened / your idea:**\n\n\n**What did you expect:**\n\n\n"
                f"---\nVersion: {APP_VERSION}\nDrag the report file here: `{os.path.basename(path)}` (already shown in Explorer)\n")
            webbrowser.open(report.issue_url(FEEDBACK_REPO, L("Проблема: ", "Issue: "), body))
        else:
            messagebox.showinfo(APP_NAME, L("Отчёт сохранён и открыт в проводнике.\nОтправьте этот файл автору — "
                                            f"{AUTHOR}, twitch.tv/who_yasha.",
                                            "The report is saved and shown in Explorer.\nSend this file to the author — "
                                            f"{AUTHOR}, twitch.tv/who_yasha."))

    # ------------------------------------------------------------ первый запуск
    def ask_language(self):
        """Самое первое окно — выбор языка (подсвечен язык Windows)."""
        win = tk.Toplevel(self.root)
        win.title("Language / Язык")
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()
        sys_lang = system_lang()
        box = ttk.Frame(win, padding=24); box.pack()
        if self.logo_pil:
            tk.Label(box, image=self._logo_wiz, bg=C["bg"]).pack(pady=(0, 10))
        ttk.Label(box, text="LANGUAGE / ЯЗЫК / IDIOMA", style="Head.TLabel").pack()
        ttk.Label(box, text="Choose the interface language · Выберите язык · Elige el idioma · Escolha o idioma",
                  style="Sub.TLabel").pack(pady=(2, 16))
        row = ttk.Frame(box); row.pack()

        def choose(code):
            self.cfg["lang_chosen"] = True
            win.grab_release()
            win.destroy()
            self.set_language(code)
            self.save_config_quiet()
            if not self.cfg.get("wizard_done"):
                self.root.after(200, self.open_wizard)
        for code, name, _short in LANGS:
            ttk.Button(row, text=name, width=12, style="Accent.TButton" if code == sys_lang else "TButton",
                       command=lambda c=code: choose(c)).pack(side="left", padx=5, ipady=6)
        win.protocol("WM_DELETE_WINDOW", lambda: choose(sys_lang))
        win.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_rooty() + 120
        win.geometry(f"+{max(0, x)}+{max(0, y)}")

    def open_wizard(self):
        Wizard(self)


class Wizard:
    """Мастер первого запуска: язык и папка игры → ReShade и пресеты → проверка в игре."""

    def __init__(self, app: App):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title(L("Мастер настройки", "Setup wizard") + " — " + APP_NAME)
        self.win.configure(bg=C["bg"])
        self.win.resizable(False, False)
        self.win.transient(app.root)
        self.win.grab_set()
        self.step = 0
        self.body = None
        app._lang_listeners = [self._relang]
        self.win.bind("<Destroy>", lambda e: setattr(app, "_lang_listeners", []) if e.widget is self.win else None)
        self.render()
        self.win.update_idletasks()
        x = app.root.winfo_rootx() + 60
        y = app.root.winfo_rooty() + 60
        (wx, wy, ww, wh), _vs = app._screen_limits()
        extra = int(160 * app._scale())          # шаги мастера бывают выше первого + заголовок окна
        x = max(wx, min(x, wx + ww - self.win.winfo_reqwidth() - 16))
        y = max(wy, min(y, wy + wh - self.win.winfo_reqheight() - extra))
        self.win.geometry(f"+{x}+{y}")

    def render(self):
        if self.body is not None:
            self.body.destroy()
        a = self.app
        self.body = ttk.Frame(self.win, padding=18)
        self.body.pack(fill="both", expand=True)
        head = ttk.Frame(self.body); head.pack(fill="x", pady=(0, 12))
        if a.logo_pil:
            tk.Label(head, image=a._logo_wiz, bg=C["bg"]).pack(side="left", padx=(0, 14))
        tb = ttk.Frame(head); tb.pack(side="left")
        ttk.Label(tb, text=L("ДОБРО ПОЖАЛОВАТЬ", "WELCOME"), style="Head.TLabel").pack(anchor="w")
        steps = [L("Режим", "Mode"), L("Игра", "Game"), L("Как записывать", "Capture")]
        sr = ttk.Frame(tb); sr.pack(anchor="w", pady=(4, 0))
        for i, s in enumerate(steps):
            tk.Label(sr, text=f" {i + 1}. {s} ", bg=C["accent"] if i == self.step else C["panel"],
                     fg=C["bone"] if i == self.step else C["muted"], font=F_TAB).pack(side="left", padx=(0, 4))

        o, f = card(self.body)
        o.pack(fill="x")
        getattr(self, f"page{self.step}")(f)

        nav = ttk.Frame(self.body); nav.pack(fill="x", pady=(14, 0))
        ttk.Button(nav, text=L("Пропустить", "Skip"), command=self.finish).pack(side="left")
        if self.step < 2:
            ttk.Button(nav, text=L("Далее →", "Next →"), style="Accent.TButton", command=self.next).pack(side="right")
        else:
            ttk.Button(nav, text=L("Готово", "Done"), style="Accent.TButton", command=self.finish).pack(side="right")
        if self.step > 0:
            ttk.Button(nav, text=L("← Назад", "← Back"), command=self.back).pack(side="right", padx=6)

    def _relang(self):
        self.win.title(L("Мастер настройки", "Setup wizard") + " — " + APP_NAME)
        self.win.lift()
        self.render()

    def line(self, f, text, style="Panel.TLabel"):
        ttk.Label(f, text=text, style=style, justify="left", wraplength=500).pack(anchor="w", pady=2)

    def page0(self, f):
        a = self.app
        lr = ttk.Frame(f, style="Panel.TFrame"); lr.pack(anchor="w", pady=(0, 8))
        ttk.Label(lr, text="Язык / Language / Idioma:", style="Panel.TLabel").pack(side="left", padx=(0, 8))
        for code, name, _short in LANGS:
            ttk.Radiobutton(lr, text=name, value=code, variable=a.var_lang,
                            command=a.on_lang).pack(side="left", padx=4)
        self.line(f, L("Программа показывает перки тиммейтов рядом с их аватарками. Как их показывать?",
                       "The app shows your teammates' perks next to their portraits. How should they be shown?"))
        var = tk.StringVar(value=a.cfg["output"])

        def pick():
            if var.get() != a.cfg["output"]:
                a.var_output.set(var.get())
                a.on_output_changed()
                self.win.lift()
                self.render()
        ttk.Radiobutton(f, text=L("Окном поверх игры — ничего ставить не нужно (проще)",
                                  "Overlay window — nothing to install (easier)"),
                        value="overlay", variable=var, command=pick).pack(anchor="w", pady=1)
        self.line(f, L("Нужен режим экрана «Оконный без рамки». Можно скрыть перки от стрима.",
                       "Needs “Borderless windowed”. The perks can be hidden from the stream."), "Muted.TLabel")
        ttk.Radiobutton(f, text=L("Через ReShade — перки рисуются внутри игры", "Via ReShade — perks are drawn inside the game"),
                        value="reshade", variable=var, command=pick).pack(anchor="w", pady=(6, 1))
        self.line(f, L("Нужен установленный ReShade. Перки видны в любом режиме экрана и на стриме.",
                       "Needs ReShade installed. The perks show in any display mode and on stream."), "Muted.TLabel")

    def page1(self, f):
        a = self.app
        if a.cfg["output"] == "overlay":
            self.line(f, L("ReShade и папка игры для этого режима не нужны.", "Neither ReShade nor the game folder is needed."))
            fs = winutil.dbd_fullscreen_mode()
            if fs == 0:
                tk.Label(f, text=L("✖ В настройках DBD стоит «Полноэкранный» режим — переключите на «Оконный без рамки».",
                                   "✖ DBD is set to “Fullscreen” — switch it to “Borderless windowed”."),
                         bg=C["panel"], fg=C["bad"], font=F_BOLD, wraplength=500, justify="left").pack(anchor="w", pady=6)
            elif fs in (1, 2):
                tk.Label(f, text=L("✔ Режим экрана в DBD подходит.", "✔ DBD display mode is fine."), bg=C["panel"],
                         fg=C["ok"], font=F_BOLD).pack(anchor="w", pady=6)
            else:
                self.line(f, L("Включите в настройках DBD режим экрана «Оконный без рамки» (Borderless) — "
                               "в полноэкранном режиме окно поверх игры не видно.",
                               "Set DBD's display mode to “Borderless windowed” — the overlay can't be seen in exclusive fullscreen."))
            ttk.Checkbutton(f, text=L("Скрывать перки от записи и стрима (OBS, Discord) — их увидите только вы",
                                      "Hide the perks from recording and streaming (OBS, Discord) — only you see them"),
                            variable=a.bind_cfg(tk.BooleanVar(value=a.cfg["overlay_hide_capture"]), "overlay_hide_capture", bool,
                                                after=lambda: a.overlay.set_hide_from_capture(a.cfg["overlay_hide_capture"]))
                            ).pack(anchor="w", pady=(6, 0))
            return
        g = a.cfg.get("game_dir", "")
        ok = bool(g) and gp.game_exe_in(g)
        tk.Label(f, text=("✔ " + g) if ok else L("✖ Игра пока не найдена", "✖ Game not found yet"), bg=C["panel"],
                 fg=C["ok"] if ok else C["bad"], font=F_BOLD, wraplength=500, justify="left").pack(anchor="w", pady=(0, 6))
        b = ttk.Frame(f, style="Panel.TFrame"); b.pack(anchor="w")
        ttk.Button(b, text=L("Указать папку…", "Choose folder…"),
                   command=lambda: (a.pick_dir(parent=self.win), self.render())).pack(side="left", padx=(0, 6))
        ttk.Button(b, text=L("Найти автоматически", "Auto-detect"), command=lambda: a.auto_find(done=self.render)).pack(side="left")
        self.line(f, L("Подойдёт папка «Dead by Daylight» или любая папка внутри неё.",
                       "The “Dead by Daylight” folder or any folder inside it will do."), "Muted.TLabel")
        if not ok:
            return
        tk.Frame(f, bg=C["border"], height=1).pack(fill="x", pady=8)
        if not a.game_ready():
            self.line(f, L("ReShade не найден в папке игры. Установите ReShade (версию БЕЗ поддержки аддонов) "
                           "для DeadByDaylight-Win64-Shipping.exe, затем нажмите «Проверить снова». "
                           "Или вернитесь назад и выберите режим «Окном поверх игры».",
                           "ReShade was not found in the game folder. Install ReShade (the version WITHOUT add-on support) "
                           "for DeadByDaylight-Win64-Shipping.exe, then press “Check again”. "
                           "Or go back and choose the overlay window mode."))
            bb = ttk.Frame(f, style="Panel.TFrame"); bb.pack(anchor="w", pady=6)
            ttk.Button(bb, text=L("Проверить снова", "Check again"), command=self.render).pack(side="left", padx=(0, 6))
            ttk.Button(bb, text=L("Сайт ReShade", "ReShade website"), command=lambda: webbrowser.open("https://reshade.me")).pack(side="left")
            return
        a.install(force=False, announce=False)
        self.line(f, L("Готово: шейдер установлен, клавиша перезагрузки прописана, эффект включён во всех пресетах:",
                       "Done: shader installed, reload key set, effect enabled in all presets:"))
        for p in gp.find_presets(g)[:8]:
            okp = gp.preset_has_effect(p)
            tk.Label(f, text=("✔ " if okp else "✖ ") + os.path.basename(p), bg=C["panel"],
                     fg=C["ok"] if okp else C["bad"], font=F_BODY).pack(anchor="w")
        self.line(f, L("Если игра сейчас запущена — перезапустите её. Для нового пресета: вкладка «Игра» → «Включить во всех пресетах».",
                       "If the game is running, restart it. For a new preset: “Game” tab → “Enable in all presets”."), "Muted.TLabel")

    def page2(self, f):
        a = self.app
        self.line(f, L("Как записывать перки?", "How should the perks be captured?"))
        var = tk.StringVar(value=a.cfg["trigger"])

        def pick():
            a.var_trigger.set(var.get())
            a.on_trigger_changed()
            self.win.lift()
            self.render()
        ttk.Radiobutton(f, text=L(f"По хоткею {pretty_key(a.cfg['hotkey_capture'])} — программа сама жмёт TAB",
                                  f"With {pretty_key(a.cfg['hotkey_capture'])} — the app presses TAB itself"),
                        value="hotkey", variable=var, command=pick).pack(anchor="w", pady=1)
        ttk.Radiobutton(f, text=L("Сам открываю TAB — программа ничего не жмёт",
                                  "I open TAB myself — the app presses nothing"),
                        value="passive", variable=var, command=pick).pack(anchor="w", pady=1)
        tk.Frame(f, bg=C["border"], height=1).pack(fill="x", pady=8)
        self.line(f, L("Проверим в игре:", "Let's test it in game:"))
        self.line(f, "\n".join([
            "1. " + (L("Зайдите в матч в режиме «Оконный без рамки».", "Join a match in “Borderless windowed” mode.")
                     if a.cfg["output"] == "overlay" else L("Зайдите в матч.", "Join a match.")),
            "2. " + a.how_step(),
            "3. " + L("Услышите короткий звук и увидите надпись «Перки записаны» в углу экрана.",
                      "You'll hear a short sound and see “Perks captured” in the corner of the screen.")]))
        b = ttk.Frame(f, style="Panel.TFrame"); b.pack(anchor="w", pady=6)
        ttk.Button(b, text="▶ " + L("Звук «готово»", "“Done” sound"), command=lambda: sound.play("ok", a.cfg["sound_volume"], True)).pack(side="left", padx=(0, 6))
        ttk.Button(b, text="▶ " + L("Надпись", "On-screen note"),
                   command=lambda: a.show_toast("ok", L("Перки записаны", "Perks captured"), force=True)).pack(side="left")
        self.line(f, L("Хоткеи, звук и трей — на вкладке «Настройки». Если что-то не работает — «Настройки» → «Сообщить о проблеме».",
                       "Hotkeys, sound and tray are on the “Settings” tab. If something doesn't work — “Settings” → “Report a bug”."),
                  "Muted.TLabel")

    def next(self):
        self.step = min(2, self.step + 1)
        self.render()

    def back(self):
        self.step = max(0, self.step - 1)
        self.render()

    def finish(self):
        self.app.cfg["wizard_done"] = True
        self.app.save_config_quiet()
        self.win.grab_release()
        self.win.destroy()
        self.app.build_ui()


def selftest(hud_path, tab_path, out_path):
    """Скрытый режим: DBDPerkLayer.exe --selftest hud.png tab.png result.txt — проверка распознавания без игры."""
    import ocr
    lines = []
    try:
        hud, tab = core.imread_unicode(hud_path), core.imread_unicode(tab_path)
        g, sv, mp = core.analyze(hud, tab, log=lines.append, auto=True)
        lines.append("map=" + ",".join(str(i) for i, _, _ in mp))
        lines.append("ocr=" + str(ocr.TESS))
    except Exception as e:
        import traceback
        lines.append("ERROR " + traceback.format_exc())
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    if len(sys.argv) >= 5 and sys.argv[1] == "--selftest":
        selftest(sys.argv[2], sys.argv[3], sys.argv[4])
        return
    updated_from = None
    if "--updated" in sys.argv:
        i = sys.argv.index("--updated")
        updated_from = sys.argv[i + 1] if i + 1 < len(sys.argv) else None
    if updated_from:
        winutil.signal_update_ready()            # старая версия ждёт этого, чтобы закрыться
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WhoYasha.DBDPerkLayer")
        except Exception:
            pass
        k32 = ctypes.windll.kernel32
        t_end = time.monotonic() + 20
        while True:
            h = k32.CreateMutexW(None, False, "DBDPerkLayer_single_instance")
            if k32.GetLastError() != 183:
                break
            if updated_from and time.monotonic() < t_end:
                k32.CloseHandle(h)               # после обновления ждём, пока закроется старая версия
                time.sleep(0.3)
                continue
            # уже запущена — просим её показать окно (даже если она в трее) и тихо выходим
            if not winutil.signal_running_instance():
                ctypes.windll.user32.MessageBoxW(None, "DBD Perk Layer is already running (see the tray).\n"
                                                       "DBD Perk Layer уже запущен (посмотрите в трее).", APP_NAME, 0x40)
            return
        globals()["_INSTANCE_MUTEX"] = h
    root = tk.Tk()
    App(root, updated_from=updated_from)
    root.mainloop()


if __name__ == "__main__":
    main()
