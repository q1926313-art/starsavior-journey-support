"""Place only the companion window; never move or send input to the game."""

from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
from os import getpid

from journey_live_engine import Target, pid_for


class _MonitorInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("monitor", W.RECT), ("work", W.RECT), ("flags", W.DWORD)]


# Use one coordinate space for the two windows, monitor work area, and move.
# Do not change Tk's process awareness or scaling.
_PER_MONITOR_V2 = C.c_void_p(-4)
_MONITOR_ENUM = C.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, C.POINTER(W.RECT), W.LPARAM)
_GA_ROOT = 2
_SHOW_MIN_NO_ACTIVE = 7
_NO_SIZE = 0x0001
_NO_ZORDER = 0x0004
_NO_ACTIVATE = 0x0010
_NO_OWNER_ZORDER = 0x0200
_SIDES = ("top", "bottom", "left", "right")
_PAUSED = "게임 창이나 패널로 돌아오면 다시 붙어요."

_u = C.WinDLL("user32", use_last_error=True)
_u.SetThreadDpiAwarenessContext.argtypes = (C.c_void_p,)
_u.SetThreadDpiAwarenessContext.restype = C.c_void_p
_u.GetAncestor.argtypes = (W.HWND, W.UINT)
_u.GetAncestor.restype = W.HWND
_u.GetForegroundWindow.argtypes = ()
_u.GetForegroundWindow.restype = W.HWND
_u.EnumDisplayMonitors.argtypes = (W.HDC, C.POINTER(W.RECT), _MONITOR_ENUM, W.LPARAM)
_u.GetMonitorInfoW.argtypes = (W.HMONITOR, C.POINTER(_MonitorInfo))
_u.ShowWindow.argtypes = (W.HWND, C.c_int)
_u.GetWindowRect.argtypes = (W.HWND, C.POINTER(W.RECT))
_u.GetClientRect.argtypes = (W.HWND, C.POINTER(W.RECT))
_u.IsIconic.argtypes = (W.HWND,)
_u.IsWindowVisible.argtypes = (W.HWND,)
_u.SetWindowPos.argtypes = (W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)


