"""Windows bits around the assistant: tray icon, one copy at a time, start with Windows, hotkey, updates."""
import contextlib
import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from sigi.core import APP_ID, FROZEN, HERE, OS, UPDATE_REPO, VERSION, log, no_window

_tray = None
_handles = {}          # mutex / event handles: kept open for as long as the program lives


def _call(fn):
    """Run a callback from the tray / hotkey / signal without letting it kill that thread."""
    try:
        fn()
    except Exception:
        log.exception("callback")


# ------------------------------------------------------------------ tray
def start_tray(on_settings, on_write, on_quit):
    """Icon next to the clock. Returns the icon, or None when there is no tray."""
    global _tray
    try:
        import pystray
        from PIL import Image

        def quit_(icon, item):
            remove_tray()
            _call(on_quit)

        icon = pystray.Icon("JARVIS", Image.open(str(HERE / "assets" / "jarvis.ico")), 'סיגי - מקשיב ל"היי סיגי"',
                            menu=pystray.Menu(
                                pystray.MenuItem("הגדרות", lambda icon, item: _call(on_settings), default=True),
                                pystray.MenuItem("כתוב לסיגי", lambda icon, item: _call(on_write)),
                                pystray.MenuItem("יציאה", quit_)))
        icon.run_detached()
        _tray = icon
        return icon
    except Exception as e:
        log.warning(f"tray icon unavailable: {e}")
        return None


def remove_tray():
    """Take the icon away now, before os._exit: icon.stop() only asks for it, and a dead icon would stay by the clock."""
    if _tray:
        _call(lambda: setattr(_tray, "visible", False))


# ------------------------------------------------------------------ one copy at a time
def _kernel32():
    """Private copy, so argtypes and last-error are not shared with other modules."""
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes, k.CreateMutexW.restype = [w.LPVOID, w.BOOL, w.LPCWSTR], w.HANDLE
    k.CreateEventW.argtypes, k.CreateEventW.restype = [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR], w.HANDLE
    k.SetEvent.argtypes = [w.HANDLE]
    k.WaitForSingleObject.argtypes, k.WaitForSingleObject.restype = [w.HANDLE, w.DWORD], w.DWORD
    k.GetCurrentThreadId.restype = w.DWORD
    return k


def _open_event(k):
    """Auto-reset event; a signal sent before the first copy starts watching is kept, not lost."""
    if "event" not in _handles:
        _handles["event"] = k.CreateEventW(None, False, False, f"Local\\{APP_ID}.open")
    return _handles["event"]


def already_running():
    """True when another copy has the microphone. The mutex name is shared with the old versions."""
    if OS != "Windows":
        return False
    try:
        k = _kernel32()
        ctypes.set_last_error(0)
        _handles["mutex"] = k.CreateMutexW(None, False, f"Global\\{APP_ID}")
        err = ctypes.get_last_error()
        _open_event(k)
        return err in (183, 5)           # already exists / exists but belongs to someone else
    except Exception as e:
        log.warning(f"single instance: {e}")
        return False


def signal_first():
    """Second launch: ask the running copy to open its settings."""
    if OS != "Windows":
        return False
    try:
        try:
            ctypes.WinDLL("user32").AllowSetForegroundWindow(ctypes.c_uint32(0xFFFFFFFF))
        except Exception:
            pass                         # only affects whether the sheet comes to the front
        k = _kernel32()
        return bool(k.SetEvent(_open_event(k)))
    except Exception as e:
        log.warning(f"signal: {e}")
        return False


def watch_signal(callback):
    """First copy: run callback each time the program is launched again."""
    if OS != "Windows":
        return None

    def loop():
        try:
            k = _kernel32()
            event = _open_event(k)
            while event and k.WaitForSingleObject(event, 0xFFFFFFFF) == 0:
                _call(callback)
        except Exception as e:
            log.warning(f"signal watch: {e}")
    t = threading.Thread(target=loop, name="signal", daemon=True)
    t.start()
    return t


# ------------------------------------------------------------------ start with Windows
def _shortcut_path():
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/JARVIS.lnk"


def _shortcut_target():
    """(program, arguments, folder, icon) of the Startup shortcut."""
    if FROZEN:
        return sys.executable, "--background", str(Path(sys.executable).parent), sys.executable
    py = Path(sys.executable)
    if py.name.lower() == "python.exe":
        py = py.with_name("pythonw.exe")
    return str(py), f'"{HERE / "sigi_main.py"}" --background', str(HERE), str(HERE / "assets" / "jarvis.ico")


