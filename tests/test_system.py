import hashlib
import queue
import subprocess
import sys
import threading
import types
from pathlib import Path

import httpx
import pytest

from sigi import system as S

API = f"https://api.github.com/repos/{S.UPDATE_REPO}/releases/latest"
URL = f"https://github.com/{S.UPDATE_REPO}/releases/download/v99.0/JARVIS-Setup.exe"
CDN = "https://release-assets.githubusercontent.com/x/JARVIS-Setup.exe"
SETUP = b"MZ" + b"sigi" * 1000


# ---------------------------------------------------------------- hotkey
def test_parse_hotkey():
    assert S.parse_hotkey("ctrl+alt+space") == (3, 0x20)
    assert S.parse_hotkey("Win + Shift + s") == (12, ord("S"))
    assert S.parse_hotkey("f9") == (0, 0x78)


@pytest.mark.parametrize("bad", ["", "space", "a", "shift+a", "ctrl", "ctrl+alt", "ctrl+a+b", "ctrl+nope", "ctrl+ש"])
def test_parse_hotkey_bad(bad):
    with pytest.raises(ValueError):
        S.parse_hotkey(bad)


class FakeUser32:
    def __init__(self, taken=()):
        self.q, self.taken, self.held, self.threads = queue.Queue(), taken, [], []

    def PeekMessageW(self, *a):
        return 0

    def RegisterHotKey(self, hwnd, id_, mods, vk):
        self.threads.append(threading.get_ident())
        if vk in self.taken:
            return 0
        self.held.append((mods, vk))
        return 1

    def UnregisterHotKey(self, hwnd, id_):
        self.threads.append(threading.get_ident())
        self.held.pop()
        return 1

    def GetMessageW(self, ref, *a):
        ref._obj.message = m = self.q.get(timeout=5)
        return 0 if m == S.Hotkey.WM_QUIT else 1

    def PostThreadMessageW(self, tid, m, *a):
        assert tid == 77
        self.q.put(m)
        return 1


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(S, "OS", "Windows")
    u = FakeUser32(taken=(ord("T"),))
    monkeypatch.setattr(S, "_user32", lambda: u)
    monkeypatch.setattr(S, "_kernel32", lambda: types.SimpleNamespace(GetCurrentThreadId=lambda: 77))
    return u


def test_hotkey_fires_and_survives_bad_callback(win):
    hits, two = [], threading.Event()

    def cb():
        hits.append(1)
        if len(hits) == 2:
            two.set()
        raise RuntimeError("boom")
    h = S.Hotkey("ctrl+alt+space", cb)
    assert h.start() and h.ok
    assert win.held == [(3 | 0x4000, 0x20)]
    win.q.put(0x312)
    win.q.put(0x312)
    assert two.wait(2)
    h.stop()
    assert win.held == []
    assert len(set(win.threads)) == 1        # registered and released on the same thread


def test_hotkey_taken_then_changed_then_off(win):
    h = S.Hotkey("ctrl+t", lambda: None)
    assert h.start() is False and h.ok is False
    assert h.set("ctrl+alt+space") and h.ok
    assert h.set("") and h.ok and win.held == []
    assert h.set("garbage") is False
    h.stop()
    h.stop()


# ---------------------------------------------------------------- one copy / signal
def test_single_instance_and_signal(monkeypatch):
    monkeypatch.setattr(S, "OS", "Windows")
    monkeypatch.setattr(S, "_handles", {})
    names, err, sem = [], [0], threading.Semaphore(0)

    def wait(handle, ms):
        assert handle == "event"
        return 0 if sem.acquire(timeout=2) else 0x102

    def mutex(a, b, name):
        names.append(name)
        return "mutex"
    k = types.SimpleNamespace(CreateMutexW=mutex, CreateEventW=lambda a, b, c, name: names.append(name) or "event",
                              SetEvent=lambda h: sem.release() or 1, WaitForSingleObject=wait)
    monkeypatch.setattr(S, "_kernel32", lambda: k)
    monkeypatch.setattr(S.ctypes, "set_last_error", lambda e: None, raising=False)
    monkeypatch.setattr(S.ctypes, "get_last_error", lambda: err[0], raising=False)
    assert S.already_running() is False
    err[0] = 183
    assert S.already_running() is True
    assert names[0] == "Global\\MrSigal.JARVIS"      # same as the old versions
    assert S.signal_first() is True                  # sent before anyone watches: must not be lost
    got = threading.Event()
    S.watch_signal(got.set)
    assert got.wait(2)


