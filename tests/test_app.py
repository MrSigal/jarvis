"""The loop with fake ears, brain and voice: no Windows, sound or network."""
import threading
import time
import types

import numpy as np
import pytest

from sigi import app as A
from sigi.core import CFG, DEFAULTS
from sigi.ears import Ears
from sigi.voiceid import DENIED

LOUD = np.full(16000, 1000, np.int16)
QUIET = np.full(16000, 100, np.int16)


class FakeEars:
    """script: for each listen(): text | (text, pcm) | exception; "" ends the script with silence."""
    level_of = staticmethod(Ears.level_of)

    def __init__(self):
        self.script, self.wakes, self.mic_ok = [], [], True
        self.ref_level, self.last_pcm, self._keep = 1000.0, None, False
        self.timeouts, self.work, self.talk = [], [], False
        self.closed = False

    def read(self):
        time.sleep(0.002)
        return b""

    def flush(self): pass
    def beep(self): pass
    def close(self): self.closed = True

    def wait_wake(self, chunk):
        w = self.wakes.pop(0) if self.wakes else None
        if isinstance(w, Exception):
            raise w
        return w

    def listen(self, timeout=6.0):
        self.timeouts.append(timeout)
        self.last_pcm = None
        if not self.script:
            end = time.monotonic() + min(timeout, 0.7)
            while time.monotonic() < end:
                self.read()
            return None
        s = self.script.pop(0)
        if s == "wait":
            for _ in range(1500):
                self.read()
            raise AssertionError("nobody interrupted")
        text, self.last_pcm = s if isinstance(s, tuple) else (s, LOUD)
        return text

    def follow_work(self, done, on_text):
        for w in self.work:
            on_text(w)
        self.work = []
        done.wait(5)

    def follow_talk(self, done, stop):
        if self.talk:
            self.talk = False
            stop()
            return True
        done.wait(5)
        return False


class FakeBrain:
    def __init__(self):
        self.asked, self.answers, self.corrections = [], [], []
        self.error, self.ignored, self.guiding = "", False, False
        self.stops, self.gate, self.running = 0, None, threading.Event()

    def ask(self, text):
        self.asked.append(text)
        self.ignored = False
        self.running.set()
        if self.gate:
            self.gate.wait(5)
        a = self.answers.pop(0) if self.answers else ""
        if isinstance(a, Exception):
            raise a
        if a == "IGNORE":
            self.ignored = True
            return ""
        return a

    def correct(self, text):
        self.corrections.append(text)
        return self.running.is_set() and self.gate is not None

    def stop(self):
        self.stops += 1
        if self.gate:
            self.gate.set()

    def warm(self): pass


class FakeVoice:
    def __init__(self):
        self.said, self.gate, self.stops, self.speaking = [], None, 0, threading.Event()

    def say(self, text):
        self.said.append(text)
        self.speaking.set()
        if self.gate:
            self.gate.wait(5)
        return True

    def stop(self):
        self.stops += 1
        if self.gate:
            self.gate.set()

    def warm(self): pass
    def preview(self, voice): return True


@pytest.fixture
def ui(monkeypatch):
    calls = []

    class Rec:
        def __getattr__(self, name):
            return lambda *a, **k: calls.append((name, *a))
    rec = Rec()
    rec.calls = calls
    monkeypatch.setattr(A, "ui", rec)
    monkeypatch.setattr(A, "save_config", lambda: True)
    monkeypatch.setattr(A.apps, "instant", lambda t: (lambda: "הגברתי.") if t == "תגביר" else None)
    CFG.update(DEFAULTS, follow_up_seconds=1.0)
    yield rec
    CFG.update(DEFAULTS)


@pytest.fixture
def app(ui):
    a = A.Assistant()
    a.thread = threading.current_thread()
    a.use_ears(FakeEars())
    a.brain, a.speaker = FakeBrain(), FakeVoice()
    a.phase = "idle"
    return a


def aside(fn):
    t = threading.Thread(target=fn, daemon=True)
    t.start()
    return t


def test_wake_with_words_answers_and_leaves(app, ui):
    app.ears.wakes, app.brain.answers = [None, "מה כתוב פה"], ["כתוב שלום"]
    app.turn()
    assert app.brain.asked == ["מה כתוב פה"] and app.speaker.said == ["כתוב שלום"]
    assert ui.calls[-1] == ("js", "conversation", False)
    assert app.phase == "idle"


def test_name_only_then_sentence(app):
    app.ears.wakes, app.ears.script = [""], ["תפתח את המייל"]
    app.turn()
    assert app.brain.asked == ["תפתח את המייל"] and app.ears.timeouts[0] == A.FIRST


def test_instant_does_not_ask_the_brain(app):
    app.ears.wakes = ["תגביר"]
    app.turn()
    assert app.brain.asked == [] and app.speaker.said == ["הגברתי."]


def test_instant_that_failed_goes_to_the_brain(app, monkeypatch):
    monkeypatch.setattr(A.apps, "instant", lambda t: lambda: None)
    app.think("תפתח משהו")
    assert app.brain.asked == ["תפתח משהו"]


