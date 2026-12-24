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
# key: (Hebrew names, names in the Start menu, direct launch, process names, web address)
KNOWN = {
    "chrome": ("כרום|גוגל כרום", "google chrome|chrome", "chrome.exe", "chrome", ""),
    "edge": ("אדג'|אדג|מיקרוסופט אדג'", "microsoft edge|edge", "msedge.exe", "msedge", ""),
    "firefox": ("פיירפוקס|פיירפוקז", "firefox", "firefox.exe", "firefox", ""),
    "notepad": ("פנקס רשימות|פנקס הרשימות|נוטפד", "notepad", "notepad.exe", "notepad", ""),
    "calculator": ("מחשבון", "calculator|calc", "calc.exe", "calculator|calculatorapp", ""),
    "explorer": ("סייר קבצים|סייר הקבצים", "file explorer|explorer|files", "explorer.exe", "explorer", ""),
    "paint": ("צייר|פיינט", "paint", "mspaint.exe", "mspaint", ""),
    "word": ("וורד", "word|microsoft word", "winword.exe", "winword", ""),
    "excel": ("אקסל", "excel|microsoft excel", "excel.exe", "excel", ""),
    "powerpoint": ("פאוורפוינט|פאואר פוינט", "powerpoint|microsoft powerpoint", "powerpnt.exe", "powerpnt", ""),
    "outlook": ("אאוטלוק|אווטלוק", "outlook|outlook (classic)", "outlook.exe", "outlook|olk", ""),
    "vs code": ("וי אס קוד|ויז'ואל סטודיו קוד", "visual studio code|vs code|vscode", "", "code", ""),
    "settings": ("הגדרות|הגדרות המחשב|הגדרות ווינדוס", "settings", "ms-settings:", "systemsettings", ""),
    "task manager": ("מנהל המשימות|מנהל משימות", "task manager", "taskmgr.exe", "taskmgr", ""),
    "cmd": ("שורת הפקודה|סי אם די", "command prompt|cmd", "cmd.exe", "cmd", ""),
    "terminal": ("טרמינל", "terminal|windows terminal", "wt.exe", "windowsterminal", ""),
    "powershell": ("פאוורשל", "powershell|windows powershell", "powershell.exe", "powershell", ""),
    "camera": ("מצלמה", "camera", "microsoft.windows.camera:", "windowscamera", ""),
    "store": ("חנות|חנות מיקרוסופט", "microsoft store|store", "ms-windows-store:", "winstore.app", ""),
    "photos": ("תמונות", "photos", "ms-photos:", "photos|microsoft.photos", ""),
    "clock": ("שעון", "clock", "ms-clock:", "time", ""),
    "downloads": ("הורדות|תיקיית ההורדות|תיקיית הורדות", "downloads", "shell:Downloads", "", ""),
    "documents": ("מסמכים|תיקיית המסמכים|תיקיית מסמכים", "documents", "shell:Personal", "", ""),
    "pictures": ("תיקיית התמונות|תיקיית תמונות", "pictures", "shell:My Pictures", "", ""),
    "recycle bin": ("סל המחזור|סל מחזור", "recycle bin", "shell:RecycleBinFolder", "", ""),
    "spotify": ("ספוטיפיי", "spotify", "", "spotify", "https://open.spotify.com"),
    "whatsapp": ("וואטסאפ|ווטסאפ|וואצאפ|ווצאפ", "whatsapp", "", "whatsapp|whatsapp.root", "https://web.whatsapp.com"),
    "telegram": ("טלגרם", "telegram|telegram desktop", "", "telegram", "https://web.telegram.org"),
    "discord": ("דיסקורד", "discord", "", "discord", "https://discord.com/app"),
    "zoom": ("זום", "zoom|zoom workplace", "", "zoom", "https://app.zoom.us/wc/home"),
    "teams": ("טימס", "microsoft teams|teams", "", "ms-teams|teams", "https://teams.microsoft.com"),
    "netflix": ("נטפליקס", "netflix", "", "netflix", "https://www.netflix.com"),
    "claude": ("קלוד", "claude", "", "claude", "https://claude.ai"),
    "chatgpt": ("צ'אט ג'יפיטי|צ'אט ג'י פי טי|ג'י פי טי", "chatgpt", "", "chatgpt", "https://chatgpt.com"),
    "steam": ("סטים", "steam", "", "steam|steamwebhelper", ""),
    "epic": ("אפיק|אפיק גיימס", "epic games launcher|epic games|epic", "", "epicgameslauncher", ""),
    "xbox": ("אקס בוקס", "xbox", "", "xboxpcapp", ""),
    "battle.net": ("באטל נט", "battle.net", "", "battle.net", ""),
    "ubisoft": ("יוביסופט", "ubisoft connect|ubisoft", "", "upc|ubisoftconnect", ""),
    "riot": ("ריוט", "riot client|riot", "", "riotclientux|riot client", ""),
    "roblox": ("רובלוקס", "roblox player|roblox", "", "robloxplayerbeta", ""),
    "minecraft": ("מיינקראפט", "minecraft launcher|minecraft", "", "minecraft|minecraftlauncher", ""),
    "fortnite": ("פורטנייט", "fortnite", "", "fortniteclient-win64-shipping", ""),
    "valorant": ("ולורנט|וולורנט", "valorant", "", "valorant-win64-shipping|valorant", ""),
    "rocket league": ("רוקט ליג", "rocket league", "", "rocketleague", ""),
    "ea sports fc": ("פיפא|פיפה|אף סי", "ea sports fc|fifa", "", "fc24|fc25|fc26|fc27", ""),
    "call of duty": ("קול אוף דיוטי|וורזון", "call of duty", "", "cod", ""),
    "gta": ("גי טי איי|ג'י טי איי", "grand theft auto v|grand theft auto|gta", "", "gta5|gta5_enhanced", ""),
    "apex legends": ("אייפקס|אייפקס לג'נדס", "apex legends", "", "r5apex|r5apex_dx12", ""),
    "counter-strike": ("קאונטר סטרייק|סי אס", "counter-strike 2|counter-strike", "", "cs2|csgo", ""),
    "league of legends": ("ליג אוף לג'נדס", "league of legends", "", "leagueclientux|league of legends", ""),
    "forza": ("פורזה", "forza horizon 5|forza", "", "forzahorizon5", ""),
    "overwatch": ("אובר וואץ'|אוברווטש|אוברוואטש", "overwatch", "", "overwatch", ""),
    # sites
    "youtube": ("יוטיוב", "youtube", "", "", "https://www.youtube.com"),
    "google": ("גוגל", "google", "", "", "https://www.google.com"),
    "gmail": ("ג'ימייל|גימייל", "gmail", "", "", "https://mail.google.com"),
    "facebook": ("פייסבוק", "facebook", "", "", "https://www.facebook.com"),
    "instagram": ("אינסטגרם|אינסטה", "instagram", "", "", "https://www.instagram.com"),
    "tiktok": ("טיקטוק", "tiktok", "", "", "https://www.tiktok.com"),
    "wikipedia": ("ויקיפדיה", "wikipedia|ויקיפדיה", "", "", "https://he.wikipedia.org"),
    "ynet": ("וויינט", "ynet", "", "", "https://www.ynet.co.il"),
    "walla": ("וואלה", "walla", "", "", "https://www.walla.co.il"),
    "waze": ("וייז|ווייז", "waze", "", "", "https://www.waze.com/live-map"),
    "google maps": ("גוגל מפות|מפות|מפות גוגל", "google maps", "", "", "https://www.google.com/maps"),
    "google drive": ("גוגל דרייב|דרייב", "google drive", "", "", "https://drive.google.com"),
    "google translate": ("גוגל תרגום|גוגל טרנסלייט|תרגום גוגל", "google translate", "", "", "https://translate.google.com"),
    "google calendar": ("יומן גוגל|גוגל יומן", "google calendar", "", "", "https://calendar.google.com"),
    "google photos": ("גוגל תמונות|תמונות גוגל", "google photos", "", "", "https://photos.google.com"),
    "google docs": ("גוגל דוקס", "google docs", "", "", "https://docs.google.com"),
}
# Words that also mean something inside another program ("close the settings"): if no such window is open, ask the brain.
GENERIC = {"settings", "camera", "store", "photos", "clock", "terminal", "calculator", "downloads", "documents",
           "pictures", "recycle bin", "explorer", "powerpoint", "google maps"}
