"""
Мелочи Windows: какое окно сейчас активно, где окно игры, единственный экземпляр программы,
режим экрана в настройках DBD. На других ОС функции возвращают безопасные значения.
"""
from __future__ import annotations

import os
import sys
import threading

import gamepaths as gp

WIN = sys.platform == "win32"
_GAME = {e.lower() for e in gp.GAME_EXES}

if WIN:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenEventW.restype = wintypes.HANDLE
    kernel32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]

_names: dict[int, str] = {}
OWN_PID = os.getpid()


def _process_name(pid: int) -> str:
    if pid in _names:
        return _names[pid]
    name = ""
    h = kernel32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(520)
            n = wintypes.DWORD(520)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                name = os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    if len(_names) > 256:
        _names.clear()
    _names[pid] = name
    return name


def foreground() -> tuple[int, int, str]:
    """(hwnd, pid, имя exe) активного окна. Если не получилось — (0, 0, "")."""
    if not WIN:
        return 0, 0, ""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0, 0, ""
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(hwnd), pid.value, _process_name(pid.value)
    except Exception:
        return 0, 0, ""


def game_active() -> bool:
    """Игра — активное окно? (вне Windows считаем, что да — для тестов)."""
    if not WIN:
        return True
    return foreground()[2] in _GAME


def own_active() -> bool:
    if not WIN:
        return False
    return foreground()[1] == OWN_PID


def game_monitor_rect():
    """(left, top, width, height) монитора, на котором активное окно игры, или None."""
    if not WIN:
        return None
    hwnd, _, name = foreground()
    if name not in _GAME:
        return None
    try:
        mon = user32.MonitorFromWindow(hwnd, 2)          # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return None
        r = mi.rcMonitor
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        return None


# ------------------------------------------------------------------ единственный экземпляр
_EVENT_NAME = "DBDPerkLayer_show_window"


def signal_running_instance() -> bool:
    """Если программа уже запущена — просим её показать окно и возвращаем True."""
    if not WIN:
        return False
    h = kernel32.OpenEventW(0x0002, False, _EVENT_NAME)    # EVENT_MODIFY_STATE
    if not h:
        return False
    kernel32.SetEvent(h)
    kernel32.CloseHandle(h)
    return True


def listen_show_requests(callback):
    """Ждём сигнала от второго запуска и вызываем callback (из фонового потока)."""
    if not WIN:
        return
    h = kernel32.CreateEventW(None, False, False, _EVENT_NAME)
    if not h:
        return

    def loop():
        while True:
            if kernel32.WaitForSingleObject(h, 0xFFFFFFFF) == 0:
                try:
                    callback()
                except Exception:
                    pass
    threading.Thread(target=loop, name="show-requests", daemon=True).start()


# ------------------------------------------------------------------ режим экрана DBD
def dbd_fullscreen_mode() -> int | None:
    """FullscreenMode из настроек игры: 0 — полный экран, 1 — оконный без рамки, 2 — оконный.
    None — файл не найден."""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        return None
    best = None
    for sub in ("WindowsClient", "EGS", "WinGDK", "Windows"):
        p = os.path.join(base, "DeadByDaylight", "Saved", "Config", sub, "GameUserSettings.ini")
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if best is None or mt > best[0]:
            best = (mt, p)
    if not best:
        return None
    try:
        with open(best[1], "r", encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                k, sep, v = line.partition("=")
                if sep and k.strip() == "FullscreenMode":
                    return int(v.strip())
    except (OSError, ValueError):
        pass
    return None
