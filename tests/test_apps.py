import json
import os
import subprocess

import pytest

from sigi import apps


@pytest.fixture
def did(monkeypatch):
    """Records what would have happened."""
    calls = []
    monkeypatch.setattr(apps, "OS", "Windows")
    monkeypatch.setitem(apps._INDEX, "items", [("Blender 4.3", "blender.lnk"), ("Spotify", "spotify.lnk"),
                                               ("OBS Studio", "obs.lnk"), ("הפרויקט שלי", "proj.lnk")])
    monkeypatch.setitem(apps._INDEX, "full", True)
    monkeypatch.setitem(apps._INDEX, "t", float("inf"))
    monkeypatch.setattr(apps, "_launch", lambda t: calls.append(("launch", t)))
    monkeypatch.setattr(apps.webbrowser, "open", lambda u: calls.append(("web", u)) or True)
    for name in ("volume", "media", "window", "close_app"):
        monkeypatch.setattr(apps, name, lambda *a, _n=name: calls.append((_n, *a)) or {"ok": True})
    return calls


class Popen:
    """A PowerShell that answers `out`; None = it never ends."""
    out, returncode, killed, seen = "", 0, 0, {}

    def __init__(self, args, **kw):
        self.args = args
        Popen.seen = dict(kw, args=args)

    def communicate(self, timeout=None):
        if self.out is None:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return self.out, ""

    def kill(self): Popen.killed += 1


def test_stop_ends_a_running_command(monkeypatch):
    from sigi.screen import STOP
    monkeypatch.setattr(apps, "OS", "Windows")
    monkeypatch.setattr(apps.subprocess, "Popen", Popen)
    monkeypatch.setattr(Popen, "out", None)
    monkeypatch.setattr(Popen, "killed", 0)
    STOP.set()
    try:
        assert not apps.run_powershell("sleep 50")["ok"] and Popen.killed == 1
    finally:
        STOP.clear()


def run(text):
    do = apps.instant(text)
    return None if do is None else (do() or "ok")


YOUTUBE, SPOTIFY = ("web", "https://www.youtube.com"), ("launch", "spotify.lnk")


