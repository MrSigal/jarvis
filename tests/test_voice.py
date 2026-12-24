import asyncio
import os
import re
import sys
import threading
import time
import types

import pytest

os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

from sigi import voice
from sigi.core import CFG


# ---------------------------------------------------------------- text
@pytest.mark.parametrize("raw, heard", [
    ("**פתחתי** את `Chrome` 🎉", "פתחתי את Chrome."),
    ("ראה [כאן](https://example.com/a?b=1).", "ראה כאן."),
    ("הנה: https://www.ynet.co.il/news/article/1 תודה", "הנה: ynet.co.il תודה."),
    ("# כותרת\n- ראשון\n- שני", "כותרת. ראשון. שני."),
    ("1. פתח הגדרות\n2. לחץ שמור", "1, פתח הגדרות. 2, לחץ שמור."),
    ("זה עולה ₪1,250 או $20.5", "זה עולה 1250 שקלים או 20.5 דולר."),
    ("הנחה של 20% היום", "הנחה של 20 אחוז היום."),
    ("עוד 5-7 דקות", "עוד 5 עד 7 דקות."),
    ("עוד ב-5 דקות", "עוד ב-5 דקות."),
    ("טלפון 050-1234567 בתאריך 2026-12-24", "טלפון 050-1234567 בתאריך 2026-12-24."),
    ("בשעה 14:30, גרסה 3.12", "בשעה 14:30, גרסה 3.12."),
    ("בחוץ -5°C", "בחוץ מינוס 5 מעלות."),
    ("הגדרות → תצוגה", "הגדרות, תצוגה."),
    ("כן/לא", "כן או לא."),
    ("דו\"ח של צה\"ל על \"הסרט\"", "דו\"ח של צה\"ל על הסרט."),
    ("```python\nprint(1)\n```\nמוכן", "מוכן."),
    ("| שם | גיל |\n|---|---|\n| דן | 5 |", "שם, גיל. דן, 5."),
    ("2 + 3 = 5", "2 ועוד 3 שווה 5."),
    ("my_file.txt נשמר", "my_file.txt נשמר."),
    ("מה?!!", "מה?"),
    ("רגע…", "רגע."),
    ("👍🏽 ❤️ 1️⃣", "1."),
    ("\u200fשלום\u200e", "שלום."),
    ("🎉", ""), ("```x```", ""), ("", ""), (None, ""), (" -- ", ""),
])
def test_clean(raw, heard):
    assert voice.clean(raw) == heard


def test_split_first_sentence_alone_and_nothing_lost():
    text = "פתחתי את הדפדפן בשבילך. עכשיו מחפש. " + "עוד משפט אחד ארוך יחסית. " * 12
    parts = voice.split(text.strip())
    assert parts[0] == "פתחתי את הדפדפן בשבילך."
    assert " ".join(parts) == text.strip()
    assert all(len(p) <= 225 for p in parts)
    assert voice.split("כן. פתחתי את זה.") == ["כן. פתחתי את זה."]
    endless = "מילה ארוכה " * 100
    assert "".join(voice.split(endless)).replace(" ", "") == endless.replace(" ", "")
    assert max(map(len, voice.split("א" * 1000))) <= 220


# ---------------------------------------------------------------- playing (pygame's silent "dummy" driver)
class Service:
    """Stands in for edge_tts. The "mp3" here is plain samples; _decode is replaced to match."""

    def __init__(self, np):
        self.np, self.asked, self.error, self.delay, self.seconds = np, [], None, 0.0, 0.4

    def Communicate(self, text, speaker, **kw):
        self.asked.append(text)
        return types.SimpleNamespace(stream=self._stream)

    async def _stream(self):
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        np = self.np
        speech = np.full(int(voice.RATE * self.seconds), 5000, np.int16)
        data = np.concatenate([np.zeros(4800, np.int16), speech, np.zeros(19200, np.int16)]).tobytes()
        yield {"type": "SentenceBoundary"}
        for i in range(0, len(data), 4000):
            yield {"type": "audio", "data": data[i:i + 4000]}
            await asyncio.sleep(0.001)