# ---------------------------------------------------------------- start with Windows
def test_startup_shortcut(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "OS", "Windows")
    monkeypatch.setattr(S, "FROZEN", True)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    exe = tmp_path / "O'Brien" / "JARVIS.exe"
    monkeypatch.setattr(sys, "executable", str(exe))
    lnk = S._shortcut_path()
    lnk.parent.mkdir(parents=True)
    calls = []

    def run(cmd, **kw):
        calls.append(cmd[-1])
        lnk.write_bytes("|".join(["--background", str(exe.parent), str(exe)]).encode("utf-16-le"))
        return types.SimpleNamespace(returncode=0, stderr=b"")
    monkeypatch.setattr(subprocess, "run", run)
    assert S.set_start_with_windows(True)
    assert "O''Brien" in calls[0] and "'--background'" in calls[0] and lnk.name == "JARVIS.lnk"
    assert S.set_start_with_windows(True) and len(calls) == 1        # already right
    lnk.write_bytes(b"old shortcut")
    assert S.set_start_with_windows(True) and len(calls) == 2
    assert S.set_start_with_windows(False) and not lnk.exists()
    assert S.set_start_with_windows(False)


# ---------------------------------------------------------------- tray
def test_tray(monkeypatch):
    made = {}

    class Icon:
        def __init__(self, name, img, title, menu):
            made.update(menu=menu, icon=self, stopped=False)

        def run_detached(self):
            made["running"] = True

        def stop(self):
            made["stopped"] = True
    fake = types.SimpleNamespace(Icon=Icon, Menu=lambda *a: a, MenuItem=lambda text, fn, default=False: (text, fn))
    monkeypatch.setitem(sys.modules, "pystray", fake)
    monkeypatch.setattr(S, "_tray", None)
    got = []
    assert S.start_tray(lambda: got.append("s"), lambda: got.append("w"), lambda: got.append("q")) is made["icon"]
    assert [t for t, _ in made["menu"]] == ["הגדרות", "כתוב לסיגי", "יציאה"]
    for _, fn in made["menu"]:
        fn(made["icon"], None)
    assert got == ["s", "w", "q"] and made["running"] and made["stopped"]


# ---------------------------------------------------------------- updates
def release(**asset):
    a = {"name": "JARVIS-Setup.exe", "size": len(SETUP), "browser_download_url": URL,
         "digest": "sha256:" + hashlib.sha256(SETUP).hexdigest(), **asset}
    return httpx.Response(200, json={"tag_name": "v99.0", "assets": [a]})


@pytest.fixture
def net(monkeypatch):
    """Routes httpx to a dict url -> response, following redirects for real."""
    routes = {API: release(), URL: httpx.Response(302, headers={"location": CDN}), CDN: httpx.Response(200, content=SETUP)}

    def handle(req):
        r = routes[str(req.url)]
        if isinstance(r, Exception):
            raise r
        return httpx.Response(r.status_code, headers=r.headers, content=r.content)
    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(httpx, "get", client.get)
    monkeypatch.setattr(httpx, "stream", client.stream)
    monkeypatch.setattr(S, "VERSION", "11.0")
    return routes


