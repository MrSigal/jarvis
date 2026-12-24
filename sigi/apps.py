"""Programs, sites, windows, sound and power. The commonest Hebrew commands run from here instantly, without AI."""
import ctypes
import difflib
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
import uuid
import webbrowser
from contextlib import contextmanager
from pathlib import Path

from sigi.core import OS, log, no_window

# ---------------------------------------------------------------- what Sigi knows by name
# English key: (Hebrew names, other names in the Start menu, direct launch, other process names, web address).
# Only what people ask for all the time: the brain finds everything else by its real name.
KNOWN = {
    "chrome": ("כרום|קרום|גוגל כרום", "google chrome", "chrome.exe", "", ""),
    "edge": ("אדג'|מיקרוסופט אדג'", "microsoft edge", "msedge.exe", "msedge", ""),
    "firefox": ("פיירפוקס", "", "firefox.exe", "", ""),
    "notepad": ("פנקס רשימות|נוטפד", "", "notepad.exe", "", ""),
    "calculator": ("מחשבון", "calc", "calc.exe", "calculatorapp", ""),
    "explorer": ("סייר קבצים", "file explorer|files", "explorer.exe", "", ""),
    "paint": ("צייר|פיינט", "", "mspaint.exe", "mspaint", ""),
    "word": ("וורד|מיקרוסופט וורד", "microsoft word", "winword.exe", "winword", ""),
    "excel": ("אקסל|מיקרוסופט אקסל", "microsoft excel", "excel.exe", "", ""),
    "powerpoint": ("פאוורפוינט|פאואר פוינט", "microsoft powerpoint", "powerpnt.exe", "powerpnt", ""),
    "outlook": ("אאוטלוק|אווטלוק", "outlook (classic)", "outlook.exe", "olk", ""),
    "settings": ("הגדרות|הגדרות מחשב|הגדרות של מחשב|הגדרות ווינדוס", "", "ms-settings:", "systemsettings", ""),
    "task manager": ("מנהל משימות", "", "taskmgr.exe", "taskmgr", ""),
    "cmd": ("שורת פקודה", "command prompt", "cmd.exe", "", ""),
    "terminal": ("טרמינל", "windows terminal", "wt.exe", "windowsterminal", ""),
    "camera": ("מצלמה", "", "microsoft.windows.camera:", "windowscamera", ""),
    "photos": ("תמונות", "", "ms-photos:", "microsoft.photos", ""),
    "clock": ("שעון", "", "ms-clock:", "time", ""),
    "downloads": ("הורדות|תיקיית הורדות|תיקייה של ההורדות", "", "shell:Downloads", "", ""),
    "documents": ("מסמכים|תיקיית מסמכים", "", "shell:Personal", "", ""),
    "recycle bin": ("סל מחזור", "", "shell:RecycleBinFolder", "", ""),
    "spotify": ("ספוטיפיי", "", "", "", "open.spotify.com"),
    "whatsapp": ("וואטסאפ|וואצאפ|ווטסאפ|ווצאפ", "", "", "whatsapp.root", "web.whatsapp.com"),
    "telegram": ("טלגרם", "telegram desktop", "", "", "web.telegram.org"),
    "discord": ("דיסקורד", "", "", "", "discord.com/app"),
    "zoom": ("זום", "zoom workplace", "", "", "app.zoom.us/wc/home"),
    "teams": ("טימס", "microsoft teams", "", "ms-teams", "teams.microsoft.com"),
    "netflix": ("נטפליקס", "", "", "", "www.netflix.com"),
    "claude": ("קלוד", "", "", "", "claude.ai"),
    "chatgpt": ("צ'אט ג'יפיטי|צ'אט ג'י פי טי|צ'אט gpt", "", "", "", "chatgpt.com"),
    "steam": ("סטים", "", "", "steamwebhelper", ""),
    "minecraft": ("מיינקראפט", "minecraft launcher", "", "minecraftlauncher", ""),
    "roblox": ("רובלוקס", "roblox player", "", "robloxplayerbeta", ""),
}
SITES = {
    "youtube": ("יוטיוב", "www.youtube.com"), "google": ("גוגל", "www.google.com"),
    "gmail": ("ג'ימייל|ג'מייל", "mail.google.com"), "facebook": ("פייסבוק", "www.facebook.com"),
    "instagram": ("אינסטגרם|אינסטגראם|אינסטה", "www.instagram.com"), "tiktok": ("טיקטוק", "www.tiktok.com"),
    "wikipedia": ("ויקיפדיה", "he.wikipedia.org"), "ynet": ("וויינט", "www.ynet.co.il"),
    "waze": ("וייז", "www.waze.com/live-map"), "google maps": ("גוגל מפות|גוגל מפס|מפות", "www.google.com/maps"),
    "google drive": ("גוגל דרייב|דרייב", "drive.google.com"), "google translate": ("גוגל טרנסלייט|תרגום גוגל", "translate.google.com"),
    "google calendar": ("יומן גוגל", "calendar.google.com"),
}
# Words that also mean something inside another program ("close the settings"): if no such window is open, ask the brain.
GENERIC = {"settings", "camera", "photos", "clock", "terminal", "calculator", "downloads", "documents", "recycle bin",
           "explorer", "powerpoint", "google maps"}
