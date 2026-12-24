# -*- coding: utf-8 -*-
"""Sigi's pen: hand-drawn marks over the real screen, and her own small cursor.

Every mark is one click-through layered window, exactly as large as the mark. A stroke is rendered once into a
list of its pixels sorted by the moment the pen reaches them, so animating it only copies the newly inked pixels.
Coordinates are physical pixels of the virtual screen (monitors left of / above the main one are negative).
"""

import atexit
import math
import os
import random
import re
import threading
import time
import unicodedata
from collections import OrderedDict, deque

import numpy as np

from sigi.core import CAN_HIDE, HERE, OS, log

INK = (255, 82, 44)                 # one warm ink; the white halo carries it on dark screens
TEXT = (28, 28, 34)
DRAW, STAGGER, FADE_IN, FADE_OUT = 0.35, 0.16, 0.17, 0.18          # seconds
HOLD = 45.0                         # marks leave by themselves (sooner when he clicks, scrolls or goes on: Screen.watch)
GLIDE, CLICK, CURSOR_REST = 0.12, 0.34, 12.0
HALO = 5.5                          # reach of the halo outside the ink, at scale 1
MAX_MARKS = 12
KINDS = ("circle", "arrow", "underline", "box", "note")
_BIDI_MARKS = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


# ---------------------------------------------------------------- Hebrew text (PIL's basic layout has no bidi)
_MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")
_LTR = re.compile(r"[0-9A-Za-z\u00c0-\u024f]+(?:[ .,:/\\@#&'’+*=_%\-–]*[0-9A-Za-z\u00c0-\u024f]+)*[%+°]?")


def visual(text):
    """Logical Hebrew line -> the left-to-right glyph order that a layout engine without bidi has to be given."""
    text = _BIDI_MARKS.sub("", unicodedata.normalize("NFC", str(text)))
    text = "".join(c for c in text if not unicodedata.combining(c))                     # niqqud cannot be stacked here
    if not any(unicodedata.bidirectional(c) in ("R", "AL") for c in text):
        return text
    out, at = [], 0
    for m in _LTR.finditer(text):
        out += [text[at:m.start()].translate(_MIRROR)[::-1], m.group()]
        at = m.end()
    out.append(text[at:].translate(_MIRROR)[::-1])
    return "".join(reversed(out))


_fonts = {}


def _font(px):
    if px not in _fonts:
        from PIL import ImageFont
        try:
            _fonts[px] = ImageFont.truetype(str(HERE / "assets" / "overlay_font.ttf"), px,
                                            layout_engine=ImageFont.Layout.BASIC)
        except OSError:
            log.warning("overlay font is missing")
            _fonts[px] = ImageFont.load_default(px)
    return _fonts[px]


def _wrap(text, font, width, lines=3):
    out = [""]
    for word in text.split():
        while font.getlength(word) > width and len(word) > 1:                           # one endless word (a path, a url)
            n = next((k for k in range(len(word) - 1, 1, -1) if font.getlength(word[:k]) <= width), 1)
            out.append(word[:n]) if out[-1] else out.__setitem__(-1, word[:n])
            word = word[n:]
        both = (out[-1] + " " + word).strip()
        if font.getlength(both) <= width:
            out[-1] = both
        else:
            out.append(word)
    if len(out) > lines:
        out = out[:lines]
        while out[-1] and font.getlength(out[-1] + "…") > width:
            out[-1] = out[-1][:-1]
        out[-1] = out[-1].rstrip() + "…"
    return out


# ---------------------------------------------------------------- the pen: paths
def _resample(pts, step):
    pts = np.asarray(pts, float)
    d = np.r_[0, np.cumsum(np.hypot(*np.diff(pts, axis=0).T))]
    n = max(8, int(d[-1] / step) + 1)
    at = np.linspace(0, d[-1], n)
    return np.c_[np.interp(at, d, pts[:, 0]), np.interp(at, d, pts[:, 1])], at


def _wobble(pts, at, s, rnd, amount=0.8):
    """A steady hand is never perfectly steady: slow drift across the direction of travel."""
    t = np.gradient(pts, axis=0)
    t /= np.maximum(np.hypot(t[:, 0], t[:, 1]), 1e-6)[:, None]
    off = sum(a * np.sin(at / (wave * s) * 2 * math.pi + rnd.uniform(0, 6.28))
              for a, wave in ((0.55, rnd.uniform(150, 210)), (0.3, rnd.uniform(70, 95)), (0.15, rnd.uniform(33, 44))))
    return pts + np.c_[-t[:, 1], t[:, 0]] * (off * amount * s)[:, None]


def _pressure(at, s, rnd, width, head=0.3, tail=0.12, inn=26, out=46):
    """Radius along the stroke: lands quickly, presses, lifts off into a thin tail."""
    total = at[-1]
    a = np.clip(at / max(1e-6, min(inn * s, total * 0.25)), 0, 1)
    b = np.clip((total - at) / max(1e-6, min(out * s, total * 0.4)), 0, 1)
    ramp = (head + (1 - head) * np.sin(a * math.pi / 2)) * (tail + (1 - tail) * np.sin(b * math.pi / 2))
    swell = 1 + 0.13 * np.sin(at / max(total, 1) * 2 * math.pi * rnd.uniform(1.1, 1.6) + rnd.uniform(0, 6.28))
    return width / 2 * s * ramp * swell


def _pen(w, h, s):
    """Slightly bolder for big targets."""
    return 3.9 + 1.5 * min(1.0, max(w, h) / (700 * s))


def _keep_in(pts, area, s):
    m = 4.5 * s
    kept = np.c_[np.clip(pts[:, 0], area[0] + m, area[2] - m), np.clip(pts[:, 1], area[1] + m, area[3] - m)]
    if len(pts) < 40 or np.abs(kept - pts).max() < 0.5:
        return kept
    padded = np.pad(kept, ((7, 7), (0, 0)), mode="edge")                                 # turn softly along the edge
    return np.c_[np.convolve(padded[:, 0], np.full(15, 1 / 15), "valid"), np.convolve(padded[:, 1], np.full(15, 1 / 15), "valid")]


def _circle(x, y, w, h, s, area, rnd):
    pen = _pen(w, h, s)
    clear = pen / 2 * 1.15 * s + 2.5 * s                                                # ink never touches the target
    hw, hh = max(w / 2, 9 * s), max(h / 2, 9 * s)
    ratio = max(hw / hh, hh / hw)
    n = 2.1 + 0.34 * min(ratio - 1, 6)                                                  # long fields get a squarer loop
    pad = 5 * s
    while ((hw + clear) / (hw + pad)) ** n + ((hh + clear) / (hh + pad)) ** n > 1:
        pad += s
    a, b = hw + pad, hh + pad
    start, sweep = math.radians(-58), math.radians(-(360 + 30))                          # from upper right, leftwards
    k = np.linspace(0, 1, 900)
    th = start + sweep * k
    c, d = np.cos(th), np.sin(th)
    # Both ends sit outside the loop, so they cross like a real pen circle
    loose = s * min(1.0, 0.35 + min(a, b) / (110 * s))
    lift = 6 * loose * np.clip(1 - k / 0.13, 0, 1) ** 1.5 + 10 * loose * np.clip((k - 0.87) / 0.13, 0, 1) ** 1.4
    px = np.sign(c) * np.abs(c) ** (2 / n) * (a + lift)
    py = np.sign(d) * np.abs(d) ** (2 / n) * (b + lift)
    pts, at = _resample(np.c_[x + w / 2 + px, y + h / 2 + py], 1.5 * s)
    pts = _keep_in(_wobble(pts, at, s, rnd), area, s)
    return [(pts, _pressure(at, s, rnd, pen), 0.0, 1.0)]