def test_typed_needs_no_ears(app):
    app.ears, app._ears_at = None, time.monotonic() + 99
    app.typed("  open chrome ")
    app.turn()
    assert app.brain.asked == ["open chrome"]


def test_follow_up_ignores_far_talk_and_keeps_his_loudness(app, ui):
    CFG["follow_up_seconds"] = 1.5
    app.ears.wakes, app.ears.script = ["שאלה ראשונה"], [("מישהו ברקע", QUIET), "ועוד שאלה"]
    app.turn()
    assert app.brain.asked == ["שאלה ראשונה", "ועוד שאלה"]
    assert app.ears.ref_level == 1000.0 and ("js", "forgetLast") in ui.calls


def test_brain_can_ignore(app, ui):
    app.ears.wakes, app.brain.answers = ["בלה בלה"], ["IGNORE"]
    app.turn()
    assert app.speaker.said == [] and ("js", "forgetLast") in ui.calls


@pytest.mark.parametrize("word", ["תודה", "זהו, תודה.", "לא משנה", "עצור", "תודה סיגי"])
def test_goodbye_ends_it(app, word):
    app.ears.wakes, app.ears.script = ["שאלה"], [word, "לא אמור להישמע"]
    app.turn()
    assert app.brain.asked == ["שאלה"] and app.brain.stops == 1


def test_question_and_guiding_wait_longer(app):
    app.brain.answers = ["לשלוח?"]
    app.think("תשלח")
    assert app.follow == A.QUESTION
    app.brain.guiding = True
    app.think("איפה זה")
    assert app.follow == A.GUIDE


def test_long_wait_only_takes_the_next_step(app):
    app.ears.last_pcm = LOUD
    assert app.meant_for_me("הבא", 1000, True) and app.meant_for_me("אוקיי, עשיתי", 1000, True)
    assert not app.meant_for_me("אמא התקשרה אליי", 1000, True)
    assert app.meant_for_me("סיגי תעזור לי", 1000, True)
    assert app.meant_for_me("אמא התקשרה אליי", 1000, False)


def test_hotkey_stops_work(app, ui):
    app.brain.gate, app.brain.answers = threading.Event(), ["לא אמור להיאמר"]
    app.ears.wakes = ["תעשה משהו ארוך"]
    aside(lambda: (app.brain.running.wait(3), app.call()))
    t0 = time.monotonic()
    app.turn()
    assert time.monotonic() - t0 < 2 and app.speaker.said == []
    assert ("toast", "עצרתי") in ui.calls and app.ears.timeouts == []        # no listening after a stop by hand


def test_hotkey_stops_speech(app):
    app.speaker.gate, app.brain.answers, app.ears.wakes = threading.Event(), ["תשובה ארוכה"], ["שאלה"]
    aside(lambda: (app.speaker.speaking.wait(3), app.call()))
    app.turn()
    assert app.speaker.stops and app.ears.timeouts == []


def test_hotkey_while_listening(app):
    app.ears.script = ["wait"]
    app.called.set()
    aside(lambda: (wait_for(lambda: app.phase == "hearing"), app.call()))
    app.turn()                                    # pressed twice = changed his mind
    assert app.brain.asked == []


def wait_for(check, limit=3):
    end = time.monotonic() + limit
    while not check() and time.monotonic() < end:
        time.sleep(0.005)
    return check()


def test_hotkey_in_the_follow_up_starts_over(app):
    app.ears.wakes, app.ears.script = ["שאלה"], ["wait", "בקשה חדשה"]
    aside(lambda: (wait_for(lambda: app.phase == "hearing"), app.call()))
    app.turn()
    assert app.brain.asked == ["שאלה", "בקשה חדשה"] and app.ears.timeouts[1] == A.FIRST


def test_voice_stop_and_correction(app, ui):
    app.brain.gate, app.ears.work = threading.Event(), ["לא, הטאב השני", "עצור"]
    app.ears.wakes = ["תסגור את הטאב"]
    app.brain.running.set()
    app.turn()
    assert app.brain.corrections == ["לא, הטאב השני"] and app.brain.stops == 1
    assert ("hearing", "לא, הטאב השני") in ui.calls and app.ears.timeouts      # after a stop by voice he may go on


def test_correction_that_came_too_late_is_the_next_request(app):
    app.ears.work, app.ears.wakes = ["לא, הטאב השני"], ["תסגור את הטאב"]
    app.turn()
    assert app.brain.asked == ["תסגור את הטאב", "לא, הטאב השני"]
    app.ears.work = ["לא ככה"]
    app.typed("תעשה")
    app.turn()
    assert app.brain.asked[-2:] == ["תעשה", "לא ככה"]


def test_barge_in(app):
    app.ears.wakes, app.ears.talk, app.ears.script = ["שאלה"], True, ["משהו אחר"]
    app.brain.answers = ["תשובה"]
    app.turn()
    assert app.speaker.stops == 1 and app.brain.asked == ["שאלה", "משהו אחר"]


