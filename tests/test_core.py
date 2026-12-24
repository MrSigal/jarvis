import base64
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parent.parent / "sigi" / "core.py"
KEY = "sk-ant-api03-Secret_Key-123456"


def fake_dpapi(data, protect):
    if protect:
        return b"X" + data[::-1]
    if data[:1] != b"X":
        raise OSError("DPAPI failed")
    return data[1:][::-1]


def blob(key):
    return "dpapi:" + base64.b64encode(fake_dpapi(key.encode(), True)).decode()


@pytest.fixture
def start(tmp_path, monkeypatch):
    """start(windows) = a fresh private copy of core.py on tmp_path, as after a program launch."""
    monkeypatch.setenv("SIGI_DATA_DIR", str(tmp_path))
    made = []

    def _start(windows=True):
        close(made)
        spec = importlib.util.spec_from_file_location("core_under_test", SOURCE)
        core = importlib.util.module_from_spec(spec)
        if windows:
            import platform
            monkeypatch.setattr(platform, "system", lambda: "Windows")
            code = SOURCE.read_text(encoding="utf-8")
            head, tail = code.rsplit("load_config()", 1)
            exec(compile(head, str(SOURCE), "exec"), core.__dict__)
            core._dpapi = fake_dpapi
            core.load_config()
        else:
            spec.loader.exec_module(core)
        made.append(core)
        return core
    yield _start
    close(made)


def close(made):
    for core in made:
        for h in list(core.log.handlers):
            h.close()
            core.log.removeHandler(h)
    made.clear()


def disk(tmp_path):
    return json.loads((tmp_path / "sigi.json").read_text(encoding="utf-8"))


def put(tmp_path, name, data):
    (tmp_path / name).write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


def test_first_run_defaults(start, tmp_path):
    core = start(windows=False)
    assert core.CFG == core.DEFAULTS == disk(tmp_path)
    assert core.VERSION and core.DATA_DIR == tmp_path


@pytest.mark.parametrize("stored", [KEY, blob(KEY)])
def test_import_only_listed_settings(start, tmp_path, stored):
    old = {"anthropic_api_key": stored, "daily_limit_usd": 2.5, "voice": "he-IL-HilaNeural", "wake_threshold": 0.4,
           "start_with_windows": False, "_sigi_v100": True, "pause_seconds": 3, "follow_up_seconds": 10,
           "user_name": "x", "mail_address": "a@b.c", "claude_model": "claude-sonnet-5-6"}
    put(tmp_path, "config.json", old)
    others = ("memory.json", "reminders.json", "lists.json", "mail_state.json", "voice_profile.json", "jarvis.log")
    for name in others:
        put(tmp_path, name, "old data")
        os.utime(tmp_path / name, (1, 1))
    core = start()
    assert core.CFG == {**core.DEFAULTS, "anthropic_api_key": KEY, "daily_cap": 2.5, "voice": "he-IL-HilaNeural",
                        "wake_threshold": 0.4, "start_with_windows": False}
    assert disk(tmp_path)["anthropic_api_key"] == blob(KEY)
    assert json.loads((tmp_path / "config.json").read_text()) == old
    for name in others:                                 # neither read, changed nor deleted
        s = (tmp_path / name).stat()
        assert (s.st_size, s.st_mtime, s.st_atime) == (8, 1, 1)


def test_import_happens_once(start, tmp_path):
    put(tmp_path, "config.json", {"anthropic_api_key": KEY})
    core = start()
    core.CFG["anthropic_api_key"] = ""
    assert core.save_config()
    assert start().CFG["anthropic_api_key"] == ""


def test_older_config_drops_old_voice_and_sensitivity(start, tmp_path):
    put(tmp_path, "config.json", {"anthropic_api_key": KEY, "voice": "he-IL-HilaNeural", "wake_threshold": 0.3})
    core = start()
    assert core.CFG["voice"] == core.DEFAULTS["voice"] and core.CFG["wake_threshold"] == 0.6
    assert core.CFG["anthropic_api_key"] == KEY


@pytest.mark.parametrize("old", ["{bad", "[]", {"anthropic_api_key": 5, "daily_limit_usd": "abc"}])
def test_bad_old_config(start, tmp_path, old):
    put(tmp_path, "config.json", old)
    core = start()
    assert core.CFG == core.DEFAULTS


@pytest.mark.parametrize("bad", ["", "{\"voice\":", "[1]", "null", "\x00" * 50])
def test_damaged_settings_survive(start, tmp_path, bad):
    put(tmp_path, "config.json", {"anthropic_api_key": blob(KEY)})
    put(tmp_path, "sigi.json", bad)
    core = start()
    assert core.CFG["anthropic_api_key"] == KEY           # recovered from the old file
    assert disk(tmp_path)["voice"] == core.DEFAULTS["voice"]
    assert (tmp_path / "sigi.bad").exists()