def _box(x, y, w, h, s, area, rnd):
    pen = _pen(w, h, s)
    g = 6.5 * s
    l, t, r, b = x - g, y - g, x + w + g, y + h + g
    q = min(9 * s, (r - l) / 3, (b - t) / 3)
    bow = [rnd.uniform(0.3, 1.0) * s for _ in range(4)]
    path = []

    def side(x0, y0, x1, y1, nx, ny, amount):
        k = np.linspace(0, 1, 40)[:, None]
        path.append(np.array([[x0, y0]]) + k * [[x1 - x0, y1 - y0]] + np.sin(k * math.pi) * [[nx * amount, ny * amount]])

    def corner(cx, cy, a0):
        k = np.radians(np.linspace(a0, a0 - 90, 14))
        path.append(np.c_[cx + q * np.cos(k), cy + q * np.sin(k)])

    side(r + 6 * s, t - 0.8 * s, l + q, t, 0, -1, bow[0])                               # right to left, like Hebrew
    corner(l + q, t + q, 270)
    side(l, t + q, l, b - q, -1, 0, bow[1])
    corner(l + q, b - q, 180)
    side(l + q, b, r - q, b, 0, 1, bow[2])
    corner(r - q, b - q, 90)
    side(r, b - q, r + 0.8 * s, t - 9 * s, 1, 0, bow[3])
    pts, at = _resample(np.vstack(path), 1.5 * s)
    pts = _keep_in(_wobble(pts, at, s, rnd, 0.6), area, s)
    return [(pts, _pressure(at, s, rnd, pen), 0.0, 1.0)]


def _underline(x, y, w, h, s, area, rnd):
    k = np.linspace(0, 1, 200)
    y0 = y + h + 6.5 * s
    xs = x + w + 5 * s - k * (w + 10 * s)
    sag = min(3.0 * s, w * 0.02) * np.sin(k * math.pi)
    pts, at = _resample(np.c_[xs, y0 + sag + 1.2 * s * (1 - k)], 1.5 * s)
    pts = _keep_in(_wobble(pts, at, s, rnd, 0.7), area, s)
    return [(pts, _pressure(at, s, rnd, _pen(w, h, s) + 0.5, tail=0.1, out=70), 0.0, 1.0)]


def _arrow_curve(x, y, angle, length, bend, s):
    """Points from tail to tip. angle: where the tail lies, seen from the target."""
    ux, uy = math.cos(angle), math.sin(angle)
    tip, tail = np.array([x + ux * 9 * s, y + uy * 9 * s]), np.array([x + ux * length, y + uy * length])
    side = np.array([-uy, ux]) * bend * length
    c1, c2 = tail + (tip - tail) * 0.35 + side, tail + (tip - tail) * 0.78 + side * 0.72
    k = np.linspace(0, 1, 160)[:, None]
    return tail * (1 - k) ** 3 + 3 * c1 * k * (1 - k) ** 2 + 3 * c2 * k * k * (1 - k) + tip * k ** 3


def _arrow(x, y, angle, length, bend, s, area, rnd):
    pts, at = _resample(_arrow_curve(x, y, angle, length, bend, s), 1.5 * s)
    calm = np.clip((at[-1] - at) / (30 * s), 0, 1)[:, None]                              # the tip itself must be exact
    pts = pts * (1 - calm) + _wobble(pts, at, s, rnd) * calm
    tip = pts[-1]
    back = pts[max(0, len(pts) - 1 - int(16 / 1.5))] - tip
    a = math.atan2(back[1], back[0])
    size = min(21 * s, length * 0.3)
    barbs = [tip + size * f * np.array([math.cos(a + d), math.sin(a + d)]) for d, f in ((0.62, 1.0), (-0.58, 0.93))]
    k = np.linspace(0, 1, 30)[:, None]
    legs = []
    for i, p in enumerate(barbs):
        mid = (p + tip) / 2 + (tip - pts[-12]) / 12 * s * 0.6 + (tip + back - p) * 0.05
        leg = p * (1 - k) ** 2 + 2 * mid * k * (1 - k) + tip * k * k
        legs.append(leg if i == 0 else leg[::-1])
    head, h_at = _resample(np.vstack(legs), 1.2 * s)
    r = 4.4 / 2 * s * (0.35 + 0.65 * np.sin(np.clip(np.minimum(h_at, h_at[-1] - h_at) / (size * 0.75), 0, 1) * math.pi / 2))
    shaft = _pressure(at, s, rnd, 4.4, head=0.16, tail=0.85, inn=80, out=12)
    return [(_keep_in(pts, area, s), shaft, 0.0, 0.66), (_keep_in(head, area, s), r, 0.72, 1.0)]


# ---------------------------------------------------------------- the pen: pixels
def _simplify(cols, tol):
    """Drops points a straight tapered segment already covers (keeps large loops cheap)."""
    keep, i, n = [0], 0, len(cols)
    while i < n - 1:
        j, best = i + 2, i + 1
        while j < n and j - i <= 48:
            k = np.linspace(0, 1, j - i + 1)[:, None]
            if np.abs(cols[i] * (1 - k) + cols[j] * k - cols[i:j + 1]).max() > tol:
                break
            best = j
            j += 1 if j - i < 6 else 4
        keep.append(best)
        i = best
    return cols[keep]


