"""
Окно-оверлей поверх игры (режим без ReShade).

Прозрачное окно Windows с попиксельной альфой (UpdateLayeredWindow):
  * клики и клавиатура проходят сквозь него (WS_EX_TRANSPARENT | WS_EX_NOACTIVATE);
  * всегда поверх (WS_EX_TOPMOST), не появляется на панели задач и в Alt+Tab (WS_EX_TOOLWINDOW);
  * можно исключить из записи/стрима (SetWindowDisplayAffinity WDA_EXCLUDEFROMCAPTURE, Win10 2004+).
Работает в оконном / «без рамки» режиме игры. В эксклюзивном полноэкранном Windows не даёт рисовать поверх.

Окно живёт в своём потоке с собственным циклом сообщений; другие потоки только кладут
картинку и посылают окну сообщение WM_APP.
"""
from __future__ import annotations

import sys
import threading

import numpy as np

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    WS_POPUP = 0x80000000
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOPMOST = 0x00000008
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    SW_SHOWNOACTIVATE = 4
    SW_HIDE = 0
    WM_APP = 0x8000
    WM_TIMER = 0x0113
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    ULW_ALPHA = 0x02
    AC_SRC_OVER = 0x00
    AC_SRC_ALPHA = 0x01
    HWND_TOPMOST = wintypes.HWND(-1)
    SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010
    WDA_NONE, WDA_EXCLUDEFROMCAPTURE, WDA_MONITOR = 0x00, 0x11, 0x01

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                    ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    class MSG(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT), ("wParam", wintypes.WPARAM),
                    ("lParam", wintypes.LPARAM), ("time", wintypes.DWORD), ("pt", wintypes.POINT)]

    user32.DefWindowProcW.restype = LRESULT
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                           ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
                                           wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, wintypes.LPVOID]
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                       ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class Overlay:
    """Прозрачное окно поверх игры. Все методы можно вызывать из любого потока."""

    def __init__(self, class_name="DBDPerkLayerOverlay", always_hide_capture=False, visible_check=None):
        """visible_check() -> bool: можно ли сейчас показывать окно (например, только когда игра активна)."""
        self.CLASS_NAME = class_name
        self.always_hide_capture = always_hide_capture
        self.visible_check = visible_check
        self._shown = False
        self._ticks = 0
        self.available = sys.platform == "win32"
        self.hwnd = None
        self._thread = None
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._pending = None            # (bgra premultiplied, x, y)
        self._opacity = 1.0
        self._hide_from_capture = False
        self._capture_guard = 0
        self._last = None               # последний показанный слой (straight BGRA), чтобы менять прозрачность
        self._last_pos = (0, 0)
        self.capture_exclusion_supported = None

    # ---------------------------------------------------------------- запуск окна
    def start(self):
        if not self.available or self._thread:
            return
        self._thread = threading.Thread(target=self._run, name="overlay", daemon=True)
        self._thread.start()
        self._ready.wait(3)

    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        self._wndproc = WNDPROC(self._proc)        # держим ссылку, иначе её съест сборщик мусора
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = self.CLASS_NAME
        user32.RegisterClassExW(ctypes.byref(wc))
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(ex, self.CLASS_NAME, "DBD Perk Layer overlay", WS_POPUP,
                                           0, 0, 1, 1, None, None, hinst, None)
        user32.SetTimer(self.hwnd, 1, 250, None)       # следим за активным окном и держимся наверху
        self._apply_affinity()
        self._ready.set()
        msg = MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_APP:
                self._flush()
                return 0
            if msg == WM_APP + 1:
                self._apply_affinity()
                return 0
            if msg == WM_TIMER:
                self._ticks += 1
                self._sync_visible()
                if self._shown and self._ticks % 6 == 0:
                    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    # ---------------------------------------------------------------- видимость
    def _allowed(self) -> bool:
        if self.visible_check is None:
            return True
        try:
            return bool(self.visible_check())
        except Exception:
            return True

    def _sync_visible(self):
        """Показываем окно, только когда есть что показать и игра (или наша программа) на переднем плане."""
        # во время нашего снимка на старой Windows (нет исключения из захвата) окно прячем
        hidden_for_capture = self._capture_guard > 0 and not self.capture_exclusion_supported
        want = self._last is not None and not hidden_for_capture and self._allowed()
        if want != self._shown and self.hwnd:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE if want else SW_HIDE)
            if want:
                user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
            self._shown = want

    # ---------------------------------------------------------------- рисование
    def _flush(self):
        with self._lock:
            job, self._pending = self._pending, None
        if job is None or not self.hwnd:
            return
        img, x, y = job
        if img is None:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self._shown = False
            return
        h, w = img.shape[:2]
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth, bmi.biHeight = w, -h            # сверху вниз
        bmi.biPlanes, bmi.biBitCount = 1, 32
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
        old = gdi32.SelectObject(mem, hbmp)
        try:
            ctypes.memmove(bits, np.ascontiguousarray(img).ctypes.data, w * h * 4)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(wintypes.POINT(x, y)),
                                       ctypes.byref(wintypes.SIZE(w, h)), mem,
                                       ctypes.byref(wintypes.POINT(0, 0)), 0, ctypes.byref(blend), ULW_ALPHA)
            self._shown = False
            self._sync_visible()
        finally:
            gdi32.SelectObject(mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)

    @staticmethod
    def _premultiply(bgra: np.ndarray, opacity: float) -> np.ndarray:
        f = bgra.astype(np.float32)
        a = f[:, :, 3:4] / 255.0 * opacity
        out = np.empty_like(bgra)
        out[:, :, :3] = np.clip(f[:, :, :3] * a + 0.5, 0, 255).astype(np.uint8)
        out[:, :, 3] = np.clip(a[:, :, 0] * 255 + 0.5, 0, 255).astype(np.uint8)
        return out

    def show(self, layer_bgra: np.ndarray, x: int, y: int):
        """Показать слой (обычная, не премультиплицированная BGRA) в точке экрана (x, y)."""
        if not self.available:
            return
        self.start()
        # окно размером только с область, где что-то нарисовано, — меньше работы для композитора
        alpha = layer_bgra[:, :, 3]
        ys, xs = np.nonzero(alpha)
        if len(xs) == 0:
            return self.clear()
        x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
        crop = layer_bgra[y0:y1, x0:x1]
        self._last, self._last_pos = crop, (x + int(x0), y + int(y0))
        self._post(self._premultiply(crop, self._opacity), *self._last_pos)

    def clear(self):
        self._last = None
        if self.available and self.hwnd:
            self._post(None, 0, 0)

    def set_opacity(self, opacity: float):
        self._opacity = max(0.05, min(1.0, opacity))
        if self._last is not None:
            self._post(self._premultiply(self._last, self._opacity), *self._last_pos)

    def _post(self, img, x, y):
        with self._lock:
            self._pending = (img, x, y)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP, 0, 0)

    # ---------------------------------------------------------------- запись / стрим
    def _apply_affinity(self):
        if not self.hwnd:
            return
        hide = self._hide_from_capture or self.always_hide_capture or self._capture_guard > 0
        want = WDA_EXCLUDEFROMCAPTURE if hide else WDA_NONE
        ok = user32.SetWindowDisplayAffinity(self.hwnd, want)
        if want == WDA_EXCLUDEFROMCAPTURE:
            self.capture_exclusion_supported = bool(ok)

    def set_hide_from_capture(self, hide: bool):
        self._hide_from_capture = bool(hide)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_APP + 1, 0, 0)

    def begin_own_capture(self):
        """На время нашего снимка экрана прячем окно от захвата, чтобы старые перки не попали в кадр."""
        if not (self.available and self.hwnd):
            return
        self._capture_guard += 1
        self._apply_affinity_sync()
        if not self.capture_exclusion_supported and self._shown:
            user32.ShowWindow(self.hwnd, SW_HIDE)          # старая Windows: просто прячем на миг
            self._shown = False

    def end_own_capture(self):
        if not (self.available and self.hwnd):
            return
        self._capture_guard = max(0, self._capture_guard - 1)
        self._apply_affinity_sync()
        user32.PostMessageW(self.hwnd, WM_TIMER, 1, 0)     # окно само решит, показываться ли

    def _apply_affinity_sync(self):
        # SetWindowDisplayAffinity можно вызывать только из потока окна — шлём сообщение и ждём
        if not self.hwnd:
            return
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW(self.hwnd, WM_APP + 1, 0, 0)

    def stop(self):
        if self.available and self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
