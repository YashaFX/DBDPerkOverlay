"""
DBD Perk Layer — программа с хоткеем.

По хоткею:
  1) снимает экран (аватарки на HUD видны),
  2) нажимает TAB, ждёт, снимает экран с перками, закрывает TAB,
  3) сопоставляет аватарки TAB <-> HUD, собирает прозрачный слой,
  4) кладёт его в reshade-shaders/Textures/DBDPerkLayer.png и просит ReShade перезагрузить эффект.
"""
from __future__ import annotations

import copy
import ctypes
import json
import os
import queue
import shutil
import sys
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
import sound
from overlay import Overlay
from i18n import L, set_lang

APP_NAME = "DBD Perk Layer"
APP_VERSION = "1.4.0"
# Куда игроки шлют отзывы: "владелец/репозиторий" на GitHub. Пусто — отчёт просто сохраняется в папку.
FEEDBACK_REPO = "YashaFX/DBDPerkOverlay"
BASE_DIR = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
RES_DIR = getattr(sys, "_MEIPASS", BASE_DIR)          # где лежит .fx внутри exe
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
DEBUG_DIR = os.path.join(BASE_DIR, "debug")
FX_NAME = "DBDPerkLayer.fx"
PREVIEW_W, PREVIEW_H = 448, 432          # превью: область HUD 560x540 (эталон) в масштабе 0.8
PREVIEW_REF = (0, 520, 560, 1060)       # какая часть HUD (в эталонных координатах) видна в превью
PNG_NAME = "DBDPerkLayer.png"

DEFAULTS = {
    "game_dir": "",
    "hotkey_capture": "f8",
    "hotkey_layout": "f7",
    "hotkey_clear": "f6",
    "layout": "diamond",
    "resolution": "auto",
    "live_push": False,
    "tab_key": "tab",
    "tab_mode": "toggle",       # toggle: нажать-отпустить; hold: держать пока снимаем
    "tab_delay_ms": 250,
    "reload_key": "f9",         # Effect reload key ReShade — программа сама пропишет её в ReShade.ini
    "menu_scale": 1.0,
    "hud_scale": 1.0,
    "monitor": 1,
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
}
HOTKEY_DEFAULTS = {"hotkey_capture": "f8", "hotkey_layout": "f7", "hotkey_clear": "f6", "hotkey_toggle": "f5", "reload_key": "f9"}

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


def monitor_rect(monitor_index: int):
    with _mss()() as sct:
        mons = sct.monitors
        m = mons[monitor_index] if monitor_index < len(mons) else mons[1]
        return m["left"], m["top"], m["width"], m["height"]


def grab(monitor_index: int) -> np.ndarray:
    with _mss()() as sct:
        mons = sct.monitors
        mon = mons[monitor_index] if monitor_index < len(mons) else mons[1]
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
    st.configure("Vertical.TScrollbar", background=C["panel2"], troughcolor=C["field"], arrowcolor=C["muted"])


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


def system_is_russian() -> bool:
    """Язык интерфейса Windows — русский/украинский/белорусский/казахский?"""
    if sys.platform != "win32":
        return True
    try:
        return (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) in (0x19, 0x22, 0x23, 0x3F)
    except Exception:
        return True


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