BROWSERS = {"chrome", "msedge", "firefox", "opera", "brave", "vivaldi", "arc"}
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


_NAMES = {_norm(n): key for key, row in KNOWN.items() for n in (key, *row[0].split("|"), *row[1].split("|")) if n}


def known(name):
    """Key in KNOWN for exactly this name (with or without a leading ה), or None."""
    n = _norm(name)
    return _NAMES.get(n) or (_NAMES.get(n[1:]) if n.startswith("ה") else None)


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


def _powershell(command, timeout):
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    command = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command
    return subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", command], capture_output=True,
                          stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=timeout, creationflags=no_window())


def _shortcuts():
    env = os.environ.get
    menus = [Path(env(v)) / "Microsoft/Windows/Start Menu/Programs" for v in ("APPDATA", "PROGRAMDATA") if env(v)]
    desks = [Path.home() / "Desktop"] + ([Path(env("PUBLIC")) / "Desktop"] if env("PUBLIC") else [])
    try:                                                 # the real desktop, also when OneDrive moved it
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders") as k:
            desks.insert(0, Path(winreg.QueryValueEx(k, "Desktop")[0]))
    except (ImportError, OSError):
        pass
    out = []
    for root, pattern in [(m, "**/*") for m in menus] + [(d, "*") for d in desks]:
        try:
            out += [(p.stem, str(p)) for p in root.glob(pattern) if p.suffix.lower() in (".lnk", ".url", ".exe")]
        except OSError:
            pass
    return out


