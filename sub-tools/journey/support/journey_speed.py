"""Submit keys for fresh speed indicators only while the selected game is foreground.

SendInput uses the system keyboard stream, not a window-specific queue. A focus
change between the last check and Windows inserting the input is unavoidable.
Insertion does not mean the game accepted the key.
"""
from __future__ import annotations

import ctypes as C
from concurrent.futures import Future
from ctypes import wintypes as W
from dataclasses import dataclass, field
from queue import Queue
from threading import Event, Thread
from time import monotonic, sleep
from tkinter import TclError
from weakref import finalize

import psutil

from journey_live_engine import Target, game_process, grab
from journey_speed_icons import speed_key


_MIN_INTERVAL = 0.2
_MAX_CAPTURE_AGE = _MIN_INTERVAL
# Keep a down visible across multiple 60 Hz game frames for state polling.
_HOLD_MS = 50
_RELEASE_RETRY_MS = 15
_RELEASE_ATTEMPTS = 3
_VK_ESCAPE = 0x1B
_VK_TAB = 0x09
# Hardware scan codes for these two non-extended keys, independent of layout.
_SPEED_KEYS = {_VK_TAB: ('Tab', 0x0F), _VK_ESCAPE: ('Esc', 0x01)}
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_SCANCODE = 0x0008
# Mouse (including X buttons), modifiers and either manual speed key.
_BLOCKING_KEYS = (0x01, 0x02, 0x04, 0x05, 0x06, 0x10, 0x11, 0x12,
                  0x5B, 0x5C, _VK_TAB, _VK_ESCAPE)


@dataclass(frozen=True, slots=True)
class _Recipient:
    hwnd: int
    pid: int
    thread: int
    started_at: float


@dataclass(frozen=True, slots=True)
class _Stroke:
    name: str
    scan: int


class _MouseInput(C.Structure):
    _fields_ = (
        ('dx', C.c_int32), ('dy', C.c_int32), ('mouseData', C.c_uint32),
        ('dwFlags', C.c_uint32), ('time', C.c_uint32), ('dwExtraInfo', C.c_size_t),
    )


class _KeyboardInput(C.Structure):
    _fields_ = (
        ('wVk', C.c_uint16), ('wScan', C.c_uint16), ('dwFlags', C.c_uint32),
        ('time', C.c_uint32), ('dwExtraInfo', C.c_size_t),
    )


class _HardwareInput(C.Structure):
    _fields_ = (('uMsg', C.c_uint32), ('wParamL', C.c_uint16), ('wParamH', C.c_uint16))


class _InputData(C.Union):
    _fields_ = (('mi', _MouseInput), ('ki', _KeyboardInput), ('hi', _HardwareInput))


class _Input(C.Structure):
    _fields_ = (('type', C.c_uint32), ('data', _InputData))


def _keyboard_input(scan: int, flags: int = 0) -> _Input:
    return _Input(_INPUT_KEYBOARD, _InputData(ki=_KeyboardInput(0, scan, _KEYEVENTF_SCANCODE | flags)))