BROWSERS = {"chrome", "msedge", "firefox", "opera", "brave", "vivaldi"}
PROTECTED = {"msedgewebview2", "svchost", "csrss", "winlogon", "lsass", "dwm", "system", "services", "smss", "wininit",
             "fontdrvhost", "conhost", "sihost", "ctfmon", "searchhost", "startmenuexperiencehost",
             "shellexperiencehost", "textinputhost", "lockapp", "logonui"}
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
                 "XamlExplorerHostIslandWindow", "TopLevelWindowForOverflowXamlIsland"}
FOLDER_CLASSES = {"CabinetWClass", "ExploreWClass"}


def _norm(s):
    """Letters and digits only, doubled vav/yod as one: spelling differences the recogniser makes do not matter."""
    s = re.sub(r"[^a-z0-9\u05d0-\u05ea]+", "", (s or "").lower())
    return s.replace("וו", "ו").replace("יי", "י")


def _key(s):
    """Like _norm, also without ה before a word: "סייר הקבצים" is "סייר קבצים"."""
    return _norm(re.sub(r"(?<![\w'])ה+(?=\w)", "", s or ""))


_NAMES = {_key(n): key for table in (KNOWN, SITES) for key, row in table.items()
          for n in (key, *row[0].split("|"), *(row[1].split("|") if table is KNOWN else ())) if n}


def known(name):
    """Key in KNOWN or SITES for exactly this name, or None."""
    return _NAMES.get(_key(name))


# ---------------------------------------------------------------- matching names, also across alphabets
_HE = {"ב": "b", "פ": "p", "ף": "p", "כ": "k", "ך": "k", "ק": "k", "ח": "k", "ג": "g", "ד": "d", "ט": "t", "ת": "t",
       "ס": "s", "ש": "s", "צ": "s", "ץ": "s", "ז": "s", "ר": "r", "ל": "l", "מ": "m", "ם": "m", "נ": "n", "ן": "n"}
_EN = {"b": "b", "v": "b", "p": "p", "f": "p", "k": "k", "q": "k", "c": "k", "g": "g", "j": "g", "d": "d", "t": "t",
       "s": "s", "z": "s", "x": "ks", "r": "r", "l": "l", "m": "m", "n": "n"}


def _skeleton(word):
    """How a word sounds, consonants only: "בלנדר" and "Blender" both give "blndr"."""
    w = word.lower()
    if re.search(r"[א-ת]", w):
        w = re.sub(r"^וו?|וו", "ב", w)
        out = "".join(_HE.get(c, c if c.isdigit() else "") for c in w)
    else:
        for a, b in (("sch", "s"), ("tch", "s"), ("sh", "s"), ("ch", "s"), ("ph", "f"), ("ck", "k")):
            w = w.replace(a, b)
        w = re.sub(r"^w", "v", re.sub(r"c(?=[eiy])", "s", w))
        out = "".join(_EN.get(c, c if c.isdigit() else "") for c in w)
    return re.sub(r"(.)\1+", r"\1", out)


def _words(s):
    return [w for w in re.split(r"[^a-z0-9\u05d0-\u05ea']+", (s or "").lower()) if w]


def _score(query, name):
    """0..1: is `name` what was meant by `query`? 1 = same, 0.9+ = whole words of it, lower = sounds or looks like it."""
    q, n = _norm(query), _norm(name)
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    words = _words(name)
    if len(q) >= 3:
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                if _norm("".join(words[i:j])) == q:
                    return 0.95 if i == 0 else 0.9
    he = [bool(re.search(r"[א-ת]", x)) for x in (q, n)]
    if he[0] == he[1]:
        r = difflib.SequenceMatcher(None, q, n).ratio()
        return r * 0.9 if min(len(q), len(n)) >= 4 and r >= 0.82 else 0.0
    sq = "".join(map(_skeleton, _words(query)))
    parts = [_skeleton(w) for w in words]
    sn = "".join(parts)
    if len(sq) < 3 or not sn:
        return 0.85 if len(sq) == 2 and sq == sn else 0.0
    if sq == sn:
        return 0.88
    if any(sq == "".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, len(parts) + 1)):
        return 0.84
    r = difflib.SequenceMatcher(None, sq, sn).ratio()
    return r * 0.85 if len(sq) >= 4 and sq[0] == sn[0] and r >= 0.85 else 0.0


# ---------------------------------------------------------------- what is installed
_INDEX = {"items": [], "t": 0.0, "full": False}          # items: [(name, what os.startfile gets)]
_index_lock = threading.Lock()
_SKIP = re.compile(r"uninstall|unins\d|\bהסר[תה]?\b|read ?me|release notes|\bhelp\b|documentation|website", re.I)