@pytest.mark.parametrize("text,want", [
    # open
    ("תפתח כרום", ("launch", "chrome.exe")), ("תפתח לי בבקשה את כרום", ("launch", "chrome.exe")),
    ("פתחי ספוטיפיי", SPOTIFY), ("פתח את הכרום.", ("launch", "chrome.exe")),
    ("היי סיגי, תפתחי לי את יוטיוב בבקשה", YOUTUBE), ("סיגי תפתח יוטיוב", YOUTUBE),
    ("אפשר לפתוח יוטיוב?", YOUTUBE), ("את יכולה לפתוח לי את יוטיוב?", YOUTUBE),
    ("אתה יכול בבקשה לפתוח יוטיוב", YOUTUBE), ("תוכל לפתוח את היוטיוב", YOUTUBE),
    ("אני רוצה שתפתח לי יוטיוב", YOUTUBE), ("לפתוח יוטיוב", YOUTUBE), ("בבקשה תפתח יוטיוב עכשיו", YOUTUBE),
    ("יאללה תפתח יוטיוב", YOUTUBE), ("תפתח רגע את יוטיוב", YOUTUBE), ("תיכנס ליוטיוב", YOUTUBE),
    ("תיכנסי לאתר של יוטיוב", YOUTUBE), ("תפתח את האתר יוטיוב", YOUTUBE), ("תפעיל ספוטיפיי", SPOTIFY),
    ("הפעילי את ספוטיפיי", SPOTIFY), ("תריץ את אפליקציית ספוטיפיי", SPOTIFY), ("תפתח ספוטיפי", SPOTIFY),
    ("תפתח Spotify", SPOTIFY), ("תפתח מחשבון", ("launch", "calc.exe")),
    ("תפתח את ההגדרות", ("launch", "ms-settings:")), ("תפתח הגדרות", ("launch", "ms-settings:")),
    ("פתח ג׳ימייל", ("web", "https://mail.google.com")), ("תפתח ווטסאפ", ("web", "https://web.whatsapp.com")),
    ("תפתח וואטס-אפ", ("web", "https://web.whatsapp.com")), ("תפתח OBS Studio", ("launch", "obs.lnk")),
    ("תפתח את הפרויקט שלי", ("launch", "proj.lnk")), ("תפתח את המצלמה", ("launch", "microsoft.windows.camera:")),
    ("תפתח את תיקיית ההורדות", ("launch", "shell:Downloads")), ("תפתח דפדפן", ("web", "https://www.google.com")),
    # the way the recogniser writes it
    ("תפתח קרום", ("launch", "chrome.exe")), ("תפתחי את ה YouTube", YOUTUBE), ("תפתח יו טיוב", YOUTUBE),
    ("תפתח ספוטי פיי", SPOTIFY), ("תפתח ווטס אפ", ("web", "https://web.whatsapp.com")),
    ("תפתח ג'מייל", ("web", "https://mail.google.com")), ("תפתח צאט GPT", ("web", "https://chatgpt.com")),
    ("תפתח אינסטגראם", ("web", "https://www.instagram.com")), ("תפתח את ההגדרות של המחשב", ("launch", "ms-settings:")),
    ("תפתח בלנדר", ("launch", "blender.lnk")), ("תפעיל את blender", ("launch", "blender.lnk")),
    ("תגביר את הוליום", ("volume", "up", 10)), ("תגביר את ה volume", ("volume", "up", 10)),
    ("תגביר את הווליום ל80", ("volume", "set", 80)), ("תגביר עד הסוף", ("volume", "set", 100)),
    ("תוריד את הווליום לאפס", ("volume", "set", 0)), ("תוריד קצת את הווליום", ("volume", "down", 5)),
    ("תעלה את הווליום קצת", ("volume", "up", 5)), ("תעשה mute", ("volume", "mute")), ("תשים על מיוט", ("volume", "mute")),
    ("תסגור את ה tab", ("window", "close_tab")), ("תדלג לשיר הבא", ("media", "next")),
    ("תסגור בלנדר", ("close_app", "Blender 4.3")),
    # close
    ("סגור את כרום", ("close_app", "chrome")), ("תסגרי את הספוטיפיי", ("close_app", "spotify")),
    ("לסגור את דיסקורד", ("close_app", "discord")), ("סגור יוטיוב", ("close_app", "youtube")),
    ("סגור את זה", ("window", "close_this")), ("תסגור לי את זה בבקשה", ("window", "close_this")),
    ("סגרי את החלון", ("window", "close_window")), ("סגור את החלון הזה", ("window", "close_window")),
    ("אפשר לסגור את החלון?", ("window", "close_window")), ("סגור את האפליקציה הזאת", ("window", "close_window")),
    ("סגור את הטאב", ("window", "close_tab")), ("תסגרי את הלשונית הזאת", ("window", "close_tab")),
    ("סגור כרטיסייה", ("window", "close_tab")),
    # windows
    ("מזער", ("window", "minimize")), ("תמזערי את החלון", ("window", "minimize")),
    ("תמזער את זה", ("window", "minimize")), ("הגדל את החלון", ("window", "maximize")),
    ("תגדילי את החלון למסך מלא", ("window", "maximize")), ("שולחן העבודה", ("window", "show_desktop")),
    ("תראה לי את שולחן העבודה", ("window", "show_desktop")), ("תראי לי את שולחן העבודה", ("window", "show_desktop")),
    ("תמזער הכל", ("window", "show_desktop")), ("תעבור לשולחן העבודה", ("window", "show_desktop")),
    # sound
    ("תגביר", ("volume", "up", 10)), ("הגבירי את הווליום", ("volume", "up", 10)),
    ("תגביר קצת את המוזיקה", ("volume", "up", 5)), ("תגביר עוד קצת", ("volume", "up", 5)),
    ("תגביר הרבה", ("volume", "up", 25)), ("תעלה את הקול", ("volume", "up", 10)), ("יותר חזק", ("volume", "up", 10)),
    ("תנמיכי בבקשה", ("volume", "down", 10)), ("הנמך את הסאונד", ("volume", "down", 10)),
    ("להנמיך את השיר", ("volume", "down", 10)), ("תחליש קצת", ("volume", "down", 5)),
    ("תוריד את הווליום", ("volume", "down", 10)), ("תורידי את העוצמה", ("volume", "down", 10)),
    ("שים ווליום על 30", ("volume", "set", 30)), ("תשימי את הווליום על 30 אחוז", ("volume", "set", 30)),
    ("ווליום 40%", ("volume", "set", 40)), ("תגביר ל-80", ("volume", "set", 80)),
    ("תנמיך את המוזיקה ל 20", ("volume", "set", 20)), ("ווליום על חמישים", ("volume", "set", 50)),
    ("תגביר למקסימום", ("volume", "set", 100)), ("תגביר ב-20", ("volume", "up", 20)),
    ("תנמיכי את הקול ב 15 אחוז", ("volume", "down", 15)), ("תוריד את הווליום ל-0", ("volume", "set", 0)),
    ("תשתיק", ("volume", "mute")), ("השתיקי את המחשב", ("volume", "mute")), ("תעשה מיוט", ("volume", "mute")),
    ("בטל השתקה", ("volume", "unmute")), ("תחזיר את הקול", ("volume", "unmute")),
    ("עצור את המוזיקה", ("media", "play_pause")), ("תעצרי את הסרטון", ("media", "play_pause")),
    ("תמשיך את השיר", ("media", "play_pause")), ("פאוז", ("media", "play_pause")),
    ("תפסיק לנגן", ("media", "play_pause")), ("שיר הבא", ("media", "next")), ("תעבירי שיר", ("media", "next")),
    ("תעבור לשיר הבא", ("media", "next")), ("דלג על השיר", ("media", "next")), ("תעביר את השיר", ("media", "next")),
    ("תחזרי לשיר הקודם", ("media", "previous")), ("השיר הקודם", ("media", "previous")),
])
def test_instant(did, text, want):
    assert run(text) is not None
    assert did == [want]


