"""Threads: stops, clicks and words that arrive at the worst moment, and hundreds of random turns that must not hang."""
import contextlib
import faulthandler
import queue
import random
import sys
import threading
import time
import types

import numpy as np
import pytest

from sigi import app as A, brain as B, ears as E, ui as U, voice as V
from sigi.core import CFG, DEFAULTS

LOUD = np.full(16000, 1000, np.int16)


def until(check, limit=4.0):
    end = time.monotonic() + limit
    while not check() and time.monotonic() < end:
        time.sleep(0.003)
    return check()


def aside(fn, *a):
    t = threading.Thread(target=fn, args=a, daemon=True)
    t.start()
    return t


class Block:
    def __init__(self, d): self.d = d
    def model_dump(self, **_): return dict(self.d)


class Claude:
    """A client whose answers take a few ms. plan(text) -> list of blocks."""
    def __init__(self):
        self.asked, self.plan, self.n = [], lambda text: [("x", "תשובה")], 0
        self.messages = self.models = self

    def retrieve(self, *_): pass

    @contextlib.contextmanager
    def stream(self, **k):
        last = k["messages"][-1]["content"]
        text = next((b["text"] for b in last if b["type"] == "text" and b["text"].startswith("[יום")), "").split("\n")[-1]
        self.asked.append(text)
        self.n += 1
        yield self.events(self.plan(text), self.n)

    @staticmethod
    def events(blocks, n):
        N = types.SimpleNamespace
        yield N(type="message_start", message=N(usage=N(input_tokens=10, output_tokens=1)))
        for i, (kind, v) in enumerate(blocks):
            if isinstance(v, float):
                time.sleep(v)
                continue
            if kind == "boom":
                raise RuntimeError(v)
            yield N(type="content_block_stop", index=i, content_block=Block(
                {"type": "text", "text": v} if kind == "x" else
                {"type": "tool_use", "id": f"t{n}_{i}", "name": kind, "input": v}))
        yield N(type="message_delta", usage=N(output_tokens=5), delta=N(stop_reason="end_turn"))


class Quiet:
    def __init__(self): self.calls = []
    def __getattr__(self, name): return lambda *a, **k: (self.calls.append((name, *a)), {"ok": True})[1]


class Voice(V.Speaker):
    """The real rules of say / stop / preview, without sound."""
    def __init__(self):
        self._news, self._lock, self._gen, self._cache = threading.Condition(), threading.Lock(), 0, {}
        self._quiet_until, self._speaking, self.length, self._tidy = 0.0, False, 0.02, threading.Timer(1, int)
        self._device, self._loop, self.heard = types.SimpleNamespace(open=lambda: True), None, []

    def warm(self): pass
    def _silence(self): pass

    def _feed(self, text, voice):
        f = V._Feed(text, voice)
        f.done = f.ok = True
        return f

    def _play(self, feeds, gen):
        self.heard.append(" ".join(f.text for f in feeds))
        with self._news:
            self._news.wait_for(lambda: self._gen != gen, self.length)
        return True


class Room:
    """Ears with the real threading habits; notices when two threads read at the same time."""
    level_of, is_stop, NAME_RE = staticmethod(E.Ears.level_of), E.Ears.is_stop, E.Ears.NAME_RE

    def __init__(self, rnd=None):
        self.rnd, self.one, self.torn, self.on_flush = rnd, threading.Lock(), 0, None
        self.mic_ok, self.ref_level, self.last_pcm, self._keep, self._holding = True, 1000.0, None, False, False

    def luck(self, p): return self.rnd is not None and self.rnd.random() < p

    def read(self):
        if not self.one.acquire(blocking=False):
            self.torn += 1
            return b""
        try:
            time.sleep(0.001)
        finally:
            self.one.release()
        if self.luck(0.0005):
            raise OSError("the driver fell")
        return b""

    def flush(self):
        if self.on_flush:
            self.on_flush()

    def beep(self): pass
    def close(self): pass

    def some(self, n):
        for _ in range(n):
            self.read()

    def wait_wake(self, _):
        if self.luck(0.03):
            self.some(8)
            return self.rnd.choice(["", "תפתח משהו", "עצור", E.voice_id.DENIED])

    def listen(self, timeout=6.0):
        self.last_pcm = None
        self.some(self.rnd.randint(1, 15) if self.rnd else 15)
        if self.luck(0.5):
            self.last_pcm = LOUD
            return self.rnd.choice(["בקשה בקול", "סיגי עוד משהו", "הבא", "תודה", None])

    def follow_work(self, done, on_text):
        while not done.is_set():
            self.read()
            if self.luck(0.01):
                on_text(self.rnd.choice(["עצור", "לא, השני", "סיגי ועוד משהו"]))

    def follow_talk(self, done, stop, on_stop=None):
        while not done.is_set():
            self.read()
            if self.luck(0.01):
                stop()
                return True
        return False