@pytest.fixture
def rig(monkeypatch):
    np = pytest.importorskip("numpy")
    pytest.importorskip("pygame")
    pytest.importorskip("aiohttp")
    monkeypatch.setitem(CFG, "speak", True)
    service = Service(np)
    monkeypatch.setitem(sys.modules, "edge_tts", service)
    monkeypatch.setattr(voice, "_decode", lambda b: np.frombuffer(b[:len(b) // 2 * 2], np.int16))
    monkeypatch.setattr(voice.Speaker, "_knock", lambda self: asyncio.sleep(0))
    tracks = []

    class Track(voice._Track):
        def __init__(self, *a):
            super().__init__(*a)
            tracks.append(self)
    monkeypatch.setattr(voice, "_Track", Track)
    s = voice.Speaker()
    yield types.SimpleNamespace(s=s, service=service, tracks=tracks, np=np)
    s.stop()


def in_thread(fn, *a):
    out = []
    t = threading.Thread(target=lambda: out.append(fn(*a)), daemon=True)
    t.start()
    return t, out


def until(check, limit=2.0):
    end = time.time() + limit
    while time.time() < end:
        if check():
            return True
        time.sleep(0.002)
    return False


def test_whole_speech_is_heard_and_silence_is_trimmed(rig):
    assert rig.s.say("משפט ראשון ארוך מספיק. משפט שני גם כן.") is True
    assert rig.service.asked == ["משפט ראשון ארוך מספיק.", "משפט שני גם כן."]
    t = rig.tracks[0]
    assert int((t.pcm == 5000).sum()) == 2 * int(voice.RATE * 0.4)          # every loud sample, both sentences
    loud = rig.np.flatnonzero(t.pcm)
    gaps = rig.np.diff(loud)
    assert gaps.max() <= voice.TAIL + voice.LEAD + 1                        # not the 1 s the service sends
    assert not rig.s.speaking


def test_stop_is_immediate(rig):
    rig.service.seconds = 5
    t, out = in_thread(rig.s.say, "משפט ארוך מאוד")
    assert until(lambda: rig.s.speaking)
    import pygame
    t0 = time.perf_counter()
    rig.s.stop()
    assert not pygame.mixer.Channel(0).get_busy()
    t.join(1)
    assert time.perf_counter() - t0 < 0.05
    assert out == [True] and not rig.s.speaking


def test_stop_while_waiting_for_the_service(rig):
    rig.service.delay = 5
    t, out = in_thread(rig.s.say, "עוד רגע מגיע")
    assert until(lambda: rig.service.asked)
    rig.s.stop()
    t.join(1)
    assert out == [False]


def test_short_answers_come_from_memory(rig):
    rig.service.seconds = 0.2
    assert rig.s.say("סיימתי") and rig.s.say("סיימתי")
    assert rig.service.asked == ["סיימתי."]
    first, second = rig.tracks
    assert (first.pcm == 5000).sum() == (second.pcm == 5000).sum() > 0
    assert rig.s.preview("he-IL-HilaNeural")
    assert len(rig.service.asked) == 2
    assert rig.s._tidy.is_alive() and rig.s._tidy.interval == 300
    rig.s._tidy.function()                              # 5 quiet minutes later
    assert not rig.s._cache


def test_offline_is_silent_and_does_not_wait_again(rig):
    rig.service.error = OSError("no internet")
    assert rig.s.say("שלום לך") is False
    asked = len(rig.service.asked)
    assert rig.s.say("ועוד משהו") is False
    assert len(rig.service.asked) == asked
    rig.service.error, rig.s._quiet_until = None, 0
    assert rig.s.say("חזרתי לרשת") is True


def test_no_sound_device_then_it_comes_back(rig, monkeypatch):
    def broken():
        raise RuntimeError("No available audio device")
    with monkeypatch.context() as m:
        m.setattr(rig.s._device, "_ensure", broken)
        assert rig.s.say("אין רמקול") is False
    assert rig.s.say("יש רמקול") is True


def test_changed_device_is_reopened(rig, monkeypatch):
    assert rig.s._device.open()
    before = rig.s._device.opened
    assert rig.s._device.open() and rig.s._device.opened == before
    monkeypatch.setattr(rig.s._device, "_list", lambda: ["Headset"])
    assert rig.s._device.open() and rig.s._device.opened > before


def test_stuck_sound_driver_does_not_freeze(rig, monkeypatch):
    assert rig.s._device.open()
    monkeypatch.setattr(rig.s._device, "_ensure", lambda: time.sleep(1))
    t0 = time.time()
    assert rig.s._device.open(0.1) is False
    assert time.time() - t0 < 0.5


def test_speech_switched_off(rig, monkeypatch):
    monkeypatch.setitem(CFG, "speak", False)
    assert rig.s.say("שלום") is False and not rig.service.asked
    assert rig.s.say("🎉") is False


def test_no_audio_files_on_disk():
    source = open(voice.__file__, encoding="utf-8").read()
    assert not re.search(r"tempfile|\bopen\([^)]*[\"']wb", source)