@pytest.mark.parametrize("text", [
    "", "   ", "סיגי", "היי סיגי", "תודה", "כן", "כרום", "יוטיוב",
    # a second clause or more detail
    "תפתח כרום ותחפש חתולים", "תפתח כרום, תחפש חתולים", "תפתח כרום ויוטיוב", "תפתח יוטיוב ותשים שיר",
    "תפתח את המייל האחרון", "תפתח את המייל", "תפתח יוטיוב בכרום", "תפתח כרום בחלון חדש", "תפתח כרום במסך השני",
    "תפתח לשונית חדשה", "תפתח את ההגדרות של כרום", "תפתח הגדרות תצוגה", "תפתח את וואטסאפ של אמא",
    "תפתח ספוטיפיי ותנגן מוזיקה", "תפתח את הקובץ בוורד", "תפתח מסמך חדש בוורד", "תפתח את הסרטון הראשון",
    "תפתח את החלון", "תפתח את זה", "תיכנס לחשבון שלי", "תפעיל מוזיקה", "תפעיל את המצלמה", "תפעיל שעון מעורר",
    "סגור את כל הלשוניות", "סגור את כל החלונות", "תסגור הכל", "סגור את כרום ואת וורד", "תסגור את זה ותפתח כרום",
    "סגור את החלון השני", "סגור את הטאב של יוטיוב", "סגור", "תסגור את הדפדפן", "סגור בלי לשמור", "תסגור את המחשב",
    # not commands
    "אל תפתח כרום", "אל תסגור את זה", "לא לסגור את החלון", "פתחת כרום?", "למה פתחת את כרום", "איך לפתוח יוטיוב",
    "איך סוגרים את החלון", "לסגור את זה?", "רוצה לסגור את זה?", "קול 5", "תעבור לכרום", "מישהו פתח יוטיוב", "הוא הפעיל ספוטיפיי", "תגיד לו לפתוח כרום",
    "אמרתי לו תסגור את החלון", "איפה ההגדרות", "מה זה דיסקורד",
    # sound words that mean something else
    "תוריד את השיר", "תורידי את הסרטון", "תוריד את המשחק", "תעלה את הסרטון", "תגביר את הבהירות",
    "תגביר את המוזיקה בספוטיפיי", "תשתיק את המיקרופון", "תשתיק את הקבוצה", "עצור", "תפסיק", "תמשיך", "תדלג",
    "שקט", "שים על 50", "תעלה ל 5", "ווליום 300", "תגביר ל 500", "תשים שיר של עומר אדם", "תשים את השיר הבא של עומר אדם",
    "תעצור את ההקלטה", "תגביר ותעבור שיר", "תמשיך את המסמך", "תגדיל את זה", "תגדיל את התמונה", "תגדיל את הטקסט",
    "מסך מלא", "הסרטון הבא", "תמזער את התמונה", "תצלם מסך", "תכבה את המחשב", "תנעל את המחשב", "מה השעה",
    "תפתח " + "כרום " * 30,
    # everyday talk in the room
    "הגביר את הקצב", "הוריד את הווליום", "הפסיק את המשחק", "פתח תקווה 30", "סגור עניין", "אז סגור", "תסגור את החלון קר לי",
    "תפתח את הדלת", "תפתח את הקובץ", "תפתח את התפריט", "תפתח תיקייה חדשה", "תפתח חלון", "תיכנס", "תפתח",
    "תנמיך את המזגן ל 20", "תעביר ערוץ", "תעביר לי את המלח", "תחזור אחורה", "תעצור רגע", "תשים לב", "תבטל את ההזמנה",
    "תחזיר את הטאב", "תחליף סיסמה", "תדלג על הפרסומת", "תוריד כרום", "תכבה את הטלוויזיה", "מישהו יכול לסגור את החלון",
    "תסגור את החלון של כרום", "תפתח וואטסאפ עם דני", "תריץ את הקוד", "תפעיל טיימר", "ערוץ הבא", "אפשר מים",
])
def test_goes_to_the_brain(did, text):
    assert apps.instant(text) is None
    assert did == []