@pytest.fixture
def lab(monkeypatch, tmp_path):
    page = Quiet()
    monkeypatch.setattr(A, "ui", page)
    monkeypatch.setattr(A, "save_config", lambda: True)
    monkeypatch.setattr(A, "check_key", lambda k: (True, None))
    monkeypatch.setattr(A.apps, "instant", lambda t: (lambda: "הגברתי.") if t == "תגביר" else None)
    monkeypatch.setattr(B.Spend, "FILE", tmp_path / "spend.json")
    monkeypatch.setattr(B, "SPEND", B.Spend())
    monkeypatch.setattr(V, "log", types.SimpleNamespace(warning=print, exception=print, debug=print))
    for name in ("apps", "overlay", "ui"):
        monkeypatch.setattr(B, name, Quiet())
    pic = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}
    monkeypatch.setattr(B, "screen", types.SimpleNamespace(held=False, picture=lambda *a: dict(pic), settle=lambda: None,
                                                           at=lambda c: c, act=lambda *a: "OK"))
    CFG.update(DEFAULTS, anthropic_api_key="sk-test", follow_up_seconds=1.0)
    app = A.Assistant()
    app.brain, app.speaker, app.claude, app.page = B.Brain(), Voice(), Claude(), page
    app.brain._client = lambda: app.claude
    app.thread = threading.current_thread()
    app.use_ears(Room())
    app.phase = "idle"
    yield app
    B.STOP.set()
    CFG.update(DEFAULTS)


# ------------------------------------------------------------------ the worst moment
def test_stop_just_before_the_brain_starts(lab):
    lab.ears.on_flush = lambda: lab.phase == "working" and lab.stop()
    lab.typed("תמחק הכול")
    lab.turn()
    assert lab.claude.asked == [] and lab.speaker.heard == []


@pytest.mark.parametrize("what", ["stop", "typed"])
def test_stop_or_typing_just_before_he_speaks(lab, what):
    lab.speaker.length = 2.0
    act = lab.stop if what == "stop" else lambda: lab.text_q.empty() and lab.typed("משהו אחר")
    lab.ears.on_flush = lambda: lab.phase == "speaking" and act()
    lab.typed("שאלה")
    lab.turn()
    assert lab.speaker.heard == [] and lab.text_q.qsize() == (what == "typed")


def test_stop_drops_what_was_waiting(lab):
    lab.phase = "speaking"
    lab.typed("עוד בקשה")
    lab.called.set()
    lab.stop()
    assert lab.text_q.empty() and not lab.called.is_set()


def test_words_of_an_old_task_do_not_start_later(lab):
    lab.heard_working("לא, השני")                  # written down only after that task was over
    lab.typed("בקשה חדשה")
    lab.turn()
    assert lab.claude.asked == ["בקשה חדשה"]