def _app_paths():
    out = []
    try:
        import winreg
    except ImportError:
        return out
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths") as k:
                for i in range(winreg.QueryInfoKey(k)[0]):
                    exe = winreg.EnumKey(k, i)
                    if exe.lower().endswith(".exe"):
                        out.append((exe[:-4], exe))
        except OSError:
            pass
    return out


def _epic_games(folder=None):
    out = []
    folder = folder or Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Epic/EpicGamesLauncher/Data/Manifests"
    for f in Path(folder).glob("*.item"):
        try:
            j = json.loads(f.read_text(encoding="utf-8", errors="replace"))
            if j.get("AppName") and not j.get("bIsIncompleteInstall"):
                ids = (j.get("CatalogNamespace", ""), j.get("CatalogItemId", ""), j["AppName"])
                out.append((j.get("DisplayName") or j["AppName"], "com.epicgames.launcher://apps/"
                            + "%3A".join(urllib.parse.quote(str(x), safe="") for x in ids) + "?action=launch&silent=true"))
        except (OSError, ValueError, AttributeError):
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

        for source in (_shortcuts, _epic_games, _steam_games, _app_paths):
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
    """Only ever gets something from KNOWN or from the index, never text that was heard or typed."""
    if OS != "Windows":
        raise OSError("only on Windows")
    os.startfile(target)


def open_app(name):
    name = (name or "").strip()
    if not name:
        return {"ok": False, "error": "חסר שם של תוכנה"}
    key = known(name)
    names, url = [name], ""
    if key:
        _, finds, run, procs, url = KNOWN[key]
        names = finds.split("|") + KNOWN[key][0].split("|")
        if run:
            try:
                _launch(run)
                return {"ok": True, "opened": key}
            except OSError as e:
                log.info(f"open {key}: {e}")
        elif url and not procs:
            return open_website(url)
    hit, near = _find(names, 0.9 if key else 0.7)
    if hit:
        try:
            _launch(hit[1])
            out = {"ok": True, "opened": hit[0]}
            if hit[1].startswith(("steam:", "com.epicgames")):
                out["note"] = "נפתח דרך המשגר, זה יכול לקחת דקה"
            return out
        except OSError as e:
            log.warning(f"open {hit[0]}: {e}")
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
    if key and KNOWN[key][4]:
        return KNOWN[key][4]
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
        log.warning(f"browser: {e}")
    return {"ok": False, "error": "הדפדפן לא נפתח"}


def web_search(q):
    q = (q or "").strip()
    if not q:
        return {"ok": False, "error": "חסר מה לחפש"}
    return open_website("https://www.google.com/search?" + urllib.parse.urlencode({"q": q}))


