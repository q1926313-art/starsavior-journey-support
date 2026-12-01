"""Draw the choice HUD in our own unowned, nonactivating Win32 popup."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from typing import TYPE_CHECKING

from journey_hud_content import hud_region, render_hud
from journey_live_engine import REF_SIZE, pid_for

if TYPE_CHECKING:
    from PIL.Image import Image
    from journey_live_engine import Snapshot, Target


class _WindowClass(C.Structure):
    _fields_ = [
        ('style', W.UINT), ('procedure', C.c_void_p),
        ('class_extra', C.c_int), ('window_extra', C.c_int),
        ('instance', W.HINSTANCE), ('icon', W.HANDLE), ('cursor', W.HANDLE),
        ('background', W.HANDLE), ('menu_name', W.LPCWSTR), ('class_name', W.LPCWSTR),
    ]


class _MonitorInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('monitor', W.RECT), ('work', W.RECT), ('flags', W.DWORD)]


class _BitmapInfo(C.Structure):
    _fields_ = [
        ('header_size', W.DWORD), ('width', W.LONG), ('height', W.LONG),
        ('planes', W.WORD), ('bit_count', W.WORD), ('compression', W.DWORD),
        ('image_size', W.DWORD), ('x_density', W.LONG), ('y_density', W.LONG),
        ('colors_used', W.DWORD), ('colors_important', W.DWORD), ('color_table', W.DWORD),
    ]


_CLASS_NAME = 'StarSaviorJourneyChoiceHUD'
_PER_MONITOR_V2 = C.c_void_p(-4)
_GWL_EXSTYLE = -20
_GW_HWNDPREV = 3
_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_SHOWWINDOW = 0x0040
_SWP_HIDEWINDOW = 0x0080
_SWP_FIXED = _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE
_ULW_OPAQUE = 0x00000004

_u = C.WinDLL('user32', use_last_error=True)
_g = C.WinDLL('gdi32', use_last_error=True)
_k = C.WinDLL('kernel32', use_last_error=True)
_k.GetModuleHandleW.argtypes = (W.LPCWSTR,)
_k.GetModuleHandleW.restype = W.HMODULE
_u.RegisterClassW.argtypes = (C.POINTER(_WindowClass),)
_u.RegisterClassW.restype = W.WORD
_u.CreateWindowExW.argtypes = (W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                              C.c_int, C.c_int, C.c_int, C.c_int,
                              W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID)
_u.CreateWindowExW.restype = W.HWND
_u.DestroyWindow.argtypes = (W.HWND,)
_u.DestroyWindow.restype = W.BOOL
_u.SetThreadDpiAwarenessContext.argtypes = (C.c_void_p,)
_u.SetThreadDpiAwarenessContext.restype = C.c_void_p
_u.GetForegroundWindow.argtypes = ()
_u.GetForegroundWindow.restype = W.HWND
_u.IsWindowVisible.argtypes = (W.HWND,)
_u.IsWindowVisible.restype = W.BOOL
_u.IsIconic.argtypes = (W.HWND,)
_u.IsIconic.restype = W.BOOL
_u.GetWindowLongW.argtypes = (W.HWND, C.c_int)
_u.GetWindowLongW.restype = W.LONG
_u.GetWindow.argtypes = (W.HWND, W.UINT)
_u.GetWindow.restype = W.HWND
_u.GetClientRect.argtypes = (W.HWND, C.POINTER(W.RECT))
_u.GetClientRect.restype = W.BOOL
_u.MapWindowPoints.argtypes = (W.HWND, W.HWND, C.POINTER(W.RECT), W.UINT)
_u.MapWindowPoints.restype = C.c_int
_u.MonitorFromRect.argtypes = (C.POINTER(W.RECT), W.DWORD)
_u.MonitorFromRect.restype = W.HMONITOR
_u.GetMonitorInfoW.argtypes = (W.HMONITOR, C.POINTER(_MonitorInfo))
_u.GetMonitorInfoW.restype = W.BOOL
_u.SetWindowPos.argtypes = (W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)
_u.SetWindowPos.restype = W.BOOL
_u.UpdateLayeredWindow.argtypes = (W.HWND, W.HDC, C.POINTER(W.POINT), C.POINTER(W.SIZE),
                                  W.HDC, C.POINTER(W.POINT), W.DWORD, C.c_void_p, W.DWORD)
_u.UpdateLayeredWindow.restype = W.BOOL
_g.CreateCompatibleDC.argtypes = (W.HDC,)
_g.CreateCompatibleDC.restype = W.HDC
_g.CreateDIBSection.argtypes = (W.HDC, C.POINTER(_BitmapInfo), W.UINT,
                               C.POINTER(C.c_void_p), W.HANDLE, W.DWORD)
_g.CreateDIBSection.restype = W.HBITMAP
_g.SelectObject.argtypes = (W.HDC, W.HANDLE)
_g.SelectObject.restype = W.HANDLE
_g.DeleteDC.argtypes = (W.HDC,)
_g.DeleteDC.restype = W.BOOL
_g.DeleteObject.argtypes = (W.HANDLE,)
_g.DeleteObject.restype = W.BOOL

_registered = False


def _create_window() -> int | None:
    global _registered
    instance = _k.GetModuleHandleW(None)
    if not instance:
        return None
    if not _registered:
        window_class = _WindowClass(procedure=C.cast(_u.DefWindowProcW, C.c_void_p),
                                    instance=instance, class_name=_CLASS_NAME)
        if not _u.RegisterClassW(C.byref(window_class)):
            return None
        _registered = True
    # LAYERED + TRANSPARENT makes even opaque pixels pass clicks to other processes.
    return _u.CreateWindowExW(_WS_EX_LAYERED | _WS_EX_TRANSPARENT | _WS_EX_NOACTIVATE
                              | _WS_EX_TOOLWINDOW, _CLASS_NAME, None, _WS_POPUP,
                              0, 0, 0, 0, None, None, instance, None)


def _foreground(target: Target) -> bool:
    hwnd = target.hwnd
    return bool(
        hwnd and target.pid and _u.GetForegroundWindow() == hwnd
        and pid_for(hwnd) == target.pid and _u.IsWindowVisible(hwnd) and not _u.IsIconic(hwnd)
        # Never enter the topmost band, including when the game is in it.
        and not (_u.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOPMOST)
    )


def _placement(hwnd: int, region: tuple[int, int, int, int]) -> tuple[int, int, int, int, float] | None:
    client = W.RECT()
    if not _u.GetClientRect(hwnd, C.byref(client)):
        return None
    C.set_last_error(0)
    if not _u.MapWindowPoints(hwnd, None, C.byref(client), 2) and C.get_last_error():
        return None
    width, height = client.right - client.left, client.bottom - client.top
    if width < 720 or height <= 0 or not 1.70 <= width / height <= 1.86:
        return None
    ref_width, ref_height = REF_SIZE
    left, top, right, bottom = region
    if not (0 <= left < right <= ref_width and 0 <= top < bottom <= ref_height):
        return None
    sx, sy = width / ref_width, height / ref_height
    rect = W.RECT(client.left + round(left * sx), client.top + round(top * sy),
                  client.left + round(right * sx), client.top + round(bottom * sy))
    monitor = _u.MonitorFromRect(C.byref(rect), 0)  # MONITOR_DEFAULTTONULL
    info = _MonitorInfo(size=C.sizeof(_MonitorInfo))
    if not monitor or not _u.GetMonitorInfoW(monitor, C.byref(info)):
        return None
    bounds = info.monitor
    if not (bounds.left <= rect.left < rect.right <= bounds.right
            and bounds.top <= rect.top < rect.bottom <= bounds.bottom):
        return None
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top, min(sx, sy)


def _upload(hwnd: int, image: Image, x: int, y: int) -> bool:
    width, height = image.size
    dc = _g.CreateCompatibleDC(None)
    if not dc:
        return False
    info = _BitmapInfo(header_size=40, width=width, height=-height, planes=1, bit_count=32)
    bits = C.c_void_p()
    bitmap = None
    try:
        bitmap = _g.CreateDIBSection(dc, C.byref(info), 0, C.byref(bits), None, 0)
        if not bitmap or not bits:
            return False
        original = _g.SelectObject(dc, bitmap)
        if not original:
            return False
        try:
            pixels = image.tobytes('raw', 'BGRX')
            C.memmove(bits, pixels, len(pixels))
            return bool(_u.UpdateLayeredWindow(hwnd, None, C.byref(W.POINT(x, y)),
                                               C.byref(W.SIZE(width, height)), dc,
                                               C.byref(W.POINT(0, 0)), 0, None, _ULW_OPAQUE))
        finally:
            _g.SelectObject(dc, original)
    finally:
        _g.DeleteDC(dc)
        if bitmap:
            _g.DeleteObject(bitmap)


class ChoiceHUD:
    """One overlay, created lazily; call from the companion's Tk thread."""

    def __init__(self) -> None:
        self._hwnd: int | None = None
        self._closed = False
        self._visible = False
        self._key: tuple | None = None
        self._position: tuple[int, int] | None = None

    def update(self, target: Target | None, snapshot: Snapshot | None) -> None:
        if self._closed:
            return
        shown = False
        try:
            if target is None or snapshot is None:
                return
            region = hud_region(snapshot)
            if region is None or not _foreground(target):
                return
            previous = _u.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
            if not previous:
                return
            try:
                shown = self._show(target, snapshot, region)
            finally:
                _u.SetThreadDpiAwarenessContext(previous)
        finally:
            if not shown:
                self.hide()

    def _show(self, target: Target, snapshot: Snapshot, region: tuple[int, int, int, int]) -> bool:
        spot = _placement(target.hwnd, region)
        if spot is None:
            return False
        x, y, width, height, scale = spot
        # hud_region already validated evidence and OCR anchors; their jitter does not change pixels.
        recommendation = snapshot.headline if snapshot.status == '추천' else None
        key = (width, height, scale, region, snapshot.rows, recommendation)
        if key != self._key:
            image = render_hud(snapshot, width, height, scale)
            if image is None:
                self._key = key
                self._position = None
                return False
            if image.mode != 'RGB' or not (0 < image.width <= width and 0 < image.height <= height):
                return False
            # Rendering can take time; recheck the target and physical geometry before uploading.
            if not _foreground(target):
                return False
            now = _placement(target.hwnd, region)
            if now is None or now[2:] != spot[2:]:
                return False
            x, y = now[:2]
            if not self._hwnd:
                self._hwnd = _create_window()
            if not self._hwnd or not _foreground(target) or not _upload(self._hwnd, image, x, y):
                return False
            self._key = key
            self._position = (x, y)
        elif self._position is None:
            return False
        elif self._position != (x, y):
            # A source-less update moves the existing compositor surface without repainting it.
            if not (_foreground(target) and _u.UpdateLayeredWindow(
                    self._hwnd, None, C.byref(W.POINT(x, y)), None, None, None, 0, None, 0)):
                self._key = None
                return False
            self._position = (x, y)

        if self._visible and _u.GetWindow(target.hwnd, _GW_HWNDPREV) == self._hwnd:
            return True
        if not _foreground(target):
            return False
        # HWND_TOP raises our normal popup over the active game, without making it topmost.
        if not _u.SetWindowPos(self._hwnd, None, 0, 0, 0, 0, _SWP_FIXED | _SWP_SHOWWINDOW):
            return False
        self._visible = True
        return _foreground(target)

    def hide(self) -> None:
        if self._visible:
            if not _u.SetWindowPos(self._hwnd, None, 0, 0, 0, 0,
                                   _SWP_FIXED | _SWP_NOZORDER | _SWP_HIDEWINDOW):
                self._destroy()
            self._visible = False

    def _destroy(self) -> None:
        if self._hwnd:
            _u.DestroyWindow(self._hwnd)
            self._hwnd = None
        self._key = self._position = None

    def close(self) -> None:
        self.hide()
        self._destroy()
        self._closed = True