@pytest.mark.parametrize("what", ["typed", "call"])
def test_typing_or_hotkey_just_before_he_listens_again(lab, what):
    said, heard = [], []

    class Slow(Room):
        def listen(self, timeout=6.0):
            heard.append(timeout)
            return super().listen(timeout)

        @property
        def ref_level(self):                      # the loop looks at it between its last check and listening
            if lab.phase == "idle" and lab.claude.asked and not said:
                said.append(1)
                lab.typed("חדש") if what == "typed" else lab.call()
            return 1000.0

        @ref_level.setter
        def ref_level(self, v): pass
    lab.use_ears(Slow())
    lab.converse("שאלה", False)
    assert said and heard[:1] == ([] if what == "typed" else [A.FIRST])


def test_stop_while_the_sentence_after_the_name_is_recorded(lab):
    lab.ears._holding = True
    lab.call()
    assert lab.cancel.is_set() and not lab.called.is_set()


def test_a_question_that_was_stopped_cannot_be_approved(lab):
    brain, real = lab.brain, lab.brain.consent.ask_for
    lab.claude.plan = lambda t: [("power", {"action": "shutdown"})]
    brain.consent.ask_for = lambda *a: (brain.stop(), real(*a))[1]
    assert brain.ask("כבה") == "" and brain.consent.answer("כן") is None


def test_nothing_runs_after_stop(lab):
    ran = []
    B.STOP.set()
    with pytest.raises(B.Stopped):
        B._aside(lambda: ran.append(1))
    assert not ran


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_reading_thread_always_reports(lab, monkeypatch):
    monkeypatch.setattr(B.SPEND, "add", lambda *a: 1 / 0)
    lab.claude.plan = lambda t: [("x", "כן")]
    out = []
    t = aside(lambda: out.append(lab.brain.ask("שאלה")))
    t.join(4)
    assert out


def test_learning_that_took_too_long_ends(lab):
    go = threading.Event()
    t = aside(lambda: until(lambda: not lab.jobs.empty()) and lab.run_job())
    seen = []

    def slow():
        seen.append(lab.cancel.wait(3))
        go.set()
    with pytest.raises(TimeoutError):
        lab.in_loop(slow, 0.2)
    t.join(4)
    assert seen == [True]


def test_quit_even_when_something_is_stuck(lab, monkeypatch):
    left = threading.Event()
    monkeypatch.setattr(A.os, "_exit", lambda code: left.set())
    go = threading.Event()
    lab.stop = lambda: go.wait(20)
    t = aside(lab.quit)
    try:
        assert left.wait(5)
    finally:                                      # it must end while _exit is still the fake one, or it ends pytest
        go.set()
        t.join(5)


def test_a_stuck_sound_driver_does_not_hold_the_loop(monkeypatch):
    class Stream:
        def __init__(self, **_): self.open = True
        def start(self): pass
        def close(self): self.open = False
        abort = close
    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(InputStream=Stream, _terminate=lambda: 0, _initialize=lambda: 0))
    mic = E.Mic()
    stream = mic.stream
    mic.lock.acquire()                            # a restart that doesn't come back
    t = aside(mic.close)
    t.join(4)
    assert not t.is_alive()
    mic.lock.release()
    assert until(lambda: not stream.open)         # and once it does, the microphone is let go


def test_words_written_down_too_late_are_dropped(monkeypatch):
    ears, chunk, got = E.Ears.__new__(E.Ears), np.zeros(E.CHUNK, np.int16), []
    ears._judge, ears.last_rms = E.ThreadPoolExecutor(1), 0
    talk, done, gate = iter([1.0] * 5), threading.Event(), threading.Event()
    ears.read, ears.speech_prob, ears.level_of, ears._ref = lambda: (time.sleep(0.002), chunk)[1], lambda c: next(talk, 0.0), lambda a: 1, lambda: 1
    ears._wake_text = lambda pcm: gate.wait(8) and "עצור"
    t = aside(ears.follow_work, done, got.append)
    time.sleep(0.1)
    done.set()
    t.join(6)
    gate.set()
    ears._judge.shutdown(wait=True)
    assert not t.is_alive() and got == []


