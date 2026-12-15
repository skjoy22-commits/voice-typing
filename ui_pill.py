# -*- coding: utf-8 -*-
"""
ui_pill.py — the floating dictation pill, rendered with Pillow.

The pill is a single anti-aliased RGBA image (3x supersampled, then
downsampled), which the status window blits with per-pixel alpha
(UpdateLayeredWindow).  That gives real rounded corners and a soft
shadow instead of the stair-stepped Tk canvas shapes.

Everything here is pure drawing: no Tk, no worker, no I/O.  Call
``render()`` with a state name and you get an RGBA ``PIL.Image``.

    from ui_pill import render
    img = render("recording", level=0.4, t=1.2)

CLI (writes a preview of every state):
    python ui_pill.py out_dir
"""

from __future__ import annotations

import os
import sys

from PIL import Image, ImageDraw, ImageFilter

# --------------------------------------------------------------------------
# design tokens
# --------------------------------------------------------------------------

TOKENS = {
    "surface_top": (255, 255, 255),
    "surface_bottom": (249, 251, 254),
    "hairline": (228, 232, 238),
    "ink": (32, 37, 44),
    "ink_hover": (15, 19, 24),
    "muted": (170, 177, 188),
    "muted_hover": (126, 134, 146),
    "soft": (243, 245, 249),
    "soft_hover": (232, 237, 245),
    "record": (229, 72, 77),
    "record_soft": (253, 238, 238),
    "busy": (91, 91, 214),
    "busy_soft": (237, 238, 251),
    "ok": (18, 161, 80),
    "ok_soft": (231, 247, 239),
    "warn": (217, 45, 32),
    "warn_soft": (253, 236, 235),
    "notice": (237, 145, 24),
    "notice_soft": (253, 245, 232),
}

# pill geometry (1x, inside the padded window)
W, H = 164, 46
RADIUS = H / 2.0
PAD = 12                      # room for the drop shadow
WIN_W, WIN_H = W + PAD * 2, H + PAD * 2

GRIP_CX = 21
MIC_CX = 84
MIC_CY = H / 2.0
MIC_R = 15
MENU_CX = 142
MENU_CY = H / 2.0

# click targets in pill coordinates (0..W)
MIC_HIT = (MIC_CX - MIC_R - 4, MIC_CX + MIC_R + 4)
MENU_HIT = (MENU_CX - 16, W)

SS = 3                        # supersampling factor


class _Pen:
    """Tiny drawing helper that works in 1x coordinates."""

    def __init__(self, img: Image.Image, ss: int = SS):
        self.img = img
        self.d = ImageDraw.Draw(img)
        self.ss = ss

    def _b(self, x0, y0, x1, y1):
        s = self.ss
        return (x0 * s, y0 * s, x1 * s, y1 * s)

    def dot(self, cx, cy, r, color):
        self.d.ellipse(self._b(cx - r, cy - r, cx + r, cy + r), fill=color)

    def capsule(self, x0, y0, x1, y1, fill=None, outline=None, width=1.0):
        s = self.ss
        self.d.rounded_rectangle(
            self._b(x0, y0, x1, y1),
            radius=(y1 - y0) / 2.0 * s,
            fill=fill,
            outline=outline,
            width=max(1, int(round(width * s))),
        )

    def rrect(self, x0, y0, x1, y1, r, fill=None, outline=None, width=1.0):
        s = self.ss
        self.d.rounded_rectangle(
            self._b(x0, y0, x1, y1),
            radius=r * s,
            fill=fill,
            outline=outline,
            width=max(1, int(round(width * s))),
        )

    def line(self, pts, color, w=1.8, caps=True):
        s = self.ss
        p = [(x * s, y * s) for x, y in pts]
        self.d.line(p, fill=color, width=max(1, int(round(w * s))), joint="curve")
        if caps:
            r = w / 2.0
            for x, y in (p[0], p[-1]):
                self.d.ellipse((x - r * s, y - r * s, x + r * s, y + r * s), fill=color)

    def arc(self, x0, y0, x1, y1, start, end, color, w=2.0):
        s = self.ss
        self.d.arc(self._b(x0, y0, x1, y1), start, end, fill=color,
                   width=max(1, int(round(w * s))))


# --------------------------------------------------------------------------
# pieces
# --------------------------------------------------------------------------