def test_typing_while_busy(app):
    app.phase, app.brain.gate = "working", threading.Event()
    app.brain.running.set()
    app.typed("לא שם")
    assert app.brain.corrections == ["לא שם"] and app.text_q.empty()
    app.typed("עצור")
    assert app.halt.is_set()
    app.phase = "speaking"
    app.typed("שאלה חדשה")
    assert app.text_q.get_nowait() == "שאלה חדשה" and app.speaker.stops == 2


def test_error_in_one_turn_does_not_end_the_loop(app, ui):
    app.brain.answers = [RuntimeError("x"), "טוב"]
    app.typed("א")
    app.typed("ב")
    app.safe_turn()
    assert ("toast", A.OOPS, "error") in ui.calls and app.phase == "idle"
    app.safe_turn()
    assert app.speaker.said == ["טוב"]


def test_broken_ears_are_replaced(app, monkeypatch):
    old, new = app.ears, FakeEars()
    old.wakes, new.wakes = [OSError("gone")], ["אני כאן"]
    monkeypatch.setattr(A, "Ears", lambda: new)
    A.Ears.is_stop, A.Ears.NAME_RE = Ears.is_stop, Ears.NAME_RE
    app._ears_wait = 0.01
    app.turn()
    assert old.closed and app.ears is new and app.brain.asked == ["אני כאן"]


def test_no_microphone_opens_the_writing_box(app, ui):
    app.ears.mic_ok = False
    app.called.set()
    app.turn()
    assert ("write",) in ui.calls


def test_stranger_is_told_once(app, ui):
    app.ears.wakes = [DENIED, DENIED, "שלום"]
    app.turn()
    assert sum(c[0] == "toast" for c in ui.calls) == 1


def test_no_key_opens_settings(app, ui):
    app.brain.error, app.brain.answers = "no_key", ["חסר מפתח"]
    app.think("מה זה")
    assert ("settings",) in ui.calls


# ------------------------------------------------------------------ the page
def test_settings_never_show_the_key(app):
    CFG["anthropic_api_key"] = "sk-ant-secret-123"
    s = A.Api(app).get_settings()
    assert "sk-ant-secret-123" not in str(s) and s["has_key"] is True
    assert {"version", "spent_today", "voice_enrolled", "mic_ok"} <= set(s)


def test_save_settings(app, monkeypatch):
    api = A.Api(app)
    app.hotkey = types.SimpleNamespace(set=lambda c: c != "ctrl+alt+x")
    monkeypatch.setattr(A, "check_key", lambda k: None if "good" in k else "לא")
    assert api.save_settings({"daily_cap": 3})["ok"] and CFG["daily_cap"] == 3
    assert not api.save_settings({"model": "gpt"})["ok"]
    assert not api.save_settings({"hotkey": "ctrl+alt+x"})["ok"] and CFG["hotkey"] == DEFAULTS["hotkey"]
    assert not api.save_settings({"anthropic_api_key": "sk-ant-bad"})["ok"] and not CFG["anthropic_api_key"]
    assert api.save_settings({"anthropic_api_key": "sk-ant-good"})["ok"]
    assert not api.save_settings({"only_my_voice": True})["ok"]


def test_enroll_runs_on_the_loop_thread(app, monkeypatch):
    got = []
    monkeypatch.setattr(A.voice_id, "enroll", lambda clips: got.append(len(clips)) or (True, ""))
    app.ears.script = ["היי סיגי"] * 4
    out = []
    t = aside(lambda: out.append(A.Api(app).enroll_voice()))
    app.jobs_seen = wait_for(lambda: not app.jobs.empty())
    app.typed("סוף")
    app.run_job()
    t.join(3)
    assert out == [{"ok": True}] and got == [4] and app.phase == "idle"


def test_update_answer_fits_the_page(app, monkeypatch):
    monkeypatch.setattr(A.system, "check_update", lambda: {"ok": True, "latest": "11.0", "available": False})
    assert A.Api(app).check_update()["version"] == ""


def test_public_api_is_the_contract(app):
    names = {n for n in dir(A.Api(app)) if not n.startswith("_")}
    assert names == {"ui_ready", "shape", "push_to_talk", "stop", "send_text", "get_settings", "save_settings", "test_voice",
                     "enroll_voice", "forget_voice", "check_update", "update_now", "open_link", "quit"}


def test_real_signatures_match():
    """Everything the loop uses exists in the real modules."""
    import inspect
    from sigi import brain, system, ui as page
    from sigi.voice import Speaker
    for cls, names in ((Ears, "wait_wake read flush listen follow_work follow_talk level_of beep close mic_ok is_stop NAME_RE"),
                       (Speaker, "say stop preview warm"), (brain.Brain, "ask stop correct warm"),
                       (page.UI, "state say toast js hearing settings write shape flush create start")):
        for n in names.split():
            assert hasattr(cls, n), (cls, n)
    from sigi.screen import screen, uia_call                                     # noqa: F401
    assert all(hasattr(screen, n) for n in ("picture", "at", "act", "release"))
    inspect.signature(Ears.follow_work).bind(None, None, None)
    inspect.signature(system.start_tray).bind(None, None, None)