def test_instant_answers(did, monkeypatch):
    assert apps.instant("תפתח יוטיוב")() == ""
    assert apps.instant("תפתח מיינקראפט")() == "לא מצאתי את מיינקראפט במחשב."
    monkeypatch.setattr(apps, "close_app", lambda n: {"ok": False, "not_open": True, "error": "x"})
    assert apps.instant("סגור את דיסקורד")() is None      # could be a background browser tab
    assert apps.instant("סגור את סטים")() == "לא מצאתי חלון פתוח של סטים."
    assert apps.instant("סגור את ההגדרות")() is None      # maybe settings inside a program
    monkeypatch.setattr(apps, "close_app", lambda n: {"ok": False, "still_open": True, "error": apps._STILL_OPEN})
    assert "לשמור" in apps.instant("סגור וורד")()


def test_instant_never_scans(did, monkeypatch):
    monkeypatch.setitem(apps._INDEX, "items", [])
    monkeypatch.setitem(apps._INDEX, "full", False)
    monkeypatch.setattr(apps, "_refresh", lambda: pytest.fail("slow"))
    assert apps.instant("תפתח את משהו לא ידוע") is None
    assert apps.instant("תפתח ספוטיפיי") is not None


def test_known_names_do_not_collide():
    seen = {}
    for key, row in (*apps.KNOWN.items(), *apps.SITES.items()):
        assert len(row) == (5 if key in apps.KNOWN else 2)
        for n in row[0].split("|"):
            assert seen.setdefault(apps._key(n), key) == key
            assert apps.known(n) == key and apps.known("ה" + n) == key
    assert apps.GENERIC <= {*apps.KNOWN, *apps.SITES} and not {*apps.KNOWN} & {*apps.SITES}


# ---------------------------------------------------------------- finding programs
@pytest.mark.parametrize("query,want", [
    ("בלנדר", "Blender 4.3"), ("blender", "Blender 4.3"), ("Blander", None), ("אודסיטי", "Audacity"),
    ("פוטושופ", "Adobe Photoshop 2025"), ("פרמייר", "Adobe Premiere Pro 2025"), ("יוניטי", None),
    ("photoshop", "Adobe Photoshop 2025"), ("word", None), ("hollow night", "Hollow Knight"),
    ("הולו נייט", None), ("סטארדו ואלי", "Stardew Valley"), ("קאפקאט", "CapCut"), ("נגן המדיה", "נגן המדיה"),
    ("מה המצב", None), ("בנק הפועלים", None), ("א", None),
])
def test_fuzzy(monkeypatch, query, want):
    names = ["Blender 4.3", "Audacity", "Adobe Photoshop 2025", "Adobe Premiere Pro 2025", "WordPad", "Hollow Knight",
             "Stardew Valley", "CapCut", "נגן המדיה", "Unity Hub", "Unity 6"]
    monkeypatch.setitem(apps._INDEX, "items", [(n, n) for n in names])
    hit, _ = apps._lookup([query], 0.7)
    if want is None and query in ("Blander", "יוניטי", "הולו נייט"):   # either refused or the right one, never another
        assert hit is None or hit[0] in ("Blender 4.3", "Unity Hub", "Unity 6", "Hollow Knight")
    else:
        assert (hit and hit[0]) == want


