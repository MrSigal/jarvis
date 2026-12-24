import json
import os
import re
import sys
import threading
import time
import types
from contextlib import nullcontext

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sigi import ui as mod  # noqa: E402

OURS, WORD, MENU, OTHER = 10, 20, 30, 40


class Page:
    """A window whose page can be made slow."""
    def __init__(self):
        self.scripts, self.gate = [], threading.Event()
        self.gate.set()
        self.native = types.SimpleNamespace(Handle=types.SimpleNamespace(ToInt64=lambda: OURS))

    def run_js(self, code):
        self.scripts.append(code)
        self.gate.wait(5)

    def calls(self):
        return re.findall(r"try\{hud\.(.*?)\}catch", "\n".join(self.scripts))


class U32:
    """Just enough of Windows."""
    def __init__(self):
        self.front, self.style, self.pos, self.affinity, self.region = WORD, 0x40000, None, 1, "none"
        self.moves, self.fronts, self.alpha, self.shown = [], [], None, 1
        self.locked, self.joined, self.hung = False, None, None

    def GetForegroundWindow(self): return self.front
    def GetShellWindow(self): return 99
    def GetWindowTextLengthW(self, h): return 0 if h == MENU else 5
    def IsWindow(self, h): return h in (OURS, WORD, OTHER)
    def GetWindowThreadProcessId(self, h, p): return h
    def IsHungAppWindow(self, h): return h == self.hung

    def AttachThreadInput(self, me, other, on):
        assert me == threading.get_native_id() and other != me
        self.joined = other if on else None
        return 1

    def SetForegroundWindow(self, h):
        if self.locked and not self.joined:
            return
        self.fronts.append(h)
        self.front = h

    def GetSystemMetrics(self, i): return -7680
    def GetWindowLongPtrW(self, h, i): return self.style
    def SetWindowLongPtrW(self, h, i, v): self.style = v
    def SetWindowDisplayAffinity(self, h, a): return self.affinity
    def SetLayeredWindowAttributes(self, h, c, a, f): self.alpha = a
    def ShowWindow(self, h, c): self.shown = c
    def SetWindowRgn(self, h, r, b): self.region = r

    def SetWindowPos(self, h, after, x, y, w, t, flags):
        self.pos = (x, y, w, t)
        self.moves.append(self.pos)


@pytest.fixture
def box(monkeypatch):
    """A UI on a fake Windows, ready to show the box on a 150% screen left of the main one."""
    monkeypatch.delenv("SIGI_VISIBLE", raising=False)
    monkeypatch.setattr(mod, "OS", "Windows")
    ui, u = mod.UI(), U32()
    ui.window, ui.fake = Page(), u
    ui.u32 = lambda: u
    ui._ours = lambda h: h == OURS
    ui._physical = nullcontext
    ui._screen_in_use = lambda: (-2880, 0, 0, 1560, 1.5)
    ui._gdi = lambda: types.SimpleNamespace(CreateRoundRectRgn=lambda *a: a)
    ui.picture, ui.grabs = Image.new("RGB", (720, 260), "white"), []
    ui._grab = lambda *spot: ui.grabs.append(spot) or ui.picture
    ui.unseen = True
    ui.flush()
    return ui


def test_waits_for_page_keeps_order_and_only_newest():
    ui = mod.UI()
    ui.window, ui.shape_now = Page(), "strip"
    ui.state("listening")
    for i in range(50):
        ui.level(i / 50)
        ui.hearing(f"מילה {i}")
    ui.say("user", 'שלום "עולם"')
    ui.hearing("סוף", True)
    ui.hearing("חדש")
    time.sleep(0.05)
    assert not ui.window.scripts                       # nothing before the page is up
    ui.flush()
    assert ui._sent(2)
    assert len(ui.window.scripts) == 1
    assert ui.window.calls() == ['setState("listening")', "level(0.98)", 'say("user", "שלום \\"עולם\\"")',
                                 'hearing("סוף", true)', 'hearing("חדש", false)']


