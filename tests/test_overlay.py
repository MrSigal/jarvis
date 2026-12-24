import ctypes
import itertools
import time

import numpy as np
import pytest

from sigi import overlay as o

TARGET = {"x": 200, "y": 150, "w": 120, "h": 40}


def ink_in(image, box):
    """Ink (not halo) inside a rectangle."""
    a = np.asarray(image.crop(box)).astype(int)
    return int(((a[..., 3] > 60) & (a[..., 0] - a[..., 2] > 60)).sum())


@pytest.mark.parametrize("logical,shown", [
    ("שלום", "םולש"), ("לחץ Ctrl+S עכשיו", "וישכע Ctrl+S ץחל"), ("(פעם אחת)", "(תחא םעפ)"), ("Save as", "Save as"),
    ("עלה 12.5% היום", "םויה 12.5% הלע"), ("שָׁלוֹם", "םולש")])
def test_hebrew_order(logical, shown):
    assert o.visual(logical) == shown


@pytest.mark.parametrize("kind", ["circle", "box", "underline"])
@pytest.mark.parametrize("scale", [1.0, 1.5, 2.5])
def test_marks_leave_the_target_clear(kind, scale):
    t = {k: v * scale for k, v in TARGET.items()}
    image = o.render_marks([{"kind": kind, "text": "כאן", **t}], (int(700 * scale), int(400 * scale)), 1, scale)
    box = tuple(int(v) for v in (t["x"], t["y"], t["x"] + t["w"], t["y"] + t["h"]))
    assert ink_in(image, (0, 0, *image.size)) > 200 and ink_in(image, box) == 0
    assert np.asarray(image.crop(box))[..., 3].max() < 60                 # nor the label


def test_arrow_points_without_covering():
    image = o.render_marks([{"kind": "arrow", "x": 300, "y": 200}], (600, 400))
    assert ink_in(image, (295, 195, 305, 205)) == 0
    assert ink_in(image, (280, 180, 320, 220)) > 10


@pytest.mark.parametrize("x,y", list(itertools.product((4, 760), (4, 560))))
@pytest.mark.parametrize("kind", o.KINDS)
def test_stays_on_screen_in_corners(kind, x, y):
    for piece, _, _ in o.compose([{"kind": kind, "x": x, "y": y, "w": 34, "h": 34, "text": "הערה קצרה כאן"}], [(0, 0, 800, 600, 1.0)]):
        if isinstance(piece, o.Ink):
            ys, xs = np.divmod(piece.idx[piece.ink_alpha > 0.5], piece.w)
            assert piece.x + xs.min() >= 1 and piece.x + xs.max() <= 798 and piece.y + ys.min() >= 1 and piece.y + ys.max() <= 598
        else:
            assert piece.x + piece.edge >= 0 and piece.y + piece.edge >= 0
            assert piece.x + piece.w - piece.edge <= 800 and piece.y + piece.h - piece.edge <= 600


def test_negative_monitor_and_its_scale():
    screens = [(0, 0, 1920, 1080, 1.0), (-2560, -300, 0, 1140, 1.5)]
    (ink, _, _), (label, _, _) = o.compose([{"kind": "circle", "x": -2550, "y": -290, "w": 60, "h": 40, "text": "כאן"}], screens)
    assert -2560 <= ink.x < -2490 and -300 <= ink.y and label.x < 0
    assert label.ch > o.Label("כאן", 1.0).ch
    assert o.compose([{"kind": "circle", "x": 5000, "y": 5000, "w": 10, "h": 10}], screens) == []


def test_bad_marks_are_ignored():
    bad = [None, 3, {}, {"kind": "star", "x": 1, "y": 1}, {"kind": "box", "x": "a"}, {"kind": "note", "x": 1, "y": 1, "text": " "},
           {"kind": "circle", "x": float("nan"), "y": 0}, {"kind": "circle", "x": 1e300, "y": 0}]
    assert o.compose(bad, [(0, 0, 800, 600, 1.0)]) == []
    o.render_marks([{"kind": k, "x": 100, "y": 100, "w": 0, "h": 0, "text": "א" * 400} for k in o.KINDS], (300, 200))
    o.render_marks([{"kind": k, "x": -5, "y": -5, "w": 310, "h": 210} for k in o.KINDS], (300, 200))


def test_incremental_reveal_equals_full_picture():
    ink = o.compose([{"kind": "circle", **TARGET}], [(0, 0, 800, 600, 1.0)])[0][0]
    step, whole = np.zeros(ink.w * ink.h, "<u4"), np.zeros(ink.w * ink.h, "<u4")
    seen = []
    for a, b in zip(np.linspace(0, 1, 22)[:-1], np.linspace(0, 1, 22)[1:]):
        dirty = ink.reveal(step, a, b)
        assert dirty is None or (0 <= dirty[0] < dirty[2] <= ink.w and 0 <= dirty[1] < dirty[3] <= ink.h)
        seen.append(np.count_nonzero(step))
    ink.reveal(whole, 0, 1)
    assert (step == whole).all() and seen == sorted(seen) and seen[0] < seen[-1] / 3
    b = whole.view(np.uint8).reshape(-1, 4)
    assert (b[:, :3] <= b[:, 3:4]).all()                                  # valid premultiplied pixels


def test_progress_and_cursor():
    m = [{"kind": "arrow", "x": 300, "y": 200, "text": "כאן"}]
    assert o.render_marks(m, (600, 400), 0).getbbox() is None
    assert ink_in(o.render_marks(m, (600, 400), 0.3), (0, 0, 600, 400)) < ink_in(o.render_marks(m, (600, 400), 1), (0, 0, 600, 400))
    for s in (1, 1.25, 3):
        c, tip = o.render_cursor(s), int(o.CURSOR_PAD * s)
        assert c.getpixel((tip + int(3 * s), tip + int(3 * s)))[3] == 255 and c.getpixel((0, 0))[3] < 40