class _Win32:
    def __init__(self):
        u = self._u = C.WinDLL('user32', use_last_error=True)
        u.GetForegroundWindow.argtypes = ()
        u.GetForegroundWindow.restype = W.HWND
        u.GetWindowThreadProcessId.argtypes = (W.HWND, C.POINTER(W.DWORD))
        u.GetWindowThreadProcessId.restype = W.DWORD
        for function in (u.IsWindow, u.IsWindowVisible, u.IsIconic):
            function.argtypes = (W.HWND,)
            function.restype = W.BOOL
        u.GetAsyncKeyState.argtypes = (C.c_int,)
        u.GetAsyncKeyState.restype = C.c_short
        u.SendInput.argtypes = (W.UINT, C.POINTER(_Input), C.c_int)
        u.SendInput.restype = W.UINT

    def recipient(self, target: Target) -> _Recipient | None:
        process = game_process(target.pid)
        if process is None:
            return None
        try:
            started_at = process.create_time()
            if not process.is_running():
                return None
        except (psutil.Error, OSError):
            return None
        u = self._u
        pid = W.DWORD()
        thread = u.GetWindowThreadProcessId(target.hwnd, C.byref(pid))
        if thread and pid.value == target.pid and u.IsWindow(target.hwnd):
            return _Recipient(target.hwnd, pid.value, thread, started_at)
        return None

    def foreground(self, target: Target) -> _Recipient | None:
        u = self._u
        hwnd = target.hwnd
        if not self.is_foreground(hwnd):
            return None
        recipient = self.recipient(target)
        if (recipient is not None and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd)
                and self.is_foreground(hwnd)):
            return recipient
        return None

    def blocked(self) -> bool:
        return any(self._u.GetAsyncKeyState(key) < 0 for key in _BLOCKING_KEYS)

    def is_foreground(self, hwnd: int) -> bool:
        return self._u.GetForegroundWindow() == hwnd

    def send(self, packet: _Input) -> int | None:
        """Return None on insertion, otherwise the Win32 error (possibly zero)."""
        C.set_last_error(0)
        if self._u.SendInput(1, C.byref(packet), C.sizeof(_Input)) == 1:
            return None
        return C.get_last_error()


def _input_failure(name: str, operation: str, error: int) -> str:
    # UIPI blocks can return zero with no diagnostic.
    reason = f'Windows 오류 {error}' if error else '원인 확인 불가'
    return f'{name} {operation} 실패 · {reason}'


@dataclass(frozen=True, slots=True)
class _Observation:
    recipient: _Recipient
    sampled_at: float
    key: int | None
    status: str


@dataclass(frozen=True, slots=True)
class _Request:
    target: Target
    pinned: _Recipient | None
    cancelled: Event = field(default_factory=Event)
    result: Future[_Observation | None] = field(default_factory=Future)


def _fresh(sampled_at: float) -> bool:
    return sampled_at <= monotonic() <= sampled_at + _MAX_CAPTURE_AGE


def _observe(native: _Win32, request: _Request) -> _Observation | None:
    if request.cancelled.is_set():
        return None
    recipient = native.foreground(request.target)
    if recipient is None or (request.pinned is not None and request.pinned != recipient):
        return None
    blocked = native.blocked()
    sampled_at = monotonic()
    key = None
    status = '수동 입력 중' if blocked else '새 화면 대기'
    if not blocked and not request.cancelled.is_set():
        try:
            frame = grab(request.target)
            if not request.cancelled.is_set() and _fresh(sampled_at):
                key = speed_key(frame)
                status = '점등 아이콘 대기' if key is None else '아이콘 확인'
        except (OSError, RuntimeError, ValueError):
            status = '캡처 대기'
    return _Observation(recipient, sampled_at, key, status)


def _observe_loop(native: _Win32, requests: Queue[_Request | None]) -> None:
    while (request := requests.get()) is not None:
        try:
            observation = _observe(native, request)
        except Exception as error:
            request.result.set_exception(error)
        else:
            request.result.set_result(observation)