def test_slow_page_never_blocks_the_caller():
    ui = mod.UI()
    ui.window, ui.shape_now = Page(), "strip"
    ui.flush()
    ui.window.gate.clear()
    ui.state("listening")
    t = time.perf_counter()
    for i in range(500):
        ui.level((i % 100) / 100)
    assert time.perf_counter() - t < 0.5
    assert not ui._sent(0.02)
    ui.window.gate.set()
    assert ui._sent(2)
    assert len(ui.window.scripts) <= 4 and ui.window.calls()[-1] == "level(0.99)"


def test_level_is_dropped_when_nobody_sees_it_and_a_page_error_is_survived():
    ui = mod.UI()
    ui.window = Page()
    ui.flush()
    ui.level(0.5)
    assert not ui._pending
    good, ui.window.run_js = ui.window.run_js, lambda c: 1 / 0
    ui.state("idle")
    assert ui._sent(2)
    ui.window.run_js = good
    ui.toast("היי")
    assert ui._sent(2) and ui.window.calls() == ['toast("היי", "info")']


def test_place():
    area = (1920, 0, 5760, 2100, 2.0)
    assert mod.UI.place("strip", 100, area) == (3120, 0, 1440, 200)
    assert mod.UI.place("strip", 9999, area)[3] == 520
    x, y, w, h = mod.UI.place("sheet", 0, (0, 40, 1280, 680, 1.25))     # a low screen: must stay on it
    assert y >= 40 and y + h <= 680


def test_strip_shows_glass_first_and_leaves_the_keyboard(box):
    box.shape("strip", 100)
    assert box.visible and box.fake.pos == (-1980, 0, 1080, 150)
    assert box.grabs == [(-1980, 0, 1.5)] and box.window.calls()[0].startswith('behind("')
    assert box.fake.style & mod.NOACTIVATE and not box.fake.fronts and box.prev == WORD
    n = len(box.fake.moves)
    box.shape("strip", 100)
    assert len(box.fake.moves) == n                    # nothing changed, nothing done
    box.shape("off")
    assert not box.visible and box.fake.pos[0] + 720 < -7680 and not box.fake.fronts


def test_typing_takes_the_keyboard_once_and_gives_it_back(box):
    box.shape("type", 104)
    assert box.fake.fronts == [OURS] and not box.fake.style & mod.NOACTIVATE
    box.fake.front = OTHER                             # he went to another window
    box.shape("type", 160)
    assert box.fake.fronts == [OURS]                   # growing doesn't pull him back
    box.shape("off")
    assert box.fake.fronts == [OURS] and box.prev == OTHER
    box.shape("sheet")
    assert box.fake.region
    box.shape("off")
    assert box.fake.fronts == [OURS, OURS, OTHER]
    box.shape("type")
    box.shape("strip")
    assert box.fake.fronts[-1] == OTHER and box.fake.style & mod.NOACTIVATE


def test_keyboard_when_windows_refuses(box):
    box.fake.locked, box.fake.hung = True, WORD
    box._take_keyboard(OURS)
    assert box.fake.front == WORD                      # never tied to a hung window
    box.fake.hung = None
    box._take_keyboard(OURS)
    assert box.fake.front == OURS and box.fake.joined is None


def test_prev_ignores_menus_and_ourselves(box):
    for h in (WORD, MENU, OURS):
        box.fake.front = h
        box._track()
    assert box.prev == WORD