# ---------------------------------------------------------------- windows
_u32 = None


def _user32():
    global _u32
    if _u32 is None:
        from ctypes import wintypes as w
        u = ctypes.WinDLL("user32", use_last_error=True)
        for f, res, args in (
                ("GetForegroundWindow", w.HWND, []), ("SetForegroundWindow", w.BOOL, [w.HWND]),
                ("IsWindow", w.BOOL, [w.HWND]), ("IsWindowVisible", w.BOOL, [w.HWND]),
                ("IsWindowEnabled", w.BOOL, [w.HWND]), ("IsIconic", w.BOOL, [w.HWND]),
                ("GetWindow", w.HWND, [w.HWND, w.UINT]), ("GetAncestor", w.HWND, [w.HWND, w.UINT]),
                ("GetClassNameW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
                ("InternalGetWindowText", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
                ("GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
                ("PostMessageW", w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
                ("ShowWindowAsync", w.BOOL, [w.HWND, ctypes.c_int]),
                ("keybd_event", None, [w.BYTE, w.BYTE, w.DWORD, ctypes.c_size_t]), ("LockWorkStation", w.BOOL, [])):
            fn = getattr(u, f)
            fn.restype, fn.argtypes = res, args
        _u32 = u
    return _u32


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
        return {"ok": False, "error": "Windows לא נתן לסגור, כנראה התוכנה רצה כמנהל"}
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
    row = KNOWN.get(key, ("", "", "", "", ""))
    procs = {p for p in row[3].split("|") if p}
    names = [n for n in (row[0] + "|" + row[1]).split("|") if n] if key else [name]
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
    wanted = {_norm(n) for n in names}                   # a site: only its tab, never the whole browser
    for w in wins:
        if w["exe"] in BROWSERS and any(_norm(s) in wanted for s in _segments(w["title"])):
            return _close_tab(w)
    return {"ok": False, "not_open": True, "error": f"{name} לא פתוח כרגע"}


def window(action):
    """minimize, maximize, restore, show_desktop, switch, snap_left, snap_right, close_window, close_tab, close_this"""
    if action not in ("minimize", "maximize", "restore", "show_desktop", "switch", "snap_left", "snap_right",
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
    if action in ("minimize", "maximize", "restore"):
        ok = _user32().ShowWindowAsync(win["hwnd"], {"minimize": 6, "maximize": 3, "restore": 9}[action])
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
    """play_pause, next, previous, stop"""
    vk = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}.get(action)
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
            sleep = ctypes.WinDLL("powrprof").SetSuspendState
            threading.Thread(target=sleep, args=(0, 0, 0), daemon=True).start()
            return {"ok": True, "action": action}
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/shutdown.exe"
        r = subprocess.run([str(exe), *args[action]], capture_output=True, timeout=10, creationflags=no_window())
        return {"ok": True, "action": action} if r.returncode == 0 else {"ok": False, "error": "Windows סירב"}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "error": str(e)}


def run_powershell(cmd):
    if OS != "Windows":
        return dict(_NOT_WINDOWS)
    try:
        r = _powershell(cmd, 60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "הפקודה לא הסתיימה תוך דקה ונעצרה"}
    except OSError as e:
        return {"ok": False, "error": str(e)}
    out = (r.stdout + ("\n" + r.stderr if r.stderr else "")).strip()
    return {"ok": r.returncode == 0, "exit_code": r.returncode, "output": out[-2500:]}


# ---------------------------------------------------------------- instant commands
_WAKE = r"(?:(?:היי|הי|אוקיי|אוקי) )?סיגי"
_BEFORE = re.compile(rf"(?:{_WAKE}|בבקשה|טוב|אוקיי|אוקי|יאללה|יאלה|נו|אז|עכשיו|רגע|תודה) ")
_ASK = re.compile(r"(?:(?:האם )?(?:את |אתה )?(?:תוכלי?|יכולה?)|אפשר|אני (?:רוצה|צריכה?|מבקשת?)|"
                  r"(?:תעש[הי]|עש[הי]) לי טובה(?: ו)?|אכפת לך|בא לך)(?= |$) ?(?:בבקשה )?(?:לי )?")
_AFTER = re.compile(r" (?:בבקשה|עכשיו|רגע|תודה|תודה רבה|מהר|אם אפשר|אם אתה יכול|אם את יכולה|בשבילי|סיגי)$")
_INFINITIVE = re.compile(r"ל(?:פתוח|סגור|הפעיל|הריץ|הגביר|הנמיך|החליש|הגדיל|מזער|השתיק|עצור|הפסיק|המשיך|העביר|דלג|היכנס)\b")


def _clean(text):
    """The bare command: no call, no politeness, plain quotes. None when it is only a question about doing it."""
    s = re.sub(r"[\u0591-\u05bd\u05bf-\u05c7\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", text or "")
    s = re.sub(r"[׳’‘`´]", "'", s)
    s = re.sub(r"[־–—-]", " ", s)
    question = s.rstrip().endswith("?")
    s = re.sub(r"[,.!?:;\"״“”]+(?=\s|$)|(?<=\s)[\"״“”]|^[\"״“”]", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    asked = False
    while True:
        m = _BEFORE.match(s) or (not asked and _ASK.match(s))
        if m and m.end():
            asked = asked or bool(_ASK.fullmatch(m[0]))
            s = s[m.end():].strip()
            continue
        t = _AFTER.sub("", s)
        if t == s:
            break
        s = t
    if asked:
        s = re.sub(r"^ש(?=ת)", "", s)
    if question and not asked and _INFINITIVE.match(s):
        return None
    return s


_FILL = r"(?: (?:לי|לנו|בבקשה|רגע|עכשיו|גם|שוב|מהר|כבר))*(?: את)?"
_OPEN = r"(?:ת?פתחי?|תפתחו|פתחו|לפתוח)"
_RUN = r"(?:הפעל|הפעילי|תפעילי?|להפעיל|הר[ץצ]|הריצי|תרי[ץצ]י?|להריץ)"
_CLOSE = r"(?:ת?סגור|ת?סגרי|סיגרי|תסגרו|סגרו|לסגור)"
_ENTER = r"(?:תי?כנסי?|היכנסי?|להיכנס)(?: לי| רגע| בבקשה)*(?: ל| אל )"
_KIND = r"(?:ה?אתר של |ה?אתר |ה?תוכנה (?:של )?|תוכנת (?:ה)?|ה?אפליקציה (?:של )?|אפליקציי?ת (?:ה)?|ה?משחק )?"
_OPEN_RX = re.compile(rf"(?:{_OPEN}{_FILL} |(?P<run>{_RUN}){_FILL} |{_ENTER}){_KIND}(?P<what>.+)")
_CLOSE_RX = re.compile(rf"{_CLOSE}{_FILL} {_KIND}(?P<what>.+)")

_LOUDER = r"(?:הגבר|הגבירי|תגבירי?|להגביר)"
_LOWER = r"(?:הנמך|הנמיכי|תנמי[ךכ]י?|להנמיך|החלש|החלישי|תחלישי?|להחליש)"
_SOUND = r"ה?(?:ווליום|עוצמה|עוצמת הקול|עוצמת השמע|קול|סאונד)"
_PLAYING = r"ה?(?:מוזיקה|שיר|סרטון|סרט|וידאו|נגינה|סדרה|פרק|פודקאסט)"
_SIZE = r"(?: (?P<size>עוד קצת|קצת|טיפה|מעט|עוד|הרבה|ממש))?"
_SIZE2 = r"(?: (?P<size2>עוד קצת|קצת|טיפה|מעט|עוד|הרבה|מאוד|ממש))?"
_NUM = r"(?P<n>\d{1,3}|עשר|עשרים|שלושים|ארבעים|חמישים|שישים|שבעים|שמונים|תשעים|מאה|חצי|ה?מקסימום)(?: ?%| ?אחוז(?:ים)?)?"
_NUMBERS = {"עשר": 10, "עשרים": 20, "שלושים": 30, "ארבעים": 40, "חמישים": 50, "חצי": 50, "שישים": 60, "שבעים": 70,
            "שמונים": 80, "תשעים": 90, "מאה": 100, "מקסימום": 100, "המקסימום": 100}
_MUSIC = rf"(?: (?:{_SOUND}|ה?מוזיקה|ה?שיר))?"
_THIS = r"(?: ה?(?:זה|זאת|זו|נוכחית?|פתוחה?))?"


def _number(m):
    n = _NUMBERS.get(m["n"])
    return int(m["n"]) if n is None else n


def _amount(m):
    size = m.groupdict().get("size") or m.groupdict().get("size2") or ""
    return 5 if any(w in size for w in ("קצת", "טיפה", "מעט")) else 25 if size in ("הרבה", "מאוד", "ממש") else 10


# (pattern, action(match), what to say when it worked; "" = the user sees or hears it himself)
_INSTANT = [(re.compile(rx), fn, reply) for rx, fn, reply in [
    (rf"{_LOUDER}(?: לי)?{_SIZE}(?: את)?{_MUSIC}{_SIZE2}|(?:העלה|העלי|תעל[הי]|להעלות)(?: לי)?(?: קצת)?(?: את)? {_SOUND}(?: קצת)?|"
     r"(?:קצת |עוד )?יותר חזק", lambda m: volume("up", _amount(m)), "הגברתי."),
    (rf"{_LOWER}(?: לי)?{_SIZE}(?: את)?{_MUSIC}{_SIZE2}|(?:הורד|הורידי|תורידי?|להוריד)(?: לי)?(?: קצת)?(?: את)? {_SOUND}(?: קצת)?|"
     r"(?:קצת |עוד )?יותר חלש", lambda m: volume("down", _amount(m)), "הנמכתי."),
    (rf"(?:{_LOUDER}|{_LOWER})(?: את)?{_MUSIC} (?:ל ?|על |עד ){_NUM}",
     lambda m: volume("set", _number(m)), "בוצע."),
    (rf"(?!ה?קול )(?:(?:שי[םמ]י?|תשי[םמ]י?|לשים|העלה|העלי|תעל[הי]|הורד|הורידי|תורידי?|קבע|תקבעי?)(?: לי)?(?: את)? )?{_SOUND} (?:ל ?|על |עד )?{_NUM}",
     lambda m: volume("set", _number(m)), "בוצע."),
    (rf"{_LOUDER}(?: את)?{_MUSIC} ב ?{_NUM}", lambda m: volume("up", _number(m)), "הגברתי."),
    (rf"{_LOWER}(?: את)?{_MUSIC} ב ?{_NUM}", lambda m: volume("down", _number(m)), "הנמכתי."),
    (rf"(?:השתק|השתיקי|תשתיקי?|להשתיק)(?: את)?(?: (?:{_SOUND}|ה?מחשב|ה?מוזיקה))?|(?:(?:תעש[הי]|עש[הי]|שי[םמ]י?|תשי[םמ]י?) )?(?:על )?מיוט",
     lambda m: volume("mute"), ""),
    (rf"(?:ת?בטלי?|לבטל)(?: את)? (?:ה?השתקה|ה?מיוט)|(?:החזר|החזירי|תחזירי?|להחזיר)(?: לי)?(?: את)? {_SOUND}",
     lambda m: volume("unmute"), "החזרתי את הקול."),
    (rf"(?:ת?עצור|ת?עצרי|לעצור|הפסק|הפסי?קי|תפסיקי?|להפסיק|ת?כבה|ת?כבי|המשך|המשיכי|תמשי[ךכ]י?|להמשיך)(?: רגע)?(?: את)? {_PLAYING}{_THIS}|"
     r"(?:תפסיקי?|תמשי[ךכ]י?|המשך|המשיכי|להפסיק|להמשיך) (?:לנגן|את הנגינה)|(?:(?:תעש[הי]|עש[הי]|לעשות) )?(?:פאוז|פוז|פליי|play|pause)",
     lambda m: media("play_pause"), ""),
    (r"(?:(?:ת?עברי|ת?עבור|לעבור|תעבי?רי?|העבר|העבירי|להעביר|תשי[םמ]י?|שי[םמ]י?)(?: לי)?(?: את)? ?ל? ?)?ה?שיר ה?בא|"
     r"(?:תעבי?רי?|העבר|העבירי|להעביר|תחלי[ףפ]י?|החלף|החליפי|להחליף)(?: לי)?(?: את)? ה?שיר|(?:ת?דלגי?|לדלג) על ה?שיר(?: הזה)?",
     lambda m: media("next"), ""),
    (r"(?:(?:ת?חזור|ת?חזרי|לחזור|תחזירי?|החזר|החזירי|ת?עבור|ת?עברי|תשי[םמ]י?|שי[םמ]י?)(?: לי)?(?: את)? ?ל? ?)?ה?שיר ה?קודם",
     lambda m: media("previous"), ""),
    (r"(?:ת?מזערי?|למזער)(?: לי)?(?: את)? (?:ה?כו?ל|כל החלונות)|(?:(?:תרא[הי]|הרא[הי]|הצג|הציגי|תציגי?|ת?עבור ל|ת?עברי ל|ת?חזור ל|ת?חזרי ל|"
     rf"{_OPEN})(?: לי)?(?: את)? ?)?(?:שולחן ה?עבודה|ה?דסקטופ)", lambda m: window("show_desktop"), ""),
    (rf"(?:ת?מזערי?|למזער)(?: לי)?(?: את)?(?: זה| ה?חלון{_THIS})?", lambda m: window("minimize"), ""),
    (rf"(?:תגדילי?|הגדל|הגדילי|להגדיל|תמקס[םמ]י?|מקס[םמ]י?)(?: לי)?(?: את)? ה?חלון{_THIS}(?: לכל המסך| על כל המסך| למסך מלא)?",
     lambda m: window("maximize"), ""),
    (rf"{_CLOSE}{_FILL} (?:ה?(?:לשונית|כרטיסיי?ה|כרטיסיה|טאב|דף|עמוד|אתר){_THIS})", lambda m: window("close_tab"), ""),
    (rf"{_CLOSE}{_FILL} ה?(?:חלון|תוכנה|אפליקציה){_THIS}", lambda m: window("close_window"), ""),
    (rf"{_CLOSE}{_FILL} (?:זה|זאת)", lambda m: window("close_this"), ""),
]]


def _simple(fn, m, reply):
    r = fn(m)
    return reply if r.get("ok") else r.get("error")


def _open_known(key, what):
    r = open_app(key)
    return "" if r.get("ok") else f"לא מצאתי את {what} במחשב."


def _open_installed(name, target):
    try:
        _launch(target)
        return ""
    except OSError as e:
        log.warning(f"open {name}: {e}")
        return None


def _close_named(name, what, sure):                      # sure: no such window means it really is not open
    r = close_app(name)
    if r.get("ok"):
        return ""
    if r.get("not_open"):
        return f"{what} לא פתוח כרגע." if sure else None
    return r["error"] + "."


def _installed(what):
    """Item in the index with exactly this name. Never waits for the index."""
    n = _norm(what)
    return next((i for i in list(_INDEX["items"]) if len(n) >= 3 and _norm(i[0]) == n), None)


def instant(text):
    """For a complete everyday command: a function that does it at once and returns what to say
    ("" = nothing, None = it did not work out, ask the brain). Anything else: None."""
    if not text or len(text) > 90:
        return None
    s = _clean(text)
    if not s:
        return None
    for rx, fn, reply in _INSTANT:
        m = rx.fullmatch(s)
        if m:
            if m.groupdict().get("n") and _number(m) > 100:
                return None
            return lambda: _simple(fn, m, reply)
    m = _OPEN_RX.fullmatch(s)
    if m:
        what = m["what"]
        if _norm(what) in ("דפדפן", "הדפדפן"):
            return lambda: _open_known("google", what)
        key = known(what)
        if key:                                          # "turn on the camera" in a call is not "open the Camera app"
            return None if m["run"] and key in ("camera", "clock") else (lambda: _open_known(key, what))
        item = _installed(what)
        return (lambda: _open_installed(*item)) if item else None
    m = _CLOSE_RX.fullmatch(s)
    if m:
        what = m["what"]
        key = known(what)
        if key:
            return lambda: _close_named(key, what, key not in GENERIC and not KNOWN[key][4])
        item = _installed(what)
        return (lambda: _close_named(item[0], what, False)) if item else None
    return None