def _powershell(command, timeout, stop=None):
    """The finished process; None when the event `stop` ended it in the middle."""
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command
    p = subprocess.Popen([str(exe), "-NoProfile", "-NonInteractive", "-Command", command], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace", creationflags=no_window())
    end = time.monotonic() + timeout
    while True:
        try:
            out, err = p.communicate(timeout=0.05)
            return subprocess.CompletedProcess(p.args, p.returncode, out, err)
        except subprocess.TimeoutExpired:
            stopped = stop is not None and stop.is_set()
            if stopped or time.monotonic() >= end:
                p.kill()
                if stopped:
                    return None
                raise


def _shortcuts():
    env = os.environ.get
    menus = [Path(env(v)) / "Microsoft/Windows/Start Menu/Programs" for v in ("APPDATA", "PROGRAMDATA") if env(v)]
    desks = [Path(env("PUBLIC", "")) / "Desktop"]
    try:                                                 # the real desktop, also when OneDrive moved it
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
            desks.append(Path(winreg.QueryValueEx(k, "Desktop")[0]))
    except (ImportError, OSError):
        desks.append(Path.home() / "Desktop")
    out = []
    for root, pattern in [(m, "**/*") for m in menus] + [(d, "*") for d in desks]:
        try:
            out += [(p.stem, str(p)) for p in root.glob(pattern) if p.suffix.lower() in (".lnk", ".url", ".exe")]
        except OSError:
            pass
    return out


def _steam_games(steam=None):
    out = []
    try:
        if steam is None:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                steam = winreg.QueryValueEx(k, "SteamPath")[0]
        steam = Path(steam)
        libs, vdf = {steam}, steam / "steamapps/libraryfolders.vdf"
        if vdf.exists():
            text = vdf.read_text(encoding="utf-8", errors="replace")
            libs |= {Path(p.replace("\\\\", "\\")) for p in re.findall(r'"path"\s+"([^"]+)"', text)}
        for acf in (f for lib in libs for f in (lib / "steamapps").glob("appmanifest_*.acf")):
            t = acf.read_text(encoding="utf-8", errors="replace")
            aid, nm = re.search(r'"appid"\s+"(\d+)"', t), re.search(r'"name"\s+"([^"]+)"', t)
            if aid and nm and "redistributable" not in nm[1].lower():
                out.append((nm[1], f"steam://rungameid/{aid[1]}"))
    except (ImportError, OSError):
        pass
    return out


def _store_apps():
    """Everything the Start screen shows, including Store apps. Takes a second or two."""
    r = _powershell("Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress", 25)
    rows = json.loads(r.stdout or "[]")
    return [(a["Name"], "shell:AppsFolder\\" + a["AppID"]) for a in (rows if isinstance(rows, list) else [rows])
            if a.get("Name") and a.get("AppID") and not a["AppID"].lower().startswith(("http:", "https:"))]


def _refresh():
    """Read what is installed; the fast part is usable before the slow part is ready."""
    asked = time.monotonic()
    with _index_lock:
        if _INDEX["full"] and _INDEX["t"] >= asked:      # someone else just did it
            return
        seen, items = set(), []

        def add(rows):
            for name, target in rows:
                n = _norm(name)
                if n and n not in seen and not _SKIP.search(name):
                    seen.add(n)
                    items.append((name, target))

        for source in (_shortcuts, _steam_games):
            try:
                add(source())
            except Exception:
                log.exception("installed programs")
        if not _INDEX["full"]:
            _INDEX["items"] = list(items)
        try:
            add(_store_apps())
        except Exception as e:
            log.warning(f"Get-StartApps: {e}")
        _INDEX.update(items=items, t=time.monotonic(), full=True)


def warm():
    """Call once at startup: learns the installed programs in the background."""
    if OS == "Windows":
        threading.Thread(target=_refresh, daemon=True, name="apps").start()


def _lookup(names, least):
    """(best item or None, names that are also close)."""
    scored = []
    for name, target in list(_INDEX["items"]):
        s = max(_score(q, name) for q in names)
        if s > 0:
            scored.append((s, name, target))
    scored.sort(key=lambda x: (-x[0], len(x[1])))
    near = [x[1] for x in scored[:8]]
    if not scored or scored[0][0] < least:
        return None, near
    best = scored[0]
    if best[0] < 0.9 and len(scored) > 1 and best[0] - scored[1][0] < 0.03:
        return None, near                                # two programs sound the same: let the brain choose
    return best[1:], near


def _find(names, least):
    hit, near = _lookup(names, least)
    if hit is None and OS == "Windows" and (not _INDEX["full"] or time.monotonic() - _INDEX["t"] > 60):
        _refresh()                                       # maybe it was installed a moment ago
        hit, near = _lookup(names, least)
    return hit, near


# ---------------------------------------------------------------- open
def _launch(target):
    """Only ever gets something from KNOWN or the index, or a page of Windows settings; never other text."""
    if OS != "Windows":
        raise OSError("only on Windows")
    os.startfile(target)


def open_app(name):
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "חסר שם של תוכנה"}
    if re.fullmatch(r"ms-settings:[a-z0-9-]*", name, re.I):
        try:
            _launch(name.lower())
            return {"ok": True, "opened": name}
        except OSError as e:
            return {"ok": False, "error": str(e)}
    key = known(name)
    names, url = [name], ""
    if key in SITES:
        return open_website(name)
    if key:
        he, finds, run, _, url = KNOWN[key]
        names = [n for n in (key, *finds.split("|"), *he.split("|")) if n]
        if run:
            try:
                _launch(run)
                return {"ok": True, "opened": key}
            except OSError as e:
                log.info(f"open: {type(e).__name__}")
    hit, near = _find(names, 0.9 if key else 0.7)
    if hit:
        try:
            _launch(hit[1])
            out = {"ok": True, "opened": hit[0]}
            if hit[1].startswith("steam:"):
                out["note"] = "נפתח דרך המשגר, זה יכול לקחת דקה"
            return out
        except OSError as e:
            log.warning(f"open: {type(e).__name__}")
            return {"ok": False, "error": f"Windows לא הצליח לפתוח את {hit[0]}"}
    if url:
        return open_website(url)
    out = {"ok": False, "error": f"לא מצאתי במחשב תוכנה בשם {name}"}
    if near:
        out["similar"] = near
    return out