# ======================================================================
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.cfg = self.load_config()
        set_lang(self.cfg.get("lang", "ru"))
        self.busy = threading.Lock()
        self.analysis = None          # (geometry, survivors, mapping, hud_bgr)
        self.preview_src = ""
        self.fx_rev = 0
        self.hotkey_handles = []
        self._hotkey_map = {}
        self._kb_hook = None
        self._kb_down = set()
        self._preview_job = None
        self._push_job = None
        self._uiq = queue.Queue()
        self._log_lines = []
        self.tray = None
        self._tray_hint_shown = False
        self._capturing_key = None
        root.title(APP_NAME)
        root.resizable(False, False)
        apply_theme(root)
        self.load_images()
        self.outer = None
        self.overlay = None
        self.build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Unmap>", self.on_unmap)
        root.bind_all("<KeyPress>", self._on_keypress, add="+")
        root.after(50, self._pump_ui)
        self.apply_hotkeys()
        self.start_tray()
        self.overlay = Overlay()
        if self.cfg["output"] == "overlay":
            self.overlay.start()
            self.overlay.set_hide_from_capture(self.cfg["overlay_hide_capture"])
            self.overlay.set_opacity(self.cfg["overlay_opacity"] / 100)
        self.init_game_dir()
        self.load_demo()
        if not self.cfg.get("lang_chosen"):
            root.after(400, self.ask_language)
        elif not self.cfg.get("wizard_done"):
            root.after(600, self.open_wizard)
        elif self.cfg["tray_start"] and self.tray:
            root.after(300, self.hide_to_tray)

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
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except FileNotFoundError:
            pass
        except Exception as e:
            print("config error:", e)
        style = copy.deepcopy(core.DEFAULT_STYLE)
        for lay, vals in (cfg.get("style") or {}).items():
            if lay in style:
                style[lay].update({k: v for k, v in vals.items() if k in style[lay]})
        cfg["style"] = style
        if not core.parse_resolution(str(cfg.get("resolution", ""))):
            cfg["resolution"] = "auto"
        if not cfg.get("lang_chosen"):
            cfg["lang"] = "ru" if system_is_russian() else "en"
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

    def hotkey_row(self, parent, row, key, title, note=None):
        ttk.Label(parent, text=title, style="Panel.TLabel").grid(row=row, column=0, sticky="w", pady=3)
        btn = tk.Label(parent, text=pretty_key(self.cfg[key]), bg=C["field"], fg=C["bone"], font=F_BOLD,
                       width=14, relief="flat", bd=0, padx=6, pady=4, cursor="hand2",
                       highlightthickness=1, highlightbackground=C["border"], highlightcolor=C["accent"])
        btn.grid(row=row, column=1, sticky="w", padx=8, pady=3)
        btn.bind("<Button-1>", lambda e: self.start_key_capture(key, btn))
        self.reset_btn(parent, lambda: self.set_hotkey(key, HOTKEY_DEFAULTS[key], btn)).grid(row=row, column=2, padx=(0, 6))
        if note:
            ttk.Label(parent, text=note, style="Muted.TLabel").grid(row=row, column=3, sticky="w")
        self.hotkey_widgets[key] = btn

    def start_key_capture(self, key, btn):
        if self._capturing_key:
            k0, b0 = self._capturing_key
            b0.configure(text=pretty_key(self.cfg[k0]), highlightbackground=C["border"], bg=C["field"])
        self._capturing_key = (key, btn)
        self.remove_hotkeys()        # чтобы нажатие не сработало как хоткей
        btn.configure(text=L("нажмите клавишу…", "press a key…"), highlightbackground=C["accent_hi"], bg=C["accent_lo"])
        btn.focus_set()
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

    def _finish_capture(self, combo):
        key, btn = self._capturing_key
        self._capturing_key = None
        btn.configure(highlightbackground=C["border"], bg=C["field"])
        if combo is not None:
            others = {k: self.cfg[k] for k in HOTKEY_DEFAULTS if k != key}
            if combo and combo in others.values():
                self.status(L("Эта клавиша уже занята другим действием.", "That key is already used by another action."))
                sound.play("error", self.cfg["sound_volume"], self.cfg["sound"])
                combo = None
        if combo is not None:
            self.set_hotkey(key, combo, btn)
        else:
            btn.configure(text=pretty_key(self.cfg[key]))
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
        if self.outer is not None:
            self.outer.destroy()
        c = self.cfg
        self.hotkey_widgets = {}
        outer = ttk.Frame(self.root, padding=(14, 10, 14, 6))
        outer.grid(sticky="nsew")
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
        for code in ("ru", "en"):
            on = self.cfg["lang"] == code
            b = tk.Label(lang_box, text=code.upper(), width=4, pady=5, font=F_TAB, cursor="hand2",
                         bg=C["accent"] if on else C["panel2"], fg=C["bone"] if on else C["muted"])
            b.pack(side="left")
            b.bind("<Button-1>", lambda e, c=code: self.set_language(c))
            if not on:
                b.bind("<Enter>", lambda e, w=b: w.configure(fg=C["bone"]))
                b.bind("<Leave>", lambda e, w=b: w.configure(fg=C["muted"]))
        self.btn_vis = ttk.Button(hb, command=lambda: self.run_bg(self.toggle_visibility))
        self.btn_vis.pack(side="left", padx=(0, 8))
        self.btn_tray = ttk.Button(hb, text=L("Свернуть в трей", "Minimize to tray"), command=self.hide_to_tray)
        self.btn_tray.pack(side="left")
        self.update_vis_button()

        nb = ttk.Notebook(outer)
        nb.grid(row=1, column=0, sticky="nsew")
        look, game, sett, logf = (ttk.Frame(nb, padding=10) for _ in range(4))
        nb.add(look, text=L("ВНЕШНИЙ ВИД", "LAYOUT"))
        nb.add(game, text=L("ИГРА", "GAME"))
        nb.add(sett, text=L("НАСТРОЙКИ", "SETTINGS"))
        nb.add(logf, text=L("ЖУРНАЛ", "LOG"))
        self.nb = nb

        self._build_look(look)
        self._build_game(game)
        self._build_settings(sett)

        lw = tk.Frame(logf, bg=C["border"], padx=1, pady=1); lw.pack(fill="both", expand=True)
        self.txt = tk.Text(lw, height=34, width=118, font=("Consolas", 9), bg=C["field"], fg=C["text"],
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
        ent = ttk.Entry(row, textvariable=self.var_dir, width=70)
        ent.pack(side="left", fill="x", expand=True)
        ent.bind("<Return>", lambda e: self.set_game_dir(self.var_dir.get(), announce=True))
        ttk.Button(row, text=L("Обзор…", "Browse…"), command=self.pick_dir).pack(side="left", padx=(6, 0))
        ttk.Button(row, text=L("Найти автоматически", "Auto-detect"), command=self.auto_find).pack(side="left", padx=(6, 0))
        ttk.Label(f, text=L("Достаточно указать папку «Dead by Daylight» (например, A:\\SteamLibrary\\steamapps\\common\\Dead by Daylight) —\n"
                            "программа сама найдёт Binaries\\Win64, ReShade и папку шейдеров.",
                            "Just pick the “Dead by Daylight” folder (e.g. A:\\SteamLibrary\\steamapps\\common\\Dead by Daylight) —\n"
                            "the app finds Binaries\\Win64, ReShade and the shader folder by itself."),
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(6, 0))

        o, f = card(game, L("Состояние", "Status"))
        o.pack(fill="x", pady=(0, 8))
        self.status_rows = {}
        for key, text in [("game", L("Игра", "Game")), ("reshade", "ReShade"),
                          ("shader", L("Шейдер DBD Perk Layer", "DBD Perk Layer shader")),
                          ("reload", L("Клавиша перезагрузки ReShade", "ReShade reload key"))]:
            r = ttk.Frame(f, style="Panel.TFrame"); r.pack(fill="x", pady=2)
            dot = tk.Label(r, text="●", bg=C["panel"], fg=C["muted"], font=("Segoe UI", 11))
            dot.pack(side="left")
            tk.Label(r, text=text, bg=C["panel"], fg=C["bone"], font=F_BOLD, width=27, anchor="w").pack(side="left", padx=(4, 0))
            val = tk.Label(r, text="—", bg=C["panel"], fg=C["muted"], font=F_BODY, anchor="w", justify="left")
            val.pack(side="left")
            self.status_rows[key] = (dot, val)
        ttk.Button(f, text=L("Переустановить шейдер", "Reinstall shader"),
                   command=lambda: self.install(force=True, announce=True)).pack(anchor="w", pady=(8, 0))

        o, f = card(game, L("Пресеты ReShade", "ReShade presets"))
        o.pack(fill="x", pady=(0, 8))
        ttk.Label(f, style="Panel.TLabel", justify="left", text=L(
            "Эффект должен быть включён в КАЖДОМ пресете, которым вы пользуетесь. Программа включает его сама\n"
            "и ставит последним в списке (чтобы цветокоррекция не перекрашивала перки).",
            "The effect must be enabled in EVERY preset you use. The app enables it for you and puts it\n"
            "last in the list (so colour grading doesn't tint the perks).")).pack(anchor="w")
        self.presets_box = ttk.Frame(f, style="Panel.TFrame")
        self.presets_box.pack(fill="x", pady=(6, 4))
        pr = ttk.Frame(f, style="Panel.TFrame"); pr.pack(fill="x")
        ttk.Button(pr, text=L("Включить во всех пресетах", "Enable in all presets"), style="Accent.TButton",
                   command=lambda: self.enable_presets(announce=True)).pack(side="left")
        ttk.Label(pr, text=L("  Делайте это при закрытой игре: ReShade с Auto Save может перезаписать пресет.",
                             "  Do this with the game closed: ReShade with Auto Save may overwrite the preset."),
                  style="Muted.TLabel").pack(side="left")

        o, f = card(game, L("В игре", "In game"))
        o.pack(fill="x")
        ttk.Label(f, style="Panel.TLabel", justify="left", text=L(
            "1. Играйте в режиме «Оконный без рамки» (Borderless).\n"
            "2. Если создадите новый пресет ReShade — нажмите «Включить во всех пресетах».\n"
            f"3. Нажмите {pretty_key(self.cfg['hotkey_capture'])} — перки появятся у аватарок.",
            "1. Play in “Borderless windowed” mode.\n"
            "2. If you create a new ReShade preset, press “Enable in all presets”.\n"
            f"3. Press {pretty_key(self.cfg['hotkey_capture'])} — perks appear next to the portraits.")).pack(anchor="w")

    def _build_game_overlay(self, game):
        c = self.cfg
        o, f = card(game, L("Окно поверх игры", "Overlay window"))
        o.pack(fill="x", pady=(0, 8))
        cb = ttk.Checkbutton(f, text=L("Скрывать перки от записи и стрима (OBS, Discord) — их увидите только вы",
                                       "Hide the perks from recording and streaming (OBS, Discord) — only you see them"),
                             variable=self.bind_cfg(tk.BooleanVar(value=c["overlay_hide_capture"]), "overlay_hide_capture", bool,
                                                    after=lambda: self.overlay and self.overlay.set_hide_from_capture(self.cfg["overlay_hide_capture"])))
        cb.pack(anchor="w")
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
        ttk.Label(f, style="Panel.TLabel", justify="left", text=L(
            "1. Включите в настройках DBD режим экрана «Оконный без рамки» (Borderless).\n"
            "    В полноэкранном режиме Windows не даёт окнам рисоваться поверх игры.\n"
            f"2. Нажмите {pretty_key(self.cfg['hotkey_capture'])} — перки появятся у аватарок сразу, без перезагрузки.\n"
            "3. Окно не мешает игре: клики и клавиши проходят сквозь него.\n"
            "4. ReShade и папка игры для этого режима не нужны.",
            "1. Set DBD's display mode to “Borderless windowed”.\n"
            "    In exclusive fullscreen Windows doesn't let windows draw over the game.\n"
            f"2. Press {pretty_key(self.cfg['hotkey_capture'])} — perks appear next to the portraits instantly.\n"
            "3. The window never gets in the way: clicks and keys pass through it.\n"
            "4. Neither ReShade nor the game folder is needed in this mode.")).pack(anchor="w")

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
            self.run_bg(self._clear_reshade_layer)           # чтобы перки не задвоились, если ReShade остался включён
            self.log(L("Режим: окно поверх игры.", "Mode: overlay window."))
        else:
            self.overlay.clear()
            self.install(force=False, announce=False)
            self.log(L("Режим: ReShade.", "Mode: ReShade."))
        self.build_ui()
        self.nb.select(tab)
        if self.analysis and self.preview_src != "demo":
            self.run_bg(self.push_to_game)

    def _clear_reshade_layer(self):
        if self.game_ready():
            self.publish_reshade(np.zeros((8, 8, 4), np.uint8), quiet=True)

    # ======================= НАСТРОЙКИ
    def _build_settings(self, sett):
        c = self.cfg
        top = ttk.Frame(sett); top.pack(fill="x")
        o, f = card(top, L("Хоткеи", "Hotkeys"))
        o.pack(side="left", fill="both", expand=True, padx=(0, 8))
        g = ttk.Frame(f, style="Panel.TFrame"); g.pack(fill="x")
        self.hotkey_row(g, 0, "hotkey_capture", L("Снять перки", "Capture perks"))
        self.hotkey_row(g, 1, "hotkey_layout", L("Сменить вид", "Switch layout"))
        self.hotkey_row(g, 2, "hotkey_toggle", L("Вкл / выкл оверлей", "Overlay on / off"))
        self.hotkey_row(g, 3, "hotkey_clear", L("Очистить слой", "Clear layer"))
        self.hotkey_row(g, 4, "reload_key", L("Перезагрузка ReShade", "ReShade reload"))
        ttk.Label(f, text=L("Нажмите на кнопку, затем нужную клавишу. ↺ — по умолчанию.\nКлавиша перезагрузки сама прописывается в ReShade.ini.",
                            "Click a button, then press the key. ↺ — default.\nThe reload key is written to ReShade.ini automatically."),
                  style="Muted.TLabel", justify="left").pack(anchor="w", pady=(4, 0))

        col = ttk.Frame(top); col.pack(side="left", fill="both", expand=True)
        o, f = card(col, L("Трей", "Tray"))
        o.pack(fill="x", pady=(0, 8))
        for text, key in [(L("Сворачивать в трей", "Minimize to tray"), "tray_minimize"),
                          (L("Крестик сворачивает в трей, а не закрывает", "Close button hides to tray"), "tray_close"),
                          (L("Запускаться сразу в трее", "Start minimized to tray"), "tray_start")]:
            ttk.Checkbutton(f, text=text, variable=self.bind_cfg(tk.BooleanVar(value=c[key]), key, bool)).pack(anchor="w", pady=1)

        o, f = card(col, L("Звук", "Sound"))
        o.pack(fill="x")
        ttk.Checkbutton(f, text=L("Звук после снятия перков (готово / ошибка)", "Sound after capture (done / error)"),
                        variable=self.bind_cfg(tk.BooleanVar(value=c["sound"]), "sound", bool)).pack(anchor="w")
        vr = ttk.Frame(f, style="Panel.TFrame"); vr.pack(fill="x", pady=(4, 0))
        ttk.Label(vr, text=L("Громкость", "Volume"), style="Panel.TLabel").pack(side="left")
        self.var_vol = self.bind_cfg(tk.IntVar(value=c["sound_volume"]), "sound_volume", int)
        red_scale(vr, self.var_vol, 0, 100, None, length=150).pack(side="left", padx=6)
        tk.Label(vr, textvariable=self.var_vol, width=3, bg=C["panel"], fg=C["bone"], font=F_BOLD).pack(side="left")
        ttk.Button(vr, text="▶ " + L("ОК", "OK"), command=lambda: sound.play("ok", self.cfg["sound_volume"], True)).pack(side="left", padx=(8, 2))
        ttk.Button(vr, text="▶ " + L("Ошибка", "Error"), command=lambda: sound.play("error", self.cfg["sound_volume"], True)).pack(side="left")

        mid = ttk.Frame(sett); mid.pack(fill="x", pady=(8, 8))
        o, f = card(mid, L("Захват", "Capture"))
        o.pack(side="left", fill="both", expand=True, padx=(0, 8))
        g = ttk.Frame(f, style="Panel.TFrame"); g.pack(fill="x")
        self.var_tab_mode = self.bind_cfg(tk.StringVar(value=c["tab_mode"]), "tab_mode")
        ttk.Label(g, text=L("Меню TAB", "TAB menu"), style="Panel.TLabel").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Radiobutton(g, text=L("нажать", "press"), value="toggle", variable=self.var_tab_mode).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Radiobutton(g, text=L("удерживать", "hold"), value="hold", variable=self.var_tab_mode).grid(row=0, column=2, sticky="w")
        ttk.Label(g, text=L("Ждать открытия меню, мс", "Wait for menu, ms"), style="Panel.TLabel").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Spinbox(g, from_=50, to=2000, increment=25, width=7,
                    textvariable=self.bind_cfg(tk.IntVar(value=c["tab_delay_ms"]), "tab_delay_ms", int)).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(g, text=L("Монитор №", "Monitor #"), style="Panel.TLabel").grid(row=2, column=0, sticky="w", pady=2)
        ttk.Spinbox(g, from_=1, to=6, width=7,
                    textvariable=self.bind_cfg(tk.IntVar(value=c["monitor"]), "monitor", int)).grid(row=2, column=1, sticky="w", padx=8)
        ttk.Checkbutton(f, text=L("Не показывать свои перки (когда играю за выжившего)", "Hide my own perks (when playing survivor)"),
                        variable=self.bind_cfg(tk.BooleanVar(value=c["hide_self"]), "hide_self", bool,
                                               after=lambda: self.schedule_preview(push=self.analysis is not None and self.preview_src != "demo"))).pack(anchor="w", pady=(6, 0))
        ttk.Checkbutton(f, text=L("Сохранять отладочные скриншоты (для отчёта)", "Keep debug screenshots (for reports)"),
                        variable=self.bind_cfg(tk.BooleanVar(value=c["save_debug"]), "save_debug", bool)).pack(anchor="w")

        o, f = card(mid, L("Масштаб интерфейса игры", "Game UI scale"))
        o.pack(side="left", fill="both", expand=True)
        self.var_auto_scale = self.bind_cfg(tk.BooleanVar(value=c["auto_scale"]), "auto_scale", bool, after=self._sync_scale_state)
        ttk.Checkbutton(f, text=L("Определять автоматически (рекомендуется)", "Detect automatically (recommended)"),
                        variable=self.var_auto_scale).pack(anchor="w")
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
        o, f = card(bot, L("Язык / Language", "Language / Язык"))
        o.pack(side="left", fill="both", padx=(0, 8))
        self.var_lang = tk.StringVar(value=c["lang"])
        ttk.Radiobutton(f, text="Русский", value="ru", variable=self.var_lang, command=self.on_lang).pack(anchor="w")
        ttk.Radiobutton(f, text="English", value="en", variable=self.var_lang, command=self.on_lang).pack(anchor="w")

        o, f = card(bot, L("Помощь и отзывы", "Help and feedback"))
        o.pack(side="left", fill="both", expand=True)
        b = ttk.Frame(f, style="Panel.TFrame"); b.pack(fill="x")
        ttk.Button(b, text=L("Мастер настройки", "Setup wizard"), command=self.open_wizard).pack(side="left", padx=(0, 6))
        ttk.Button(b, text=L("Тест на своих скриншотах…", "Test on screenshots…"), command=self.test_from_files).pack(side="left", padx=(0, 6))
        b2 = ttk.Frame(f, style="Panel.TFrame"); b2.pack(fill="x", pady=(6, 0))
        ttk.Button(b2, text=L("Отчёт для автора", "Report for the author"), command=self.make_report).pack(side="left", padx=(0, 6))
        ttk.Button(b2, text=L("Сообщить о проблеме / идея", "Report a bug / idea"), style="Accent.TButton",
                   command=self.send_feedback).pack(side="left")
        ttk.Label(f, text=L("Отчёт — один zip со скриншотами захвата, журналом и настройками.",
                            "The report is one zip with capture screenshots, the log and settings."),
                  style="Muted.TLabel").pack(anchor="w", pady=(4, 0))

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
        self.update_tray_menu()
        for cb in list(getattr(self, "_lang_listeners", [])):
            try:
                cb()
            except Exception:
                pass

    def update_keys_label(self):
        c = self.cfg
        self.lbl_keys.configure(text=f"{pretty_key(c['hotkey_capture'])}  {L('снять перки', 'capture')}     "
                                     f"{pretty_key(c['hotkey_layout'])}  {L('сменить вид', 'layout')}     "
                                     f"{pretty_key(c['hotkey_toggle'])}  {L('вкл/выкл', 'on/off')}     "
                                     f"{pretty_key(c['hotkey_clear'])}  {L('очистить', 'clear')}")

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
        if not resolved:
            self.var_dir.set(path)
            self.refresh_status(bad_path=path)
            if announce:
                messagebox.showwarning(APP_NAME, L("В этой папке не найдена Dead by Daylight.\n\nУкажите папку «Dead by Daylight» из steamapps\\common\n"
                                                   "или папку DeadByDaylight\\Binaries\\Win64.",
                                                   "Dead by Daylight was not found in this folder.\n\nPick the “Dead by Daylight” folder from steamapps\\common\n"
                                                   "or DeadByDaylight\\Binaries\\Win64."))
            return
        self.var_dir.set(resolved)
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
            self.refresh_status()
            return
        if not gp.reshade_installed(g):
            self.refresh_status()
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
        self.refresh_status()
        self.refresh_presets()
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
        self.refresh_presets()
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
            M(L("Снять перки", "Capture perks"), lambda *_: self.run_bg(self.capture)),
            M(L("Сменить вид", "Switch layout"), lambda *_: self.run_bg(self.toggle_layout)),
            M(lambda *_: L("Выключить оверлей", "Turn overlay off") if self.cfg["layer_visible"] else L("Включить оверлей", "Turn overlay on"),
              lambda *_: self.run_bg(self.toggle_visibility)),
            M(L("Очистить слой", "Clear layer"), lambda *_: self.run_bg(self.clear_layer)),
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
            self.btn_tray.state(["disabled"])
            self.log(L("Трей недоступен: ", "Tray unavailable: ") + str(e))

    def hide_to_tray(self):
        if not self.tray:
            self.root.iconify()
            return
        self.root.withdraw()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            try:
                self.tray.notify(L(f"Работаю в трее. {pretty_key(self.cfg['hotkey_capture'])} — снять перки.",
                                   f"Running in the tray. {pretty_key(self.cfg['hotkey_capture'])} — capture perks."), APP_NAME)
            except Exception:
                pass

    def show_window(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def on_unmap(self, event):
        if event.widget is self.root and self.root.state() == "iconic" and self.cfg["tray_minimize"] and self.tray:
            self.root.after(10, self.hide_to_tray)

    def on_close(self):
        if self.cfg["tray_close"] and self.tray:
            self.hide_to_tray()
        else:
            self.quit()

    def quit(self):
        self.save_config_quiet()
        try:
            if self.overlay:
                self.overlay.stop()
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
        src = {"demo": L("демо", "demo"), "capture": L("последний захват", "last capture"),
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
        p = os.path.join(BASE_DIR, "debug", "preview_full.png")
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
        for combo, fn in [(self.cfg["hotkey_capture"], self.capture),
                          (self.cfg["hotkey_layout"], self.toggle_layout),
                          (self.cfg["hotkey_toggle"], self.toggle_visibility),
                          (self.cfg["hotkey_clear"], self.clear_layer)]:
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
            if ev.event_type == "up":
                self._kb_down.discard(name)
                return
            if name in self._kb_down or self._capturing_key:     # автоповтор при удержании / идёт назначение
                return
            self._kb_down.add(name)
            mods = frozenset(m for m in ("ctrl", "shift", "alt") if keyboard.is_pressed(m))
            fn = self._hotkey_map.get((mods, name))
            if fn:
                self.run_bg(fn)
        except Exception:
            pass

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

    # ------------------------------------------------------------ основное
    def beep(self, kind):
        sound.play(kind, self.cfg["sound_volume"], self.cfg["sound"])

    def capture(self):
        if self.overlay:
            self.overlay.begin_own_capture()
        try:
            self._capture()
        finally:
            if self.overlay:
                self.overlay.end_own_capture()

    def _capture(self):
        c = self.cfg
        t0 = time.perf_counter()
        time.sleep(0.03)
        hud = grab(c["monitor"])
        key = c["tab_key"]
        delay = c["tab_delay_ms"] / 1000
        if c["tab_mode"] == "hold":
            key_down(key)
            time.sleep(delay)
            tab = grab(c["monitor"])
            key_up(key)
        else:
            tap(key)
            time.sleep(delay)
            tab = grab(c["monitor"])
        opened = core.tab_open_any(tab, hud)
        if c["tab_mode"] == "toggle":
            if opened:
                tap(key)
            else:
                time.sleep(delay)
                tab = grab(c["monitor"])
                opened = core.tab_open_any(tab, hud)
                if opened:
                    tap(key)
        if c["save_debug"]:
            os.makedirs(DEBUG_DIR, exist_ok=True)
            core.imwrite_unicode(os.path.join(DEBUG_DIR, "last_hud.png"), hud)
            core.imwrite_unicode(os.path.join(DEBUG_DIR, "last_tab.png"), tab)
        if not opened:
            self.beep("error")
            self.log(L("Меню TAB не распознано. Увеличьте задержку или переключите режим TAB на «удерживать».",
                       "TAB menu not detected. Increase the delay or switch TAB mode to “hold”."))
            return
        if not self.cfg.get("layer_visible", True):
            self.cfg["layer_visible"] = True
            self.save_config_quiet()
            self.ui(self.update_vis_button)
            self.update_tray_menu()
        self.process(hud, tab, "capture")
        self.beep("ok")
        self.log(L(f"Перки сняты за {int((time.perf_counter() - t0) * 1000)} мс.",
                   f"Perks captured in {int((time.perf_counter() - t0) * 1000)} ms."))

    def process(self, hud, tab, label, publish=True, quiet=False):
        c = self.cfg
        hud = core.normalize_capture(hud, c["resolution"])
        tab = core.normalize_capture(tab, c["resolution"])
        if hud.shape != tab.shape:
            tab = cv2.resize(tab, (hud.shape[1], hud.shape[0]), interpolation=cv2.INTER_AREA)
        lg = (lambda *a: None) if quiet else self.log
        if c["auto_scale"]:
            g, sv, mp = core.analyze(hud, tab, log=lg, auto=True, hint=c.get("scale_hint"))
            if label != "demo":
                c["scale_hint"] = g.hud_scale
                self.save_config_quiet()
        else:
            g, sv, mp = core.analyze(hud, tab, c["menu_scale"], c["hud_scale"], log=lg)
        if sv[0].get("self") and not quiet and c["hide_self"]:
            lg(L("Вы играете за выжившего — свои перки скрыты.", "You're playing survivor — your own perks are hidden."))
        self.analysis = (g, sv, mp, hud)
        self.preview_src = label
        layer = self.current_layer()
        if publish:
            self.publish(layer)
        self.show_preview(core.composite_preview(hud, layer))

    def push_to_game(self):
        if not self.cfg.get("layer_visible", True) and self.preview_src != "demo":
            self.set_visibility(True)
            return
        if self.preview_src == "demo":
            self.log(L("В игру отправляется только настоящий захват или тест на своих скриншотах.",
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
            self.var_layout.set(nxt)
            self.load_style_vars()
            self.refresh_preview()
        self.ui(ui)
        if self.analysis and self.preview_src != "demo":
            self.publish(self.current_layer())

    def clear_layer(self):
        if self.cfg["output"] == "overlay":
            self.overlay.clear()
        else:
            self.publish(np.zeros((8, 8, 4), np.uint8))
        self.log(L("Слой очищен.", "Layer cleared."))

    def publish(self, layer_bgra: np.ndarray):
        if not self.cfg.get("layer_visible", True):
            return                       # оверлей выключен — новый слой покажем при включении
        if self.cfg["output"] == "overlay":
            self.publish_overlay(layer_bgra)
        else:
            self.publish_reshade(layer_bgra)

    def update_vis_button(self):
        if not getattr(self, "btn_vis", None):
            return
        on = self.cfg.get("layer_visible", True)
        self.btn_vis.configure(text=("● " + L("Выключить оверлей", "Turn overlay off")) if on
                               else ("○ " + L("Включить оверлей", "Turn overlay on")),
                               style="Accent.TButton" if on else "TButton")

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
            if self.cfg["output"] == "overlay":
                self.overlay.clear()
            elif self.game_ready():
                self.publish_reshade(np.zeros((8, 8, 4), np.uint8), quiet=True)
        if not quiet:
            self.log(L("Оверлей включён.", "Overlay on.") if visible else L("Оверлей выключен.", "Overlay off."))

    def toggle_visibility(self):
        self.set_visibility(not self.cfg.get("layer_visible", True))
        self.beep("ok")

    def publish_overlay(self, layer_bgra: np.ndarray):
        x, y, w, h = monitor_rect(self.cfg["monitor"])
        if layer_bgra.shape[1] != w or layer_bgra.shape[0] != h:
            # слой посчитан для разрешения игры — растягиваем на монитор (игра в «без рамки» занимает весь экран)
            layer_bgra = cv2.resize(layer_bgra, (w, h), interpolation=cv2.INTER_LINEAR)
        self.overlay.show(layer_bgra, x, y)
        self.log(L("Перки показаны поверх игры.", "Perks shown over the game."))

    def publish_reshade(self, layer_bgra: np.ndarray, quiet=False):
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
            time.sleep(0.05)
            tap(self.cfg["reload_key"])
        if not quiet:
            self.log(L("Слой обновлён в игре.", "Layer updated in game."))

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
            path = report.make_report(BASE_DIR, DEBUG_DIR, self.cfg, "".join(self._log_lines), APP_VERSION, self._report_extra())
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
        sys_ru = system_is_russian()
        box = ttk.Frame(win, padding=24); box.pack()
        if self.logo_pil:
            tk.Label(box, image=self._logo_wiz, bg=C["bg"]).pack(pady=(0, 10))
        ttk.Label(box, text="LANGUAGE / ЯЗЫК", style="Head.TLabel").pack()
        ttk.Label(box, text="Choose the interface language · Выберите язык интерфейса", style="Sub.TLabel").pack(pady=(2, 16))
        row = ttk.Frame(box); row.pack()

        def choose(code):
            self.cfg["lang_chosen"] = True
            win.grab_release()
            win.destroy()
            self.set_language(code)
            self.save_config_quiet()
            if not self.cfg.get("wizard_done"):
                self.root.after(200, self.open_wizard)
        for code, name in (("en", "English"), ("ru", "Русский")):
            ttk.Button(row, text=name, width=14, style="Accent.TButton" if (code == "ru") == sys_ru else "TButton",
                       command=lambda c=code: choose(c)).pack(side="left", padx=6, ipady=6)
        win.protocol("WM_DELETE_WINDOW", lambda: choose("ru" if sys_ru else "en"))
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
        steps = [L("Игра", "Game"), L("Режим", "Mode"), L("Проверка", "Test")]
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
        ttk.Label(f, text=text, style=style, justify="left", wraplength=560).pack(anchor="w", pady=2)

    def page0(self, f):
        a = self.app
        lr = ttk.Frame(f, style="Panel.TFrame"); lr.pack(anchor="w", pady=(0, 8))
        ttk.Label(lr, text="Язык / Language:", style="Panel.TLabel").pack(side="left", padx=(0, 8))
        for code, name in (("ru", "Русский"), ("en", "English")):
            ttk.Radiobutton(lr, text=name, value=code, variable=a.var_lang,
                            command=a.on_lang).pack(side="left", padx=4)
        self.line(f, L("Программа показывает перки выживших рядом с их аватарками. Сначала найдём игру.",
                       "The app shows survivor perks next to their portraits. First, let's find the game."))
        g = a.cfg.get("game_dir", "")
        ok = bool(g) and gp.game_exe_in(g)
        tk.Label(f, text=("✔ " + g) if ok else L("✖ Игра пока не найдена", "✖ Game not found yet"), bg=C["panel"],
                 fg=C["ok"] if ok else C["bad"], font=F_BOLD, wraplength=560, justify="left").pack(anchor="w", pady=6)
        b = ttk.Frame(f, style="Panel.TFrame"); b.pack(anchor="w")
        ttk.Button(b, text=L("Указать папку…", "Choose folder…"),
                   command=lambda: (a.pick_dir(parent=self.win), self.render())).pack(side="left", padx=(0, 6))
        ttk.Button(b, text=L("Найти автоматически", "Auto-detect"), command=lambda: a.auto_find(done=self.render)).pack(side="left")
        self.line(f, L("Подойдёт папка «Dead by Daylight» или любая папка внутри неё.",
                       "The “Dead by Daylight” folder or any folder inside it will do."), "Muted.TLabel")

    def page1(self, f):
        a = self.app
        self.line(f, L("Как показывать перки?", "How should the perks be shown?"))
        var = tk.StringVar(value=a.cfg["output"])

        def pick():
            if var.get() != a.cfg["output"]:
                a.var_output.set(var.get())
                a.on_output_changed()
                self.win.lift()
                self.render()
        ttk.Radiobutton(f, text=L("Через ReShade — перки внутри игры", "Via ReShade — perks drawn inside the game"),
                        value="reshade", variable=var, command=pick).pack(anchor="w", pady=1)
        ttk.Radiobutton(f, text=L("Окном поверх игры — без ReShade, ничего ставить не нужно",
                                  "Overlay window — no ReShade, nothing to install"),
                        value="overlay", variable=var, command=pick).pack(anchor="w", pady=1)
        tk.Frame(f, bg=C["border"], height=1).pack(fill="x", pady=8)
        if a.cfg["output"] == "overlay":
            self.line(f, L("Готово, ReShade не нужен. Включите в настройках DBD режим «Оконный без рамки» (Borderless) — "
                           "в полноэкранном режиме окно поверх игры не видно.",
                           "Done, no ReShade needed. Set DBD's display mode to “Borderless windowed” — "
                           "the overlay can't be seen in exclusive fullscreen."))
            ttk.Checkbutton(f, text=L("Скрывать перки от записи и стрима (OBS, Discord)", "Hide the perks from recording and streaming (OBS, Discord)"),
                            variable=a.bind_cfg(tk.BooleanVar(value=a.cfg["overlay_hide_capture"]), "overlay_hide_capture", bool,
                                                after=lambda: a.overlay.set_hide_from_capture(a.cfg["overlay_hide_capture"]))).pack(anchor="w", pady=(6, 0))
            return
        if not a.game_ready():
            self.line(f, L("ReShade не найден в папке игры. Установите ReShade (версию БЕЗ поддержки аддонов) "
                           "для DeadByDaylight-Win64-Shipping.exe, затем вернитесь к этому шагу.",
                           "ReShade was not found in the game folder. Install ReShade (the version WITHOUT add-on support) "
                           "for DeadByDaylight-Win64-Shipping.exe, then come back to this step."))
            ttk.Button(f, text=L("Проверить снова", "Check again"), command=self.render).pack(anchor="w", pady=6)
            return
        a.install(force=False, announce=False)
        self.line(f, L("Готово: шейдер установлен, клавиша перезагрузки прописана, эффект включён во всех пресетах:",
                       "Done: shader installed, reload key set, effect enabled in all presets:"))
        g = a.cfg["game_dir"]
        for p in gp.find_presets(g)[:8]:
            ok = gp.preset_has_effect(p)
            tk.Label(f, text=("✔ " if ok else "✖ ") + os.path.basename(p), bg=C["panel"],
                     fg=C["ok"] if ok else C["bad"], font=F_BODY).pack(anchor="w")
        self.line(f, L("Если игра сейчас запущена — перезапустите её. Эффект должен оставаться включённым в каждом пресете, "
                       "которым вы пользуетесь. Для нового пресета: вкладка «Игра» → «Включить во всех пресетах».",
                       "If the game is running, restart it. The effect must stay enabled in every preset you use. "
                       "For a new preset: “Game” tab → “Enable in all presets”."), "Muted.TLabel")

    def page2(self, f):
        a = self.app
        self.line(f, L("Проверим в игре:", "Let's test it in game:"))
        self.line(f, L("1. Запустите матч в режиме «Оконный без рамки» (Borderless).\n"
                       f"2. Нажмите {pretty_key(a.cfg['hotkey_capture'])} — программа сама откроет и закроет TAB.\n"
                       "3. Услышите короткий звук «готово», и перки появятся рядом с аватарками.",
                       "1. Start a match in “Borderless windowed” mode.\n"
                       f"2. Press {pretty_key(a.cfg['hotkey_capture'])} — the app opens and closes TAB by itself.\n"
                       "3. You'll hear a short “done” sound and the perks will appear next to the portraits."))
        b = ttk.Frame(f, style="Panel.TFrame"); b.pack(anchor="w", pady=6)
        ttk.Button(b, text="▶ " + L("Звук «готово»", "“Done” sound"), command=lambda: sound.play("ok", a.cfg["sound_volume"], True)).pack(side="left", padx=(0, 6))
        ttk.Button(b, text="▶ " + L("Звук «ошибка»", "“Error” sound"), command=lambda: sound.play("error", a.cfg["sound_volume"], True)).pack(side="left")
        self.line(f, L("Хоткеи, звук и трей настраиваются на вкладке «Настройки». Если что-то не работает — "
                       "«Настройки» → «Сообщить о проблеме».",
                       "Hotkeys, sound and tray are on the “Settings” tab. If something doesn't work — "
                       "“Settings” → “Report a bug”."), "Muted.TLabel")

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
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WhoYasha.DBDPerkLayer")
        except Exception:
            pass
        ctypes.windll.kernel32.CreateMutexW(None, False, "DBDPerkLayer_single_instance")
        if ctypes.windll.kernel32.GetLastError() == 183:
            ctypes.windll.user32.MessageBoxW(None, "DBD Perk Layer is already running (see the tray).\n"
                                                   "DBD Perk Layer уже запущен (посмотрите в трее).", APP_NAME, 0x40)
            return
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