def test_unreadable_for_a_moment_is_not_overwritten(start, tmp_path, monkeypatch):
    core = start()
    core.CFG["anthropic_api_key"] = KEY
    core.save_config()
    before = (tmp_path / "sigi.json").read_bytes()

    def locked(self):
        raise PermissionError("locked")
    with monkeypatch.context() as m:
        m.setattr(Path, "read_bytes", locked)
        m.setattr(core.time, "sleep", lambda s: None)
        assert core.load_config() == core.DEFAULTS
    assert (tmp_path / "sigi.json").read_bytes() == before


def test_unknown_and_bad_values(start, tmp_path):
    put(tmp_path, "sigi.json", {"memory": "x", "daily_cap": -5, "wake_threshold": "0.5", "speak": "yes",
                                "model": "gpt", "pause_seconds": float("nan"), "follow_up_seconds": True,
                                "hotkey": "Ctrl + Shift + F9", "only_my_voice": 1})
    core = start()
    assert core.CFG == {**core.DEFAULTS, "daily_cap": 0.05, "wake_threshold": 0.5, "hotkey": "ctrl+shift+f9",
                        "only_my_voice": True}
    core.CFG.update(junk=1, voice=None)
    assert core.save_config()
    assert "junk" not in core.CFG and core.CFG["voice"] == core.DEFAULTS["voice"]
    assert set(disk(tmp_path)) == set(core.DEFAULTS)


def test_clean_value(start):
    clean = start().clean_value
    assert clean("hotkey", "") == "" and clean("hotkey", "space") is None and clean("hotkey", "ctrl+") is None
    assert clean("anthropic_api_key", f" \u200f{KEY}\n") == KEY
    assert clean("anthropic_api_key", "sk-\u2022\u2022\u2022") is None
    assert clean("daily_cap", float("inf")) is None and clean("daily_cap", 10 ** 400) is None
    assert clean("daily_cap", []) is None and clean("nothing", 1) is None


def test_key_that_cannot_be_decrypted_stays_on_disk(start, tmp_path):
    foreign = "dpapi:" + base64.b64encode(b"other user").decode()
    put(tmp_path, "sigi.json", {"anthropic_api_key": foreign})
    core = start()
    assert core.CFG["anthropic_api_key"] == ""
    core.CFG["speak"] = False
    core.save_config()
    assert disk(tmp_path)["anthropic_api_key"] == foreign
    core.CFG["anthropic_api_key"] = KEY
    core.save_config()
    assert disk(tmp_path)["anthropic_api_key"] == blob(KEY)


def test_never_plain_on_windows(start, tmp_path):
    core = start()

    def broken(data, protect):
        raise OSError("no")
    core._dpapi = broken
    core.CFG["anthropic_api_key"] = KEY
    assert core.save_config() is False
    assert KEY not in (tmp_path / "sigi.json").read_text() and core.CFG["anthropic_api_key"] == KEY
    core._dpapi = fake_dpapi
    assert core.save_config() and disk(tmp_path)["anthropic_api_key"] == blob(KEY)


def test_failed_save_keeps_previous_file(start, tmp_path, monkeypatch):
    core = start()
    before = (tmp_path / "sigi.json").read_bytes()

    def fail(*a):
        raise PermissionError("busy")
    monkeypatch.setattr(core.os, "replace", fail)
    monkeypatch.setattr(core.time, "sleep", lambda s: None)
    core.CFG["speak"] = False
    assert core.save_config() is False
    assert (tmp_path / "sigi.json").read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))


def test_log_never_holds_the_key(start, tmp_path):
    core = start()
    core.CFG["anthropic_api_key"] = "custom-key-987654"
    core.log.info("a %s b %s c %s", KEY, "custom-key-987654", blob(KEY))
    try:
        raise ValueError(KEY)
    except ValueError:
        core.log.exception("failed")
    text = (tmp_path / "sigi.log").read_text(encoding="utf-8")
    try:
        open(tmp_path / "מה שהוא אמר")
    except OSError:
        core.log.exception("failed")
    text = (tmp_path / "sigi.log").read_text(encoding="utf-8")
    assert "Traceback" in text and "[key]" in text and "FileNotFoundError 2" in text and "ValueError" in text
    assert "מה שהוא אמר" not in text.replace('open(tmp_path / "מה שהוא אמר")', "")      # its own source line
    for secret in (KEY, "custom-key-987654", blob(KEY)):
        assert secret not in text


def test_hebrew_only(start):
    f = start().hebrew_only
    assert f(" תפתח Fortnite ") == "תפתח Fortnite"
    assert not f("hello") and not f("привет שלום") and not f(None) and not f("א")


def test_import_is_light():
    import subprocess
    code = "import sys, sigi.core; print([m for m in ('anthropic','webview','numpy') if m in sys.modules])"
    env = {**os.environ, "SIGI_DATA_DIR": os.environ.get("PYTEST_TMP", "/tmp/sigi-import-test")}
    out = subprocess.run([sys.executable, "-c", code], cwd=SOURCE.parent.parent, env=env, capture_output=True, text=True)
    assert out.stdout.strip() == "[]", out.stderr