def test_open_app(did):
    assert apps.open_app("בלנדר") == {"ok": True, "opened": "Blender 4.3"}
    assert not apps.open_app("כלום ושום דבר")["ok"]
    assert not apps.open_app("")["ok"]
    assert did == [("launch", "blender.lnk")]
    assert apps.open_app("ms-settings:display")["ok"] and did[-1] == ("launch", "ms-settings:display")


@pytest.mark.parametrize("bad", ["ms-settings:x & calc", "calc & del x", '"; Remove-Item C:\\', "C:\\evil.exe", "$(calc)", "..\\..\\x.exe"])
def test_open_app_never_runs_the_text(did, bad):
    r = apps.open_app(bad)
    assert all(t in ("calc.exe",) or t.endswith(".lnk") for _, t in did)
    assert bad not in str(did) and (r["ok"] or not did)


def test_open_falls_back(did, monkeypatch):
    def launch(t):
        if t == "winword.exe":
            raise FileNotFoundError(t)
        did.append(("launch", t))
    monkeypatch.setattr(apps, "_launch", launch)
    monkeypatch.setitem(apps._INDEX, "items", [("Word", "word.lnk"), ("WordPad", "pad.lnk")])
    assert apps.open_app("וורד")["ok"] and did == [("launch", "word.lnk")]


def test_missing_program_rescans_once(did, monkeypatch):
    scans = []

    def refresh():
        scans.append(1)
        apps._INDEX["items"] = [("Krita", "krita.lnk")]
    monkeypatch.setitem(apps._INDEX, "t", -1000.0)
    monkeypatch.setattr(apps, "_refresh", refresh)
    assert apps.open_app("krita")["ok"] and scans == [1]


def test_refresh(monkeypatch):
    monkeypatch.setattr(apps, "_INDEX", {"items": [], "t": 0.0, "full": False})
    early = []
    monkeypatch.setattr(apps, "_shortcuts", lambda: [("Foo", "foo.lnk"), ("Uninstall Foo", "u.lnk"), ("הסרת פו", "x"),
                                                     ("הסרטים שלי", "m.lnk")])
    monkeypatch.setattr(apps, "_steam_games", lambda: [("Game", "steam://rungameid/5"), ("foo", "foo.exe")])
    monkeypatch.setattr(apps, "_store_apps", lambda: early.extend(apps._INDEX["items"]) or [("Netflix", "shell:AppsFolder\\n")])
    apps._refresh()
    assert early == [("Foo", "foo.lnk"), ("הסרטים שלי", "m.lnk"), ("Game", "steam://rungameid/5")]
    assert apps._INDEX["items"] == early + [("Netflix", "shell:AppsFolder\\n")] and apps._INDEX["full"]


def test_store_apps(monkeypatch):
    seen = {}

    class Fake:
        returncode = 0

        def __init__(self, args, **kw):
            seen.update(kw, args=args)
            self.args = args

        def communicate(self, timeout):
            return json.dumps([{"Name": "מחשבון", "AppID": "Calc!App"}, {"Name": "Site", "AppID": "https://x.com"}]), ""
    monkeypatch.setattr(apps.subprocess, "Popen", Fake)
    monkeypatch.setattr(apps, "no_window", lambda: 0x08000000)
    assert apps._store_apps() == [("מחשבון", "shell:AppsFolder\\Calc!App")]
    assert seen["creationflags"] == 0x08000000 and not seen.get("shell") and isinstance(seen["args"], list)


def test_games(tmp_path):
    lib = tmp_path / "steamapps"
    lib.mkdir()
    (lib / "appmanifest_730.acf").write_text('"appid"  "730"\n"name"  "Counter-Strike 2"')
    (lib / "appmanifest_1.acf").write_text('"appid"  "1"\n"name"  "Steamworks Common Redistributables"')
    assert apps._steam_games(tmp_path) == [("Counter-Strike 2", "steam://rungameid/730")]