@pytest.fixture
def pc(net, monkeypatch, tmp_path):
    monkeypatch.setattr(S, "OS", "Windows")
    monkeypatch.setattr(S, "_updating", threading.Lock())
    monkeypatch.setattr(S.tempfile, "tempdir", str(tmp_path))
    p = types.SimpleNamespace(net=net, ran=[], exits=[], tmp=tmp_path)

    def popen(cmd, **kw):
        assert Path(cmd[0]).read_bytes() == SETUP
        p.ran.append((cmd, kw))
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(S, "_exit_soon", lambda: p.exits.append(1))
    return p


def test_versions():
    assert S._vtuple("v11.0") == S._vtuple("11") < S._vtuple("11.0.1") < S._vtuple("11.10")
    assert S._vtuple("beta") == ()


def test_check(net, monkeypatch):
    r = S.check_update()
    assert r["ok"] and r["available"] and (r["current"], r["latest"]) == ("11.0", "99.0")
    monkeypatch.setattr(S, "VERSION", "99.0")
    assert S.check_update()["available"] is False
    net[API] = httpx.Response(200, json={"tag_name": "v100", "assets": []})
    assert S.check_update()["available"] is False


def test_check_when_api_is_limited(net):
    net[API] = httpx.Response(403)
    page = f"https://github.com/{S.UPDATE_REPO}/releases/latest"
    net[page] = httpx.Response(302, headers={"location": f"https://github.com/{S.UPDATE_REPO}/releases/tag/v99.0"})
    r = S.check_update()
    assert r["available"] and r["installer"]["url"] == URL
    net[page] = httpx.ConnectError("offline")
    r = S.check_update()
    assert r["ok"] is False and r["error"] and r["available"] is False


def test_update_runs_installer_once(pc, monkeypatch):
    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    (pc.tmp / "sigi-update-old").mkdir()
    assert S.update_now() == {"ok": True}
    (cmd, kw), = pc.ran
    assert cmd[1:] == ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]
    assert "_PYI_ARCHIVE_FILE" not in kw["env"] and kw["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert pc.exits == [1] and not (pc.tmp / "sigi-update-old").exists()
    assert S.update_now()["ok"] is False and len(pc.ran) == 1


def test_update_without_known_size(pc):
    pc.net[API] = release(size=0, digest=None)
    assert S.update_now() == {"ok": True}


@pytest.mark.parametrize("change", [
    {API: release(size=len(SETUP) + 1)},                                    # cut short
    {API: release(size=len(SETUP) - 1)},                                    # longer than promised
    {API: release(digest="sha256:" + "0" * 64)},
    {API: release(browser_download_url="https://evil.example/JARVIS-Setup.exe")},
    {API: release(browser_download_url="http://github.com/JARVIS-Setup.exe")},
    {URL: httpx.Response(302, headers={"location": "https://evil.example/s.exe"}),
     "https://evil.example/s.exe": httpx.Response(200, content=SETUP)},
    {CDN: httpx.Response(404)},
    {API: release(size=0, digest=None), CDN: httpx.Response(200, content=b"<html>")},
    {CDN: httpx.ConnectError("gone")},
])
def test_bad_download_never_runs(pc, change):
    pc.net.update(change)
    r = S.update_now()
    assert r["ok"] is False and r["error"]
    assert pc.ran == [] and pc.exits == [] and list(pc.tmp.iterdir()) == []
    assert not S._updating.locked()                  # can try again


def test_no_update_needed(pc, monkeypatch):
    monkeypatch.setattr(S, "VERSION", "99.0")
    assert S.update_now()["ok"] is False and pc.ran == []


def test_github_hosts():
    assert S._is_github(URL) and S._is_github(CDN)
    assert not S._is_github("https://github.com.evil.example/x")
    assert not S._is_github("https://evilgithubusercontent.com/x")


@pytest.mark.skipif(S.OS == "Windows", reason="Linux only")
def test_quiet_off_windows():
    assert S.already_running() is False and S.signal_first() is False and S.watch_signal(print) is None
    assert S.set_start_with_windows(True) is False and S.update_now()["ok"] is False
    assert S.Hotkey("ctrl+alt+space", print).start() is False
