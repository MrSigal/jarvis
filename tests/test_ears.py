"""Ears end to end: real wake model, real neural VAD and real recordings; fake microphone, Google, window and voice id."""
import sys
import threading
import time
import types
import urllib.request
import wave
from pathlib import Path

import numpy as np
import pytest

ASSETS = Path(__file__).resolve().parent.parent / "assets"
CHUNK = 1280


def wav(name):
    with wave.open(str(ASSETS / name)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)


CALL, OTHER = wav("test_call.wav"), wav("test_other.wav")


def quiet(sec, level=15):
    return np.random.default_rng(1).normal(0, level, int(sec * 16000)).astype(np.int16)


class FakeSD:
    """A microphone that hands over the next chunk whenever the program is ready for one."""
    def __init__(self):
        self.script, self.pos, self.opened, self.restarts = np.zeros(0, np.int16), 0, 0, 0
        self.unplugged = self.no_device = False
        self.ears = None

    def feed(self, *parts):
        self.script, self.pos = np.concatenate(parts), 0

    def InputStream(self, callback, blocksize, **_):
        if self.no_device:
            raise OSError("no device")
        self.opened += 1
        room, off, sd = quiet(20), threading.Event(), self

        class Stream:
            def start(self):
                threading.Thread(target=self.run, daemon=True).start()

            def run(self):
                i = 0
                while not off.is_set():
                    mic = sd.ears and sd.ears.mic
                    if sd.unplugged or not mic or len(mic.buf) > 1:
                        time.sleep(0.0005)
                        continue
                    c = sd.script[sd.pos:sd.pos + blocksize]
                    sd.pos += blocksize
                    if len(c) < blocksize:
                        i = (i + 1) % 200
                        c = room[i * blocksize:(i + 1) * blocksize]
                    callback(c.reshape(-1, 1), blocksize, None, None)

            def abort(self):
                off.set()

            close = abort
        return Stream()

    def _terminate(self):
        self.restarts += 1

    def _initialize(self):
        pass

    def play(self, *a):
        pass

    wait = play


class Google:
    def __init__(self):
        self.say, self.calls, self.now, self.most, self.delay, self.fail = "", [], 0, 0, 0.0, False
        self.lock = threading.Lock()

    def recognize_google(self, audio, language, show_all):
        assert language == "he-IL" and show_all
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.calls.append(len(audio.pcm) / 32000)
            said = self.say(len(self.calls)) if callable(self.say) else self.say
        time.sleep(self.delay)
        with self.lock:
            self.now -= 1
        if self.fail:
            raise OSError("offline")
        return {"alternative": [{"transcript": said, "confidence": 0.9}]} if said else []


class UI:
    def __init__(self):
        self.states, self.words, self.toasts = [], [], []

    def state(self, s): self.states.append(s)
    def level(self, v): pass
    def hearing(self, text, final=False): self.words.append((text, final))
    def toast(self, text, kind=""): self.toasts.append(text)


class Voice:
    DENIED, ok = "\x00denied", True

    def allowed(self, audio, wake=False):
        return self.ok


@pytest.fixture
def lab(monkeypatch):
    pytest.importorskip("openwakeword")
    sd, google, ui, voice = FakeSD(), Google(), UI(), Voice()
    sr = types.SimpleNamespace(Recognizer=lambda: google, UnknownValueError=type("U", (Exception,), {}),
                               AudioData=lambda pcm, rate, width: types.SimpleNamespace(pcm=pcm))
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    monkeypatch.setitem(sys.modules, "speech_recognition", sr)
    for name, attr, obj in (("sigi.ui", "ui", ui), ("sigi.voiceid", "voice_id", voice)):
        m = types.ModuleType(name)
        setattr(m, attr, obj)
        monkeypatch.setitem(sys.modules, name, m)
    monkeypatch.delitem(sys.modules, "sigi.ears", raising=False)
    import sigi.ears as mod
    monkeypatch.setattr(mod, "CFG", {"pause_seconds": 0.9, "wake_threshold": 0.6, "only_my_voice": False})
    monkeypatch.setattr(mod.Mic, "STALL", 0.15)
    monkeypatch.setattr(mod.Mic, "CHECK", 0.1)
    ears = mod.Ears()
    sd.ears = ears
    assert ears.ww is not None and ears.vad is not None
    yield types.SimpleNamespace(ears=ears, sd=sd, google=google, ui=ui, voice=voice, mod=mod)
    ears.close()
    sys.modules.pop("sigi.ears", None)