# ---------------------------------------------------------------- closing
def win(n, exe, title, cls="X", pid=99):
    return {"hwnd": n, "exe": exe, "title": title, "cls": cls, "pid": pid}


DESK = [win(1, "chrome", "(3) Song - YouTube - Google Chrome"), win(2, "explorer", "Program Manager", "Progman"),
        win(3, "explorer", "Documents - File Explorer", "CabinetWClass"), win(4, "notepad", "zoom notes - Notepad"),
        win(5, "winword", "a.docx - Word"), win(6, "winword", "b.docx - Word"),
        win(7, "applicationframehost", "WhatsApp"), win(8, "python", "Sigi", pid=os.getpid()),
        win(9, "chrome", "how to use netflix - Google Search - Google Chrome"), win(10, "dwm", "dwm"),
        win(11, "blender", "Blender 4.3")]


@pytest.mark.parametrize("name,closed,tab", [
    ("כרום", [1, 9], None), ("word", [5, 6], None), ("explorer", [3], None), ("explorer.exe", [3], None),
    ("youtube", [], 1), ("יוטיוב", [], 1), ("וואטסאפ", [7], None), ("zoom", [], None), ("netflix", [], None),
    ("dwm", [], None), ("Sigi", [], None), ("Program Manager", [], None), ("בלנדר", [11], None),
    ("google", [], None), ("משהו אחר", [], None),
])
def test_close_app(monkeypatch, name, closed, tab):
    got, tabs = [], []
    monkeypatch.setattr(apps, "OS", "Windows")
    monkeypatch.setattr(apps, "_windows", lambda: DESK)
    monkeypatch.setattr(apps, "_close_windows", lambda w: got.extend(x["hwnd"] for x in w) or {"ok": True})
    monkeypatch.setattr(apps, "_close_tab", lambda w: tabs.append(w["hwnd"]) or {"ok": True})
    r = apps.close_app(name)
    assert got == closed and tabs == ([tab] if tab else [])
    assert r["ok"] == bool(closed or tab)


class FakeUser32:
    def __init__(self, stay=(), denied=(), asks=()):
        self.gone, self.sent, self.keys, self.shown = set(), [], [], []
        self.stay, self.denied, self.asks = stay, denied, asks

    def PostMessageW(self, h, msg, w, l):
        if h in self.denied:
            return 0
        self.sent.append((h, msg))
        if h not in self.stay and h not in self.asks:
            self.gone.add(h)
        return 1

    def IsWindow(self, h): return h not in self.gone
    IsWindowVisible = IsWindow
    def IsWindowEnabled(self, h): return h not in self.asks
    def GetForegroundWindow(self): return 1
    def ShowWindowAsync(self, h, how): self.shown.append((h, how)); return 1
    def keybd_event(self, vk, scan, flags, extra): self.keys.append((vk, flags))


def test_close_is_polite(monkeypatch):
    def close(**kw):
        u = FakeUser32(**kw)
        monkeypatch.setattr(apps, "_user32", lambda: u)
        r = apps._close_windows([win(5, "winword", "a"), win(6, "winword", "b")], timeout=0.05)
        assert all(msg == 0x10 for _, msg in u.sent)
        return r
    assert close() == {"ok": True, "closed": ["winword"]}
    assert close(asks=(5,))["still_open"] and "לשמור" in close(asks=(5,))["error"]
    assert close(stay=(5, 6))["still_open"]
    assert "כמנהל" in close(denied=(5, 6))["error"]
    source = open(apps.__file__, encoding="utf-8").read()       # the one kill is of our own PowerShell
    assert "taskkill" not in source and source.count(".kill()") == 1 and "shell=True" not in source