def set_start_with_windows(on):
    """Create / remove the Startup shortcut. True when it is as asked."""
    if OS != "Windows":
        return False
    try:
        lnk = _shortcut_path()
        if not on:
            lnk.unlink(missing_ok=True)
            return True
        target, args, folder, icon = _shortcut_target()
        if lnk.exists():                 # already right: skip PowerShell, which takes about a second
            data = lnk.read_bytes()
            if all(s.encode("utf-16-le") in data for s in (args, folder, icon)):
                return True
        q = lambda s: "'" + str(s).replace("'", "''") + "'"
        ps = (f"$ErrorActionPreference='Stop';$s=(New-Object -ComObject WScript.Shell).CreateShortcut({q(lnk)});"
              f"$s.TargetPath={q(target)};$s.Arguments={q(args)};$s.WorkingDirectory={q(folder)};"
              f"$s.IconLocation={q(icon)};$s.Save()")
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        r = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", ps],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=20, creationflags=no_window())
        if r.returncode:
            log.warning(f"startup shortcut: {r.stderr[-300:]!r}")
        return r.returncode == 0
    except Exception as e:
        log.warning(f"startup shortcut: {e}")
        return False


# ------------------------------------------------------------------ global hotkey
_MODS = {"alt": 1, "ctrl": 2, "control": 2, "shift": 4, "win": 8}
_KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "backspace": 0x08, "insert": 0x2D, "delete": 0x2E,
         "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
         "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
         **{f"f{i}": 0x6F + i for i in range(1, 25)}}


def parse_hotkey(combo):
    """"ctrl+alt+space" -> (mods, vk). ValueError when it is not one key with a modifier (F-keys may stand alone)."""
    mods, vk = 0, None
    for part in str(combo).lower().split("+"):
        part = part.strip()
        if part in _MODS:
            mods |= _MODS[part]
            continue
        key = _KEYS.get(part) or (ord(part.upper()) if re.fullmatch(r"[a-z0-9]", part) else None)
        if key is None or vk is not None:
            raise ValueError(f"bad hotkey: {combo!r}")
        vk = key
    if vk is None or not (mods & ~4 or 0x70 <= vk <= 0x87):      # shift+letter alone is ordinary typing
        raise ValueError(f"bad hotkey: {combo!r}")
    return mods, vk


def _user32():
    from ctypes import wintypes as w
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.RegisterHotKey.argtypes = [w.HWND, ctypes.c_int, w.UINT, w.UINT]
    u.UnregisterHotKey.argtypes = [w.HWND, ctypes.c_int]
    u.GetMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT]
    u.PeekMessageW.argtypes = [ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT]
    u.PostThreadMessageW.argtypes = [w.DWORD, w.UINT, w.WPARAM, w.LPARAM]
    return u


class Hotkey:
    """System-wide key. `.ok` is False when the combination is invalid or another program holds it; "" = off (ok)."""
    WM_QUIT, WM_HOTKEY, NOREPEAT = 0x12, 0x312, 0x4000

    def __init__(self, combo, callback):
        self.combo, self.callback, self.ok = combo or "", callback, True
        self._thread, self._tid, self._lock = None, 0, threading.RLock()

    def start(self):
        with self._lock:
            self.stop()
            self.ok = True
            if not self.combo:
                return True
            try:
                mods, vk = parse_hotkey(self.combo)
            except ValueError as e:
                log.warning(str(e))
                self.ok = False
                return False
            if OS != "Windows":
                self.ok = False
                return False
            self.ok = False
            ready = threading.Event()
            self._thread = threading.Thread(target=self._loop, args=(mods, vk, ready), name="hotkey", daemon=True)
            self._thread.start()
            ready.wait(3)
            return self.ok

    def stop(self):
        with self._lock:
            t, self._thread = self._thread, None
            if t and t.is_alive():
                _user32().PostThreadMessageW(self._tid, self.WM_QUIT, 0, 0)
                t.join(2)

    def set(self, combo):
        with self._lock:
            self.combo = combo or ""
            return self.start()

    def _loop(self, mods, vk, ready):
        try:
            from ctypes import wintypes as w
            u, msg = _user32(), w.MSG()
            self._tid = _kernel32().GetCurrentThreadId()
            u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)     # makes the queue, so stop() always arrives
            # a hotkey belongs to the thread that registered it: register, wait and release all here
            self.ok = bool(u.RegisterHotKey(None, 1, mods | self.NOREPEAT, vk))
            if not self.ok:
                log.warning(f"hotkey {self.combo} is taken")
                return
            ready.set()
            try:
                while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == self.WM_HOTKEY:
                        threading.Thread(target=_call, args=(self.callback,), daemon=True).start()
            finally:
                u.UnregisterHotKey(None, 1)
        except Exception as e:
            self.ok = False
            log.warning(f"hotkey: {e}")
        finally:
            ready.set()


# ------------------------------------------------------------------ updates
SETUP = "JARVIS-Setup.exe"
MAX_SIZE = 1 << 30
_updating = threading.Lock()


def _vtuple(v):
    """"11.0" -> (11,), so that 11 and 11.0 are the same version. () when it is not a version."""
    v = str(v).strip().lstrip("vV")
    if not re.fullmatch(r"\d+(\.\d+)*", v):
        return ()
    t = [int(x) for x in v.split(".")]
    while t and not t[-1]:
        t.pop()
    return tuple(t)


def _is_github(url):
    u = urlsplit(str(url))
    host = u.hostname or ""
    return u.scheme == "https" and (host == "github.com" or host.endswith(".githubusercontent.com"))