class Ink:
    """A rendered stroke: flat pixel indexes in pen order, their premultiplied BGRA values and pen times."""

    def __init__(self, strokes, s, area):
        reach = HALO * s
        every = np.vstack([np.c_[p, r] for p, r, _, _ in strokes])
        pad = every[:, 2].max() + reach + 2
        self.x, self.y = (int(max(math.floor(every[:, i].min() - pad), area[i])) for i in (0, 1))
        self.w = max(1, int(min(math.ceil(every[:, 0].max() + pad), area[2])) - self.x)
        self.h = max(1, int(min(math.ceil(every[:, 1].max() + pad), area[3])) - self.y)
        dist = np.full((self.h, self.w), 1e6, np.float32)
        when = np.zeros((self.h, self.w), np.float32)
        for pts, rad, t0, t1 in strokes:
            run = np.r_[0, np.cumsum(np.hypot(*np.diff(pts, axis=0).T))]
            speed = (t1 - t0) / max(run[-1], 1e-6)
            seg = _simplify(np.c_[pts - (self.x, self.y), rad, run], 0.09)
            for (ax, ay, ar, a0), (bx, by, br, b0) in zip(seg[:-1].tolist(), seg[1:].tolist()):
                m = max(ar, br) + reach
                x0, x1 = max(0, int(min(ax, bx) - m)), min(self.w, int(max(ax, bx) + m) + 2)
                y0, y1 = max(0, int(min(ay, by) - m)), min(self.h, int(max(ay, by) + m) + 2)
                if x1 <= x0 or y1 <= y0:
                    continue
                gx = np.arange(x0, x1, dtype=np.float32) + 0.5 - ax                      # pixel centres
                gy = (np.arange(y0, y1, dtype=np.float32) + 0.5 - ay)[:, None]
                dx, dy = bx - ax, by - ay
                u = np.clip((gx * dx + gy * dy) / max(dx * dx + dy * dy, 1e-9), 0, 1)
                off = np.sqrt((gx - u * dx) ** 2 + (gy - u * dy) ** 2)
                new = off - (ar + u * (br - ar))
                # the pen is a round nib, so the growing end is round as well
                t = t0 + speed * (a0 + u * (b0 - a0) - np.sqrt(np.maximum(m * m - off * off, 0)))
                old, seen = dist[y0:y1, x0:x1], when[y0:y1, x0:x1]
                both = (old < 0.4) & (new < 0.4)
                np.copyto(seen, np.where(both, np.minimum(seen, t), t), where=(new < old) | both)
                np.minimum(old, new, out=old)
        idx = np.flatnonzero(dist < reach)
        d = dist.ravel()[idx]
        t = np.clip(when.ravel()[idx], 0, 1)
        order = np.argsort(t, kind="stable")
        self.idx, self.t, d = idx[order], t[order], d[order]
        ink = np.clip(0.5 - d, 0, 1)
        rim = np.clip((1.9 * s - d) / (1.3 * s), 0, 1) * 0.8
        glow = 0.42 * np.clip(1 - d / reach, 0, 1) ** 2
        white = np.maximum(rim, glow) * (1 - ink)
        px = np.empty((len(d), 4), np.float32)
        for i, c in enumerate(reversed(INK)):
            px[:, i] = c * ink + 255 * white
        px[:, 3] = 255 * (ink + white)
        self.bgra = (np.minimum(px, 255) + 0.5).astype(np.uint8)
        self.words = self.bgra.view("<u4").ravel()
        self.soft = 1.6 * s * max((t1 - t0) / max(float(np.hypot(*np.diff(p, axis=0).T).sum()), 1) for p, _, t0, t1 in strokes)
        self.ink_alpha = ink

    def reveal(self, buf, before, now):
        """Paints what the pen covered between two moments (0..1) into the flat uint32 buffer; returns the dirty rect."""
        full = len(self.t) if now >= 1 else int(np.searchsorted(self.t, now - self.soft))
        a = 0 if before <= 0 else int(np.searchsorted(self.t, before - self.soft))
        c = max(full, int(np.searchsorted(self.t, now)))
        if c <= a:
            return None
        buf[self.idx[a:full]] = self.words[a:full]
        if c > full:
            k = np.clip((now - self.t[full:c]) / self.soft, 0, 1)[:, None]
            buf[self.idx[full:c]] = (self.bgra[full:c] * k).astype(np.uint8).view("<u4").ravel()
        ys, xs = np.divmod(self.idx[a:c], self.w)
        return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


class Label:
    """The note: a small glass-white card with a soft shadow."""

    def __init__(self, text, s):
        from PIL import Image, ImageChops, ImageDraw, ImageFilter
        font = _font(max(9, round(16.5 * s)))
        lines = _wrap(text, font, 270 * s)
        wide = [font.getlength(visual(line)) for line in lines]
        step, px, py = round(22 * s), round(13 * s), round(7.5 * s)
        self.edge = e = round(13 * s)                                                   # room for the shadow
        self.cw, self.ch = math.ceil(max(wide)) + 2 * px, step * len(lines) + 2 * py
        self.w, self.h = self.cw + 2 * e, self.ch + 2 * e
        self.x = self.y = 0
        z = 4                                                                           # supersampled corners

        def card(grow, dy=0):
            m = Image.new("L", (self.w * z, self.h * z), 0)
            g = grow * z
            ImageDraw.Draw(m).rounded_rectangle((e * z - g, (e + dy) * z - g, (e + self.cw) * z - 1 + g, (e + self.ch + dy) * z - 1 + g),
                                                radius=12 * s * z + g, fill=255)
            return m.resize((self.w, self.h), Image.Resampling.BOX)

        face = card(0)
        shadow = card(0, 3 * s).filter(ImageFilter.GaussianBlur(4.2 * s)).point(lambda v: v * 0.30)
        image = Image.new("RGBA", (self.w, self.h), (12, 14, 24, 0))
        image.putalpha(shadow)
        line = Image.new("RGBA", image.size, (20, 24, 40, 0))
        line.putalpha(ImageChops.subtract(card(max(0.75, 0.8 * s)), face).point(lambda v: v * 0.20))
        image.alpha_composite(line)
        glass = np.empty((self.h, self.w, 4), np.uint8)
        fall = np.clip((np.arange(self.h) - e) / self.ch, 0, 1)[:, None]                  # light from above
        for i, (top, low) in enumerate(((255, 249), (255, 250), (255, 252))):
            glass[..., i] = top + (low - top) * fall
        glass[..., 3] = np.asarray(face) * 0.955
        image.alpha_composite(Image.fromarray(glass, "RGBA"))
        draw = ImageDraw.Draw(image)
        ascent, descent = font.getmetrics()
        for i, line in enumerate(lines):
            x = self.w - e - px - wide[i] if len(lines) > 1 else (self.w - wide[i]) / 2
            draw.text((x, e + py + i * step + (step - ascent - descent) / 2), visual(line), font=font, fill=TEXT)
        self.image = image
        self.words = _premultiplied(image)

    def place(self, x, y):
        self.x, self.y = round(x) - self.edge, round(y) - self.edge


def _premultiplied(image):
    """RGBA picture -> flat uint32 BGRA with premultiplied alpha, the format UpdateLayeredWindow wants."""
    a = np.asarray(image, dtype=np.uint16)
    alpha = a[..., 3:4]
    out = np.empty(a.shape, np.uint8)
    out[..., :3] = (a[..., 2::-1] * alpha + 127) // 255
    out[..., 3] = a[..., 3]
    return out.view("<u4").ravel().copy()


# ---------------------------------------------------------------- composition: what goes where
def _clean(mark):
    """One mark from the model -> numbers that can be trusted, or None."""
    try:
        kind = str(mark.get("kind", "")).lower()
        x, y, w, h = (float(mark.get(k) or 0) for k in "xywh")
    except (AttributeError, TypeError, ValueError):
        return None
    if kind not in KINDS or not all(map(math.isfinite, (x, y, w, h))) or max(map(abs, (x, y, w, h))) > 1e6:
        return None
    if w < 0:
        x, w = x + w, -w
    if h < 0:
        y, h = y + h, -h
    if kind in ("arrow", "note"):
        w = h = 0.0
    text = " ".join(str(mark.get("text") or "").split())[:160]
    return None if kind == "note" and not text else {"kind": kind, "x": x, "y": y, "w": w, "h": h, "text": text}


