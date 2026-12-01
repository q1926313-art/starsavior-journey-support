"""Observe a click in the selected game client only. No hooks, injection, or input log."""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W


_U = C.WinDLL('user32')
_U.GetForegroundWindow.restype = W.HWND
_U.GetWindowThreadProcessId.argtypes = (W.HWND, C.POINTER(W.DWORD))
_U.GetCursorPos.argtypes = (C.POINTER(W.POINT),)
_U.WindowFromPoint.argtypes = (W.POINT,)
_U.WindowFromPoint.restype = W.HWND
_U.GetAncestor.argtypes = (W.HWND, W.UINT)
_U.GetAncestor.restype = W.HWND
_U.ScreenToClient.argtypes = (W.HWND, C.POINTER(W.POINT))
_U.GetClientRect.argtypes = (W.HWND, C.POINTER(W.RECT))
_U.GetAsyncKeyState.argtypes = (C.c_int,)
_U.GetAsyncKeyState.restype = C.c_short


# In the archived 800×450 j38-rin-duel and j12-first-love-choice frames the
# rim starts at x538 and levels out near x550. The first bar spans y280..305
# about the diamond at 293. The right end fades into the background, with no
# distinct final hit pixel. Accept the visible interior, not a bounding box
# around the round cap, its antialiasing, the inter-row gap or the faint tail.
_CAP_X = 550.5
_INNER_RADIUS = 10.5
_RIGHT = 768


def choice_at(centers: tuple[int, ...], x: float, y: float) -> int | None:
    if not (1 <= len(centers) <= 8 and _CAP_X - _INNER_RADIUS <= x < _RIGHT
            and all(type(c) is int for c in centers) and centers[0] >= 105 and 314 <= centers[-1] <= 330
            and all(25 <= b - a <= 44 for a, b in zip(centers, centers[1:]))):
        return None
    dx = max(0.0, _CAP_X - x)
    height_squared = _INNER_RADIUS ** 2 - dx * dx
    for i, center in enumerate(centers):
        if (y - center) ** 2 <= height_squared:
            return i  # Inset interiors cannot overlap at the measured row spacing.
    return None


class GameClickReader:
    def __init__(self) -> None:
        self._rect = W.RECT()
        self._pid = W.DWORD()
        self.reset()

    def reset(self) -> None:
        self._layout = None
        self._slot: int | None = None
        self._down = False

    def _hit(self, hwnd, pid, centers):
        rect = self._rect
        if (_U.GetForegroundWindow() != hwnd
                or not _U.GetWindowThreadProcessId(hwnd, C.byref(self._pid)) or self._pid.value != pid
                or not _U.GetClientRect(hwnd, C.byref(rect)) or rect.right < 720 or rect.bottom <= 0
                or not 1.70 <= rect.right / rect.bottom <= 1.86):
            return None
        point = W.POINT()  # Transient hit test only. Do not retain a cursor position.
        if (not _U.GetCursorPos(C.byref(point)) or _U.GetAncestor(_U.WindowFromPoint(point), 2) != hwnd
                or not _U.ScreenToClient(hwnd, C.byref(point))
                or not (0 <= point.x < rect.right and 0 <= point.y < rect.bottom)):
            return None
        # Match pixel centers when converting from native client pixels to the
        # 800×450 reference grid, including noninteger scaling (e.g. 1586×892).
        slot = choice_at(centers, (point.x + .5) * 800 / rect.right - .5,
                         (point.y + .5) * 450 / rect.bottom - .5)
        return (slot, rect.right, rect.bottom) if slot is not None else None

    def poll(self, hwnd: int, pid: int, centers: tuple[int, ...]) -> int | None:
        hit = self._hit(hwnd, pid, centers) if hwnd and pid and centers else None
        if hit is None:
            self.reset()
            return None
        # Never query button state outside an attributed visible control. The
        # Win32 reads are not atomic: discard a sample if its target, size or
        # control changed across the read. Ignore the unreliable low bit.
        down = bool(_U.GetAsyncKeyState(1) & 0x8000)
        if self._hit(hwnd, pid, centers) != hit:
            self.reset()
            return None
        slot, width, height = hit
        layout = hwnd, pid, centers, width, height
        if layout != self._layout:
            self.reset()
            self._layout = layout
        if down:
            if slot != self._slot:
                self._slot = None  # Held on entry or crossed rows: cancel until release.
            self._down = True
            return None
        clicked = self._down and self._slot == slot
        self._slot, self._down = slot, False  # Only an up sample on this slot can arm it.
        return slot if clicked else None