def _latest():
    """{version, url, size, sha256} of the newest release, or None when it has no installer."""
    import httpx
    try:
        r = httpx.get(f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
                      headers={"Accept": "application/vnd.github+json"}, timeout=12, follow_redirects=True)
        if r.status_code == 200:
            d = r.json()
            a = next((a for a in d.get("assets", []) if a.get("name", "").lower() == SETUP.lower()), None)
            if not a:
                return None
            digest = str(a.get("digest") or "")
            return {"version": d.get("tag_name", "").lstrip("vV"), "url": a["browser_download_url"],
                    "size": int(a.get("size") or 0),
                    "sha256": digest[7:].lower() if digest.startswith("sha256:") else ""}
        log.warning(f"releases api said {r.status_code}")
    except httpx.HTTPError as e:
        log.warning(f"releases api: {e}")
    # the API allows 60 questions an hour per address; the web page redirects to the newest tag without a limit
    base = f"https://github.com/{UPDATE_REPO}/releases"
    r = httpx.get(f"{base}/latest", timeout=12, follow_redirects=False)
    m = re.search(r"/releases/tag/(v?([\d.]+))$", r.headers.get("location", ""))
    if not m:
        raise RuntimeError(f"GitHub said {r.status_code}")
    return {"version": m[2], "url": f"{base}/download/{m[1]}/{SETUP}", "size": 0, "sha256": ""}


def check_update():
    """{ok, current, latest, available, installer?}"""
    try:
        rel = _latest()
        if not rel or not _vtuple(rel["version"]):
            return {"ok": True, "current": VERSION, "latest": VERSION, "available": False}
        return {"ok": True, "current": VERSION, "latest": rel["version"],
                "available": _vtuple(rel["version"]) > _vtuple(VERSION), "installer": rel}
    except Exception as e:
        log.warning(f"update check: {e}")
        return {"ok": False, "current": VERSION, "latest": VERSION, "available": False,
                "error": "לא הצלחתי לבדוק אם יש עדכון. בדוק את האינטרנט ונסה שוב."}


def _download(rel, dest):
    """Save the installer; raises unless it came from GitHub over https and arrived whole."""
    import httpx
    if not _is_github(rel["url"]):
        raise ValueError("installer is not on GitHub")
    done, sha = 0, hashlib.sha256()
    with httpx.stream("GET", rel["url"], timeout=60, follow_redirects=True) as r:
        if not all(_is_github(x.url) for x in [*r.history, r]):
            raise ValueError("download left GitHub")
        r.raise_for_status()
        size = rel.get("size") or int(r.headers.get("content-length") or 0)
        if not 0 < size <= MAX_SIZE:
            raise ValueError(f"unknown installer size: {size}")
        with open(dest, "wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                done += len(chunk)
                if done > size:
                    break
                sha.update(chunk)
                f.write(chunk)
    if done != size:
        raise ValueError(f"wrong size: {done} of {size}")
    if rel.get("sha256") and sha.hexdigest() != rel["sha256"]:
        raise ValueError("wrong checksum")
    with open(dest, "rb") as f:
        if f.read(2) != b"MZ":
            raise ValueError("not a program")


def _clean_env():
    """The installer starts the new program; it must not inherit PyInstaller's notes about this one."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI_", "_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _exit_soon():
    """Leave after the page got its answer; the installer replaces our files and starts Sigi again."""
    def go():
        time.sleep(1.5)
        try:
            remove_tray()
        finally:
            os._exit(0)
    threading.Thread(target=go, daemon=True).start()


def update_now():
    """Download the newest installer, check it, run it silently and exit. {ok, error?}"""
    if OS != "Windows":
        return {"ok": False, "error": "העדכון עובד רק ב-Windows"}
    if not _updating.acquire(blocking=False):
        return {"ok": False, "error": "העדכון כבר בדרך."}
    folder, started = None, False
    try:
        info = check_update()
        if not info["ok"]:
            return {"ok": False, "error": info["error"]}
        if not info["available"]:
            return {"ok": False, "error": "זו הגרסה הכי חדשה."}
        for old in Path(tempfile.gettempdir()).glob("sigi-update-*"):
            shutil.rmtree(old, ignore_errors=True)
        # a new private folder: an installer loads DLLs lying next to it, so never run it from Downloads or Temp itself
        folder = Path(tempfile.mkdtemp(prefix="sigi-update-"))
        setup = folder / SETUP
        _download(info["installer"], setup)
        with contextlib.suppress(Exception):     # PyInstaller's DLL folder is inherited; the installer must not load from it
            _kernel32().SetDllDirectoryW(None)
        subprocess.Popen([str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0), env=_clean_env(), close_fds=True)
        log.info(f"updating {VERSION} -> {info['latest']}")
        started = True                   # keep the lock: a second click must not start a second installer
        _exit_soon()
        return {"ok": True}
    except Exception as e:
        log.warning(f"update: {e}")
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
        return {"ok": False, "error": "העדכון לא הצליח. בדוק את האינטרנט ונסה שוב."}
    finally:
        if not started:
            _updating.release()