def wake(lab, sec):
    """Listen for the name through `sec` seconds of sound."""
    for _ in range(int(sec / 0.08)):
        r = lab.ears.wait_wake(lab.ears.read())
        if r is not None:
            return r
    return None


def scores(monkeypatch, lab, peak):
    """Cap the real model's score, to act as an unsure call."""
    real = lab.ears._score
    monkeypatch.setattr(lab.ears, "_score", lambda c: min(peak, real(c)))


# ---------------------------------------------------------------- the name
def test_call_wakes_and_other_talk_does_not(lab):
    lab.google.say = "היי סיגי תפתח כרום"
    lab.sd.feed(quiet(1), OTHER, quiet(1))
    assert wake(lab, 6.5) is None
    assert lab.google.calls == [] and lab.ui.states == []          # nothing left the PC, nothing on screen
    lab.sd.feed(quiet(1), CALL, quiet(4))
    r = wake(lab, 9)
    assert r in ("", "תפתח כרום")
    assert lab.ui.states[0] == "listening" and lab.ears.ref_level > 200


def test_unsure_call_is_checked_first(lab, monkeypatch):
    scores(monkeypatch, lab, 0.8)
    lab.google.say = "מה נשמע חבר"
    lab.sd.feed(quiet(1), CALL, quiet(3))
    assert wake(lab, 6) is None
    assert lab.google.calls and max(lab.google.calls) < 4 and lab.ui.states == []
    lab.google.say = "היי סיגי"
    lab.sd.feed(quiet(1), CALL, quiet(3))
    assert wake(lab, 6) == ""
    assert "listening" in lab.ui.states


def test_unsure_call_with_slow_google_is_dropped(lab, monkeypatch):
    scores(monkeypatch, lab, 0.8)
    monkeypatch.setattr(lab.mod.Ears, "CHECK_WAIT", 0.1)
    lab.google.say, lab.google.delay = "היי סיגי", 0.6
    lab.sd.feed(quiet(1), CALL, quiet(3))
    assert wake(lab, 5) is None


def test_stranger(lab, monkeypatch):
    lab.voice.ok = False
    lab.mod.CFG["only_my_voice"] = True
    lab.sd.feed(quiet(1), CALL, quiet(2))
    assert wake(lab, 6) == lab.voice.DENIED
    assert lab.google.calls == [] and lab.ui.states == []
    scores(monkeypatch, lab, 0.8)
    lab.ears.flush()
    lab.sd.feed(quiet(1), CALL, quiet(2))
    assert wake(lab, 6) is None and lab.google.calls == []         # an unsure stranger isn't even checked online


def test_after_the_name_nothing_is_lost(lab):
    lab.google.say = "היי סיגי"
    lab.sd.feed(quiet(1), CALL, quiet(1.2), OTHER, quiet(4))
    assert wake(lab, 6) == ""
    lab.google.say = "מה כתוב כאן במסך"
    assert lab.ears.listen(5) == "מה כתוב כאן במסך"
    assert len(lab.ears.last_pcm) > len(OTHER) * 0.7
    assert lab.ui.words[-1] == ("מה כתוב כאן במסך", True)


def test_no_wake_model_never_streams_the_room(lab):
    lab.ears.ww = None
    lab.sd.feed(OTHER, CALL)
    assert wake(lab, 8) is None and lab.google.calls == []
    assert lab.ears.follow_talk(threading.Event(), None) is False


@pytest.mark.parametrize("text,name", [("היי סיגי", 1), ("סיגי תפתח", 1), ("היי, סיגי!", 1), ("hey sigi", 1), ("הי ציגי", 1),
                                       ("סיגריה", 0), ("היי גילי", 0), ("ג'רוויס", 0), ("היי סירי", 0), ("תסיגי", 0)])
def test_name_spelling(lab, text, name):
    assert bool(lab.ears.NAME_RE.search(text)) == bool(name)


def test_strip_name(lab):
    s = lab.ears._strip_name
    assert s("אוקיי היי סיגי, תפתח כרום") == "תפתח כרום"
    assert s("היי שיגי תפתח כרום", called=True) == "תפתח כרום"
    assert s("תכתוב לו היי") == "תכתוב לו היי"


# ---------------------------------------------------------------- one sentence
def silence_after(lab, text, latency=0.0):
    """Seconds of sound recorded after the talking stopped."""
    lab.google.say, lab.google.delay = text, latency
    lab.ears.flush()
    lab.sd.feed(quiet(0.5), OTHER, quiet(6))
    got = lab.ears.listen(5)
    return got, len(lab.sd.script[:lab.sd.pos]) / 16000 - 0.5 - len(OTHER) / 16000