def _web_address(text):
    """A safe http(s) address, or None."""
    t = (text or "").strip()
    key = known(t)
    address = SITES[key][1] if key in SITES else KNOWN[key][4] if key else ""
    if address:
        return "https://" + address
    if not t or re.search(r"[\s\"<>\\^`{|}\x00-\x1f]", t):
        return None
    if not re.match(r"https?://", t, re.I):
        if re.match(r"[a-z][a-z0-9+.\-]*:(?!\d)", t, re.I):   # file:, javascript:, ms-settings: ...
            return None
        t = "https://" + t
    try:
        host = urllib.parse.urlsplit(t).hostname or ""
    except ValueError:
        return None
    return t if "." in host.strip(".") or host == "localhost" else None


def open_website(url_or_name):
    url = _web_address(url_or_name)
    if not url:
        return {"ok": False, "error": "צריך כתובת מלאה של אתר"}
    try:
        if webbrowser.open(url):                         # the user's own default browser
            return {"ok": True, "opened": url}
    except Exception as e:
        log.warning(f"browser: {type(e).__name__}")
    return {"ok": False, "error": "הדפדפן לא נפתח"}


# ---------------------------------------------------------------- windows
def _user32():
    from sigi.ui import ui
    return ui.u32()


def _describe(hwnd):
    """{hwnd, pid, exe, title, cls} of a window."""
    from ctypes import wintypes as w
    u, pid = _user32(), w.DWORD()
    title, cls = ctypes.create_unicode_buffer(512), ctypes.create_unicode_buffer(256)
    u.InternalGetWindowText(hwnd, title, 512)            # never waits for a program that is stuck
    u.GetClassNameW(hwnd, cls, 256)
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    try:
        import psutil
        exe = psutil.Process(pid.value).name().lower().removesuffix(".exe")
    except Exception:
        pass
    return {"hwnd": hwnd, "pid": pid.value, "exe": exe, "title": title.value, "cls": cls.value}


def _windows():
    """Every normal open window, front to back."""
    if OS != "Windows":
        return []
    from ctypes import wintypes as w
    u, found = _user32(), []
    proc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

    def each(hwnd, _):
        if u.IsWindowVisible(hwnd) and not u.GetWindow(hwnd, 4):     # 4 = owner: dialogs belong to their window
            found.append(hwnd)
        return True

    ctypes.WinDLL("user32").EnumWindows(proc(each), 0)
    out, dwm = [], ctypes.WinDLL("dwmapi")
    for hwnd in found:
        cloaked = w.DWORD()
        dwm.DwmGetWindowAttribute(w.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
        if not cloaked.value:
            d = _describe(hwnd)
            if d["title"]:
                out.append(d)
    return out


def _closable(win):
    if win["pid"] == os.getpid() or win["exe"] in PROTECTED or win["cls"] in SHELL_CLASSES:
        return False
    return win["exe"] != "explorer" or win["cls"] in FOLDER_CLASSES


def _target():
    """The window the user is working in (never Sigi's own), or None."""
    if OS != "Windows":
        return None
    u = _user32()
    hwnd = u.GetForegroundWindow()
    win = _describe(hwnd) if hwnd else None
    if win is None or win["pid"] == os.getpid() or "TrayWnd" in win["cls"]:
        try:
            from sigi.ui import ui
            prev = ui.prev
        except Exception:
            prev = None
        win = _describe(prev) if prev and u.IsWindow(prev) else None
    return win


def _focus(hwnd):
    """Bring a window to the front; True only when it is really there."""
    u = _user32()
    if u.GetForegroundWindow() == hwnd:
        return True
    if u.IsIconic(hwnd):
        u.ShowWindowAsync(hwnd, 9)
    _keys(0xE8)                                          # an unused key: Windows lets only who gave the last input do this
    u.SetForegroundWindow(hwnd)
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        if u.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.01)
    return False


_EXTENDED = {0x25, 0x26, 0x27, 0x28, 0x5B, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}


def _keys(*vks, times=1):
    """Press keys together by key code, so the keyboard language does not matter."""
    u = _user32()
    for _ in range(times):
        for vk in vks:
            u.keybd_event(vk, 0, vk in _EXTENDED, 0)
        for vk in reversed(vks):
            u.keybd_event(vk, 0, (vk in _EXTENDED) | 2, 0)


_NOT_WINDOWS = {"ok": False, "error": "עובד רק ב-Windows"}
_STILL_OPEN = "החלון עדיין פתוח, אולי הוא שואל אם לשמור"