def _placement(game: W.RECT, width: int, baseline_height: int, work: W.RECT,
               side: str) -> tuple[int, int, int, int] | None:
    """Return (x, y, width, height) outside the game, in one monitor's work area."""
    work_height = work.bottom - work.top
    if not (0 < width <= work.right - work.left and 0 < baseline_height <= work_height):
        return None
    if side in ("left", "right"):
        height = max(baseline_height, min(game.bottom - game.top, work_height))
        y = max(work.top, min(game.top, work.bottom - height))
        x = max(work.left, game.right) if side == "right" else min(work.right, game.left) - width
    elif side in ("top", "bottom"):
        height = baseline_height
        x = max(work.left, min((game.left + game.right - width) // 2, work.right - width))
        y = max(work.top, game.bottom) if side == "bottom" else min(work.bottom, game.top) - height
    else:
        return None
    if work.left <= x <= work.right - width and work.top <= y <= work.bottom - height:
        return x, y, width, height
    return None


def _work_areas():
    areas = []
    @_MONITOR_ENUM
    def collect(handle, _dc, _rect, _data):
        info = _MonitorInfo(size=C.sizeof(_MonitorInfo))
        if _u.GetMonitorInfoW(handle, C.byref(info)):
            areas.append(info.work)
        return True
    return areas if _u.EnumDisplayMonitors(None, None, collect, 0) else []


def fit_setup_window(panel_id: int, target: Target) -> tuple[int, int] | None:
    """Fit only the launcher's frame; return its resulting Tk client dimensions."""
    previous = _u.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
    if not previous:
        return None
    try:
        panel_id = _u.GetAncestor(panel_id, _GA_ROOT)
        game_id = target.hwnd
        if (not panel_id or panel_id == game_id or pid_for(panel_id) != getpid()
                or pid_for(game_id) != target.pid or not _u.IsWindowVisible(game_id)
                or _u.IsIconic(game_id) or _u.IsIconic(panel_id)):
            return None
        game, panel = W.RECT(), W.RECT()
        if not (_u.GetWindowRect(game_id, C.byref(game)) and _u.GetWindowRect(panel_id, C.byref(panel))):
            return None
        width = panel.right - panel.left
        height = game.bottom - game.top
        areas = _work_areas()
        if width <= 0 or height <= 0 or not areas:
            return None
        # Prefer a full-height side on any monitor. Setup must stay accessible
        # even with a fullscreen game: never park or minimize these controls.
        sides = (spot for side in ("right", "left") for area in areas
                 if (spot := _placement(game, width, 1, area, side)) is not None)
        spot = min(sides, key=lambda s: (-s[3], abs(2*s[0] + width - game.left - game.right),
                                         abs(s[1] - game.top)), default=None)
        if spot is None:
            work = min(areas, key=lambda a: max(a.left - panel.left, panel.left - a.right, 0) ** 2
                       + max(a.top - panel.top, panel.top - a.bottom, 0) ** 2)
            width = min(width, work.right - work.left)
            height = min(height, work.bottom - work.top)
            spot = (max(work.left, min(panel.left, work.right - width)),
                    max(work.top, min(game.top, work.bottom - height)), width, height)
        if not _u.SetWindowPos(panel_id, None, *spot, _NO_ZORDER | _NO_ACTIVATE | _NO_OWNER_ZORDER):
            return None
    finally:
        _u.SetThreadDpiAwarenessContext(previous)
    # Tk's geometry includes neither title bar nor borders and can use a
    # different DPI coordinate space. Measure after restoring its context.
    client = W.RECT()
    if _u.GetClientRect(panel_id, C.byref(client)):
        return client.right - client.left, client.bottom - client.top
    return None


class WindowDock:
    def __init__(self) -> None:
        self.parked_for_space = False
        self._baseline_height: int | None = None

    def follow(self, panel_id: int, target: Target, side: str) -> str:
        if side not in _SIDES:
            return "패널을 붙일 방향을 선택해 주세요."
        previous = _u.SetThreadDpiAwarenessContext(_PER_MONITOR_V2)
        if not previous:
            return "창 배율을 확인하지 못했어요."
        try:
            return self._follow(panel_id, target, side)
        finally:
            _u.SetThreadDpiAwarenessContext(previous)

    def _follow(self, panel_id: int, target: Target, side: str) -> str:
        game_id = target.hwnd
        if pid_for(game_id) != target.pid or not _u.IsWindowVisible(game_id):
            return "게임 창을 다시 선택해 주세요."
        if _u.IsIconic(game_id):
            return "게임 창이 복원되면 다시 붙어요."
        panel_id = _u.GetAncestor(panel_id, _GA_ROOT)
        if not panel_id or panel_id == game_id or pid_for(panel_id) != getpid():
            return "패널 창을 확인하지 못했어요."
        if _u.IsIconic(panel_id) or not _u.IsWindowVisible(panel_id):
            return "패널이 복원되면 다시 붙어요."
        foreground = _u.GetForegroundWindow()
        if foreground != game_id and foreground != panel_id:
            return _PAUSED
        game, panel = W.RECT(), W.RECT()
        if not (_u.GetWindowRect(game_id, C.byref(game)) and _u.GetWindowRect(panel_id, C.byref(panel))):
            return "창 위치를 확인하지 못했어요."
        width, height = panel.right - panel.left, panel.bottom - panel.top
        # Edge support freezes a usable Tk client size before polling. Cache the
        # corresponding physical outer height, including the frame, before any
        # side stretch; it is also the minimum for every monitor candidate.
        if self._baseline_height is None:
            self._baseline_height = height
        current = (panel.left, panel.top, width, height)
        # Work areas exclude taskbars and may start at negative desktop coordinates.
        areas = _work_areas()
        if not areas:
            return "모니터 작업 영역을 확인하지 못했어요."
        opposite = {"right": "left", "left": "right", "top": "bottom", "bottom": "top"}[side]
        for direction in dict.fromkeys((side, opposite, *_SIDES)):
            spots = (spot for area in areas
                     if (spot := _placement(game, width, self._baseline_height, area, direction)) is not None)
            spot = min(
                spots, default=None,
                key=lambda p: (2 * p[0] + p[2] - game.left - game.right) ** 2
                            + (2 * p[1] + p[3] - game.top - game.bottom) ** 2,
            )
            if spot is None:
                continue
            if _u.GetForegroundWindow() != foreground:
                return _PAUSED
            if spot != current:
                flags = _NO_ZORDER | _NO_ACTIVATE | _NO_OWNER_ZORDER
                if spot[3] == height:
                    flags |= _NO_SIZE
                if not _u.SetWindowPos(panel_id, None, *spot, flags):
                    return "패널을 붙이지 못했어요."
            self.parked_for_space = False
            return ""
        # Minimize once; an explicit taskbar restore must stay usable.
        if not self.parked_for_space and _u.GetForegroundWindow() == foreground:
            _u.ShowWindow(panel_id, _SHOW_MIN_NO_ACTIVE)
            self.parked_for_space = True
        return "게임 밖에 공간이 없어요. 작업 표시줄에서 패널을 열 수 있어요."