@pytest.mark.parametrize("front,action,keys,shown,posted", [
    (win(1, "chrome", "x"), "close_this", [0x11, 0x57], [], []),
    (win(1, "chrome", "x"), "close_window", [], [], [1]),
    (win(1, "notepad", "x"), "close_this", [], [], [1]),
    (win(1, "notepad", "x"), "minimize", [], [(1, 6)], []),
    (win(1, "notepad", "x"), "maximize", [], [(1, 3)], []),
    (win(1, "notepad", "x"), "show_desktop", [0x5B, 0x44], [], []),
    (win(1, "explorer", "", "Progman"), "show_desktop", [], [], []),
    (win(1, "explorer", "", "Progman"), "close_window", [], [], []),
    (win(1, "explorer", "", "WorkerW"), "close_this", [], [], []),
    (None, "close_this", [], [], []),
])
def test_window(monkeypatch, front, action, keys, shown, posted):
    u = FakeUser32()
    monkeypatch.setattr(apps, "OS", "Windows")
    monkeypatch.setattr(apps, "_user32", lambda: u)
    monkeypatch.setattr(apps, "_target", lambda: front)
    r = apps.window(action)
    down = [vk for vk, flags in u.keys if not flags & 2]
    assert down == keys and len(u.keys) == 2 * len(keys)
    assert u.shown == shown and [h for h, _ in u.sent] == posted
    assert r["ok"] == bool(keys or shown or posted or action == "show_desktop")


# ---------------------------------------------------------------- the rest
@pytest.mark.parametrize("text,want", [
    ("youtube", "https://www.youtube.com"), ("גימייל", "https://mail.google.com"), ("ynet.co.il", "https://ynet.co.il"),
    ("http://a.com/b?c=1&d=2", "http://a.com/b?c=1&d=2"), ("localhost:3000", "https://localhost:3000"),
    ("https://he.wikipedia.org/wiki/חתול", "https://he.wikipedia.org/wiki/חתול"),
    ("file:///C:/x", None), ("javascript:alert(1)", None), ("ms-settings:", None), ("בנק", None), ("", None),
    ("a.com & calc", None), ('a.com"x', None), ("C:\\x.exe", None), ("https://", None), (None, None),
])
def test_web_address(text, want):
    assert apps._web_address(text) == want


def test_web(did):
    assert apps.open_website("ynet.co.il")["ok"] and did[0][1] == "https://ynet.co.il"
    assert not apps.open_website("file:///x")["ok"] and len(did) == 1


def test_volume(monkeypatch):
    u, exact = FakeUser32(), []
    monkeypatch.setattr(apps, "OS", "Windows")
    monkeypatch.setattr(apps, "_user32", lambda: u)
    monkeypatch.setattr(apps, "_volume_exact", lambda a, n: exact.append((a, n)) or {"ok": True})
    apps.volume("up"), apps.volume("set", 150), apps.volume("set", "30")
    assert exact == [("up", 10), ("set", 100), ("set", 30)]
    assert not apps.volume("set")["ok"] and not apps.volume("loud")["ok"] and not apps.volume("set", "x")["ok"]
    monkeypatch.setattr(apps, "_volume_exact", lambda a, n: 1 / 0)      # no sound device: the keyboard keys still work
    assert apps.volume("down", 10)["ok"]
    assert u.keys == [(0xAE, 1), (0xAE, 3)] * 5


def test_media_power_unknown(monkeypatch):
    u, ran = FakeUser32(), []
    monkeypatch.setattr(apps, "OS", "Windows")
    monkeypatch.setattr(apps, "_user32", lambda: u)
    monkeypatch.setattr(apps.subprocess, "run", lambda a, **k: ran.append((a, k)) or subprocess.CompletedProcess(a, 0, "", ""))
    assert apps.media("next")["ok"] and u.keys == [(0xB0, 1), (0xB0, 3)]
    assert not apps.media("x")["ok"] and not apps.power("x")["ok"] and not apps.window("x")["ok"]
    assert apps.power("restart")["ok"] and ran[0][0][1:] == ["/r", "/t", "10"] and not ran[0][1].get("shell")
    assert apps.power("cancel")["ok"] and ran[1][0][1:] == ["/a"]       # "עצור" right after he approved it
    monkeypatch.setattr(apps, "_powershell", lambda c, *_: subprocess.CompletedProcess(c, 0, "", ""))
    assert apps.run_powershell("Get-Date") == {"ok": True, "exit_code": 0, "output": ""}


def test_off_windows_is_quiet(monkeypatch):
    monkeypatch.setattr(apps, "OS", "Linux")
    apps.warm()
    for r in (apps.open_app("כרום"), apps.close_app("כרום"), apps.volume("up"), apps.media("next"),
              apps.window("minimize"), apps.power("lock"), apps.run_powershell("x")):
        assert r["ok"] is False and r["error"]