def _close_windows(wins, timeout=1.5):
    """Ask windows to close the way the X button does. Nothing is ever killed, so unsaved work gets its question."""
    u, sent = _user32(), []
    for win in wins:
        if u.PostMessageW(win["hwnd"], 0x0010, 0, 0):    # WM_CLOSE
            sent.append(win["hwnd"])
    if not sent:
        return {"ok": False, "error": "Windows לא נותן לי לסגור תוכנה שפתוחה כמנהל, אפשר לסגור אותה ביד"}
    end = time.monotonic() + timeout
    while True:
        left = [h for h in sent if u.IsWindow(h) and u.IsWindowVisible(h)]
        if not left and len(sent) == len(wins):
            return {"ok": True, "closed": sorted({w["exe"] or w["title"] for w in wins})}
        asking = left and all(not u.IsWindowEnabled(h) for h in left)      # a question box is open over it
        if not left or asking or time.monotonic() >= end:
            return {"ok": False, "still_open": True, "error": _STILL_OPEN}
        time.sleep(0.03)


def _segments(title):
    """Parts of a window title without counters: "(3) Song - YouTube - Google Chrome"."""
    parts = re.split(r"\s+[-–—|•·]\s+", title.replace("\u200b", "").replace("\u200e", "").replace("\u200f", ""))
    return [re.sub(r"^\(\d+\+?\)\s*|\s+(and \d+ more pages?|ועוד \d+ .*)$", "", p).strip() for p in parts]


def _close_tab(win):
    if not _focus(win["hwnd"]):
        return {"ok": False, "error": "לא הצלחתי להגיע ללשונית"}
    _keys(0x11, 0x57)                                    # Ctrl+W
    return {"ok": True, "closed": "tab"}


def close_app(name):
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "חסר שם של תוכנה"}
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    key = known(name) or known(re.sub(r"\.exe$", "", name, flags=re.I))
    row = KNOWN.get(key) or (SITES[key][0], "", "", "", "") if key else ("",) * 5
    procs = {p for p in (key, *row[3].split("|")) if p}
    names = [n for n in (key, *row[0].split("|"), *row[1].split("|")) if n] if key else [name]
    wins = [w for w in _windows() if _closable(w)]
    hits = [w for w in wins if w["exe"] in procs]
    if not hits:                                         # by what the program or its window is called
        rest = [w for w in wins if w["exe"] not in BROWSERS]
        # a program Sigi knows is matched by the program part of the title only: "zoom notes - Notepad" is not Zoom
        labels = lambda w: (w["exe"], _segments(w["title"])[-1], *([] if key else [w["title"]]))
        rate = lambda w: max(_score(n, x) for n in names for x in labels(w))
        rated = [(rate(w), w) for w in rest]
        top = max((s for s, _ in rated), default=0)
        if top >= (0.95 if key else 0.8):
            exe = next(w["exe"] for s, w in rated if s == top)
            hits = [w for s, w in rated if s == top and w["exe"] == exe]
    if hits:
        return _close_windows(hits)
    wanted = {_key(n) for n in names}                   # a site: only its tab, never the whole browser
    for w in wins:
        if w["exe"] in BROWSERS and any(_key(s) in wanted for s in _segments(w["title"])):
            return _close_tab(w)
    return {"ok": False, "not_open": True, "error": f"{name} לא פתוח כרגע"}


def window(action):
    """minimize, maximize, show_desktop, switch, snap_left, snap_right, close_window, close_tab, close_this"""
    if action not in ("minimize", "maximize", "show_desktop", "switch", "snap_left", "snap_right",
                      "close_window", "close_tab", "close_this"):
        return {"ok": False, "error": "פעולה לא מוכרת"}
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    if action == "switch":
        _keys(0x12, 0x09)
        return {"ok": True}
    win = _target()
    if action == "show_desktop":
        if win is None or win["cls"] not in ("Progman", "WorkerW"):       # Win+D again would bring everything back
            _keys(0x5B, 0x44)
        return {"ok": True}
    if win is None or not _closable(win):
        return {"ok": False, "error": "אין כאן חלון פתוח"}
    if action in ("minimize", "maximize"):
        ok = _user32().ShowWindowAsync(win["hwnd"], 6 if action == "minimize" else 3)
        return {"ok": True} if ok else {"ok": False, "error": "Windows לא נתן לשנות את החלון"}
    if action.startswith("snap_"):
        if not _focus(win["hwnd"]):
            return {"ok": False, "error": "לא הצלחתי להגיע לחלון"}
        _keys(0x5B, 0x25 if action == "snap_left" else 0x27)
        return {"ok": True}
    if action == "close_tab" or (action == "close_this" and win["exe"] in BROWSERS):
        return _close_tab(win)
    return _close_windows([win])


# ---------------------------------------------------------------- sound
@contextmanager
def _speakers():
    """call(method number, argument types, *arguments) on the default speakers (IAudioEndpointVolume)."""
    def guid(s):
        return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(s).bytes_le)

    def method(ptr, number, types, *args):
        table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[number])(ptr, *args)

    p, dword, out = ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p)
    ole = ctypes.WinDLL("ole32")
    ole.CoCreateInstance.argtypes = [p, p, dword, p, out]
    ole.CoCreateInstance.restype = ctypes.HRESULT
    started = ole.CoInitializeEx(None, 0) in (0, 1)
    held = []
    try:
        enum, device, volume_ = p(), p(), p()
        ole.CoCreateInstance(guid("BCDE0395-E52F-467C-8E3D-C4579291692E"), None, 23,
                             guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), ctypes.byref(enum))
        held.append(enum)
        method(enum, 4, (ctypes.c_int, ctypes.c_int, out), 0, 1, ctypes.byref(device))
        held.append(device)
        method(device, 3, (p, dword, p, out), guid("5CDF2C82-841E-4546-9722-0CF74078229A"), 23, None,
               ctypes.byref(volume_))
        held.append(volume_)
        yield lambda number, types, *args: method(volume_, number, types, *args)
    finally:
        for ptr in reversed(held):
            table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
            ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(ptr)
        if started:
            ole.CoUninitialize()