def test_stops_by_what_was_said(lab):
    a, short = silence_after(lab, "תפתח כרום")
    b, normal = silence_after(lab, "מה כתוב בחלון הזה")
    c, long = silence_after(lab, "תפתח את המסמך של")
    assert (a, b, c) == ("תפתח כרום", "מה כתוב בחלון הזה", "תפתח את המסמך של")
    assert short < normal < long
    assert normal - short >= 0.2 and long - normal >= 0.7


def test_pause_needed(lab):
    need = lab.ears.pause_needed
    for t in ("כן", "לא", "תגביר", "תעצור את המוזיקה", "תסגור את החלון", "סיגי תפתח יוטיוב", "היי סיגי"):
        assert need(t) == 0.6, t
    for t in ("", None, "תפתח את", "תכתוב לו ו", "המסמך של", "תחפש ב", "תפתח לי", "אני רוצה", "לא לזה אבל"):
        assert need(t) == 1.8, t
    assert need("מה כתוב כאן") == 0.9
    lab.mod.CFG["pause_seconds"] = 0.5
    assert need("כן") == 0.5


def test_silence_and_clicks(lab):
    lab.sd.feed(quiet(4))
    assert lab.ears.listen(1.5) is None
    click = quiet(0.08, 9000)
    lab.sd.feed(quiet(0.5), click, quiet(3))
    assert lab.ears.listen(2) is None
    assert lab.google.calls == [] and lab.ui.states[-1] == "idle"


def test_far_talk_does_not_start(lab):
    lab.google.say = "משהו מהטלוויזיה"
    lab.ears._heard_him(lab.ears.level_of(OTHER))
    lab.sd.feed(quiet(0.5), (OTHER * 0.1).astype(np.int16), quiet(2))
    assert lab.ears.listen(5) is None and lab.google.calls == []
    lab.sd.feed(quiet(0.5), (OTHER * 0.6).astype(np.int16), quiet(3))
    assert lab.ears.listen(5) == "משהו מהטלוויזיה"


def test_noise_floor_adapts(lab):
    lab.sd.feed(quiet(20, 600))
    for _ in range(150):
        lab.ears.read()
    assert lab.ears.noise > 400
    lab.sd.feed(quiet(8, 30))
    for _ in range(80):
        lab.ears.read()
    assert lab.ears.noise < 60


def test_works_in_a_noisy_room(lab):
    lab.google.say = "מה כתוב בחלון הזה"
    hum = quiet(12, lab.ears.level_of(OTHER) / 5)
    x = hum.copy()
    x[16000:16000 + len(OTHER)] = np.clip(x[16000:16000 + len(OTHER)].astype(int) + OTHER, -32768, 32767)
    lab.sd.feed(x)
    assert lab.ears.listen(6) == "מה כתוב בחלון הזה"
    assert lab.sd.pos / 16000 < 1 + len(OTHER) / 16000 + 2.2        # the hum doesn't keep the sentence open


def test_drafts_are_live_and_spaced(lab, monkeypatch):
    clock = types.SimpleNamespace(monotonic=lambda: lab.ears._n * 0.08, sleep=lambda s: None)
    monkeypatch.setattr(lab.mod, "time", clock)
    lab.google.say = "היי סיגי מה כתוב"
    lab.sd.feed(quiet(0.5), OTHER, OTHER, OTHER, quiet(5))
    starts, real = [], lab.ears._draft
    monkeypatch.setattr(lab.ears, "_draft", lambda pcm, talk: (starts.append(len(pcm) / 32000), real(pcm, talk)))
    assert lab.ears.listen(5)
    drafts = [w for w, final in lab.ui.words if not final]
    assert len(starts) >= 8 and drafts and set(drafts) == {"מה כתוב"}
    assert min(np.diff(starts)) >= 0.5
    assert lab.ui.words[-1][1] is True


def test_drafts_never_overlap_and_late_ones_are_hidden(lab):
    lab.google.say = lambda n: f"מילה מספר {n}"
    lab.google.delay = 0.05
    lab.sd.feed(quiet(0.5), OTHER, OTHER, quiet(5))
    active, most, lock, real = [0], [0], threading.Lock(), lab.ears._draft

    def draft(*a):
        with lock:
            active[0] += 1
            most[0] = max(most[0], active[0])
        real(*a)
        with lock:
            active[0] -= 1
    lab.ears._draft = draft
    assert lab.ears.listen(5)
    n = len(lab.ui.words)
    lab.ears._draft(b"\0\0" * CHUNK, lab.ears._talk - 1)
    assert most[0] == 1 and len(lab.ui.words) == n


