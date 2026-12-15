# -*- coding: utf-8 -*-
"""
ui_layer.py — blit an RGBA Pillow image onto a Tk window with per-pixel
alpha (Windows UpdateLayeredWindow).

A normal Tk window can only be colour-keyed, which leaves jagged edges and
makes a soft shadow impossible.  A layered window stores a 32-bit premulti-
plied surface instead, so the pill gets real rounded corners and a shadow
that blends with whatever is behind it.

    surf = LayeredSurface(root)
    surf.blit(image)             # image.size must equal the window size
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes as wt

from PIL import Image

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

ULW_ALPHA = 0x02
AC_SRC_ALPHA = 0x01
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
GA_ROOT = 2

user32.GetDC.restype = wt.HDC
user32.GetDC.argtypes = (wt.HWND,)
user32.ReleaseDC.argtypes = (wt.HWND, wt.HDC)
user32.GetAncestor.argtypes = (wt.HWND, wt.UINT)
user32.GetAncestor.restype = wt.HWND
user32.GetWindowLongW.restype = ctypes.c_long
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleDC.argtypes = (wt.HDC,)
gdi32.DeleteDC.argtypes = (wt.HDC,)
gdi32.DeleteObject.argtypes = (wt.HGDIOBJ,)
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SelectObject.argtypes = (wt.HDC, wt.HGDIOBJ)
gdi32.CreateDIBSection.restype = wt.HBITMAP


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
                ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


user32.UpdateLayeredWindow.argtypes = (
    wt.HWND, wt.HDC, ctypes.POINTER(wt.POINT), ctypes.POINTER(wt.SIZE),
    wt.HDC, ctypes.POINTER(wt.POINT), wt.COLORREF, ctypes.POINTER(BLENDFUNCTION), wt.DWORD)
user32.UpdateLayeredWindow.restype = wt.BOOL

# 64-bit safe signatures: without these ctypes truncates GDI handles to 32 bits
gdi32.CreateDIBSection.argtypes = (wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT,
                                  ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
user32.SetWindowLongW.argtypes = (wt.HWND, ctypes.c_int, ctypes.c_long)
user32.SetWindowLongW.restype = ctypes.c_long
user32.GetWindowLongW.argtypes = (wt.HWND, ctypes.c_int)


def _premultiplied_bgra(img: Image.Image) -> bytes:
    """UpdateLayeredWindow wants BGRA with colours already multiplied by alpha."""
    import numpy as np

    arr = np.asarray(img.convert("RGBA"), dtype=np.uint16)
    a = arr[..., 3:4]
    rgb = (arr[..., :3] * a // 255).astype(np.uint8)
    out = np.empty(arr.shape, dtype=np.uint8)
    out[..., 0] = rgb[..., 2]
    out[..., 1] = rgb[..., 1]
    out[..., 2] = rgb[..., 0]
    out[..., 3] = arr[..., 3].astype(np.uint8)
    return out.tobytes()


class LayeredSurface:
    """Owns one DIB section and paints a Tk toplevel with it."""

    def __init__(self, root):
        root.update_idletasks()
        self.hwnd = user32.GetAncestor(root.winfo_id(), GA_ROOT) or root.winfo_id()
        style = user32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
        self._hdc_screen = user32.GetDC(None)
        self._hdc_mem = gdi32.CreateCompatibleDC(self._hdc_screen)
        self._bmi = None
        self._bits = None
        self._hbm = None
        self._size = None
        self._blend = BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)

    def _ensure(self, w, h):
        if self._size == (w, h):
            return
        if self._hbm:
            gdi32.DeleteObject(self._hbm)
            self._hbm = None
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h          # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        self._hbm = gdi32.CreateDIBSection(self._hdc_mem, ctypes.byref(bmi), 0,
                                           ctypes.byref(bits), None, 0)
        gdi32.SelectObject(self._hdc_mem, self._hbm)
        self._bmi, self._bits, self._size = bmi, bits, (w, h)

    def blit(self, img: Image.Image, x=None, y=None) -> bool:
        w, h = img.size
        self._ensure(w, h)
        data = _premultiplied_bgra(img)
        ctypes.memmove(self._bits, data, len(data))
        size = wt.SIZE(w, h)
        src = wt.POINT(0, 0)
        if x is None or y is None:
            dst = None
        else:
            self._dst = wt.POINT(x, y)
            dst = ctypes.byref(self._dst)
        return bool(user32.UpdateLayeredWindow(
            self.hwnd, self._hdc_screen, dst, ctypes.byref(size),
            self._hdc_mem, ctypes.byref(src), 0, ctypes.byref(self._blend), ULW_ALPHA))

    def close(self):
        try:
            if self._hbm:
                gdi32.DeleteObject(self._hbm)
            if self._hdc_mem:
                gdi32.DeleteDC(self._hdc_mem)
            if self._hdc_screen:
                user32.ReleaseDC(None, self._hdc_screen)
        except Exception:
            pass
        self._hbm = self._hdc_mem = self._hdc_screen = None