def _volume_exact(action, level):
    f, i, p = ctypes.c_float, ctypes.c_int, ctypes.c_void_p
    with _speakers() as call:
        if action in ("mute", "unmute"):
            call(14, (i, p), int(action == "mute"), None)
            return {"ok": True, "muted": action == "mute"}
        now = f()
        call(9, (ctypes.POINTER(f),), ctypes.byref(now))
        new = {"set": level, "up": now.value * 100 + level, "down": now.value * 100 - level}[action]
        new = max(0, min(100, round(new)))
        call(7, (f, p), new / 100, None)
        if action != "down" and new:
            call(14, (i, p), 0, None)
        return {"ok": True, "volume": new}


def _volume_keys(action, level):
    steps = max(1, round(level / 2))
    if action == "mute":
        _keys(0xAD)
    elif action == "unmute":
        _keys(0xAF)
        _keys(0xAE)
    elif action == "set":
        _keys(0xAE, times=50)
        if level:
            _keys(0xAF, times=steps)
    else:
        _keys(0xAF if action == "up" else 0xAE, times=steps)
    return {"ok": True}


def volume(action, level=None):
    """up/down by `level` points (10), set to `level`, mute, unmute."""
    if action not in ("up", "down", "set", "mute", "unmute") or (action == "set" and level is None):
        return {"ok": False, "error": "פעולה לא מוכרת"}
    try:
        level = max(0, min(100, int(10 if level is None else level)))
    except (TypeError, ValueError):
        return {"ok": False, "error": "עוצמה היא מספר מ-0 עד 100"}
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    try:
        return _volume_exact(action, level)
    except Exception as e:
        log.warning(f"volume: {e}")
        return _volume_keys(action, level)


def media(action):
    """play_pause, next, previous"""
    vk = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1}.get(action)
    if not vk:
        return {"ok": False, "error": "פעולה לא מוכרת"}
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    _keys(vk)
    return {"ok": True}


# ---------------------------------------------------------------- power and PowerShell (the brain asks for consent first)
def power(action):
    args = {"restart": ["/r", "/t", "10"], "shutdown": ["/s", "/t", "10"], "cancel": ["/a"], "sign_out": ["/l"]}
    if action not in args and action not in ("lock", "sleep"):
        return {"ok": False, "error": "פעולה לא מוכרת"}
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    try:
        if action == "lock":
            return {"ok": bool(_user32().LockWorkStation())}
        if action == "sleep":                            # returns only when the computer wakes up
            def sleep():
                if not ctypes.WinDLL("powrprof").SetSuspendState(0, 0, 0):      # laptops with Modern Standby: screen off is sleep
                    _user32().PostMessageW(0xFFFF, 0x0112, 0xF170, 2)
            threading.Thread(target=sleep, daemon=True).start()
            return {"ok": True, "action": action}
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/shutdown.exe"
        r = subprocess.run([str(exe), *args[action]], stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                           creationflags=no_window())
        return {"ok": True, "action": action} if r.returncode == 0 else {"ok": False, "error": "Windows סירב"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)}


def run_powershell(cmd):
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    from sigi.screen import STOP
    try:
        r = _powershell(cmd, 60, STOP)
        if r is None:
            return {"ok": False, "error": "נעצר"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "הפקודה לא הסתיימה תוך דקה ונעצרה"}
    except OSError as e:
        return {"ok": False, "error": str(e)}
    out = (r.stdout + ("\n" + r.stderr if r.stderr else "")).strip()
    return {"ok": r.returncode == 0, "exit_code": r.returncode, "output": out[-2500:]}


# ---------------------------------------------------------------- instant commands
_BEFORE = re.compile(r"(?:(?:(?:היי|הי|אוקיי|אוקי) )?סיגי|טוב|אוקיי|אוקי|יאללה|יאלה|נו|אז|בבקשה|תודה|עכשיו|רגע) ")
_ASK = re.compile(r"(?:(?:האם )?(?:את |אתה )?(?:תוכלי?|יכולה?)|אפשר|אני (?:רוצה|צריכה?|מבקשת?)|"
                  r"(?:תעש[הי]|עש[הי]) לי טובה|אכפת לך|בא לך) (?:בבקשה )?(?:לי )?(?:[שו](?=[לת]))?")
_AFTER = re.compile(r" (?:תודה רבה|אם אפשר|אם (?:אתה|את) יכולה?|בשבילי|סיגי)$")
_FILL = re.compile(r"(?<!\S)(?:בבקשה|תודה|עכשיו|רגע|מהר|כבר|לי|לנו|גם|שוב|את|ה)(?!\S)")