def test_offline(lab):
    lab.google.fail = True
    lab.sd.feed(quiet(0.5), OTHER, quiet(4))
    assert lab.ears.listen(5) is None
    assert len(lab.ui.toasts) == 1 and lab.ears._draft_gap >= 0.6


# ---------------------------------------------------------------- the microphone
def test_unplug_and_replug(lab):
    e = lab.ears
    e.read()
    lab.sd.unplugged = lab.sd.no_device = True
    e.mic.clear()
    t0, n = time.monotonic(), 0
    while time.monotonic() - t0 < 1.0:
        assert e.read().shape == (CHUNK,)
        n += 1
    assert n <= 20 and not e.mic_ok                                 # silence in real time, no spinning
    assert e.listen(0.3) is None and "מיקרופון" in lab.ui.toasts[-1]
    lab.sd.unplugged = lab.sd.no_device = False
    t0 = time.monotonic()
    while not e.mic_ok and time.monotonic() - t0 < 6:
        e.read()
    assert e.mic_ok and lab.sd.opened == 2 and lab.sd.restarts >= 1
    lab.google.say = "מה כתוב בחלון הזה"
    lab.sd.feed(quiet(0.5), OTHER, quiet(3))
    assert e.listen(5) == "מה כתוב בחלון הזה"


def test_default_device_changes(lab, monkeypatch):
    lab.ears.ref_level = 999
    monkeypatch.setattr(lab.mod, "default_mic", lambda: "USB headset")
    t0 = time.monotonic()
    while lab.sd.opened < 2 and time.monotonic() - t0 < 3:
        lab.ears.read()
    time.sleep(0.4)
    lab.ears.read()
    assert lab.sd.opened == 2 and lab.ears.mic.name == "USB headset" and lab.ears.ref_level == 0


# ---------------------------------------------------------------- while busy
def follow(lab, text, sound):
    done, got = threading.Event(), []
    lab.google.say = text
    lab.sd.feed(quiet(0.4), sound, quiet(1))
    t = threading.Thread(target=lab.ears.follow_work, args=(done, got.append))
    t.start()
    while lab.sd.pos < len(lab.sd.script):
        time.sleep(0.005)
    done.set()
    t.join(5)
    assert not t.is_alive()
    return got


def test_follow_work(lab):
    lab.ears._heard_him(lab.ears.level_of(OTHER))
    said = follow(lab, "עצור", OTHER)
    assert said and lab.ears.is_stop(said[0])
    assert follow(lab, "לא, הטאב השני", OTHER)[0] == "לא, הטאב השני"
    assert follow(lab, "אמא מה יש לאכול", OTHER) == []
    n = len(lab.google.calls)
    assert follow(lab, "עצור", (OTHER * 0.15).astype(np.int16)) == [] and len(lab.google.calls) == n


def test_far_talk_does_not_delay_the_answer(lab):
    done = threading.Event()
    lab.ears._heard_him(lab.ears.level_of(OTHER) * 10)
    lab.sd.feed(quiet(0.4), np.tile(OTHER, 6))
    t = threading.Thread(target=lab.ears.follow_work, args=(done, lambda text: None))
    t.start()
    while lab.sd.pos < 16000 * 1.5:
        time.sleep(0.002)
    at = lab.ears._n
    done.set()
    t.join(5)
    assert not t.is_alive() and lab.ears._n - at < 15


def test_speech_goes_through_one_encrypted_connection(monkeypatch):
    httpx = pytest.importorskip("httpx")
    import sigi.ears as mod
    seen, answer = [], [200]

    def server(request):
        seen.append((str(request.url), request.content, request.headers["content-type"]))
        return httpx.Response(answer[0], text='{"result":[]}')
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **k: real(transport=httpx.MockTransport(server)))
    google = types.SimpleNamespace(obtain_transcription=lambda request, timeout: "theirs")
    monkeypatch.setitem(sys.modules, "speech_recognition", types.ModuleType("speech_recognition"))
    monkeypatch.setitem(sys.modules, "speech_recognition.recognizers", types.SimpleNamespace(google=google))
    mod.keep_line_open()
    mine = google.obtain_transcription
    mod.keep_line_open()
    assert google.obtain_transcription is mine                      # not one over the other
    request = urllib.request.Request("http://www.google.com/x?lang=he-IL", data=b"flac", headers={"Content-Type": "audio/x-flac; rate=16000"})
    assert mine(request, 8) == '{"result":[]}'
    assert seen == [("https://www.google.com/x?lang=he-IL", b"flac", "audio/x-flac; rate=16000")]
    answer[0] = 404
    assert mine(request, 8) == "theirs"