def test_off_windows_nothing_happens(monkeypatch):
    monkeypatch.setattr(o, "OS", "Linux")
    v = o.Overlay()
    v.draw([{"kind": "circle", **TARGET}]), v.cursor_to(1, 2), v.cursor_click(), v.cursor_hide(), v.clear(), v.close()
    assert v._thread is None
    assert o.selftest()["windows"] == 0


# ---- the Windows side against a small imitation of user32/gdi32
class Fake:
    def __init__(self, name, **k):
        self.name = name
        if name == "user32":
            self.open, self.made, self.memory, self.styles, self.ids, self.break_ulw = {}, 0, {}, {}, itertools.count(0x7FF000000001), False

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*a):
            f = getattr(self, "_" + name, None)
            return f(*a) if f else 1
        self.__dict__[name] = call
        return call


class User(Fake):
    def _CreateWindowExW(self, ex, *a):
        h = next(self.ids)
        self.open[h], self.styles[h] = a[3:7], ex
        self.made += 1
        return h

    def _DestroyWindow(self, h):
        del self.open[h]
        return 1

    def _GetWindowLongW(self, h, i):
        return self.styles[h]

    def _GetWindowDisplayAffinity(self, h, p):
        p._obj.value = 0x11
        return 1

    def _PeekMessageW(self, *a):
        return 0

    def _MsgWaitForMultipleObjectsEx(self, n, handles, ms, *a):
        time.sleep(min(ms, 4) / 1000)
        return 0x102

    def _UpdateLayeredWindowIndirect(self, h, info):
        assert h in self.open
        return 0 if self.break_ulw else 1

    def _UpdateLayeredWindow(self, *a):
        return 0 if self.break_ulw else 1

    def _WindowFromPoint(self, p):
        return None

    def _GetMonitorInfoW(self, m, p):
        r = p._obj.rcMonitor
        r.left, r.top, r.right, r.bottom = (0, 0, 1920, 1080) if m == 1 else (-1280, 0, 0, 1024)
        return 1

    def _EnumDisplayMonitors(self, a, b, callback, data):
        return callback(1, None, None, 0) and callback(2, None, None, 0)


class Gdi(Fake):
    keep = []

    def _CreateDIBSection(self, dc, head, usage, bits, *a):
        block = ctypes.create_string_buffer(head._obj.biWidth * -head._obj.biHeight * 4)
        self.keep.append(block)
        bits._obj.value = ctypes.addressof(block)
        return 7


class Dwm(Fake):
    def _DwmFlush(self):
        time.sleep(0.005)
        return 0


@pytest.fixture
def windows(monkeypatch):
    dlls = {}

    def load(name, **k):
        return dlls.setdefault(name, {"user32": User, "gdi32": Gdi, "dwmapi": Dwm}.get(name, Fake)(name))
    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(o, "OS", "Windows")
    monkeypatch.delenv("SIGI_VISIBLE", raising=False)
    yield dlls
    Gdi.keep.clear()


def wait(check, limit=4):
    end = time.time() + limit
    while not check():
        assert time.time() < end
        time.sleep(0.01)


def test_whole_life_on_fake_windows(windows):
    facts = o.selftest(0.05)
    assert facts["windows"] == 8 and facts["monitors"] == 2 and facts["hidden_from_capture"] and facts["frames"] > 20
    assert not windows["user32"].open                                    # nothing left behind


def test_restart_auto_fade_and_calls_return_at_once(windows, monkeypatch):
    monkeypatch.setattr(o, "HOLD", 0.1)
    v = o.Overlay()
    v.draw([{"kind": "box", **TARGET}])
    wait(lambda: v._groups)
    t = time.perf_counter()
    v.cursor_to(500, 500), v.cursor_click(), v.cursor_to(700, 500), v.cursor_click()
    assert time.perf_counter() - t < 0.02
    wait(lambda: not v._groups)
    wait(lambda: v._cursor and v._clicked is None and not v._pending and v._pos == (700, 500))
    v.close()
    assert not windows["user32"].open and v._thread is None
    v.draw([{"kind": "circle", **TARGET}])
    wait(lambda: v._groups)
    v.close()
    assert v.fault is None and not windows["user32"].open


def test_failures_stay_inside_and_give_up(windows):
    v = o.Overlay()
    v.cursor_to(1, 1)
    wait(lambda: v._cursor)
    windows["user32"].break_ulw = True
    for i in range(3):
        v.cursor_to(50 + i, 50)
        wait(lambda: v._faults > i)
    wait(lambda: v._thread is None)
    v.draw([{"kind": "box", **TARGET}])
    assert v._thread is None and not windows["user32"].open
    with pytest.raises(RuntimeError):
        o.selftest(0)


def test_a_mark_that_stays_is_not_drawn_again(windows):
    v = o.Overlay()
    a, b = {"kind": "circle", **TARGET}, {"kind": "circle", "x": 1400, "y": 800, "w": 60, "h": 30}
    v.draw([a])
    wait(lambda: v._groups and v._groups[0].pieces[0].k >= 1)
    first = v._groups[0].pieces[0]
    v.draw([a, b])
    wait(lambda: len(v._groups) == 1 and len(v._groups[0].pieces) == 2)
    assert v._groups[0].pieces[0] is first and first.k == 1 and windows["user32"].made == 2
    v.clear()
    wait(lambda: not v._groups)
    v.close()
    assert v.fault is None and not windows["user32"].open