def _clean(text):
    """The bare command: no call, no politeness, plain quotes. None when it is only a question about doing it."""
    s = re.sub(r"[\u0591-\u05bd\u05bf-\u05c7\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", text or "").lower()
    s = re.sub(r"[־–—-]", " ", re.sub(r"[׳’‘`´]", "'", s))
    question = s.rstrip().endswith("?")
    s = re.sub(r"[,.!?:;\"״“”]+(?=\s|$)|(?<!\S)[\"״“”]", " ", s)
    s, asked = " ".join(s.split()), False
    while True:
        if m := _BEFORE.match(s):
            s = s[m.end():]
        elif not asked and (m := _ASK.match(s)):
            s, asked = s[m.end():], True
        elif (t := _AFTER.sub("", s)) != s:
            s = t
        else:
            break
    if question and not asked and s.startswith("ל"):
        return None
    return " ".join(_FILL.sub(" ", s).split())


def _hifil(short, long):
    """Imperative, future and infinitive, male and female. Never the past: "הגביר" is something he tells about."""
    return rf"ה{short}|ת{long}[יו]?|ה{long}י|לה{long}"


# the first word of a command, with double vav and yod written once
_VERBS = {v: re.compile(rx) for v, rx in {
    "OPEN": r"ת?פתח[יו]?|לפתוח", "ENTER": r"תי?כנס[יו]?|היכנס[יו]?|לה?יכנס",
    "RUN": _hifil("פעל", "פעיל") + "|" + _hifil("ר[ץצ]", "רי[ץצ]"),
    "CLOSE": r"ת?סגור|ת?סי?גר[יו]|לסגור",
    "UP": _hifil("גבר", "גביר"), "DOWN": _hifil("נמך", "נמי[ךכ]") + "|" + _hifil("חלש", "חליש"),
    "RAISE": r"העלה|העלי|תעל[היו]|להעלות", "DROP": _hifil("ורד", "וריד") + "|תוריד[יו]?",
    "PUT": r"ת?שי[םמ][יו]?|לשים|ת?קבע[יו]?", "MUTE": _hifil("שתק", "שתיק") + "|mute|מיוט",
    "UNDO": r"ת?בטל[יו]?|לבטל|" + _hifil("חזר", "חזיר"),
    "STOP": r"ת?עצור|ת?עצר[יו]|לעצור|ת?כב[היו]|" + _hifil("פסק", "פסיק"),
    "GO": _hifil("משך", "משי[ךכ]"),
    "MOVE": r"ת?עבור|ת?עבר[יו]|לעבור|ת?חזור|ת?חזר[יו]|לחזור|" + _hifil("עבר", "עביר"),
    "SWAP": _hifil("חלף", "חלי[ףפ]"), "SKIP": r"ת?דלג[יו]?|לדלג",
    "SHOW": r"תרא[היו]|הרא[הי]|" + _hifil("צג", "ציג"), "MIN": r"ת?מזער[יו]?|למזער",
    "MAX": _hifil("גדל", "גדיל") + r"|ת?מקס[םמ][יו]?", "DO": r"ת?עש[היו]|לעשות",
}.items()}

_NUMBERS = {"אפס": 0, "עשר": 10, "עשרים": 20, "שלושים": 30, "ארבעים": 40, "חמישים": 50, "חצי": 50, "שישים": 60, "שבעים": 70,
            "שמונים": 80, "תשעים": 90, "מאה": 100, "מקסימום": 100, "סוף": 100}
_N = rf"(?P<n>\d{{1,3}}|{'|'.join(_NUMBERS)})(?: ?%| ?אחוז(?:ים)?)?"
_TO = r"(?:ל ?|על |עד )"
_VOL = r"(?:וליום|volume|עוצמה|עוצמת קול|קול|סאונד)"
_MUSIC = rf"(?: {_VOL}| מוזיקה| שיר)?"
_SIZES = {"קצת": 5, "טיפה": 5, "מעט": 5, "רבה": 25, "מאוד": 25, "ממש": 25, "עוד": 10}
_SIZE = re.compile(rf" (?:{'|'.join(_SIZES)})(?!\S)")
_PLAYING = r"(?:מוזיקה|שיר|סרטון|סרט|וידאו|נגינה|סדרה|פרק|פודקאסט)"
_THIS = r"(?: (?:זה|זאת|זו|נוכחית?|פתוחה?))?"


def _by(way):
    """By how much: a number, or a word such as "a little"."""
    return lambda m, size: volume(way, int(_NUMBERS.get(m["n"], m["n"])) if m["n"] else size)