class SpeedKeys:
    """Observe on one daemon thread; only the panel's Tk thread submits keys."""

    def __init__(self, root):
        self._root = root
        self._native = _Win32()
        self._next_poll = float('-inf')
        self._recipient: _Recipient | None = None
        self._requests: Queue[_Request | None] | None = None
        self._request: _Request | None = None
        self._pending: _Stroke | None = None
        self._release_job: str | None = None
        self._halted = False
        self.status = '새 화면 대기'

    def pulse(self, target: Target) -> bool:
        """Start or finish one observation; return whether Windows inserted a down."""
        if (request := self._request) is not None:
            if not request.result.done():
                return False
            self._request = None
            observation = request.result.result()
            if observation is None:
                self.status = '게임 전경 대기'
                return False
            self._next_poll = max(self._next_poll, observation.sampled_at + _MIN_INTERVAL)
            if (request.cancelled.is_set() or request.target.hwnd != target.hwnd
                    or request.target.pid != target.pid):
                self.status = '새 화면 대기'
                return False
            return self._deliver(target, observation)

        now = monotonic()
        if self._pending is not None or self._halted or now < self._next_poll:
            return False
        self._next_poll = now + _MIN_INTERVAL
        if self._requests is None:
            # One outstanding capture and room for the shutdown sentinel. The
            # worker must not keep SpeedKeys alive; a hung PrintWindow is not joined.
            requests = Queue(maxsize=2)
            Thread(target=_observe_loop, args=(self._native, requests),
                   daemon=True, name='journey-speed-observer').start()
            finalize(self, requests.put_nowait, None)
            self._requests = requests
        self._request = _Request(target, self._recipient)
        self._requests.put_nowait(self._request)
        return False

    def _deliver(self, target: Target, observation: _Observation) -> bool:
        recipient, sampled_at, key = observation.recipient, observation.sampled_at, observation.key
        self._recipient = recipient
        if not _fresh(sampled_at):
            self.status = '새 화면 대기'
            return False
        if key not in _SPEED_KEYS:
            self.status = observation.status
            return False
        native = self._native
        stroke = _Stroke(*_SPEED_KEYS[key])
        packet = _keyboard_input(stroke.scan)
        # Capture and detection ran on another thread, so validate again here.
        if native.foreground(target) != recipient:
            self.status = '게임 전경 대기'
            return False
        if native.blocked():
            self.status = '수동 입력 중'
            return False
        if self._recipient is not recipient:
            self.status = '새 화면 대기'
            return False
        # The full identity and manual-input checks take time. This is the last
        # foreground check before submission, not an atomic targeting mechanism.
        if not native.is_foreground(recipient.hwnd):
            self.status = '게임 전경 대기'
            return False
        if not _fresh(sampled_at):
            self.status = '새 화면 대기'
            return False
        error = native.send(packet)
        self._next_poll = monotonic() + _MIN_INTERVAL
        if error is not None:
            self._halted = True
            self.status = _input_failure(stroke.name, '입력 삽입', error)
            return False
        self.status = f'{stroke.name} 입력 삽입 (Windows)'
        self._pending = stroke
        self._schedule_release(stroke, _HOLD_MS, _RELEASE_ATTEMPTS)
        return True

    def stop(self) -> None:
        """Invalidate observation, reset the recipient and release any pending key."""
        self._recipient = None
        if self._request is not None:
            self._request.cancelled.set()
        stroke, job = self._pending, self._release_job
        if stroke is not None:
            self._release_job = None
            try:
                if job is not None:
                    self._root.after_cancel(job)
            except (RuntimeError, TclError):
                pass  # Tk may already be shutting down; still release below.
            self._release_now(stroke, _RELEASE_ATTEMPTS)
        if self._pending is None:
            self._halted = False
            self.status = '새 화면 대기'

    def _schedule_release(self, stroke: _Stroke, delay: int, attempts: int) -> None:
        try:
            self._release_job = self._root.after(delay, self._release_due, stroke, attempts)
        except (RuntimeError, TclError):
            self._halted = True
            self._release_now(stroke, attempts)

    def _release_due(self, stroke: _Stroke, attempts: int) -> None:
        if self._pending is not stroke:
            return
        self._release_job = None
        if not self._release(stroke) and attempts > 1:
            self._schedule_release(stroke, _RELEASE_RETRY_MS, attempts - 1)

    def _release_now(self, stroke: _Stroke, attempts: int) -> None:
        for attempt in range(attempts):
            if attempt:
                sleep(_RELEASE_RETRY_MS / 1000)
            if self._release(stroke):
                return

    def _release(self, stroke: _Stroke) -> bool:
        # An inserted down belongs to the system input stream. Always release
        # our scan code even if the original recipient lost focus or closed.
        error = self._native.send(_keyboard_input(stroke.scan, _KEYEVENTF_KEYUP))
        if error is not None:
            self._halted = True
            self.status = _input_failure(stroke.name, '키 해제', error)
            return False
        self._pending = None
        if self._halted:
            self.status = '키 해제 완료 · 고속 모드를 다시 켜세요'
        return True
