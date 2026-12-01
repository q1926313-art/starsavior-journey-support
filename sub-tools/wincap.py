"""게임 창 자체만 캡처한다(11-21, Astra 지적: 화면 영역 캡처는 겹친 다른 앱 창까지 찍힌다).
PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT)로 게임 창 핸들의 그림만 가져온다. 다른 창이 위에 있어도 그 창은 찍히지 않는다.
반환: BGR numpy 배열(게임 창 클라이언트 크기). 실패하면 None.
"""
import ctypes, ctypes.wintypes as W
import numpy as np

u = ctypes.windll.user32
g = ctypes.windll.gdi32


class _BIH(ctypes.Structure):
    _fields_ = [('biSize', W.DWORD), ('biWidth', W.LONG), ('biHeight', W.LONG), ('biPlanes', W.WORD), ('biBitCount', W.WORD),
                ('biCompression', W.DWORD), ('biSizeImage', W.DWORD), ('biXPelsPerMeter', W.LONG), ('biYPelsPerMeter', W.LONG),
                ('biClrUsed', W.DWORD), ('biClrImportant', W.DWORD)]


def capture(hwnd):
    r = W.RECT()
    if not u.GetClientRect(hwnd, ctypes.byref(r)): return None
    w, h = r.right, r.bottom
    if w <= 0 or h <= 0: return None
    hdc = u.GetDC(hwnd); mdc = g.CreateCompatibleDC(hdc); bmp = g.CreateCompatibleBitmap(hdc, w, h); old = g.SelectObject(mdc, bmp)
    try:
        if not u.PrintWindow(hwnd, mdc, 1 | 2): return None
        bi = _BIH(); bi.biSize = ctypes.sizeof(_BIH); bi.biWidth = w; bi.biHeight = -h; bi.biPlanes = 1; bi.biBitCount = 32
        buf = ctypes.create_string_buffer(w * h * 4)
        if not g.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0): return None
        img = np.frombuffer(buf, np.uint8).reshape(h, w, 4)[:, :, :3].copy()
        return img if img.any() else None   # 전부 검은 화면이면 실패로 본다
    finally:
        g.SelectObject(mdc, old); g.DeleteObject(bmp); g.DeleteDC(mdc); u.ReleaseDC(hwnd, hdc)
