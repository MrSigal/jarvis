# -*- coding: utf-8 -*-
"""Sigi's eyes and hands: pictures of the screen he uses, and the mouse and keyboard actions Claude asks for.

Claude speaks in pixels of the last picture it got; everything else here is physical pixels of the virtual screen
(monitors left of / above the main one are negative).
"""
import base64
import contextlib
import ctypes
import math
import re
import threading
import time
from io import BytesIO

from sigi.core import OS, log
from sigi.overlay import overlay
from sigi.ui import ui

STOP = threading.Event()                # set = whatever is running ends now


class Stopped(Exception):
    """He said stop."""


def wait(sec):
    """Sleep that ends at once, with Stopped, when he says stop."""
    if STOP.wait(max(0.0, sec)):
        raise Stopped()


# ---------------------------------------------------------------- Windows
# Fixed-size types: the same layout everywhere, so the tests can check it
U16, U32, I32, PTR = ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int32, ctypes.c_void_p


class POINT(ctypes.Structure):
    _fields_ = [("x", I32), ("y", I32)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("size", U32), ("all", I32 * 4), ("work", I32 * 4), ("flags", U32)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", I32), ("dy", I32), ("data", U32), ("flags", U32), ("time", U32), ("extra", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("vk", U16), ("scan", U16), ("flags", U32), ("time", U32), ("extra", ctypes.c_size_t)]


class _Either(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", U32), ("u", _Either)]


MOVE, WHEEL, HWHEEL, ABSOLUTE = 0x1, 0x800, 0x1000, 0x8000 | 0x4000      # absolute = over all the monitors
BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
KEY_EXTENDED, KEY_UP, KEY_UNICODE = 0x1, 0x2, 0x4
CF_DIB, CF_TEXT, CF_FILES = 8, 13, 15


def to_absolute(x, y, area):
    """Pixel -> the 0..65535 units of SendInput, aimed at the middle of the pixel. area = (left, top, width, height)."""
    l, t, w, h = area
    return (max(0, min(65535, ((x - l) * 65536 + 32768) // w)), max(0, min(65535, ((y - t) * 65536 + 32768) // h)))


class Windows:
    """The few system calls needed, on our own copies of the libraries (others change the argtypes of the shared ones)."""

    def __init__(self, load=None):
        load = load or (lambda name: ctypes.WinDLL(name, use_last_error=True))
        self.user, self.gdi, self.kernel = load("user32"), load("gdi32"), load("kernel32")
        I, B, S = ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p
        for dll, calls in (
                (self.user, {
                    "SendInput": (U32, [U32, PTR, I]), "MapVirtualKeyW": (U32, [U32, U32]),
                    "GetAsyncKeyState": (ctypes.c_short, [I]), "SetCursorPos": (B, [I, I]), "GetCursorPos": (B, [PTR]),
                    "GetSystemMetrics": (I, [I]), "GetForegroundWindow": (PTR, []), "IsWindow": (B, [PTR]),
                    "GetWindowTextW": (I, [PTR, S, I]), "GetClassNameW": (I, [PTR, S, I]),
                    "WindowFromPoint": (PTR, [POINT]), "GetAncestor": (PTR, [PTR, U32]),
                    "MonitorFromWindow": (PTR, [PTR, U32]), "MonitorFromPoint": (PTR, [POINT, U32]),
                    "GetMonitorInfoW": (B, [PTR, PTR]), "GetDC": (PTR, [PTR]), "ReleaseDC": (I, [PTR, PTR]),
                    "SetThreadDpiAwarenessContext": (PTR, [PTR]),
                    "CreateWindowExW": (PTR, [U32, S, S, U32, I, I, I, I, PTR, PTR, PTR, PTR]), "DestroyWindow": (B, [PTR]),
                    "OpenClipboard": (B, [PTR]), "CloseClipboard": (B, []), "EmptyClipboard": (B, []),
                    "GetClipboardData": (PTR, [U32]), "SetClipboardData": (PTR, [U32, PTR]),
                    "IsClipboardFormatAvailable": (B, [U32]), "RegisterClipboardFormatW": (U32, [S]),
                    "GetClipboardSequenceNumber": (U32, [])}),
                (self.gdi, {
                    "CreateCompatibleDC": (PTR, [PTR]), "DeleteDC": (B, [PTR]), "SelectObject": (PTR, [PTR, PTR]),
                    "CreateDIBSection": (PTR, [PTR, PTR, U32, PTR, PTR, U32]), "DeleteObject": (B, [PTR]),
                    "BitBlt": (B, [PTR, I, I, I, I, PTR, I, I, U32]), "GdiFlush": (B, [])}),
                (self.kernel, {
                    "GlobalAlloc": (PTR, [U32, ctypes.c_size_t]), "GlobalFree": (PTR, [PTR]), "GlobalLock": (PTR, [PTR]),
                    "GlobalUnlock": (B, [PTR]), "GlobalSize": (ctypes.c_size_t, [PTR])})):
            for name, (res, args) in calls.items():
                f = getattr(dll, name, None)                # the DPI one is missing before Windows 10 1607
                if f is not None:
                    f.restype, f.argtypes = res, args

    @contextlib.contextmanager
    def physical(self):
        """Real pixels for this thread, also when the monitors have different scaling."""
        change = getattr(self.user, "SetThreadDpiAwarenessContext", None)
        old = (change(-4) or change(-3)) if change else None
        try:
            yield
        finally:
            if old:
                change(old)

    # ------------------------------------------------ windows and monitors
    def _kind(self, h):
        name = ctypes.create_unicode_buffer(100)
        if h:
            self.user.GetClassNameW(h, name, 100)
        return name.value

    def front(self):
        """(handle, title, class) of the window in front."""
        h, title = self.user.GetForegroundWindow(), ctypes.create_unicode_buffer(300)
        if h:
            self.user.GetWindowTextW(h, title, 300)
        return h, title.value, self._kind(h)

    def kind_at(self, x, y):
        """Class of the window under that point."""
        return self._kind(self.user.GetAncestor(self.user.WindowFromPoint(POINT(x, y)), 2))

    def monitor(self):
        """(left, top, right, bottom) of the whole monitor he is working on."""
        h = self.user.GetForegroundWindow()
        if h and h == ui.hwnd():
            h = ui.prev if ui.prev and self.user.IsWindow(ui.prev) else None
        if h and self._kind(h) not in ("Progman", "WorkerW"):
            m = self.user.MonitorFromWindow(h, 2)
        else:                                               # the desktop is on all of them: go by the mouse
            m = self.user.MonitorFromPoint(POINT(*self.cursor()), 2)
        i = MONITORINFO(ctypes.sizeof(MONITORINFO))
        if not self.user.GetMonitorInfoW(m, ctypes.byref(i)):
            raise RuntimeError("No monitor was found.")
        return tuple(i.all)

    def capture(self, box):
        """That part of the screen as a picture. Only it is copied (ImageGrab copies all the monitors)."""
        from PIL import Image
        u, g, (l, t, r, b) = self.user, self.gdi, box
        w, h = r - l, b - t
        head = (U32 * 10)(40, w, -h & 0xFFFFFFFF, 1 | 32 << 16)                  # BITMAPINFOHEADER, top row first
        bits, dc = PTR(), u.GetDC(None)
        mem = bmp = old = None
        try:
            mem = g.CreateCompatibleDC(dc)
            bmp = g.CreateDIBSection(dc, head, 0, ctypes.byref(bits), None, 0)
            old = g.SelectObject(mem, bmp) if mem and bmp else None
            if not old or not g.BitBlt(mem, 0, 0, w, h, dc, l, t, 0xCC0020):
                raise RuntimeError("The screen can't be seen now: it is locked or shows an administrator prompt.")
            g.GdiFlush()
            return Image.frombytes("RGB", (w, h), (ctypes.c_char * (w * h * 4)).from_address(bits.value), "raw", "BGRX")
        finally:
            if old:
                g.SelectObject(mem, old)
            if bmp:
                g.DeleteObject(bmp)
            if mem:
                g.DeleteDC(mem)
            u.ReleaseDC(None, dc)

    # ------------------------------------------------ mouse and keyboard
    def send(self, *inputs):
        """All of them in one go: his own mouse and keys can't get in between."""
        if self.user.SendInput(len(inputs), (INPUT * len(inputs))(*inputs), ctypes.sizeof(INPUT)) != len(inputs):
            raise RuntimeError("Windows did not accept the input: the screen is locked or shows an administrator prompt.")

    @staticmethod
    def _mouse(flags, x=0, y=0, data=0):
        return INPUT(0, _Either(mi=MOUSEINPUT(x, y, data & 0xFFFFFFFF, flags, 0, 0)))

    def _moved(self, x, y):
        area = [self.user.GetSystemMetrics(i) for i in (76, 77, 78, 79)]
        return self._mouse(MOVE | ABSOLUTE, *to_absolute(x, y, area))

    def cursor(self):
        p = POINT()
        self.user.GetCursorPos(ctypes.byref(p))
        return p.x, p.y

    def move(self, x, y):
        self.send(self._moved(x, y))
        for _ in range(2):                                  # crossing to a monitor with other scaling can miss at first
            if self.cursor() == (x, y):
                break
            self.user.SetCursorPos(x, y)

    def button(self, name, down, at=None):
        if self.user.GetSystemMetrics(23):                  # left-handed: Windows swaps them, so swap back
            name = {"left": "right", "right": "left"}.get(name, name)
        press = self._mouse(BUTTONS[name][0 if down else 1])
        self.send(*([self._moved(*at), press] if at else [press]))

    def wheel(self, notches, sideways=False):
        step = 120 if notches > 0 else -120
        self.send(*[self._mouse(HWHEEL if sideways else WHEEL, data=step)] * abs(notches))

    def key(self, vk, down):
        flags = (KEY_EXTENDED if vk in EXTENDED else 0) | (0 if down else KEY_UP)
        self.send(INPUT(1, _Either(ki=KEYBDINPUT(vk, self.user.MapVirtualKeyW(vk, 0), flags, 0, 0))))

    def is_down(self, vk):
        return bool(self.user.GetAsyncKeyState(vk) & 0x8000)

    def pressed(self):
        """His main mouse button: (down now, down or pressed since the last time this was asked)."""
        state = self.user.GetAsyncKeyState(2 if self.user.GetSystemMetrics(23) else 1)      # speaks of the physical buttons
        return bool(state & 0x8000), bool(state & 0x8001)

    def write(self, text):
        """The characters themselves, whatever the keyboard language is."""
        raw = text.encode("utf-16-le", "surrogatepass")
        units = [raw[i] | raw[i + 1] << 8 for i in range(0, len(raw), 2)]
        self.send(*[INPUT(1, _Either(ki=KEYBDINPUT(0, n, KEY_UNICODE | up, 0, 0))) for n in units for up in (0, KEY_UP)])

    # ------------------------------------------------ clipboard
    @contextlib.contextmanager
    def _clipboard(self):
        owner = self.user.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)     # writing needs an owner
        try:
            for _ in range(20):
                if self.user.OpenClipboard(owner):
                    break
                time.sleep(0.01)
            else:
                raise RuntimeError("The clipboard is busy.")
            try:
                yield
            finally:
                self.user.CloseClipboard()
        finally:
            self.user.DestroyWindow(owner)

    def clip_read(self):
        """What he copied: {format: bytes}. Text, formatted text, pictures and files."""
        named = [self.user.RegisterClipboardFormatW(n) for n in ("HTML Format", "Rich Text Format", "PNG", "Preferred DropEffect")]
        out = {}
        with self._clipboard():
            for f in [CF_TEXT, CF_FILES, CF_DIB] + named:
                h = self.user.GetClipboardData(f) if self.user.IsClipboardFormatAvailable(f) else None
                p = self.kernel.GlobalLock(h) if h else None
                if p:
                    out[f] = ctypes.string_at(p, self.kernel.GlobalSize(h))
                    self.kernel.GlobalUnlock(h)
        return out

    def clip_write(self, data):
        """Returns the clipboard's number, to know later if somebody else changed it."""
        private = self.user.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")     # not into Win+V
        with self._clipboard():
            self.user.EmptyClipboard()
            for f, raw in {**data, private: b"\0"}.items():
                h = self.kernel.GlobalAlloc(0x2, max(1, len(raw)))
                p = self.kernel.GlobalLock(h) if h else None
                if p:
                    ctypes.memmove(p, raw, len(raw))
                    self.kernel.GlobalUnlock(h)
                if h and not (p and self.user.SetClipboardData(f, h)):
                    self.kernel.GlobalFree(h)
                    if f in data:
                        raise RuntimeError("The clipboard did not accept the text.")
        return self.clip_number()

    def clip_number(self):
        return self.user.GetClipboardSequenceNumber()


# ---------------------------------------------------------------- key names
# By virtual key, not by character: ctrl+c is ctrl+c on a Hebrew keyboard too
VK = {"backspace": 8, "tab": 9, "enter": 13, "shift": 16, "ctrl": 17, "alt": 18, "pause": 19, "capslock": 20, "esc": 27,
      "space": 32, "pageup": 33, "pagedown": 34, "end": 35, "home": 36, "left": 37, "up": 38, "right": 39, "down": 40,
      "printscreen": 44, "insert": 45, "delete": 46, "win": 0x5B, "apps": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
      "volumemute": 0xAD, "volumedown": 0xAE, "volumeup": 0xAF, "nexttrack": 0xB0, "prevtrack": 0xB1, "playpause": 0xB3,
      ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE}
VK.update({c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"})
VK.update({f"f{i}": 0x6F + i for i in range(1, 25)})
VK.update({f"kp_{i}": 0x60 + i for i in range(10)}, kp_multiply=0x6A, kp_add=0x6B, kp_subtract=0x6D, kp_decimal=0x6E, kp_divide=0x6F)
EXTENDED = {33, 34, 35, 36, 37, 38, 39, 40, 44, 45, 46, 0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB3}
SHIFTED = dict(zip('!@#$%^&*()_:"<>?{}|~', "1234567890-;',./[]\\`"))
SAME = {"return": "enter", "kp_enter": "enter", "linefeed": "enter", "escape": "esc", "control": "ctrl", "control_l": "ctrl",
        "control_r": "ctrl", "shift_l": "shift", "shift_r": "shift", "alt_l": "alt", "alt_r": "alt", "option": "alt",
        "super": "win", "super_l": "win", "super_r": "win", "meta": "win", "cmd": "win", "command": "win", "windows": "win",
        "page_up": "pageup", "prior": "pageup", "pgup": "pageup", "page_down": "pagedown", "next": "pagedown", "pgdn": "pagedown",
        "del": "delete", "ins": "insert", "caps_lock": "capslock", "num_lock": "numlock", "scroll_lock": "scrolllock",
        "print": "printscreen", "menu": "apps", "back_space": "backspace", "spacebar": "space",
        "plus": "+", "minus": "-", "equal": "=", "comma": ",", "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";",
        "apostrophe": "'", "grave": "`", "bracketleft": "[", "bracketright": "]", "question": "?", "underscore": "_",
        "xf86audioplay": "playpause", "xf86audionext": "nexttrack", "xf86audioprev": "prevtrack", "xf86audiomute": "volumemute",
        "xf86audioraisevolume": "volumeup", "xf86audiolowervolume": "volumedown"}
MODIFIERS = ("ctrl", "alt", "shift", "win")


def chords(text):
    """'ctrl+shift+T' -> [['ctrl', 'shift', 't']]; 'Down Down Return' -> three presses. Raises on a name nobody knows."""
    text = str(text or "")
    if text and not text.strip():
        return [["space"]]
    text = re.sub(r"\s*\+\s*", "+", text.strip())
    whole = text.lower().replace(" ", "_")
    out = []
    for part in [whole] if whole in SAME else text.split():
        if part == "+" or part.endswith("++"):
            part = part[:-1] + "plus"
        names = [SAME.get(k.lower(), k if len(k) == 1 else k.lower()) for k in part.split("+") if k]
        if len(names) == 1 and len(names[0]) == 1:                               # one character
            c = names[0]
            chord = ["shift", c.lower()] if c.lower() in VK and c != c.lower() else [c]
        else:
            chord = []
            for k in names:
                if k in SHIFTED:
                    chord += [x for x in ("shift", SHIFTED[k]) if x not in chord]
                else:
                    chord.append("=" if k == "+" else k.lower())
            unknown = [k for k in chord if k not in VK]
            if unknown or not chord:
                raise RuntimeError(f"unknown key: {', '.join(unknown) or text}")
        out.append(chord)
    if not out:
        raise RuntimeError("no key was given")
    return out


def writes(chord):
    """Would this put characters into a text field?"""
    held = {k for k in chord if k in MODIFIERS}
    rest = [k for k in chord if k not in MODIFIERS]
    if held in ({"ctrl"}, {"ctrl", "shift"}) and rest == ["v"] or held == {"shift"} and rest == ["insert"]:
        return True
    return bool(rest) and held in (set(), {"shift"}, {"ctrl", "alt"}, {"ctrl", "alt", "shift"}) \
        and any(len(k) == 1 or k == "space" or k.startswith("kp_") for k in rest)


# ---------------------------------------------------------------- UI Automation
_pool = None
_pool_ready = threading.Event()
_pool_lock = threading.Lock()


def _uia_pool():
    global _pool
    with _pool_lock:
        if _pool is None:
            from concurrent.futures import ThreadPoolExecutor

            def init():                                     # COM is switched on in the thread that uses it
                try:
                    import comtypes
                    comtypes.CoInitialize()
                    import uiautomation                     # noqa: F401  (slow the first time)
                except Exception as e:
                    log.warning("uia: %s: %s", type(e).__name__, e)
                _pool_ready.set()
            _pool_ready.clear()
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia", initializer=init)
        return _pool


def uia_call(fn, timeout=25, stoppable=False):
    """All UI Automation work happens on one thread of its own (COM objects must not hop threads)."""
    global _pool
    pool = _uia_pool()
    job, end = pool.submit(fn), time.monotonic() + timeout
    while True:
        try:
            return job.result(0.02 if stoppable else max(0.0, end - time.monotonic()))
        except TimeoutError:
            if job.done():
                return job.result()
            if stoppable and STOP.is_set():
                job.cancel()
                raise Stopped() from None
            if time.monotonic() >= end:                     # a program that hangs: leave that thread behind
                with _pool_lock:
                    if _pool is pool:
                        _pool = None
                pool.shutdown(wait=False, cancel_futures=True)
                raise


READ_MAX = 10_000                        # characters of a window that Claude gets


def _scan(hwnd):
    """The text of a window, in reading order."""
    import uiautomation as auto
    top = auto.ControlFromHandle(hwnd)
    texts, stack, seen, end = [], [(top, 0)] if top else [], 0, time.monotonic() + 7
    while stack and seen < 4000 and time.monotonic() < end and not STOP.is_set():
        c, depth = stack.pop()
        seen += 1
        try:
            kind, name, off = c.ControlTypeName, " ".join((c.Name or "").split()), bool(c.IsOffscreen)
        except Exception:
            continue
        if off and depth > 1 and kind not in ("WindowControl", "PaneControl", "DocumentControl", "GroupControl"):
            continue                                        # scrolled out of view
        if kind == "DocumentControl":
            try:                                            # a page or a document gives all of its text at once
                whole = c.GetTextPattern().DocumentRange.GetText(READ_MAX + 1).replace("\ufffc", " ").strip()
            except Exception:
                whole = ""
            if len(whole) > 200:
                texts.append(whole)
                continue
        if name and not off and kind not in ("WindowControl", "PaneControl", "GroupControl", "EditControl"):
            texts.append(name)
        if kind == "EditControl":
            try:
                if not c.IsPassword:
                    texts.append(" ".join((c.GetValuePattern().Value or "").split())[:4000])
            except Exception:
                pass
        if depth < 60:
            try:
                stack.extend((k, depth + 1) for k in reversed(c.GetChildren()))
            except Exception:
                pass
    out = []
    for t in texts:                                         # a control and its label often say the same thing
        if t and (not out or t != out[-1]):
            out.append(t)
    return "\n".join(out)


def fg_window():
    """(handle, title) of the window in front."""
    return screen.pc.front()[:2]


def step_aside():
    """Keys must reach his window: if the box has the keyboard, hand it back."""
    if OS != "Windows":
        return
    try:
        if ui.hwnd() and fg_window()[0] == ui.hwnd():
            ui.give_back()
            end = time.monotonic() + 0.2
            while fg_window()[0] in (None, ui.hwnd()) and time.monotonic() < end:
                wait(0.01)
    except Stopped:
        raise
    except Exception as e:
        log.warning("step aside: %s", e)


def read_window_text():
    if OS != "Windows":
        return {"ok": False, "error": "only supported on Windows"}
    step_aside()
    hwnd, title = fg_window()
    text = uia_call(lambda: _scan(hwnd)) if hwnd else ""
    out = {"ok": True, "window": title[:80], "text": text[:READ_MAX]}
    if len(text) < 20:
        out["hint"] = "Almost no readable text here - look at the screen itself instead."
    elif len(text) > READ_MAX:
        out["cut"] = "This is only the beginning; reading again gives the same."
    return out


# ---------------------------------------------------------------- the screen
TERMINALS = {"ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow", "mintty", "VirtualConsoleClass", "PuTTY"}
# Windows where a written line can start a program: Start and its search, the Run box, folders, file dialogs
SHELL = {"Windows.UI.Core.CoreWindow", "Shell_TrayWnd", "#32770", "CabinetWClass", "ExploreWClass", "Progman", "WorkerW"}
COMMAND = re.compile(r"""^\W*(?:[^"]*[\\/])?(?:cmd|powershell(?:_ise)?|pwsh|wscript|cscript|mshta|rundll32|regsvr32|msiexec|certutil|
    bitsadmin|curl|wsl|bash|schtasks|wmic|reg|forfiles|conhost|wt|%comspec%)(?:\.exe)?["']?\s+\S      # a shell with orders
    |^[^"]*\.(?:exe|com|bat|cmd|ps1|vbs|hta|msi)["']?\s+[/-]|^\W*"[^"]*\.(?:exe|com|bat|cmd|ps1|vbs|hta|msi)"\s+\S
    |^\s*["']?\\\\""", re.I | re.X)                              # the last one: a file on another computer
SCRIPT = re.compile(r"\s*(?:javascript|vbscript):|\s*data:text/html", re.I)       # code in the address bar
OK = [{"type": "text", "text": "OK"}]


CONTROLS = {"ButtonControl", "SplitButtonControl", "HyperlinkControl", "MenuItemControl", "TabItemControl", "ListItemControl",
            "TreeItemControl", "CheckBoxControl", "RadioButtonControl", "ComboBoxControl", "EditControl", "SliderControl"}


def same_target(found, w, h):
    """Is a control (left, top, width, height) about the size Claude said? Otherwise it is only the area around the target."""
    return min(found[2:]) >= 6 and all(1 / 3 < a / b < 3 for a, b in zip(found[2:], (w, h)))


def _lines(img):
    """The edges in a picture: they stay when a button changes colour under his mouse, and move when the page scrolls."""
    import numpy as np
    g = np.asarray(img.convert("L"), dtype=np.float32)
    e = np.minimum(np.abs(np.diff(g, axis=0))[:, :-1] + np.abs(np.diff(g, axis=1))[:-1], 60)
    return e - e.mean()


def _alike(a, b):
    """1 = the same lines, about 0 = something else is there now."""
    a2, b2 = float((a * a).sum()), float((b * b).sum())
    if a2 < 1 or b2 < 1:
        return float(a2 < 1 and b2 < 1)
    return float((a * b).sum()) / math.sqrt(a2 * b2)


class Shot:
    """One look at a monitor."""

    def __init__(self, img, box):
        import numpy as np
        self.img, self.box = img, box
        small = img.resize((max(1, img.width // 4), max(1, img.height // 4)), 0)     # every 4th pixel: enough to see changes
        self.grid = np.asarray(small.getchannel("G"), dtype=np.int16)

    def changed(self, other):
        """Which part of the picture is different, 0..1."""
        import numpy as np
        if other is None or other.box != self.box:
            return 1.0
        return float((np.abs(self.grid - other.grid) > 12).mean())


class Screen:
    LONG_EDGE, PIXELS = 1568, 1_150_000     # a bigger picture is slower, and Claude would shrink it and miss with the mouse
    WRITE_MAX = 120                         # longer text is pasted
    PASTE_READ = 0.8                        # how long a program gets to read the clipboard before he gets his own back

    def __init__(self, pc=None):
        self._pc = pc
        self.view = None                    # (left, top, x scale, y scale, width, height) of the picture Claude saw last
        self.seen = None                    # that picture itself
        self.acted = 0.0                    # when the last mouse or keyboard action ended
        self._down = {}                     # what we hold down right now: ("key", vk) / ("button", name)
        self._aside = False                 # the box is hidden because a click goes under it
        self._mine = None                   # (his clipboard, our clipboard number, when it was put there)
        self._clip_lock = threading.RLock()

    @property
    def pc(self):
        if self._pc is None:
            if OS != "Windows":
                raise RuntimeError("only supported on Windows")
            self._pc = Windows()
        return self._pc

    # ------------------------------------------------ seeing
    def _grab(self):
        with self.pc.physical():
            box = self.pc.monitor()
            return Shot(self.pc.capture(box), box)

    def settle(self, longest=1.2, opening=False):
        """Look, as soon as the last action has shown its effect and the screen is still again.
        opening: a new window is on its way; a picture without it costs a whole extra round with Claude."""
        start, last = time.monotonic(), None
        while True:
            shot = self._grab()
            now = time.monotonic()
            if now - start >= longest:
                return shot
            if last is not None and now - self.acted >= 0.15 and shot.changed(last) < 0.003:
                effect = shot.changed(self.seen)            # little or nothing happened: maybe it is still coming
                if now - start >= (0 if effect > 0.02 else longest if opening else 0.3 if effect > 0.0003 else 0.5):
                    return shot
            last = shot
            wait(0.05)

    @staticmethod
    def _block(img):
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=80)
        return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.b64encode(buf.getvalue()).decode()}}

    def picture(self, shot=None):
        """The monitor he uses, as Claude gets it. From now on at() speaks of this picture."""
        if shot is None:
            shot = self._grab()
        if OS == "Windows" and _pool is None:
            _uia_pool().submit(int)                         # loading it takes a moment: ready before the first typing
        w, h = shot.img.size
        k = min(1.0, self.LONG_EDGE / max(w, h), math.sqrt(self.PIXELS / (w * h)))
        size = max(1, int(w * k)), max(1, int(h * k))
        block = self._block(shot.img.resize(size, 3, reducing_gap=2.0) if k < 1 else shot.img)
        self.view = (shot.box[0], shot.box[1], w / size[0], h / size[1], *size)
        self.seen = shot
        return block

    def at(self, c):
        """Pixel of the last picture -> real pixel."""
        l, t, kx, ky = self.view[:4] if self.view else (0, 0, 1.0, 1.0)
        return round(float(c[0]) * kx) + l, round(float(c[1]) * ky) + t

    def _point(self, c):
        if not self.view:
            raise RuntimeError("Take a screenshot first.")
        x, y = float(c[0]), float(c[1])
        l, t, kx, ky, w, h = self.view
        if not (-5 <= x <= w + 5 and -5 <= y <= h + 5):     # also catches nan
            raise RuntimeError(f"The point is outside the picture, which is {w}x{h}.")
        x, y = self.at((x, y))
        return max(l, min(x, l + round(w * kx) - 1)), max(t, min(y, t + round(h * ky) - 1))

    # ------------------------------------------------ showing him where
    def target(self, x, y, w, h, snap=True):
        """What Claude points at (centre and size in the last picture) -> (left, top, width, height) in real pixels.
        snap: Claude can be some pixels off, so take the exact borders if Windows knows a control right there."""
        cx, cy = self._point((x, y))
        w, h = w * self.view[2], h * self.view[3]
        return (snap and self._control(cx, cy, w, h)) or (round(cx - w / 2), round(cy - h / 2), round(w), round(h))

    def _control(self, x, y, w, h):
        if OS != "Windows" or _pool is None or not _pool_ready.is_set():
            return None                                     # not loaded: not worth waiting for
        box = ui.rect() if ui.visible else None
        if box and box[0] <= x < box[2] and box[1] <= y < box[3]:
            return None                                     # it would find our own box

        def ask():
            import uiautomation as auto
            with self.pc.physical():
                c = auto.ControlFromPoint(x, y)
                for _ in range(3):                          # the text or picture inside a button comes first
                    if not c:
                        break
                    r = c.BoundingRectangle
                    found = r.left, r.top, r.right - r.left, r.bottom - r.top
                    if c.ControlTypeName in CONTROLS and same_target(found, w, h):
                        return found
                    c = c.GetParentControl()
        try:
            return uia_call(ask, 0.3, stoppable=True)
        except Stopped:
            raise
        except Exception as e:
            log.info("snap: %s", type(e).__name__)
            return None

    def watch(self, marks, alive, seconds):
        """While marks are on the screen: "click" = he clicked one, "moved" = what they show is gone (scrolled, another
        window), None = not alive() any more or time is up. Runs on a thread of its own."""
        seen, end = self.seen, time.monotonic() + seconds
        if not seen or not marks:
            return None
        spots, areas = [], []
        for m in marks:
            w, h, point = m["w"], m["h"], m["kind"] in ("arrow", "note")
            x, y = (m["x"] - w // 2, m["y"] - h // 2) if point else (m["x"], m["y"])
            spots.append((x - 8, y - 8, x + w + 8, y + h + 8))
            cx, cy, dx, dy = x + w // 2, y + h // 2, min(450, w // 2 + 60), min(250, h // 2 + 40)
            l, t, r, b = seen.box
            areas.append((max(l, cx - dx), max(t, cy - dy), min(r, cx + dx), min(b, cy + dy)))
        # where Windows can't hide the marks from pictures, the first look has to be one with the marks on it
        hidden = getattr(overlay, "unseen", None)
        first = [_lines(seen.img.crop((a[0] - seen.box[0], a[1] - seen.box[1], a[2] - seen.box[0], a[3] - seen.box[1])))
                 for a in areas] if hidden else None
        last, due = None, time.monotonic() + (0 if hidden else 1.5)
        with self.pc.physical():
            was = self.pc.pressed()[0]                      # asking also forgets older clicks
            while alive() and time.monotonic() < end:
                down, hit = self.pc.pressed()
                if hit and not was:
                    x, y = self.pc.cursor()
                    if any(s[0] <= x < s[2] and s[1] <= y < s[3] for s in spots):
                        return "click"
                was = down
                if time.monotonic() >= due:
                    try:
                        now = [_lines(self.pc.capture(a)) for a in areas]
                    except RuntimeError:                    # locked, or an administrator prompt
                        now = None
                    first = first or now
                    if now and last:                        # still again, but different: a playing video isn't that
                        gone = sum(_alike(f, n) < 0.5 and _alike(p, n) > 0.9 for f, p, n in zip(first, last, now))
                        if gone * 2 >= len(areas):
                            return "moved"
                    last, due = now, time.monotonic() + 0.25
                time.sleep(0.03)
        return None

    # ------------------------------------------------ holding and letting go
    def _press(self, kind, what, **k):
        self._down[kind, what] = True                       # noted first: whatever happens it will be released
        getattr(self.pc, kind)(what, True, **k)

    def _lift(self, kind, what):
        if self._down.pop((kind, what), None):
            getattr(self.pc, kind)(what, False)

    @property
    def held(self):
        return bool(self._down)

    def release(self):
        """Let go of every button and key. Safe from any thread, at any time."""
        for kind, what in reversed(list(self._down)):
            try:
                self._lift(kind, what)
            except Exception as e:
                log.warning("release: %s", e)
        self._come_back()

    @contextlib.contextmanager
    def _holding(self, names):
        try:
            for n in names:
                self._press("key", VK[n])
            yield
        finally:
            for n in reversed(names):
                self._lift("key", VK[n])

    def _free_hands(self):
        """He may still hold the hotkey: our keys and clicks would turn into shortcuts."""
        def his():                                          # left and right by name: a plain "Alt up" leaves the right one (AltGr) down
            return [v for v in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C) if self.pc.is_down(v)]
        end = time.monotonic() + 0.3
        while his() and time.monotonic() < end:
            wait(0.01)
        for v in his():
            if v in (0xA4, 0xA5, 0x5B, 0x5C):               # a lone Alt or Win opens a menu; a meaningless key prevents that
                self.pc.key(0xE8, True)
                self.pc.key(0xE8, False)
            self.pc.key(v, False)

    # ------------------------------------------------ the box over the spot
    def _make_room(self, *points):
        r = ui.rect() if ui.visible else None
        if r and any(r[0] <= x < r[2] and r[1] <= y < r[3] for x, y in points):
            self._aside = True
            ui.hide_window()
            wait(0.03)

    def _come_back(self):
        if self._aside:
            self._aside = False
            try:
                ui.show_window()
            except Exception as e:
                log.warning("box: %s", e)

    # ------------------------------------------------ guards
    def _keyboard_ready(self, typing):
        """The keys go to his window, never into a terminal, and no text into a password field."""
        wait(0.08 - (time.monotonic() - self.acted))        # the click before this must have moved the focus
        step_aside()
        self._no_terminal()
        if typing:
            self._no_password()
        self._free_hands()

    def _no_terminal(self, kind=None):
        if (kind or self.pc.front()[2]) in TERMINALS:
            raise RuntimeError("Typing into a terminal is blocked. Use run_powershell, which asks the user first.")

    def _no_command(self, text=None):
        """Start, the Run box and the address of a folder are terminals too. text None: what is written there now."""
        if self.pc.front()[2] in SHELL and COMMAND.search(self._focused_text() if text is None else text):
            raise RuntimeError("Running a command this way is blocked. Use run_powershell, which asks the user first.")

    @staticmethod
    def _focused_text():
        if OS != "Windows":
            return ""

        def ask():
            import uiautomation as auto
            c = auto.GetFocusedControl()
            return (c and c.GetValuePattern().Value) or ""
        try:
            return uia_call(ask, 1.5, stoppable=True)
        except Stopped:
            raise
        except Exception:                                   # a list or a button: nothing is written there
            return ""

    def _no_password(self):
        there = self._in_password()
        if there == "terminal":
            self._no_terminal("ConsoleWindowClass")
        if there:
            raise RuntimeError("This is a password field. Never type into it - ask the user to fill it in.")

    @staticmethod
    def _in_password():
        if OS != "Windows":
            return False

        def ask():
            import uiautomation as auto
            c = auto.GetFocusedControl()
            if c and "xterm" in (c.ClassName or ""):        # the terminal inside VS Code or a web page
                return "terminal"
            return bool(c and c.IsPassword)
        try:
            _uia_pool()
            return uia_call(ask, 1.5 if _pool_ready.is_set() else 8, stoppable=True)
        except TimeoutError:
            return True                                     # not sure: better not to type
        except Stopped:
            raise
        except Exception as e:
            log.warning("password check: %s", type(e).__name__)
            return False

    # ------------------------------------------------ actions
    ACTIONS = {"left_click": ("left", 1), "right_click": ("right", 1), "middle_click": ("middle", 1),
               "double_click": ("left", 2), "triple_click": ("left", 3)}

    def act(self, name, a):
        """One computer action. Returns the content of its tool result; raises if it could not be done."""
        if STOP.is_set():
            raise Stopped()
        a = a or {}
        do = self._click if name in self.ACTIONS else getattr(self, "_do_" + str(name), None)
        if do is None:
            raise RuntimeError(f"unknown action {name}")
        if name in ("screenshot", "zoom", "cursor_position", "wait"):
            with self.pc.physical():
                return do(a) or OK
        try:
            with self.pc.physical():
                return (do(a, *self.ACTIONS[name]) if name in self.ACTIONS else do(a)) or OK
        finally:
            self.acted = time.monotonic()
            if not self._down:
                self._come_back()

    def _do_screenshot(self, a):
        return [self.picture(self.settle())]

    def _do_zoom(self, a):
        x0, y0, x1, y1 = map(float, a["region"])
        l, t = self._point((min(x0, x1), min(y0, y1)))
        r, b = self._point((max(x0, x1), max(y0, y1)))
        wait(0.15 - (time.monotonic() - self.acted))
        part = self.pc.capture((l, t, max(r, l + 8), max(b, t + 8)))
        k = min(3.0, 1200 / max(part.size))
        return [self._block(part.resize((max(1, round(part.width * k)), max(1, round(part.height * k))), 3))]

    def _do_cursor_position(self, a):
        l, t, kx, ky = self.view[:4] if self.view else (0, 0, 1.0, 1.0)
        x, y = self.pc.cursor()
        return [{"type": "text", "text": f"X={round((x - l) / kx)}, Y={round((y - t) / ky)}"}]

    def _do_wait(self, a):
        wait(min(10.0, float(a.get("duration") or 1)))

    # mouse
    def _go(self, c):
        """Move there, visibly, and give the program a moment to notice the mouse."""
        x, y = self._point(c)
        self._make_room((x, y))
        overlay.cursor_to(x, y)
        if ("button", "left") in self._down:
            self._glide(x, y)
        else:
            self.pc.move(x, y)
            wait(0.02)
        return x, y

    def _glide(self, x, y, sec=0.15, steps=12):
        """With the button down: programs only believe a drag that really moves."""
        x0, y0 = self.pc.cursor()
        for i in range(1, steps + 1):
            self.pc.move(round(x0 + (x - x0) * i / steps), round(y0 + (y - y0) * i / steps))
            wait(sec / steps)

    def _mods(self, a):
        names = [k for c in chords(a["text"]) for k in c] if a.get("text") else []
        if any(k not in MODIFIERS for k in names):
            raise RuntimeError("With the mouse only ctrl, alt, shift and win can be held.")
        return names

    def _click(self, a, button, times):
        mods = self._mods(a)
        self._lift("button", "left")                        # a drag that was never finished
        at = self._go(a["coordinate"]) if a.get("coordinate") else None
        if button != "left":                                # in a terminal it pastes, and what was pasted may run
            self._no_terminal(self.pc.kind_at(*(at or self.pc.cursor())))
        self._free_hands()
        with self._holding(mods):
            for i in range(times):
                if i:
                    wait(0.03)
                if at and not i:
                    overlay.cursor_click()
                try:
                    self._press("button", button, at=at)
                    time.sleep(0.01)
                finally:
                    self._lift("button", button)
            if mods:
                time.sleep(0.01)                            # the program looks at the modifier when it handles the click

    def _do_mouse_move(self, a):
        self._go(a["coordinate"])

    def _do_left_click_drag(self, a):
        mods, end = self._mods(a), self._point(a["coordinate"])
        self._lift("button", "left")
        start = self._go(a["start_coordinate"]) if a.get("start_coordinate") else self.pc.cursor()
        self._make_room(end)
        self._free_hands()
        with self._holding(mods):
            try:
                self._press("button", "left", at=start)
                overlay.cursor_click()
                wait(0.05)
                overlay.cursor_to(*end)
                self._glide(*end)
                wait(0.05)
            except Stopped:
                self.pc.move(*start)                        # back to where it was, not dropped halfway
                raise
            finally:
                self._lift("button", "left")

    def _do_left_mouse_down(self, a):
        at = self._go(a["coordinate"]) if a.get("coordinate") else None
        self._press("button", "left", at=at)
        overlay.cursor_click()

    def _do_left_mouse_up(self, a):
        if a.get("coordinate"):
            self._go(a["coordinate"])
        self._lift("button", "left")

    def _do_scroll(self, a):
        way, mods = a.get("scroll_direction") or "down", self._mods(a)
        if way not in ("up", "down", "left", "right"):
            raise RuntimeError(f"unknown direction {way}")
        n = max(1, min(30, int(float(a.get("scroll_amount") or 3))))
        if a.get("coordinate"):
            self._go(a["coordinate"])
        self._free_hands()
        with self._holding(mods):
            self.pc.wheel(n if way in ("up", "right") else -n, sideways=way in ("left", "right"))
            if mods:
                time.sleep(0.01)

    # keyboard
    def _tap(self, chord):
        if chord[-1] == "enter":
            self._no_command()
        if len(chord) == 1 and len(chord[0]) == 1 and not (chord[0].isascii() and chord[0].isalnum()):
            # / or ? or a Hebrew letter: the character itself (on a Hebrew keyboard the / key is another one)
            self.pc.write(chord[0])
            return
        with self._holding(chord):
            time.sleep(0.01)

    def _do_key(self, a):
        presses = chords(a["text"])
        self._no_run_box(presses)
        typing = any(map(writes, presses))
        self._keyboard_ready(typing)
        for i in range(max(1, min(100, int(float(a.get("repeat") or 1))))):
            for j, c in enumerate(presses):
                if i or j:
                    wait(0.01)
                if j and typing and writes(c):              # "Tab a": the focus may be in another field by now
                    wait(0.08)
                    self._no_password()
                if i or j:                                  # "alt+Tab l s Return": another window by now
                    self._no_terminal()
                self._tap(c)

    @staticmethod
    def _no_run_box(presses):
        if any({"win", "r"} <= set(c) for c in presses):
            raise RuntimeError("The Run box is blocked. Use open_app, or run_powershell, which asks the user first.")

    def _do_hold_key(self, a):
        presses = chords(a["text"])
        if len(presses) != 1 or presses[0][-1] not in VK:
            raise RuntimeError("hold_key holds one key or one combination.")
        self._no_run_box(presses)
        chord, end = presses[0], time.monotonic() + max(0.05, min(10.0, float(a.get("duration") or 1)))
        self._keyboard_ready(writes(chord))
        if chord[-1] == "enter":
            self._no_command()
        with self._holding(chord):
            wait(min(0.4, end - time.monotonic()))
            while time.monotonic() < end:                   # a real keyboard repeats the key
                if chord[-1] not in MODIFIERS:
                    self.pc.key(VK[chord[-1]], True)
                wait(min(0.04, end - time.monotonic()))

    def _do_type(self, a):
        text = str(a["text"]).replace("\r\n", "\n").replace("\r", "\n")
        body = text.rstrip("\n")
        if SCRIPT.match(body):
            raise RuntimeError("Code in the address bar is blocked.")
        self._keyboard_ready(True)
        self._no_command(body)
        if "\n" in body or len(body) > self.WRITE_MAX:      # typed line breaks would send a chat message halfway
            self._paste(body)
        else:
            for i, part in enumerate(body.split("\t")):     # a tab goes to the next field
                if i:
                    self._tap(["tab"])
                    if part:
                        wait(0.08)
                        self._no_terminal()
                        self._no_password()
                for j in range(0, len(part), 20):
                    self.pc.write(part[j:j + 20])
                    wait(0.004)
        ends = len(text) - len(body)                        # line breaks at the end are Enter (once, after a text)
        for _ in range(min(1, ends) if body else ends):
            wait(0.05 if body else 0.01)
            self._tap(["enter"])

    def _paste(self, text):
        with self._clip_lock:
            his = None
            if self._mine:                                  # the last paste is still there: let it be read first
                his, number, when = self._mine
                wait(0.3 - (time.monotonic() - when))
                if self.pc.clip_number() != number:
                    his = None                              # he copied something since
            if his is None:
                his = self.pc.clip_read()
            wait(0)
            number = self.pc.clip_write({CF_TEXT: text.replace("\n", "\r\n").encode("utf-16-le", "surrogatepass") + b"\0\0"})
            self._mine = (his, number, time.monotonic())
        t = threading.Timer(self.PASTE_READ, self.give_clipboard_back, [number])
        t.daemon = True
        t.start()
        self._tap(["ctrl", "v"])

    def give_clipboard_back(self, number=None):
        with self._clip_lock:
            if not self._mine or number not in (None, self._mine[1]):
                return                                      # a newer paste looks after it
            (his, number, _), self._mine = self._mine, None
            try:
                if self.pc.clip_number() == number:
                    self.pc.clip_write(his)
            except Exception as e:
                log.warning("clipboard: %s", type(e).__name__)


screen = Screen()
