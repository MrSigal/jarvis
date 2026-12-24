# -*- coding: utf-8 -*-
"""The window: a glass text box at the top of the screen, parked outside it at rest, and calls to its page (hud.html).

Page calls never block the caller: one worker thread sends whatever has piled up as a single script.
All coordinates here are physical pixels of the virtual screen (see _physical).
"""
import base64
import contextlib
import json
import os
import threading
import time
from collections import deque
from io import BytesIO

from sigi.core import APP_NAME, CAN_HIDE, DATA_DIR, HERE, OS, log

WIDE, TALL = 720, 260                       # the box with its shadow; the picture behind it is always this big
SHEET = (430, 660)                          # settings
NEWEST = {"level", "hearing", "behind"}     # only the latest of these matters
MODES = {"off", "strip", "type", "sheet"}
GWL_EXSTYLE, NOACTIVATE, LAYERED, TOOLWINDOW, APPWINDOW = -20, 0x08000000, 0x80000, 0x80, 0x40000
SWP_NOZORDER, SWP_NOACTIVATE = 0x4, 0x10


class UI:
    _dlls = {}

    def __init__(self):
        self.window = None
        self.ready = threading.Event()      # the page is loaded (set by flush, from Api.ui_ready)
        self.shape_now = "off"
        self.prev = None                    # the last window in front that isn't ours
        self.unseen = False                 # left out of screen captures, so the glass can see behind itself
        self._hidden = False
        self._h = self._spot = self._area = self._placed = self._last_view = None
        self._last_level = -1.0
        self._dark = False
        self._low, self._height = False, 100            # the box is at the bottom; its height now
        self._pending, self._busy, self._worker = deque(), False, None
        self._queue = threading.Condition()
        self._lock = threading.RLock()      # one change of the window at a time (each page call has its own thread)
        self._wake = threading.Event()

    # ------------------------------------------------------------------ page calls
    def js(self, fn, *args):
        code = f"hud.{fn}({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})"
        key = fn if fn in NEWEST and not (fn == "hearing" and len(args) > 1 and args[1]) else None   # final words stay
        with self._queue:
            if key:
                self._pending = deque(p for p in self._pending if p[0] != key)
            self._pending.append((key, code))
            if len(self._pending) > 300:                            # a page that never loads
                self._pending.popleft()
            if self._worker is None:
                self._worker = threading.Thread(target=self._send_loop, daemon=True, name="page")
                self._worker.start()
            self._queue.notify_all()

    def flush(self):
        """The page is up: send everything that waited for it."""
        self.ready.set()

    def _send_loop(self):
        self.ready.wait()
        while True:
            with self._queue:
                self._busy = False
                self._queue.notify_all()
                self._queue.wait_for(lambda: self._pending)
                batch, self._pending, self._busy = self._pending, deque(), True
            code = "\n".join("try{%s}catch(e){console.error(e)}" % c for _, c in batch)
            try:
                self.window.run_js(code)                            # returns when the page has run it
            except Exception as e:
                log.warning(f"page: {type(e).__name__}")            # the message may quote what is written in the box

    def _sent(self, timeout):
        """Wait (shortly) until the page has everything."""
        with self._queue:
            return self._queue.wait_for(lambda: not self._pending and not self._busy, timeout)

    def _page_busy(self):
        with self._queue:
            return self._busy or bool(self._pending)

    def state(self, s):                     self.js("setState", s)
    def say(self, role, text):              self.js("say", role, text)
    def hearing(self, text, final=False):   self.js("hearing", text, bool(final))
    def action(self, text):                 self.js("action", text)
    def toast(self, text, kind="info"):     self.js("toast", text, kind)

    def level(self, v):
        """Microphone loudness 0..1; called for every sound chunk, so it is dropped when nobody can see it."""
        v = round(max(0.0, min(1.0, float(v))), 2)
        if self.shape_now in ("strip", "type") and v != self._last_level:
            self._last_level = v
            self.js("level", v)

    def settings(self):
        self.show_window()
        self.js("settings")

    def write(self):
        self.show_window()
        self.js("write")

    # ------------------------------------------------------------------ Windows
    @staticmethod
    def u32():
        """Our own user32 (other libraries change the argtypes of the shared one)."""
        if "user32" not in UI._dlls:
            import ctypes
            import ctypes.wintypes as w
            u, P, I = ctypes.WinDLL("user32"), ctypes.c_void_p, ctypes.c_int
            for name, res, args in (
                    ("GetForegroundWindow", P, []), ("GetShellWindow", P, []), ("FindWindowW", P, [w.LPCWSTR, w.LPCWSTR]),
                    ("SetForegroundWindow", w.BOOL, [P]), ("IsWindow", w.BOOL, [P]), ("IsHungAppWindow", w.BOOL, [P]),
                    ("SetProcessDPIAware", w.BOOL, []), ("IsWindowVisible", w.BOOL, [P]),
                    ("GetWindowTextLengthW", I, [P]), ("GetClassNameW", I, [P, w.LPWSTR, I]),
                    ("GetWindowThreadProcessId", w.DWORD, [P, P]), ("AttachThreadInput", w.BOOL, [w.DWORD, w.DWORD, w.BOOL]),
                    ("MonitorFromPoint", P, [w.POINT, w.DWORD]), ("MonitorFromWindow", P, [P, w.DWORD]),
                    ("GetMonitorInfoW", w.BOOL, [P, P]), ("GetCursorPos", w.BOOL, [P]), ("GetSystemMetrics", I, [I]),
                    ("GetWindowRect", w.BOOL, [P, P]), ("ShowWindow", w.BOOL, [P, I]),
                    ("SetWindowPos", w.BOOL, [P, P, I, I, I, I, w.UINT]), ("SetWindowRgn", I, [P, P, w.BOOL]),
                    ("SetWindowDisplayAffinity", w.BOOL, [P, w.DWORD]),
                    ("SetLayeredWindowAttributes", w.BOOL, [P, w.DWORD, w.BYTE, w.DWORD]),
                    ("GetWindowLongPtrW", ctypes.c_ssize_t, [P, I]),
                    ("SetWindowLongPtrW", ctypes.c_ssize_t, [P, I, ctypes.c_ssize_t]),
                    ("GetDC", P, [P]), ("ReleaseDC", I, [P, P]),
                    # used by sigi.apps
                    ("IsWindowEnabled", w.BOOL, [P]), ("IsIconic", w.BOOL, [P]), ("GetWindow", P, [P, w.UINT]),
                    ("InternalGetWindowText", I, [P, w.LPWSTR, I]), ("ShowWindowAsync", w.BOOL, [P, I]),
                    ("PostMessageW", w.BOOL, [P, w.UINT, w.WPARAM, w.LPARAM]), ("LockWorkStation", w.BOOL, []),
                    ("keybd_event", None, [w.BYTE, w.BYTE, w.DWORD, ctypes.c_size_t]),
                    ("GetDpiForWindow", w.UINT, [P]), ("GetDpiForSystem", w.UINT, []),
                    ("SetThreadDpiAwarenessContext", P, [P])):
                f = getattr(u, name, None)                          # the DPI ones are missing before Windows 10 1607
                if f is not None:
                    f.restype, f.argtypes = res, args
            UI._dlls["user32"] = u
        return UI._dlls["user32"]

    @staticmethod
    def _gdi():
        if "gdi32" not in UI._dlls:
            import ctypes
            import ctypes.wintypes as w
            g, P, I = ctypes.WinDLL("gdi32"), ctypes.c_void_p, ctypes.c_int
            for name, res, args in (
                    ("CreateRoundRectRgn", P, [I] * 6), ("CreateCompatibleDC", P, [P]), ("DeleteDC", w.BOOL, [P]),
                    ("CreateDIBSection", P, [P, P, w.UINT, P, P, w.DWORD]), ("SelectObject", P, [P, P]),
                    ("DeleteObject", w.BOOL, [P]), ("GdiFlush", w.BOOL, []),
                    ("StretchBlt", w.BOOL, [P, I, I, I, I, P, I, I, I, I, w.DWORD])):
                f = getattr(g, name)
                f.restype, f.argtypes = res, args
            UI._dlls["gdi32"] = g
        return UI._dlls["gdi32"]

    @contextlib.contextmanager
    def _physical(self):
        """Real pixels for this thread, also when screens have different scaling (the process itself is only system-aware)."""
        old, set_ = None, getattr(self.u32(), "SetThreadDpiAwarenessContext", None)
        if set_:
            old = set_(-4) or set_(-3)                              # per-monitor v2, or v1
        try:
            yield
        finally:
            if old:
                set_(old)

    def hwnd(self):
        if not self._h and OS == "Windows" and self.window:
            try:
                self._h = int(self.window.native.Handle.ToInt64())
            except Exception:
                h = self.u32().FindWindowW(None, APP_NAME)
                self._h = h if h and self._ours(h) else None
        return self._h

    def _ours(self, h):
        import ctypes
        from ctypes import wintypes
        pid = wintypes.DWORD()
        self.u32().GetWindowThreadProcessId(h, ctypes.byref(pid))
        return pid.value == os.getpid()

    def rect(self):
        """(left, top, right, bottom) of the window on the screen, or None."""
        if OS != "Windows" or not self.hwnd():
            return None
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        with self._physical():
            ok = self.u32().GetWindowRect(self.hwnd(), ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom) if ok else None

    @property
    def visible(self):
        return self.shape_now != "off" and not self._hidden

    def show_window(self, quietly=True):
        """Undo hide_window, without taking the keyboard. True if it was hidden."""
        was, self._hidden = self._hidden, False
        if was and OS == "Windows" and self.hwnd():
            self.u32().ShowWindow(self.hwnd(), 4)
        return was

    def hide_window(self):
        """Out of the way for a moment (a click is about to land under the box)."""
        self._hidden = True
        if OS == "Windows" and self.hwnd():
            self.u32().ShowWindow(self.hwnd(), 0)

    # ------------------------------------------------------------------ keyboard focus
    def _track(self):
        """Remember the window he works in. The taskbar and menus have no title and don't count."""
        u = self.u32()
        h = u.GetForegroundWindow()
        if h and h != self.prev and u.GetWindowTextLengthW(h) > 0 and not self._ours(h):
            self.prev = h
        return h

    def give_back(self):
        """If the box has the keyboard, return it to the window he works in."""
        if OS != "Windows":
            return
        u, h = self.u32(), self.hwnd()
        if h and u.GetForegroundWindow() == h:
            u.SetForegroundWindow(self.prev if self.prev and u.IsWindow(self.prev) else u.GetShellWindow())

    def _take_keyboard(self, h):
        u = self.u32()
        u.SetForegroundWindow(h)
        front = u.GetForegroundWindow()
        if front == h or not front:
            return
        # Windows refused: we weren't the last to get input. It judges the calling thread, so this one joins the front window's
        # input for a moment (never a hung one's: that would hang us too)
        a, me = u.GetWindowThreadProcessId(front, None), threading.get_native_id()
        if a and a != me and not u.IsHungAppWindow(front) and u.AttachThreadInput(me, a, True):
            try:
                u.SetForegroundWindow(h)
            finally:
                u.AttachThreadInput(me, a, False)

    # ------------------------------------------------------------------ placing the box
    def _screen_in_use(self):
        """(left, top, right, bottom, scale) of the usable part of the screen he is working on."""
        import ctypes
        from ctypes import wintypes as w

        class MI(ctypes.Structure):
            _fields_ = [("cb", w.DWORD), ("m", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]
        u, h = self.u32(), self.prev
        name = ctypes.create_unicode_buffer(32)
        if h and u.IsWindow(h):
            u.GetClassNameW(h, name, 32)
        if name.value and name.value not in ("Progman", "WorkerW"):
            mon = u.MonitorFromWindow(h, 2)
        else:                                                       # the desktop covers all screens: go by the mouse
            p = w.POINT()
            u.GetCursorPos(ctypes.byref(p))
            mon = u.MonitorFromPoint(p, 2)
        i = MI()
        i.cb = ctypes.sizeof(i)
        u.GetMonitorInfoW(mon, ctypes.byref(i))
        return i.work.left, i.work.top, i.work.right, i.work.bottom, self._scale(mon)

    def _scale(self, mon):
        try:
            import ctypes
            x, y = ctypes.c_uint(), ctypes.c_uint()
            if "shcore" not in UI._dlls:
                UI._dlls["shcore"] = ctypes.WinDLL("shcore")
            if UI._dlls["shcore"].GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(x), ctypes.byref(y)) == 0 and x.value:
                return x.value / 96
        except Exception:
            pass
        get = getattr(self.u32(), "GetDpiForSystem", None)
        return ((get() if get else 0) or 96) / 96

    @staticmethod
    def place(mode, height, area, low=False):
        """Where the window goes: (x, y, width, height). low = at the bottom edge. Pure."""
        l, t, r, b, k = area
        if mode == "sheet":
            w, h, y = round(SHEET[0] * k), min(round(SHEET[1] * k), b - t), round(40 * k)
            y = t + min(y, max(0, b - t - h))
        else:
            w, h, y = round(WIDE * k), round(max(60, min(TALL, int(height or 100))) * k), t
            y = b - max(h, round(176 * k)) if low else t            # up to three lines grow without moving the top
        return (l + r - w) // 2, y, w, h

    def make_way(self, marks):
        """He can't see or click what the box covers (tabs, the address bar): while marks are there it waits at the bottom."""
        if self.shape_now not in ("strip", "type") or not self._area:
            return

        def covers(low):
            x, y, w, h = self.place("strip", max(150, self._height), self._area, low)      # the answer makes it taller
            return any(m["x"] < x + w and x < m["x"] + m["w"] and m["y"] < y + h and y < m["y"] + m["h"] for m in marks)
        with self._lock:
            low = covers(False) and not covers(True)
            if low != self._low:
                self._low = low
                self.shape(self.shape_now, self._height)

    def dress(self):
        """Once, when the window exists: off the taskbar, no frame, not in screenshots, parked outside the screen."""
        if OS != "Windows":
            return
        try:
            import ctypes
            u, h = self.u32(), self.hwnd()
            with self._lock:
                u.ShowWindow(h, 0)                                  # the taskbar notices the new style only this way
                u.SetWindowLongPtrW(h, GWL_EXSTYLE, u.GetWindowLongPtrW(h, GWL_EXSTYLE) & ~APPWINDOW | TOOLWINDOW | NOACTIVATE)
                if not os.environ.get("SIGI_VISIBLE"):              # (the build server photographs it)
                    self.unseen = CAN_HIDE and bool(u.SetWindowDisplayAffinity(h, 0x11))
                    if not self.unseen:                             # before Windows 10 2004: plain and slightly see-through
                        log.info("no live glass on this Windows")
                        u.SetWindowLongPtrW(h, GWL_EXSTYLE, u.GetWindowLongPtrW(h, GWL_EXSTYLE) | LAYERED)
                        u.SetLayeredWindowAttributes(h, 0, 238, 2)
                dwm = ctypes.WinDLL("dwmapi")
                dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
                for attr in (2, 33):                                # no system shadow, no rounding: the page draws its own
                    dwm.DwmSetWindowAttribute(h, attr, ctypes.byref(ctypes.c_int(1)), 4)
                if self.shape_now == "off":                         # (the page may already have opened the welcome)
                    self._park()
                if not self._hidden:
                    u.ShowWindow(h, 4)
                if self.shape_now not in ("type", "sheet"):
                    self.give_back()                                # starting up took the keyboard
        except Exception:
            log.exception("window")
        threading.Thread(target=self._glass_loop, daemon=True, name="glass").start()

    def _park(self):
        u = self.u32()
        x = min(-6000, u.GetSystemMetrics(76) - 3000)               # left of the leftmost screen; comes back at once
        u.SetWindowPos(self.hwnd(), None, x, 0, WIDE, 100, SWP_NOZORDER | SWP_NOACTIVATE)

    def shape(self, mode, height=100):
        """off = nowhere to be seen; strip / type = the glass box at the top; sheet = settings. height in page pixels."""
        if mode not in MODES:
            return
        if OS != "Windows" or not self.hwnd():
            self.shape_now = mode
            return
        self._asked = mine = object()
        with self._lock:
            if self._asked is not mine:                             # a newer call came while this one waited
                return
            try:
                with self._physical():
                    self._shape(mode, height)
            except Exception:
                log.exception("shape")
        self._wake.set()

    def _shape(self, mode, height):
        import ctypes
        u, h = self.u32(), self.hwnd()
        was, self.shape_now = self.shape_now, mode
        self._track()
        typing, typed = mode in ("type", "sheet"), was in ("type", "sheet")
        if mode == "off":
            self._low = False
            self._placed = self._last_view = None
            self._last_level = -1.0
            self.give_back()
            self._no_activate(True)
            self._park()
            return
        if was == "off" or not self._area:
            self._area = self._screen_in_use()
        self._height = int(height or 100)
        spot = self.place(mode, height, self._area, self._low)
        if (mode, spot) == self._placed:
            return
        self._placed = (mode, spot)
        if mode != "sheet":
            old, self._spot = self._spot, (spot[0], spot[1], self._area[4])
            if was in ("off", "sheet") or old != self._spot:
                try:
                    self._see_through(always=True)                  # the glass is ready before anyone sees it
                    self._sent(0.08)
                except Exception as e:
                    log.warning(f"glass: {e}")
        if not typing and typed:
            self.give_back()
        self._no_activate(not typing)
        take = typing and not typed                                 # growing while he types must not grab it again
        for _ in range(2 if was == "off" else 1):                   # crossing to another scaling may resize it once
            u.SetWindowPos(h, ctypes.c_void_p(-1), *spot, SWP_NOACTIVATE)
        self._round(h, spot, mode)
        if self._hidden and was == "off":
            self.show_window()
        if take:
            self._take_keyboard(h)

    def _no_activate(self, on):
        u, h = self.u32(), self.hwnd()
        style = u.GetWindowLongPtrW(h, GWL_EXSTYLE)
        new = style | NOACTIVATE if on else style & ~NOACTIVATE
        if new != style:
            u.SetWindowLongPtrW(h, GWL_EXSTYLE, new)

    def _round(self, h, spot, mode):
        """Round corners for the settings and for the plain look; the glass itself needs none."""
        rgn = None
        if mode == "sheet" or not (self.unseen or os.environ.get("SIGI_VISIBLE")):
            u, k = self.u32(), self._area[4]
            get = getattr(u, "GetDpiForWindow", None)
            own = ((get(h) if get else 0) or 96 * k) / 96           # a region is in the window's own pixels
            w, t, c = round(spot[2] * own / k), round(spot[3] * own / k), round(36 * own)
            rgn = self._gdi().CreateRoundRectRgn(0, 0, w + 1, t + 1, c, c)
        self.u32().SetWindowRgn(h, rgn, True)

    # ------------------------------------------------------------------ glass
    def _grab(self, x, y, k):
        """The screen behind the box, pixel for pixel: the page shows it around the glass, where any softness would be seen.
        Copies only that part (ImageGrab copies all screens)."""
        import ctypes
        from PIL import Image
        u, g, w, h = self.u32(), self._gdi(), round(WIDE * k), round(TALL * k)
        head = (ctypes.c_uint32 * 10)(40, w, (-h) & 0xFFFFFFFF, 1 | 32 << 16)      # BITMAPINFOHEADER, top row first
        bits, dc = ctypes.c_void_p(), u.GetDC(None)
        mem = bmp = old = None
        try:
            mem = g.CreateCompatibleDC(dc)
            bmp = g.CreateDIBSection(dc, head, 0, ctypes.byref(bits), None, 0)
            if not mem or not bmp:
                raise OSError("no bitmap")
            old = g.SelectObject(mem, bmp)
            if not g.StretchBlt(mem, 0, 0, w, h, dc, x, y, w, h, 0xCC0020):
                raise OSError("the screen can't be copied now")     # locked, or an administrator prompt
            g.GdiFlush()
            return Image.frombytes("RGB", (w, h), ctypes.string_at(bits, w * h * 4), "raw", "BGRX")
        finally:
            if old:
                g.SelectObject(mem, old)
            if bmp:
                g.DeleteObject(bmp)
            if mem:
                g.DeleteDC(mem)
            u.ReleaseDC(None, dc)

    def _see_through(self, always=False):
        """Send the page what is behind it, if that changed. The page blurs it, and that is the glass."""
        from PIL import ImageChops, ImageStat
        img = self._grab(*self._spot)
        small = img.convert("L").reduce(max(1, img.width // 72))
        last = self._last_view
        if not always and last is not None and ImageChops.difference(small, last).getextrema()[1] < 6:
            return False
        self._last_view = small
        dark = self._dark = ImageStat.Stat(small.crop((0, 0, small.width, small.height // 2))).mean[0] < (135 if self._dark else 105)
        if not self.unseen and not os.environ.get("SIGI_VISIBLE"):
            self.js("behind", None, dark)                           # the plain look only needs to know light or dark
            return True
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=90, subsampling=0)
        self.js("behind", base64.b64encode(buf.getvalue()).decode(), dark)
        return True

    def _glass_tick(self, delay):
        """One round; returns how long to wait for the next one."""
        if not self.visible or self.shape_now == "sheet":
            self._track()
            return 0.5
        if self.shape_now == "strip" and self._track() == self.hwnd():
            with self._lock:
                if self.shape_now == "strip":
                    self.give_back()                                # a click on the box must not take the keyboard
        if not self.unseen:
            return 0.5
        if self._page_busy():                                   # the page is still busy with the last one
            return 0.1
        with self._lock, self._physical():
            changed = self.visible and self.shape_now != "sheet" and self._see_through()
        return 0.1 if changed else min(0.4, delay + 0.05)           # nothing moves behind it: look less often

    def _glass_loop(self):
        delay = 0.5
        while True:
            if self._wake.wait(delay):
                self._wake.clear()
                delay = 0.1
                time.sleep(delay)
            try:
                delay = self._glass_tick(delay)
            except Exception as e:
                log.warning(f"glass: {e}")
                delay = 2

    # ------------------------------------------------------------------ start
    def create(self, api):
        import webview
        if OS == "Windows":
            try:
                self.u32().SetProcessDPIAware()                     # pywebview does it too late: the tray icon has a window by then
                self._track()                                       # so the keyboard can go back after the start
            except Exception as e:
                log.warning(f"window: {e}")
        self.window = webview.create_window(
            APP_NAME, url=str(HERE / "sigi" / "hud.html"), js_api=api,
            x=-6000, y=0, width=WIDE, height=100, min_size=(60, 60), background_color="#e9edf2",
            frameless=True, easy_drag=False, on_top=True, shadow=False)
        self.window.events.shown += lambda: self.dress()
        return self.window

    def start(self, func=None):
        """Runs the window until it is closed; func runs next to it in its own thread."""
        import webview
        if OS == "Windows":
            from webview.platforms import winforms
            if not winforms.is_chromium:                            # the old Explorer engine can't show the page at all
                raise RuntimeError("WebView2 is missing")
        # one folder for the browser's files: by default each start leaves a new one in Temp.
        # private: WebView2 runs InPrivate, so nothing typed is kept for autofill
        webview.start(func, debug=False, private_mode=True, storage_path=str(DATA_DIR / "webview"))


ui = UI()
create, start = ui.create, ui.start