def test_the_last_shape_wins(monkeypatch):
    page, seen = U.UI(), []
    monkeypatch.setattr(U, "OS", "Windows")
    page.hwnd, page._physical, page._shape = lambda: 1, contextlib.nullcontext, lambda mode, h: seen.append(mode)
    with page._lock:
        a = aside(page.shape, "strip")
        time.sleep(0.05)
        b = aside(page.shape, "off")
        time.sleep(0.05)
    a.join(2), b.join(2)
    assert seen[-1] == "off" and len(seen) == 1


# ------------------------------------------------------------------ everything at once
@pytest.mark.parametrize("seed", [1, 2])
def test_hundreds_of_random_turns(lab, monkeypatch, seed):
    rnd, rooms, turns, api = random.Random(seed), [], [0], A.Api(lab)
    monkeypatch.setattr(A.voice_id, "enroll", lambda clips: (True, ""))
    monkeypatch.setattr(threading, "excepthook", lambda a: broken.append(a))
    monkeypatch.setattr(A.log, "exception", lambda *a: faults.append(sys.exc_info()[1]))
    broken, faults = [], []

    def ears():
        rooms.append(Room(random.Random(rnd.random())))
        return rooms[-1]
    ears.is_stop, ears.NAME_RE = E.Ears.is_stop, E.Ears.NAME_RE
    monkeypatch.setattr(A, "Ears", ears)
    lab.ears, lab._ears_wait = None, 0.001
    lab.claude.plan = lambda t: rnd.choice([
        [("x", "תשובה קצרה")], [("x", "OK")], [("x", "IGNORE")], [("boom", "x")], [("wait", 0.02), ("x", "זה לקח זמן")],
        [("open_app", {"name": "chrome"}), ("wait", 0.01)], [("draw_on_screen", {"kind": "circle", "x": 5, "y": 5}), ("x", "כאן")],
        [("power", {"action": "sleep"})]])
    over = threading.Event()

    def loop():
        lab.thread = threading.current_thread()
        while not over.is_set():
            lab.safe_turn()
            turns[0] += 1
            lab._ears_wait = min(lab._ears_wait, 0.002)
    real_sleep = time.sleep
    monkeypatch.setattr(A.time, "sleep", lambda s: real_sleep(min(s, 0.005)))
    runner = aside(loop)
    acts = [lambda: lab.typed("בקשה"), lambda: lab.typed("בקשה"), lambda: lab.typed("עצור"), lambda: lab.typed("תגביר"), lab.call, lab.call,
            lab.stop, lambda: lab.typed("כן"), api.get_settings, lambda: api.save_settings({"speak": rnd.random() < 0.8}),
            lambda: api.save_settings({"anthropic_api_key": "sk-test"}), lambda: api.test_voice("he-IL-HilaNeural"), api.enroll_voice]
    try:
        faulthandler.dump_traceback_later(20, exit=False)
        n = 0
        end = time.monotonic() + 7       # (a busy build server gets fewer turns, not a failure)
        while turns[0] < 110 and time.monotonic() < end:
            n += 1
            helpers = [aside(rnd.choice(acts)) for _ in range(rnd.randint(1, 4))]
            real_sleep(rnd.random() * 0.02)
            if n % 15:
                continue
            for h in helpers:
                h.join(10)
                assert not h.is_alive(), "a page call or the hotkey is stuck"
            lab.stop()                            # after a stop a new request must always get through, and soon
            text = f"בדיקה {n}"
            real_sleep(0.02)
            for _ in range(3):                    # (a spoken "עצור" or a barge-in may still end one of them)
                lab.typed(text)
                if until(lambda: text in lab.claude.asked, 3):
                    break
            assert text in lab.claude.asked, f"stuck: {lab.phase}"
        assert turns[0] >= 30 and runner.is_alive()
        assert not broken and sum(r.torn for r in rooms) == 0
        assert {type(e) for e in faults} <= {OSError}, faults
    finally:
        faulthandler.cancel_dump_traceback_later()
        over.set()
        lab.typed("סוף")
        runner.join(5)
        monkeypatch.undo()