def test_follow_talk(lab):
    done, stopped = threading.Event(), []
    lab.sd.feed(quiet(1), CALL, quiet(2))
    assert lab.ears.follow_talk(done, lambda: stopped.append(1)) is True and stopped == [1]
    lab.sd.feed(quiet(1), OTHER, quiet(1))
    threading.Timer(0.5, done.set).start()
    assert lab.ears.follow_talk(done, lambda: stopped.append(1)) is False and stopped == [1]
    assert lab.google.calls == []


def test_stop_does_not_wait_for_google(lab):
    class Enough(Exception):
        pass
    off = threading.Event()

    def check():
        if off.is_set():
            raise Enough
    lab.ears.check, lab.google.delay, lab.google.say = check, 3, "תפתח"
    lab.ui.state = lambda s: s == "thinking" and threading.Timer(0.1, off.set).start()
    lab.sd.feed(quiet(0.5), OTHER, quiet(4))
    with pytest.raises(Enough):
        lab.ears.listen(5)
    done, got = threading.Event(), []              # and while he works: his words are still on their way to Google
    lab.google.say = "עצור"
    lab.sd.feed(quiet(0.4), OTHER, quiet(1))
    t = threading.Thread(target=lab.ears.follow_work, args=(done, got.append))
    t.start()
    while lab.sd.pos < len(lab.sd.script):
        time.sleep(0.005)
    lab.ears.halt.set()
    done.set()
    t.join(0.5)
    assert not t.is_alive() and got == []


def test_no_microphone_for_weeks_logs_once(monkeypatch):
    from sigi import ears as E
    said = []
    monkeypatch.setattr(E.log, "warning", lambda *a, **k: said.append(a))
    sd = FakeSD()
    sd.no_device = True
    m = E.Mic.__new__(E.Mic)
    m.sd, m.lock, m.stream, m.trouble, m.changed, m.closed = sd, threading.Lock(), None, "", 0, False
    for _ in range(50):
        assert not m._open()
    assert len(said) == 1


def test_google_down_is_not_asked_to_be_repeated(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from sigi import ears as E
    e = E.Ears.__new__(E.Ears)
    e._stt, e.last_pcm, seen = ThreadPoolExecutor(1), np.zeros(1600, np.int16), []
    e.check = lambda: None

    def down(_):
        raise OSError("blocked")
    e._google = down
    monkeypatch.setattr(E, "ui", types.SimpleNamespace(state=lambda s: seen.append(s), toast=lambda *a: seen.append("toast")))
    assert e._final(None) is None
    assert e.offline and seen == ["idle", "toast"]


def test_a_spoken_stop_while_talking(lab):
    word = OTHER[24000:24000 + 14400]
    lab.ears._heard_him(lab.ears.level_of(word))

    def during(sound, text):
        done, got = threading.Event(), []
        lab.google.say = text
        lab.sd.feed(quiet(1), sound, quiet(1))
        t = threading.Thread(target=lab.ears.follow_talk, args=(done, lambda: got.append("name"), got.append))
        t.start()
        while lab.sd.pos < len(lab.sd.script):
            time.sleep(0.005)
        time.sleep(0.05)
        done.set()
        t.join(5)
        return got
    assert during(word, "עצור") == ["עצור"]
    assert during(word, "עצור את המכונית") == []
    n = len(lab.google.calls)
    assert during((word * 0.1).astype(np.int16), "עצור") == []       # far
    assert len(lab.google.calls) == n


def test_a_tv_does_not_keep_the_sentence_open(lab):
    lab.google.say = "מה כתוב בחלון הזה"
    tv = (np.resize(OTHER, 16000 * 30) * 0.4).astype(np.int16)
    lab.sd.feed(tv)
    assert wake(lab, 7) is None
    lab.ears._heard_him(lab.ears.level_of(OTHER))
    x = tv.copy()
    x[:len(OTHER)] = np.clip(x[:len(OTHER)].astype(int) + OTHER, -32768, 32767)
    lab.sd.feed(x)
    lab.ears._keep = True
    assert lab.ears.listen(5) == "מה כתוב בחלון הזה"
    assert lab.sd.pos / 16000 < len(OTHER) / 16000 + 4