def _drop_shadow(size, box, radius, ss):
    """Soft two-layer shadow for a rounded rectangle."""
    w, h = size
    sh = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    d = ImageDraw.Draw(sh)
    x0, y0, x1, y1 = [v * ss for v in box]
    # contact shadow, then a wider ambient one
    for dy, spread, alpha, blur in ((1.2, 0.0, 34, 2.2), (3.4, 0.6, 30, 6.0)):
        pad = spread * ss
        d.rounded_rectangle(
            (x0 - pad, y0 + dy * ss - pad, x1 + pad, y1 + dy * ss + pad),
            radius=radius * ss + pad,
            fill=(23, 29, 43, alpha),
        )
        sh = sh.filter(ImageFilter.GaussianBlur(blur * ss))
        d = ImageDraw.Draw(sh)
    return sh


def _surface(size, box, radius, ss):
    """White capsule with a whisper of a vertical gradient."""
    w, h = size
    top, bottom = TOKENS["surface_top"], TOKENS["surface_bottom"]
    grad = Image.new("RGBA", (w * ss, h * ss))
    gd = ImageDraw.Draw(grad)
    y0, y1 = box[1], box[3]
    steps = int((y1 - y0) * ss)
    for i in range(steps):
        f = i / max(1, steps - 1)
        col = tuple(int(round(top[k] + (bottom[k] - top[k]) * f)) for k in range(3))
        gd.rectangle((0, (y0 * ss) + i, w * ss, (y0 * ss) + i), fill=col + (255,))

    mask = Image.new("L", (w * ss, h * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [v * ss for v in box], radius=radius * ss, fill=255)
    img = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    return img


def _mic_glyph(pen: _Pen, cx, cy, color, k=1.0, w=1.8):
    """Line-art microphone: capsule body, U holder, stem, base."""
    cy = cy + 1.3 * k          # optical centring inside the circle
    top = cy - 10.2 * k
    bot = cy + 1.0 * k
    bw = 3.0 * k
    pen.rrect(cx - bw, top, cx + bw, bot, bw, outline=color, width=w)

    # holder: two short uprights joined by a bottom semicircle
    hr = 6.8 * k
    hy = cy - 1.4 * k
    pen.arc(cx - hr, hy - hr, cx + hr, hy + hr, 0, 180, color, w)
    pen.line([(cx - hr, cy - 3.4 * k), (cx - hr, hy)], color, w, caps=False)
    pen.line([(cx + hr, cy - 3.4 * k), (cx + hr, hy)], color, w, caps=False)

    stem = hy + hr
    pen.line([(cx, stem), (cx, stem + 2.2 * k)], color, w)
    pen.line([(cx - 3.4 * k, stem + 2.2 * k), (cx + 3.4 * k, stem + 2.2 * k)], color, w)


def _check_glyph(pen: _Pen, cx, cy, color, w=2.0):
    pen.line([(cx - 5.2, cy + 0.4), (cx - 1.6, cy + 4.0), (cx + 5.6, cy - 4.4)], color, w)


def _mic_off_slash(pen: _Pen, cx, cy, color, soft, w=1.8):
    pen.line([(cx - 5.8, cy - 5.8), (cx + 5.8, cy + 5.8)], soft, w + 1.5)
    pen.line([(cx - 5.8, cy - 5.8), (cx + 5.8, cy + 5.8)], color, w)


# --------------------------------------------------------------------------
# states
# --------------------------------------------------------------------------

def _state_style(state, hover):
    """(circle fill, glyph colour, accent) for a state."""
    T = TOKENS
    if state == "recording":
        return T["record"], (255, 255, 255), T["record"]
    if state == "processing":
        return T["busy_soft"], T["busy"], T["busy"]
    if state == "typing":
        return T["ok_soft"], T["ok"], T["ok"]
    if state == "error":
        return T["warn_soft"], T["warn"], T["warn"]
    soft_hover = hover in ("mic", "all")
    fill = T["soft_hover"] if soft_hover else T["soft"]
    ink = T["ink_hover"] if soft_hover else T["ink"]
    return fill, ink, T["muted"]


_BASE_CACHE = {}


def _base_layer(hover, ss):
    """Capsule, shadow and the two dot clusters — everything that never moves.

    Building this costs a couple of gaussian blurs, so it is cached per hover
    state and reused as the canvas for every animation frame.
    """
    key = (hover, ss)
    cached = _BASE_CACHE.get(key)
    if cached is not None:
        return cached

    T = TOKENS
    size = (WIN_W, WIN_H)
    img = Image.new("RGBA", (WIN_W * ss, WIN_H * ss), (0, 0, 0, 0))

    px0, py0 = PAD, PAD - 1.5
    px1, py1 = PAD + W, PAD - 1.5 + H
    box = (px0, py0, px1, py1)

    img = Image.alpha_composite(img, _drop_shadow(size, box, RADIUS, ss))
    img = Image.alpha_composite(img, _surface(size, box, RADIUS, ss))

    pen = _Pen(img, ss)
    pen.capsule(px0, py0, px1, py1, outline=T["hairline"], width=1.0)
    # inner top highlight — a hint of "lens" without a visible line
    pen.line([(px0 + RADIUS, py0 + 1.1), (px1 - RADIUS, py0 + 1.1)],
             (255, 255, 255, 210), 1.0, caps=False)

    grip_col = T["muted_hover"] if hover in ("grip", "all") else T["muted"]
    gx = px0 + GRIP_CX
    for dx in (-2.2, 2.2):
        for dy in (-4.4, 0.0, 4.4):
            pen.dot(gx + dx, py0 + H / 2.0 + dy, 1.1, grip_col)

    menu_col = T["muted_hover"] if hover in ("menu", "all") else T["muted"]
    mx = px0 + MENU_CX
    for i in (-1, 0, 1):
        pen.dot(mx + i * 5.2, py0 + H / 2.0, 1.45, menu_col)

    _BASE_CACHE[key] = img
    return img


def render(state="idle", level=0.0, t=0.0, hover=None, scale=1, ss=SS) -> Image.Image:
    """Render the pill.  Returns an RGBA image of WIN_W*scale x WIN_H*scale."""
    ss = max(ss, scale)          # never upsample a low-res master
    T = TOKENS
    img = _base_layer(hover, ss).copy()
    pen = _Pen(img, ss)
    px0, py0 = PAD, PAD - 1.5
    cx_mic, cy_mic = px0 + MIC_CX, py0 + MIC_CY
    fill, glyph, _accent = _state_style(state, hover)

    # --- mic core ------------------------------------------------------------
    k = 1.0
    if state == "recording":
        lv = max(0.0, min(1.0, level))
        k = 1.0 + 0.05 * lv
        # very soft bloom so the disc feels alive without a second border
        r_out = MIC_R + 3.4
        a = int(10 + 26 * lv)
        pen.d.ellipse(pen._b(cx_mic - r_out, cy_mic - r_out, cx_mic + r_out, cy_mic + r_out),
                      outline=T["record"] + (a,), width=int(round(4.0 * ss)))

    r = MIC_R * k
    pen.d.ellipse(pen._b(cx_mic - r, cy_mic - r, cx_mic + r, cy_mic + r), fill=fill)

    if state == "processing":
        start = (t * 260.0) % 360.0
        pen.arc(cx_mic - (r - 1.2), cy_mic - (r - 1.2), cx_mic + (r - 1.2), cy_mic + (r - 1.2),
                start, start + 250, T["busy"], 2.2)
        _mic_glyph(pen, cx_mic, cy_mic, (126, 128, 194, 210), 0.84, 1.55)
    elif state == "typing":
        _check_glyph(pen, cx_mic, cy_mic, glyph, 2.0)
    elif state == "error":
        _mic_glyph(pen, cx_mic, cy_mic, glyph, 1.0, 1.75)
        _mic_off_slash(pen, cx_mic, cy_mic, glyph, T["warn_soft"], 1.7)
    elif state == "notice":
        _mic_glyph(pen, cx_mic, cy_mic, T["ink"], 1.0, 1.75)
        bx, by = cx_mic + r - 2.4, cy_mic - r + 2.4
        pen.dot(bx, by, 3.9, T["surface_top"] + (255,))
        pen.dot(bx, by, 2.8, T["notice"])
    else:
        _mic_glyph(pen, cx_mic, cy_mic, glyph, 0.88 if state == "recording" else 1.12, 1.75)

    if scale != 1 or ss != 1:
        return img.resize((WIN_W * scale, WIN_H * scale), Image.LANCZOS)
    return img


def state_color(state) -> tuple:
    return _state_style(state, None)[2]


# --------------------------------------------------------------------------
# CLI preview
# --------------------------------------------------------------------------

def _demo(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    states = [("idle", 0.0), ("recording", 0.35), ("processing", 0.0),
              ("typing", 0.0), ("notice", 0.0), ("error", 0.0)]
    for name, lvl in states:
        for scale in (1, 4):
            img = render(name, level=lvl, t=0.6, scale=scale)
            img.save(os.path.join(out_dir, f"pill-{name}@{scale}x.png"))
    print("saved to", out_dir)


if __name__ == "__main__":
    _demo(sys.argv[1] if len(sys.argv) > 1 else "out")