# (verb + the rest without ה, what to do, what to say when it worked: "" = the user sees or hears it himself)
_INSTANT = [(re.compile(rx), fn, reply) for rx, fn, reply in [
    (rf"(?:(?:UP|DOWN){_MUSIC} {_TO}|(?:RAISE|DROP|PUT) {_VOL} {_TO}|(?:PUT )?(?!קול){_VOL} {_TO}?){_N}", _by("set"), "שיניתי."),
    (rf"(?:UP{_MUSIC}|RAISE {_VOL})(?: ב ?{_N})?|יותר חזק", _by("up"), "הגברתי."),
    (rf"(?:DOWN{_MUSIC}|DROP {_VOL})(?: ב ?{_N})?|יותר חלש", _by("down"), "הנמכתי."),
    (rf"(?:DO |PUT (?:על )?)?MUTE(?: (?:{_VOL}|מחשב|מוזיקה))?", lambda *_: volume("mute"), ""),
    (rf"(?:UNDO|DROP) MUTE|UNDO (?:ה?שתקה|{_VOL})", lambda *_: volume("unmute"), "החזרתי את הקול."),
    (rf"(?:STOP|GO) {_PLAYING}{_THIS}|(?:STOP|GO) לנגן|(?:DO )?(?:פאוז|פוז|פאוזה|פלי|play|pause)", lambda *_: media("play_pause"), ""),
    (r"(?:(?:MOVE|SKIP|PUT) (?:ל ?)?)?שיר בא|(?:MOVE|SWAP|SKIP על) שיר(?: זה)?", lambda *_: media("next"), ""),
    (r"(?:(?:MOVE|UNDO|PUT) (?:ל ?)?)?שיר קודם", lambda *_: media("previous"), ""),
    (r"MIN (?:כו?ל|כל חלונות)|(?:(?:SHOW|OPEN|MOVE) ?(?:ל ?)?)?(?:שולחן עבודה|דסקטופ)", lambda *_: window("show_desktop"), ""),
    (rf"MIN(?: זה| חלון{_THIS})?", lambda *_: window("minimize"), ""),
    (rf"MAX חלון{_THIS}(?: (?:לכל|על כל) מסך| למסך מלא)?", lambda *_: window("maximize"), ""),
    (rf"CLOSE (?:לשונית|כרטיסי?ה|טאב|tab|דף|עמוד|אתר){_THIS}", lambda *_: window("close_tab"), ""),
    (rf"CLOSE (?:חלון|תוכנה|אפליקציה){_THIS}", lambda *_: window("close_window"), ""),
    (r"CLOSE (?:זה|זאת)", lambda *_: window("close_this"), ""),
]]
_KIND = re.compile(r"ה?(?:אתר|תוכנה|תוכנת|אפליקציה|אפליקציי?ת|משחק) (?:של )?")


def _verb(word):
    word = word.replace("וו", "ו").replace("יי", "י")
    return next((v for v, rx in _VERBS.items() if rx.fullmatch(word)), "")


def _simple(fn, m, size, reply):
    r = fn(m, size)
    return reply if r.get("ok") else r["error"] + "."


def _open_known(key, what):
    return "" if open_app(key).get("ok") else f"לא מצאתי את {what} במחשב."


def _open_installed(name, target):
    try:
        _launch(target)
        return ""
    except OSError as e:
        log.warning(f"open: {type(e).__name__}")
        return None


def _close_named(name, what, sure):                      # sure: no such window means it really is not open
    r = close_app(name)
    if r.get("ok"):
        return ""
    if r.get("not_open"):
        return f"לא מצאתי חלון פתוח של {what}." if sure else None
    return r["error"] + "."


def _installed(what):
    """The one program in the index that is called or sounds exactly like this. Never waits for the index."""
    n, sound = _key(what), "".join(map(_skeleton, _words(what)))
    hits = []
    for name, target in list(_INDEX["items"]):
        plain = re.sub(r"[\s\d.]+$", "", name) or name                       # "Blender 4.3"
        if len(n) >= 3 and n in (_key(name), _key(plain)):
            return name, target
        if len(sound) >= 4 and re.search("[א-ת]", what) and sound == "".join(map(_skeleton, _words(plain))):
            hits.append((name, target))
    return hits[0] if len(hits) == 1 else None


def instant(text):
    """For a complete everyday command: a function that does it at once and returns what to say
    ("" = nothing, None = it did not work out, ask the brain). Anything else: None."""
    s = _clean(text) if text and len(text) <= 90 else ""
    if not s:
        return None
    verb, _, rest = s.partition(" ")
    verb, rest = _verb(verb) or verb, " ".join(_verb(w) if _verb(w) == "MUTE" else w for w in rest.split())
    line = re.sub(r"(?<!\S)(ל?)ה(?=\w{2})", r"\1", f"{verb} {rest}".strip()).replace("וו", "ו").replace("יי", "י")
    size = 10
    if verb in ("UP", "DOWN", "RAISE", "DROP") or "יותר" in line:
        size = next((n for w, n in _SIZES.items() if re.search(rf"(?<!\S){w}(?!\S)", line)), 10)
        line = _SIZE.sub("", " " + line).strip()
    for rx, fn, reply in _INSTANT:
        if m := rx.fullmatch(line):
            if (m.groupdict().get("n") or "").isdigit() and int(m["n"]) > 100:
                return None
            return lambda: _simple(fn, m, size, reply)
    if verb == "ENTER":
        rest = re.sub(r"^(?:אל |ל ?)", "", rest)
    if verb not in ("OPEN", "RUN", "ENTER", "CLOSE") or not rest:
        return None
    what = _KIND.sub("", rest, count=1) if _KIND.match(rest) else rest
    key, item = known(what), _installed(what)
    if verb != "CLOSE" and _key(what) == "דפדפן":
        key = "google"
    if verb == "CLOSE":
        if key:
            return lambda: _close_named(key, what, key in KNOWN and key not in GENERIC and not KNOWN[key][4])
        return (lambda: _close_named(item[0], what, False)) if item else None
    if key:                                              # "turn on the camera" in a call is not "open the Camera app"
        return None if verb == "RUN" and key in ("camera", "clock") else (lambda: _open_known(key, what))
    return (lambda: _open_installed(*item)) if item else None