def _overlap(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _bounds(strokes, s):
    p = np.vstack([q for q, _, _, _ in strokes])
    m = 5 * s
    return p[:, 0].min() - m, p[:, 1].min() - m, p[:, 0].max() + m, p[:, 1].max() + m


def _spot(label, near, avoid, area, s, prefer=None):
    """Best free place for a label around a rectangle, inside the monitor."""
    l, t, r, b = near
    w, h, g, m = label.cw, label.ch, 7 * s, 8 * s
    cx, cy = (l + r) / 2 - w / 2, (t + b) / 2 - h / 2
    places = [(cx, b + g), (cx, t - g - h), (r + g, cy), (l - g - w, cy), (r - w, b + g), (l, b + g), (r - w, t - g - h),
              (l, t - g - h), (r + g, t), (l - g - w, t), (r + g, b - h), (l - g - w, b - h), (r + g, b + g), (l - g - w, b + g),
              (r + g, t - g - h), (l - g - w, t - g - h), (r - w - 2 * g, b - h - 2 * g), (l + 2 * g, t + 2 * g)]
    best = None
    for i, (x, y) in enumerate(places):
        px, py = min(max(x, area[0] + m), area[2] - m - w), min(max(y, area[1] + m), area[3] - m - h)
        px, py = max(px, area[0]), max(py, area[1])
        box = (px - 2 * s, py - 2 * s, px + w + 2 * s, py + h + 2 * s)
        cost = i * 0.02 + sum(weight * _overlap(box, other) for weight, other in avoid) / (w * h)
        cost += math.hypot(px - x, py - y) / (400 * s)
        if prefer is not None:
            cost += 0.25 * (1 - math.cos(math.atan2(y + h / 2 - (t + b) / 2, x + w / 2 - (l + r) / 2) - prefer))
        if best is None or cost < best[0]:
            best = (cost, px, py)
    return best


def compose(marks, monitors):
    """marks + [(left, top, right, bottom, scale)] -> [(piece, start, duration)] in seconds. Pure; used by both renderers."""
    todo = []
    for mark in list(marks or [])[:MAX_MARKS]:
        m = _clean(mark)
        if m is None:
            continue
        cx, cy = m["x"] + m["w"] / 2, m["y"] + m["h"] / 2

        def away(a):
            return math.hypot(max(a[0] - cx, 0, cx - a[2]), max(a[1] - cy, 0, cy - a[3]))
        home = min(monitors, key=away)
        if away(home) > 24 * home[4]:                                                   # a mark on the wrong thing misleads
            log.info("overlay: mark outside every monitor")
            continue
        m["area"], m["s"] = home[:4], home[4]
        todo.append(m)
    targets = [(6.0, (m["x"], m["y"], m["x"] + m["w"], m["y"] + m["h"])) for m in todo if m["w"] and m["h"]]
    points = [(6.0, (m["x"] - 12 * m["s"], m["y"] - 12 * m["s"], m["x"] + 12 * m["s"], m["y"] + 12 * m["s"]))
              for m in todo if not (m["w"] and m["h"])]
    taken, plan = [], []
    for i, m in enumerate(todo):                                                         # shapes first: labels go around all of them
        x, y, w, h, s, area = m["x"], m["y"], m["w"], m["h"], m["s"], m["area"]
        rnd = m["rnd"] = random.Random(f"{m['kind']}{x:.0f},{y:.0f},{w:.0f},{h:.0f}")      # the same mark is drawn the same way
        if m["kind"] in ("circle", "box", "underline"):
            m["strokes"] = {"circle": _circle, "box": _box, "underline": _underline}[m["kind"]](x, y, w, h, s, area, rnd)
            m["near"] = _bounds(m["strokes"], s)
            taken.append((2.0, m["near"]))
    for m in todo:
        if m["kind"] != "arrow":
            continue
        x, y, s, area = m["x"], m["y"], m["s"], m["area"]
        label = Label(m["text"], s) if m["text"] else None
        others = [z for z in targets + points + taken if not (z[1][0] <= x <= z[1][2] and z[1][1] <= y <= z[1][3])]
        best = None
        for length in (118 * s, 84 * s, 58 * s):
            for i, deg in enumerate((52, 128, -52, -128, 20, 160, -20, -160, 90, -90)):
                a = math.radians(deg)
                bend = 0.2 if math.cos(a) * math.sin(a) >= 0 else -0.2                  # bows like a wrist turns
                p = _arrow_curve(x, y, a, length, bend, s)
                near = (p[:, 0].min() - 5 * s, p[:, 1].min() - 5 * s, p[:, 0].max() + 5 * s, p[:, 1].max() + 5 * s)
                out = sum(max(0, v) for v in (area[0] - near[0], area[1] - near[1], near[2] - area[2], near[3] - area[3]))
                cost = out / (4 * s) + i * 0.03 + (118 * s - length) / (60 * s) + sum(
                    c * _overlap(near, z) / (3000 * s * s) for c, z in others)
                spot = None
                if label:
                    tx, ty = p[0]
                    end = (tx - 4 * s, ty - 4 * s, tx + 4 * s, ty + 4 * s)
                    spot = _spot(label, end, [(3.0, near)] + others, area, s, a)
                    cost += spot[0]
                if best is None or cost < best[0]:
                    best = (cost, a, length, bend, near, spot)
        _, a, length, bend, near, spot = best
        m["strokes"] = _arrow(x, y, a, length, bend, s, area, m["rnd"])
        taken.append((2.0, near))
        if label:
            label.place(*spot[1:])
            m["label"] = label
            taken.append((6.0, (spot[1], spot[2], spot[1] + label.cw, spot[2] + label.ch)))
    for m in todo:
        if not m["text"] or "label" in m:
            continue
        s = m["s"]
        label = m["label"] = Label(m["text"], s)
        near = m.get("near") or (m["x"] - 9 * s, m["y"] - 9 * s, m["x"] + 9 * s, m["y"] + 9 * s)
        _, x, y = _spot(label, near, targets + points + taken, m["area"], s)
        label.place(x, y)
        taken.append((6.0, (x, y, x + label.cw, y + label.ch)))
    start = 0.0
    for m in todo:
        if "strokes" in m:
            plan.append((Ink(m["strokes"], m["s"], m["area"]), start, DRAW))
        if "label" in m:
            plan.append((m["label"], start + (DRAW * 0.62 if "strokes" in m else 0), FADE_IN))
        start += STAGGER
    return plan


def _pen_ease(k):
    """Starts promptly, slows into the end."""
    k = min(max(k, 0.0), 1.0)
    return 0.35 * k + 0.65 * (1 - (1 - k) ** 2) * (0.6 + 0.4 * k) if k < 1 else 1.0


def _soft(k):
    k = min(max(k, 0.0), 1.0)
    return 1 - (1 - k) ** 3


def render_marks(marks, size, progress=1.0, scale=1.0, monitors=None):
    """The marks as a transparent RGBA picture, at any moment (0..1) of their appearing."""
    from PIL import Image
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    plan = compose(marks, monitors or [(0, 0, size[0], size[1], scale)])
    now = max([a + d for _, a, d in plan] or [0]) * min(max(progress, 0), 1)
    for piece, start, dur in plan:
        k = (now - start) / dur if progress < 1 else 1.0
        if k <= 0:
            continue
        if isinstance(piece, Ink):
            buf = np.zeros(piece.w * piece.h, "<u4")
            piece.reveal(buf, 0, _pen_ease(k))
            image, y = Image.frombuffer("RGBA", (piece.w, piece.h), buf.tobytes(), "raw", "BGRa", 0, 1), piece.y
        else:
            image, y = piece.image.copy(), piece.y + round(5 * (1 - _soft(k)))
            image.putalpha(image.getchannel("A").point(lambda v, a=_soft(k): v * a))
        layer = Image.new("RGBA", size, (0, 0, 0, 0))
        layer.paste(image, (piece.x, y))
        out.alpha_composite(layer)
    return out


# ---------------------------------------------------------------- the cursor: a petal of the same ink
CURSOR_PAD = 9                      # the tip sits this far (at scale 1) from the picture's top-left corner


def _drop_mask(px, tip, unit, grow=0.0):
    """A soft petal of ink leaning up-left, its point exactly on the spot."""
    from PIL import Image, ImageDraw, ImageFilter
    z = 6
    k = np.linspace(0, 1, 40)[:, None]

    def curve(*p):
        p = [np.array(q, float) for q in p]
        return p[0] * (1 - k) ** 3 + 3 * p[1] * k * (1 - k) ** 2 + 3 * p[2] * k * k * (1 - k) + p[3] * k ** 3
    shape = np.vstack([curve((1.2, 1.2), (7.4, 2.0), (14.6, 4.2), (19.4, 6.9)), curve((19.4, 6.9), (22.6, 8.7), (22.0, 12.0), (18.4, 13.4)),
                       curve((18.4, 13.4), (15.6, 14.6), (14.2, 16.2), (13.2, 18.9)), curve((13.2, 18.9), (11.9, 22.5), (8.6, 22.8), (6.8, 19.6)),
                       curve((6.8, 19.6), (4.0, 14.6), (1.9, 7.4), (1.2, 1.2))])
    pts = [(float(tip + p[0] * unit) * z, float(tip + p[1] * unit) * z) for p in shape]
    mask = Image.new("L", (px * z, px * z), 0)
    draw = ImageDraw.Draw(mask)
    draw.polygon(pts, fill=255)
    r = (1.1 * unit + grow) * z                                                         # a round nib softens the point
    for a, b in zip(pts, pts[1:] + pts[:1]):
        draw.line((a, b), fill=255, width=max(1, round(2 * r)))
        draw.ellipse((a[0] - r, a[1] - r, a[0] + r, a[1] + r), fill=255)
    return mask.resize((px, px), Image.Resampling.BOX), ImageFilter


def render_cursor(scale=1.0):
    """Sigi's pointer. The hot spot is at (CURSOR_PAD * scale, CURSOR_PAD * scale)."""
    from PIL import Image
    s, unit = scale, scale * 1.08
    px, tip = math.ceil(46 * s), CURSOR_PAD * s
    white, filters = _drop_mask(px, tip, unit, 1.9 * s)
    body, _ = _drop_mask(px, tip, unit)
    out = Image.new("RGBA", (px, px), (16, 14, 26, 0))
    shadow = Image.new("L", (px, px), 0)
    shadow.paste(white, (round(0.6 * s), round(2.2 * s)))
    out.putalpha(shadow.filter(filters.GaussianBlur(2.6 * s)).point(lambda v: v * 0.38))
    layer = Image.new("RGBA", (px, px), (255, 255, 255, 0))
    layer.putalpha(white)
    out.alpha_composite(layer)
    yy, xx = np.mgrid[0:px, 0:px].astype(np.float32)
    light = np.clip(((xx + yy) / 2 - tip) / (21 * unit), 0, 1)[..., None]                 # lit from the tip, deeper in the belly
    colour = np.array((255, 132, 74), np.float32) * (1 - light) + np.array((255, 72, 46), np.float32) * light
    ink = np.empty((px, px, 4), np.uint8)
    ink[..., :3] = colour
    ink[..., 3] = np.asarray(body)
    out.alpha_composite(Image.fromarray(ink, "RGBA"))
    return out


def _cursor_frames(scale, count=10):
    """Pictures of the pointer in one square window, hot spot in the middle: [rest, click 1..count]."""
    from PIL import Image
    reach = math.ceil(42 * scale)
    side, frames = 2 * reach, []
    yy, xx = np.mgrid[0:side, 0:side].astype(np.float32) + 0.5 - reach
    far = np.hypot(xx, yy)
    large = render_cursor(scale * 2)
    for i in range(count + 1):
        k = i / count
        image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        if 0 < k < 1:
            r, half = (5 + 21 * _soft(k)) * scale, (1.9 * (1 - k) + 0.35) * scale
            d = np.abs(far - r) - half
            ink = np.clip(0.5 - d, 0, 1)
            halo = np.clip(1.4 * scale + 0.5 - d, 0, 1) * 0.8 * (1 - ink)
            a = ink + halo
            ring = np.empty((side, side, 4), np.uint8)
            for c in range(3):
                ring[..., c] = (INK[c] * ink + 255 * halo) / np.maximum(a, 1e-3)
            ring[..., 3] = 255 * a * (1 - k) ** 0.8
            image.alpha_composite(Image.fromarray(ring, "RGBA"))
        squash = 1 - 0.17 * math.sin(math.pi * min(1, k * 1.5))                           # pressed, and up again
        pointer = render_cursor(scale) if squash > 0.999 else large.resize(
            (round(large.width * squash / 2),) * 2, Image.Resampling.BICUBIC)
        at = reach - round(CURSOR_PAD * scale * squash)
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        layer.paste(pointer, (at, at))
        image.alpha_composite(layer)
        frames.append(_premultiplied(image))
    return reach, frames


# ---------------------------------------------------------------- Windows
class _Api:
    """Private DLL instances with full 64-bit signatures (never touches ctypes.windll, which other modules share)."""

    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c, self.w = c, w
        P = c.c_void_p
        self.LRESULT = c.c_ssize_t
        self.WNDPROC = c.WINFUNCTYPE(c.c_ssize_t, P, c.c_uint, c.c_size_t, c.c_ssize_t)

        class WNDCLASSEXW(c.Structure):
            _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", self.WNDPROC), ("cbClsExtra", c.c_int),
                        ("cbWndExtra", c.c_int), ("hInstance", P), ("hIcon", P), ("hCursor", P), ("hbrBackground", P),
                        ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR), ("hIconSm", P)]

        class BLENDFUNCTION(c.Structure):
            _fields_ = [("BlendOp", c.c_ubyte), ("BlendFlags", c.c_ubyte), ("SourceConstantAlpha", c.c_ubyte), ("AlphaFormat", c.c_ubyte)]

        class UPDATELAYEREDWINDOWINFO(c.Structure):
            _fields_ = [("cbSize", w.DWORD), ("hdcDst", P), ("pptDst", c.POINTER(w.POINT)), ("psize", c.POINTER(w.SIZE)),
                        ("hdcSrc", P), ("pptSrc", c.POINTER(w.POINT)), ("crKey", w.DWORD), ("pblend", c.POINTER(BLENDFUNCTION)),
                        ("dwFlags", w.DWORD), ("prcDirty", c.POINTER(w.RECT))]

        class BITMAPINFOHEADER(c.Structure):
            _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG), ("biPlanes", w.WORD), ("biBitCount", w.WORD),
                        ("biCompression", w.DWORD), ("biSizeImage", w.DWORD), ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG),
                        ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD)]

        class MONITORINFO(c.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
        self.WNDCLASSEXW, self.BLENDFUNCTION, self.ULWINFO = WNDCLASSEXW, BLENDFUNCTION, UPDATELAYEREDWINDOWINFO
        self.BITMAPINFOHEADER, self.MONITORINFO = BITMAPINFOHEADER, MONITORINFO
        self.MONITORENUMPROC = c.WINFUNCTYPE(w.BOOL, P, P, c.POINTER(w.RECT), c.c_ssize_t)

        def bind(dll, table, optional=False):
            for name, (result, args) in table.items():
                f = getattr(dll, name, None) if optional else getattr(dll, name)
                if f is not None:
                    f.restype, f.argtypes = result, args
        B, U, I, D = w.BOOL, c.c_uint, c.c_int, w.DWORD
        self.user, self.gdi, self.kernel = (c.WinDLL(n, use_last_error=True) for n in ("user32", "gdi32", "kernel32"))
        bind(self.user, {
            "RegisterClassExW": (w.ATOM, [c.POINTER(WNDCLASSEXW)]), "UnregisterClassW": (B, [w.LPCWSTR, P]),
            "CreateWindowExW": (P, [D, w.LPCWSTR, w.LPCWSTR, D, I, I, I, I, P, P, P, P]), "DestroyWindow": (B, [P]),
            "DefWindowProcW": (c.c_ssize_t, [P, U, c.c_size_t, c.c_ssize_t]), "ShowWindow": (B, [P, I]),
            "SetWindowPos": (B, [P, P, I, I, I, I, U]), "IsWindowVisible": (B, [P]), "GetWindowRect": (B, [P, c.POINTER(w.RECT)]),
            "PeekMessageW": (B, [c.POINTER(w.MSG), P, U, U, U]), "TranslateMessage": (B, [c.POINTER(w.MSG)]),
            "DispatchMessageW": (c.c_ssize_t, [c.POINTER(w.MSG)]),
            "MsgWaitForMultipleObjectsEx": (D, [D, c.POINTER(P), D, D, D]),
            "UpdateLayeredWindowIndirect": (B, [P, c.POINTER(UPDATELAYEREDWINDOWINFO)]),
            "UpdateLayeredWindow": (B, [P, P, c.POINTER(w.POINT), c.POINTER(w.SIZE), P, c.POINTER(w.POINT), D, c.POINTER(BLENDFUNCTION), D]),
            "EnumDisplayMonitors": (B, [P, c.POINTER(w.RECT), self.MONITORENUMPROC, c.c_ssize_t]),
            "GetMonitorInfoW": (B, [P, c.POINTER(MONITORINFO)]), "GetCursorPos": (B, [c.POINTER(w.POINT)]),
            "WindowFromPoint": (P, [w.POINT]), "GetWindowLongW": (w.LONG, [P, I])})
        bind(self.user, {"SetThreadDpiAwarenessContext": (P, [P]), "SetWindowDisplayAffinity": (B, [P, D]),
                         "GetWindowDisplayAffinity": (B, [P, c.POINTER(D)])}, optional=True)
        bind(self.gdi, {
            "CreateCompatibleDC": (P, [P]), "DeleteDC": (B, [P]), "SelectObject": (P, [P, P]), "DeleteObject": (B, [P]),
            "GdiFlush": (B, []), "CreateDIBSection": (P, [P, c.POINTER(BITMAPINFOHEADER), U, c.POINTER(P), P, D])})
        bind(self.kernel, {
            "GetModuleHandleW": (P, [w.LPCWSTR]), "CreateEventW": (P, [P, B, B, w.LPCWSTR]), "SetEvent": (B, [P]), "CloseHandle": (B, [P])})
        self.shcore = self.dwm = None
        try:
            self.shcore = c.WinDLL("shcore")
            bind(self.shcore, {"GetDpiForMonitor": (c.c_long, [P, I, c.POINTER(U), c.POINTER(U)])})
        except (OSError, AttributeError):
            self.shcore = None
        try:
            self.dwm = c.WinDLL("dwmapi")
            bind(self.dwm, {"DwmFlush": (c.c_long, [])})
        except (OSError, AttributeError):
            self.dwm = None

    def fail(self, what):
        return OSError(f"{what} failed ({self.c.get_last_error()})")

    def monitors(self):
        """[(left, top, right, bottom, scale)] in physical pixels; the calling thread must be per-monitor DPI aware."""
        c, found = self.c, []

        def each(monitor, _dc, _rect, _data):
            info = self.MONITORINFO(cbSize=c.sizeof(self.MONITORINFO))
            if self.user.GetMonitorInfoW(monitor, c.byref(info)):
                dx, dy = c.c_uint(96), c.c_uint(96)
                if self.shcore:
                    self.shcore.GetDpiForMonitor(monitor, 0, c.byref(dx), c.byref(dy))
                r = info.rcMonitor
                found.append((r.left, r.top, r.right, r.bottom, min(max((dx.value or 96) / 96, 0.75), 5.0)))
            return True
        callback = self.MONITORENUMPROC(each)
        self.user.EnumDisplayMonitors(None, None, callback, 0)
        return found or [(0, 0, 1920, 1080, 1.0)]


class _Layer:
    """One layered window with its own 32-bit picture. Lives and dies on the overlay thread."""

    EX = 0x00080000 | 0x20 | 0x8 | 0x80 | 0x08000000         # LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE

    def __init__(self, api, cls, x, y, w, h):
        c = api.c
        self.api, self.x, self.y, self.w, self.h, self.shown, self.whole = api, x, y, w, h, False, True
        self.hwnd = self.dc = self.bitmap = self.old = self.buf = None
        try:
            self.hwnd = api.user.CreateWindowExW(self.EX, cls, None, 0x80000000, x, y, w, h, None, None,
                                                 api.kernel.GetModuleHandleW(None), None)
            if not self.hwnd:
                raise api.fail("CreateWindowExW")
            self.unseen = False
            if CAN_HIDE and not os.environ.get("SIGI_VISIBLE") and hasattr(api.user, "SetWindowDisplayAffinity"):
                self.unseen = bool(api.user.SetWindowDisplayAffinity(self.hwnd, 0x11))        # Sigi must not see her own ink
            self.dc = api.gdi.CreateCompatibleDC(None)
            if not self.dc:
                raise api.fail("CreateCompatibleDC")
            head = api.BITMAPINFOHEADER(c.sizeof(api.BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            bits = c.c_void_p()
            self.bitmap = api.gdi.CreateDIBSection(self.dc, c.byref(head), 0, c.byref(bits), None, 0)
            if not self.bitmap or not bits.value:
                raise api.fail("CreateDIBSection")
            self.old = api.gdi.SelectObject(self.dc, self.bitmap)
            self.buf = np.frombuffer((c.c_uint32 * (w * h)).from_address(bits.value), dtype="<u4")        # starts zeroed
        except Exception:
            self.destroy()
            raise

    def update(self, alpha=255, dirty=None):
        """Shows the picture at self.x, self.y. dirty limits the copy to what changed since the last call."""
        api, c, w = self.api, self.api.c, self.api.w
        at, size, zero = w.POINT(self.x, self.y), w.SIZE(self.w, self.h), w.POINT(0, 0)
        blend = api.BLENDFUNCTION(0, 0, max(0, min(255, int(alpha))), 1)
        info = api.ULWINFO(c.sizeof(api.ULWINFO), None, c.pointer(at), c.pointer(size), self.dc, c.pointer(zero), 0, c.pointer(blend), 2, None)
        if dirty and not self.whole:
            info.prcDirty = c.pointer(w.RECT(*dirty))
        if not api.user.UpdateLayeredWindowIndirect(self.hwnd, c.byref(info)):
            if not api.user.UpdateLayeredWindow(self.hwnd, None, c.byref(at), c.byref(size), self.dc, c.byref(zero), 0, c.byref(blend), 2):
                raise api.fail("UpdateLayeredWindow")
        self.whole = False
        if not self.shown:
            self.shown = True
            api.user.ShowWindow(self.hwnd, 4)                                              # SW_SHOWNOACTIVATE
            self.on_top()

    def on_top(self):
        self.api.user.SetWindowPos(self.hwnd, self.api.c.c_void_p(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x200)

    def paint(self, words):
        self.api.gdi.GdiFlush()
        self.buf[:] = words

    def destroy(self):
        api, self.buf = self.api, None
        if self.hwnd:
            api.user.DestroyWindow(self.hwnd)
        if self.dc:
            if self.old:
                api.gdi.SelectObject(self.dc, self.old)
            api.gdi.DeleteDC(self.dc)
        if self.bitmap:
            api.gdi.DeleteObject(self.bitmap)
        self.hwnd = self.dc = self.bitmap = self.old = None


class _Piece:
    def __init__(self, layer, art, start, dur):
        self.layer, self.art, self.start, self.dur, self.k, self.alpha = layer, art, start, dur, 0.0, -1


class _Group:
    """The marks of one draw() call; they leave together."""

    def __init__(self, pieces, now):
        self.pieces, self.leaving = pieces, None
        self.ends = max([p.start + p.dur for p in pieces] or [now]) + HOLD

    def leave(self, now):
        self.leaving = min(self.leaving or now, now)


class Overlay:
    def __init__(self):
        self._todo, self._lock = deque(), threading.Lock()
        self._thread = self._event = self._api = None
        self._faults = 0
        self.fault = None                       # last internal error, for selftest()
        self.unseen = None                      # False: this Windows cannot hide the marks from screenshots
        self.frames = 0
        self._reset()

    def _reset(self):
        self._groups, self._cursor, self._scales = [], None, OrderedDict()
        self._pos = self._from = self._to = (0.0, 0.0)
        self._moved = self._clicked = self._rest = self._cursor_leaving = None
        self._pending, self._shown_frame = 0, None

    # ---- called from any thread; return at once and never raise
    def draw(self, marks):
        marks = list(marks) if isinstance(marks, (list, tuple)) else [marks] if marks else []
        self._send(*(("draw", marks) if marks else ("clear",)))

    def clear(self):
        self._send("clear")

    def cursor_to(self, x, y):
        self._send("move", x, y)

    def cursor_click(self):
        self._send("click")

    def cursor_hide(self):
        self._send("hide")

    def close(self, timeout=2.0):
        """Takes everything off the screen and ends the thread. Safe to call twice; a later draw() starts again."""
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                return
            self._todo.append(("stop",))
            if self._event:
                self._api.kernel.SetEvent(self._event)
        if thread is not threading.current_thread():
            thread.join(timeout)

    def _send(self, *what):
        try:
            if OS != "Windows" or self._faults >= 3:
                return
            with self._lock:
                if self._thread is None or not self._thread.is_alive():
                    if what[0] in ("clear", "hide", "click"):
                        return
                    if self._api is None:
                        self._api = _Api()
                    self._event = self._api.kernel.CreateEventW(None, False, False, None)
                    self._todo.clear()
                    self._thread = threading.Thread(target=self._run, name="sigi-overlay", daemon=True)
                    self._todo.append(what)
                    self._thread.start()
                    return
                self._todo.append(what)
                self._api.kernel.SetEvent(self._event)
        except Exception as e:
            self._failed(e)

    def _failed(self, e):
        self.fault, self._faults = e, self._faults + 1
        log.warning("overlay", exc_info=True)

    # ---- overlay thread
    def _run(self):
        api, c, w = self._api, self._api.c, self._api.w
        cls, proc, stop = f"SigiOverlay{id(self):x}", None, False
        try:
            if hasattr(api.user, "SetThreadDpiAwarenessContext"):
                if not api.user.SetThreadDpiAwarenessContext(c.c_void_p(-4)):               # per monitor v2, then v1
                    api.user.SetThreadDpiAwarenessContext(c.c_void_p(-3))

            def on_message(hwnd, msg, wp, lp):
                if msg == 0x0084:                                                         # WM_NCHITTEST -> HTTRANSPARENT
                    return -1
                if msg == 0x0021:                                                         # WM_MOUSEACTIVATE -> MA_NOACTIVATE
                    return 3
                if msg == 0x007E:                                                         # WM_DISPLAYCHANGE: marks point elsewhere now
                    self._todo.append(("clear",))
                return api.user.DefWindowProcW(hwnd, msg, wp, lp)
            proc = api.WNDPROC(on_message)                                                 # must outlive the class
            info = api.WNDCLASSEXW(cbSize=c.sizeof(api.WNDCLASSEXW), lpfnWndProc=proc, hInstance=api.kernel.GetModuleHandleW(None),
                                   lpszClassName=cls)
            if not api.user.RegisterClassExW(c.byref(info)):
                raise api.fail("RegisterClassExW")
            self._cls = cls
            msg, handles = w.MSG(), (c.c_void_p * 1)(self._event)
            while not stop:
                try:
                    while api.user.PeekMessageW(c.byref(msg), None, 0, 0, 1):
                        api.user.TranslateMessage(c.byref(msg))
                        api.user.DispatchMessageW(c.byref(msg))
                    while self._todo and not stop:
                        what = self._todo.popleft()
                        stop = what[0] == "stop"
                        if not stop:
                            getattr(self, "_do_" + what[0])(*what[1:])
                    if stop:
                        break
                    began = time.perf_counter()
                    wait = self._frame(began)
                    if wait <= 0:
                        self._pace(began)
                    else:
                        api.user.MsgWaitForMultipleObjectsEx(1, handles, min(int(wait * 1000) + 1, 60000), 0x04FF, 0x4)
                except Exception as e:
                    self._failed(e)
                    self._wipe()
                    if self._faults >= 3:                                                  # give up quietly rather than flicker
                        break
        except Exception as e:
            self._failed(e)
        finally:
            self._wipe()
            api.user.UnregisterClassW(cls, api.kernel.GetModuleHandleW(None))
            with self._lock:
                api.kernel.CloseHandle(self._event)
                self._event = self._thread = None
            del proc

    def _pace(self, began):
        """One frame: the compositor's own beat, or 16 ms where it has none."""
        if self._api.dwm and self._api.dwm.DwmFlush() == 0 and time.perf_counter() - began > 0.003:
            return
        time.sleep(max(0.0, 0.016 - (time.perf_counter() - began)))

    def _wipe(self):
        for layer in [p.layer for g in self._groups for p in g.pieces] + [self._cursor]:
            if layer:
                try:
                    layer.destroy()
                except Exception:
                    log.warning("overlay: a window did not close", exc_info=True)
        self._reset()

    def _do_draw(self, marks):
        plan = compose(marks, self._api.monitors())
        pieces, fresh = [], []
        now, first = time.perf_counter(), None

        def looks(art):
            return art.x, art.y, art.w, art.h, art.words.tobytes()
        shown = {looks(p.art): p for g in self._groups if g.leaving is None for p in g.pieces}
        try:
            for art, start, dur in plan:
                same = shown.pop(looks(art), None)                                         # Claude adds marks one by one: those
                if same:                                                                   # already there must not start over
                    pieces.append(same)
                    continue
                first = start if first is None else first
                layer = _Layer(self._api, self._cls, art.x, art.y, art.w, art.h)
                fresh.append(_Piece(layer, art, now + start - first, dur))
                pieces.append(fresh[-1])
                self.unseen = layer.unseen
                if isinstance(art, Label):
                    layer.paint(art.words)
        except Exception:
            for p in fresh:
                p.layer.destroy()
            raise
        for g in self._groups:
            g.pieces = [p for p in g.pieces if p not in pieces]
        self._do_clear()
        if pieces:
            self._groups.append(_Group(pieces, now))
            if self._cursor and self._cursor.shown:
                self._raise_cursor = True

    def _do_clear(self):
        now = time.perf_counter()
        for g in self._groups:
            g.leave(now)

    def _do_move(self, x, y):
        x, y = float(x), float(y)
        if not (abs(x) < 1e6 and abs(y) < 1e6):
            return
        c, now = self._api.c, time.perf_counter()
        fresh = self._cursor is None
        spots = self._api.monitors()
        home = min(spots, key=lambda a: math.hypot(max(a[0] - x, 0, x - a[2]), max(a[1] - y, 0, y - a[3])))
        self._skin(home[4])
        if fresh:                                                                          # she sets off from his own pointer
            p = self._api.w.POINT()
            self._pos = (p.x, p.y) if self._api.user.GetCursorPos(c.byref(p)) else (x - 60, y + 40)
        self._from, self._to, self._moved, self._rest, self._cursor_leaving = self._pos, (x, y), now, now + CURSOR_REST, None
        self._pending, self._clicked = 0, None                                             # a ring belongs to the place it was made for

    def _skin(self, scale):
        """The pointer's window for this monitor's scale."""
        if scale not in self._scales:
            self._scales[scale] = _cursor_frames(scale)
            while len(self._scales) > 3:
                self._scales.popitem(last=False)
        self._reach, self._frames_art = self._scales[scale]
        side = 2 * self._reach
        if self._cursor is None or self._cursor.w != side:
            if self._cursor:
                self._cursor.destroy()
                self._cursor = None
            self._cursor = _Layer(self._api, self._cls, 0, 0, side, side)
            self.unseen = self._cursor.unseen
            self._shown_frame = None

    def _do_click(self):
        if self._cursor:
            self._pending += 1                                                             # rings once she has arrived

    def _do_hide(self):
        if self._cursor and self._cursor_leaving is None:
            self._cursor_leaving = max(time.perf_counter(), (self._moved or 0) + (GLIDE + CLICK if self._pending else 0),
                                       (self._clicked or 0) + CLICK if self._clicked else 0)

    _raise_cursor = False

    def _frame(self, now):
        """Draws what changed; returns seconds until the next needed frame (0 = keep going)."""
        waits = [60.0]
        for g in list(self._groups):
            if g.leaving is None and now >= g.ends:
                g.leave(now)
            gone = 0.0 if g.leaving is None else (now - g.leaving) / FADE_OUT
            if gone >= 1:
                self._groups.remove(g)
                self._faults = 0                                                           # it works: only faults in a row count
                for p in g.pieces:
                    p.layer.destroy()
                continue
            if g.leaving is not None:
                for p in g.pieces:
                    if p.layer.shown:
                        p.layer.update((1 - gone) * (255 if p.alpha < 0 else p.alpha))
                waits.append(0)
                self.frames += 1
                continue
            waits.append(g.ends - now)
            for p in g.pieces:
                k = min(1.0, (now - p.start) / p.dur)
                if k <= 0:
                    waits.append(p.start - now)
                elif p.k < 1:
                    if isinstance(p.art, Ink):
                        self._api.gdi.GdiFlush()
                        dirty = p.art.reveal(p.layer.buf, _pen_ease(p.k), _pen_ease(k))
                        if dirty:
                            p.layer.update(255, dirty)
                    else:
                        p.layer.y, p.alpha = p.art.y + round(5 * (1 - _soft(k))), 255 * _soft(k)
                        p.layer.update(p.alpha)
                    p.k = k
                    self.frames += 1
                    waits.append(0)
        waits.append(self._cursor_frame(now))
        return min(waits)

    def _cursor_frame(self, now):
        cur = self._cursor
        if not cur or self._moved is None:
            return 60.0
        if self._raise_cursor:
            self._raise_cursor = False
            cur.on_top()
        if self._cursor_leaving is None and now >= self._rest:
            self._cursor_leaving = now
        glide = min(1.0, (now - self._moved) / GLIDE)
        e = _soft(glide)
        self._pos = tuple(a + (b - a) * e for a, b in zip(self._from, self._to))
        if glide >= 1 and self._pending and self._clicked is None:
            self._clicked, self._pending = now, self._pending - 1
        frame, last = 0, len(self._frames_art) - 1
        if self._clicked is not None:
            k = (now - self._clicked) / CLICK
            frame = min(last, 1 + int(k * last))
            if k >= 1:
                self._clicked, frame = None, 0
        alpha = 255
        if self._cursor_leaving is not None and now >= self._cursor_leaving:
            k = (now - self._cursor_leaving) / FADE_OUT
            if k >= 1:
                cur.destroy()
                self._cursor = self._moved = self._clicked = self._cursor_leaving = self._shown_frame = None
                self._pending = 0
                return 60.0
            alpha = 255 * (1 - k)
        cur.x, cur.y = round(self._pos[0]) - self._reach, round(self._pos[1]) - self._reach
        look = (cur.x, cur.y, frame, int(alpha))
        if look != self._shown_frame:
            if self._shown_frame is None or self._shown_frame[2] != frame:
                cur.paint(self._frames_art[frame])
            cur.update(alpha)
            self._shown_frame = look
            self.frames += 1
        busy = glide < 1 or self._clicked is not None or self._pending or alpha < 255
        if busy:
            return 0
        return max(0.0, (self._cursor_leaving if self._cursor_leaving is not None else self._rest) - now)


overlay = Overlay()
atexit.register(overlay.close)


def selftest(seconds=1.0):
    """Draws every kind of mark and the cursor for real, checks the windows, takes them away. Raises on any failure.
    Returns a small dict of facts. Off Windows it only checks the drawing code."""
    marks = [{"kind": "circle", "x": 300, "y": 220, "w": 160, "h": 44, "text": "לחיצה כאן (Ctrl+S)"},
             {"kind": "box", "x": 620, "y": 200, "w": 220, "h": 120}, {"kind": "underline", "x": 300, "y": 420, "w": 200, "h": 24},
             {"kind": "arrow", "x": 560, "y": 520, "text": "ואז לכאן"}, {"kind": "note", "x": 200, "y": 600, "text": "הערה"}]
    picture = render_marks(marks, (1000, 740))
    if picture.getbbox() is None or not (HERE / "assets" / "overlay_font.ttf").is_file():
        raise RuntimeError("overlay: nothing was drawn, or its font is missing")
    if OS != "Windows":
        return {"windows": 0, "skipped": "not Windows"}
    test = Overlay()

    def until(check, limit, what):
        end = time.perf_counter() + limit
        while not check():
            if test.fault:
                raise RuntimeError(f"overlay: {test.fault}") from test.fault
            if time.perf_counter() > end:
                raise RuntimeError(f"overlay: {what}")
            time.sleep(0.02)
    try:
        began = time.perf_counter()
        test.draw(marks)
        test.cursor_to(640, 400)
        test.cursor_click()
        until(lambda: test._groups and test._cursor and all(p.layer.shown and p.k >= 1 for p in test._groups[0].pieces), 10 + seconds,
              "the marks did not finish drawing")
        ready = time.perf_counter() - began
        time.sleep(seconds)
        api, c = test._api, test._api.c
        layers = [p.layer for p in test._groups[0].pieces] + [test._cursor]
        for layer in layers:
            if not api.user.IsWindowVisible(layer.hwnd):
                raise RuntimeError("overlay: a window is not visible")
            if api.user.GetWindowLongW(layer.hwnd, -20) & 0x080800A8 != 0x080800A8:
                raise RuntimeError("overlay: a window lost its click-through style")
            if not np.count_nonzero(layer.buf):
                raise RuntimeError("overlay: a window has an empty picture")
        ours = {layer.hwnd for layer in layers}
        if api.user.WindowFromPoint(api.w.POINT(642, 404)) in ours:
            raise RuntimeError("overlay: the cursor catches clicks")
        hidden = []
        if hasattr(api.user, "GetWindowDisplayAffinity"):
            for layer in layers:
                value = c.c_ulong(0)
                api.user.GetWindowDisplayAffinity(layer.hwnd, c.byref(value))
                hidden.append(value.value == 0x11)
        frames, monitors = test.frames, len(api.monitors())
        test.clear()
        test.cursor_hide()
        until(lambda: not test._groups and test._cursor is None, 3, "the marks did not go away")
        thread = test._thread
        test.close()
        if thread and thread.is_alive():
            raise RuntimeError("overlay: its thread did not end")
        if test.fault:
            raise RuntimeError(f"overlay: {test.fault}") from test.fault
        return {"windows": len(layers), "frames": frames, "ready_s": round(ready, 2), "monitors": monitors,
                "hidden_from_capture": bool(hidden) and all(hidden)}
    finally:
        test.close()