def test_glass_only_when_visible_and_changed(box):
    assert box._glass_tick(0.1) == 0.5 and not box.grabs
    box.shape("strip")
    assert box._sent(2)
    n = len(box.window.scripts)
    assert box._glass_tick(0.1) > 0.1 and box._glass_tick(0.4) == 0.4 and len(box.window.scripts) == n
    box.picture = Image.new("RGB", (720, 260), "black")
    assert box._glass_tick(0.4) == 0.1 and box._sent(2)
    assert box.window.calls()[-1].endswith("true)")    # dark
    grabs = len(box.grabs)
    box.window.gate.clear()
    box.state("working")
    assert box._glass_tick(0.1) == 0.1 and len(box.grabs) == grabs      # page busy: no new picture
    box.window.gate.set()
    box.fake.front = OURS                              # he clicked the box
    box._glass_tick(0.1)
    assert box.fake.front == WORD
    box.shape("sheet")
    grabs = len(box.grabs)
    assert box._glass_tick(0.1) == 0.5 and len(box.grabs) == grabs


@pytest.mark.parametrize("affinity", [1, 0])
def test_dress_and_old_windows(box, monkeypatch, affinity):
    import ctypes
    monkeypatch.setattr(ctypes, "WinDLL", lambda n: types.SimpleNamespace(
        DwmSetWindowAttribute=type("F", (), {"__call__": lambda s, *a: 0})()), raising=False)
    monkeypatch.setattr(box, "_glass_loop", lambda: None)
    box.prev, box.fake.front, box.fake.affinity = WORD, OURS, affinity
    box.dress()
    assert box.unseen == bool(affinity) and box.fake.shown == 4 and box.fake.front == WORD
    assert box.fake.style & mod.TOOLWINDOW and not box.fake.style & mod.APPWINDOW and box.fake.pos[0] < -8000
    box.shape("strip")
    assert box._sent(2)
    first = json.loads("[" + box.window.calls()[0][len("behind("):-1] + "]")
    if affinity:
        assert first[0] and first[1] is False and box.fake.region is None and box.fake.alpha is None
    else:
        assert first == [None, False] and box.fake.region and box.fake.alpha and box.fake.style & mod.LAYERED


def test_hide_for_a_click_and_come_back(box):
    box.shape("strip")
    box.hide_window()
    assert not box.visible and box.fake.shown == 0
    assert box.show_window() and box.visible and box.fake.shown == 4 and not box.show_window()


def test_other_systems_and_create(monkeypatch):
    seen = {}
    shown = type("E", (), {"__iadd__": lambda s, f: seen.setdefault("hook", f) and s})()
    win = types.SimpleNamespace(events=types.SimpleNamespace(shown=shown))
    monkeypatch.setitem(sys.modules, "webview", types.SimpleNamespace(
        create_window=lambda *a, **k: seen.update(k) or win, start=lambda f, **k: seen.update(func=f)))
    monkeypatch.setattr(mod, "OS", "Linux")
    ui = mod.UI()
    api = object()
    assert ui.create(api) is win and ui.window is win and seen["js_api"] is api
    assert seen["x"] == -6000 and seen["width"] == 720 and seen["on_top"] and seen["shadow"] is False
    assert seen["url"].replace("\\", "/").endswith("sigi/hud.html") and seen["hook"]() is None
    ui.shape("strip")
    assert ui.visible and ui.rect() is None and ui.hwnd() is None
    ui.shape("nonsense")
    assert ui.shape_now == "strip"
    ui.start(print)
    assert seen["func"] is print


def test_box_makes_way_for_marks_at_the_top(monkeypatch):
    u, shaped = mod.UI(), []
    monkeypatch.setattr(u, "shape", lambda mode, h: shaped.append((mode, h, u._low)))
    u.shape_now, u._area, u._height = "strip", (0, 0, 1920, 1040, 1.0), 90
    tab, corner = {"x": 900, "y": 10, "w": 120, "h": 30}, {"x": 20, "y": 10, "w": 40, "h": 30}
    u.make_way([corner])
    assert not shaped
    u.make_way([corner, tab])
    u.make_way([tab])
    u.make_way([corner])
    assert shaped == [("strip", 90, True), ("strip", 90, False)]
    assert mod.UI.place("strip", 100, (0, 0, 1920, 1040, 1.0), True) == (600, 864, 720, 100)
