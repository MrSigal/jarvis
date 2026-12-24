"""Hearing: the wake name (on this PC), one spoken sentence, and words said while Sigi works or talks.

Sound leaves the PC only after a call, or as the ~3 seconds around an unsure "היי סיגי" that needs a second opinion."""
import ctypes
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from sigi.core import CFG, HERE, OS, hebrew_only, log
from sigi.ui import ui
from sigi.voiceid import voice_id

RATE = 16000
CHUNK = 1280                    # 80 ms, what the wake model expects
STEP = CHUNK / RATE
MIN_CONFIDENCE = 0.25           # Hebrew gets low scores from Google; below this it is noise


def rms(x):
    return float(np.sqrt(np.mean(np.asarray(x, dtype=np.float32) ** 2))) if len(x) else 0.0


def default_mic():
    """Name of the microphone Windows prefers right now (None = unknown). Cheap, and doesn't touch the open stream."""
    if OS != "Windows":
        return None
    try:
        class Caps(ctypes.Structure):
            _pack_ = 1
            _fields_ = [("mid", ctypes.c_uint16), ("pid", ctypes.c_uint16), ("ver", ctypes.c_uint32),
                        ("name", ctypes.c_wchar * 32), ("formats", ctypes.c_uint32),
                        ("channels", ctypes.c_uint16), ("reserved", ctypes.c_uint16)]
        mm = ctypes.WinDLL("winmm")
        mm.waveInMessage.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        mm.waveInGetDevCapsW.argtypes = [ctypes.c_size_t, ctypes.c_void_p, ctypes.c_uint]
        dev, flags, caps = ctypes.c_uint32(0), ctypes.c_uint32(0), Caps()
        # WAVE_MAPPER, DRVM_MAPPER_PREFERRED_GET
        if mm.waveInMessage(0xFFFFFFFF, 0x2015, ctypes.addressof(dev), ctypes.addressof(flags)):
            return None
        if mm.waveInGetDevCapsW(dev.value, ctypes.byref(caps), ctypes.sizeof(caps)):
            return None
        return caps.name
    except Exception:
        return None


class Mic:
    """80 ms chunks from the default microphone. Unplugged or replaced: it reopens by itself in the background, and
    meanwhile read() returns silence in real time, so nobody crashes, hangs or spins."""
    STALL = 1.0                 # no sound data for this long = the device is gone
    CHECK = 3.0                 # how often to look for a new default microphone

    def __init__(self):
        import sounddevice
        self.sd = sounddevice
        self.lock = threading.Lock()                 # PortAudio may not be restarted while something plays through it
        self.buf = deque(maxlen=int(10 / STEP))      # if nobody reads, the oldest sound is dropped
        self.cond = threading.Condition()
        self.stream, self.alive, self.closed = None, False, False
        self.name, self.got, self.changed = None, False, 0
        self.wanted = threading.Event()
        self._open(first=True)
        threading.Thread(target=self._keep, name="mic", daemon=True).start()

    def _data(self, indata, frames, _time, _status):
        with self.cond:
            self.buf.append(indata[:, 0].copy())
            self.got = True
            self.cond.notify()

    def _open(self, first=False):
        with self.lock:
            old, self.stream = self.stream, None
            for end in ("abort", "close"):
                try:
                    if old:
                        getattr(old, end)()
                except Exception:
                    pass
            try:
                if not first:                        # PortAudio only sees new devices after a restart
                    self.sd._terminate()
                    self.sd._initialize()
                self.got, self.name = False, default_mic()
                st = self.sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=CHUNK, callback=self._data)
                st.start()
                self.stream, self.alive = st, True
                self.changed += 1
                log.info(f"microphone open: {self.name or 'default'}")
            except Exception as e:
                self.alive = False
                log.warning(f"microphone unavailable: {e}")
        return self.alive

    def _keep(self):
        delay = 0.5
        while not self.closed:
            self.wanted.wait(self.CHECK)
            self.wanted.clear()
            if self.closed:
                return
            if self.alive:
                now = default_mic()
                if not now or now == self.name:
                    continue
                log.info("the default microphone changed")
            delay = 0.5 if self.got else min(8.0, delay * 2)     # keeps failing: try less and less often
            self._open()
            if not self.alive or not self.got:
                time.sleep(delay)
            if not self.alive:
                self.wanted.set()

    def read(self):
        with self.cond:
            if not self.buf:
                self.cond.wait_for(lambda: self.buf, self.STALL if self.alive else STEP)
            if self.buf:
                return self.buf.popleft()
            if self.alive:
                log.warning("microphone stopped sending sound")
                self.alive = False
                self.wanted.set()
        return np.zeros(CHUNK, dtype=np.int16)

    def unread(self, chunks):
        """Put chunks back, to be read again first."""
        with self.cond:
            self.buf.extendleft(reversed(chunks))

    def clear(self):
        with self.cond:
            self.buf.clear()

    def close(self):
        self.closed = True
        self.wanted.set()
        with self.lock:
            try:
                if self.stream:
                    self.stream.close()
            except Exception:
                pass


class Ears:
    SURE = 0.9                  # at this score the name was clear enough to skip the second check
    CHECK_WAIT = 4.0            # an unsure call that Google can't confirm by then is dropped

    # how Google writes the name
    NAME_RE = re.compile(r"(?:^|[\s,.!?])(?:(?:היי|הי|הַי|אי|hey|hi)[\s,]*)?(סי ?גיי?|ציגי|זיגי|sigi|siggy|siggi|ziggy)(?=$|[\s,.!?])", re.I)
    STOP_NOW = re.compile(r"^(היי )?(סיגי )?(עצור|תעצור|עצרי|די|מספיק|סטופ|stop|תפסיק|הפסק|חכה|בטל|תבטל)( סיגי| עכשיו| הכול| הכל| רגע)*$")
    STEER_NOW = re.compile(r"^(לא|לא לא|רגע|בעצם|תעצור|עצור|חכה|אבל|לא שם|לא זה|לא ככה)(?=[ ,.]|$)")

    # the sentence can't end here: keep listening
    UNFINISHED = re.compile(r"(?:^|\s)(ו|ב|ל|ה|ש|מ|כ|אז|ואז|גם|וגם|את|ואת|של|עם|על|אל|או|כי|אם|אבל|בגלל|בשביל|כמו|לא|בלי|בתוך|"
                            r"לתוך|מתוך|בין|ליד|אחרי|לפני|עד|תפתח|פתח|תסגור|תחפש|חפש|תכתוב|כתוב|תשלח|תגיד|תלחץ|תעבור|תראה|"
                            r"תמצא|תוסיף|תשנה|אני|אני רוצה|לי|איפה|איך|אממ?|אהה?)$")
    # a whole short command or answer: no need to wait for more
    COMPLETE = re.compile(
        r"(?:כן|לא|בטח|ברור|אישור|מאשר|אוקיי|אוקי|יאללה|קדימה|זהו|תודה|די|מספיק|עצור|תעצור|תפסיק|בטל|תבטל|לא תודה|כן תודה|"
        r"(?:תגביר|הגבר|תנמיך|הנמך|תחליש|תשתיק|השתק)(?: (?:את )?ה?(?:ווליום|עוצמה|קול|מוזיקה|שיר|סאונד))?(?: קצת| עוד| עוד קצת)?|"
        r"(?:תעצור|עצור|תמשיך|המשך|תנגן|נגן|תשהה) (?:את )?ה?(?:מוזיקה|שיר|סרטון|וידאו)|"
        r"(?:שיר|סרטון) (?:הבא|קודם)|(?:תעביר|תחליף) (?:את ה)?שיר|"
        r"(?:תגלול|גלול) (?:קצת )?(?:למטה|למעלה)(?: קצת)?|(?:תמזער|תגדיל|תסגור|סגור) (?:את )?(?:זה|הכול|הכל|ה?חלון|ה?טאב|ה?לשונית)|"
        r"(?:תפתח|פתח|תסגור|סגור|תפעיל|הפעל) (?:לי )?(?:את )?ה?(?:כרום|דפדפן|גוגל|יוטיוב|ספוטיפיי|וואטסאפ|ווטסאפ|ג'ימייל|"
        r"ג׳ימייל|מחשבון|פנקס רשימות|וורד|אקסל|פאוורפוינט|דיסקורד|טלגרם|סטים|הגדרות|סייר קבצים|פייסבוק|אינסטגרם|נטפליקס|טיקטוק|צייר))")

    def __init__(self):
        import speech_recognition as sr
        self.sr = sr
        self.rec = sr.Recognizer()
        self.rec.operation_timeout = 8
        self.ww = self.vad = None
        self._load_models()
        self.noise = None                            # the room's loudness when nobody talks
        self._history = deque(maxlen=63)             # loudness of the last 5 seconds
        self.last_rms, self._n = 0.0, 0
        self.ref_level, self._ref_at = 0.0, 0.0      # how loud he himself sounds from where he sits
        self.last_pcm = None
        self._ring, self._fresh, self._keep, self._holding = deque(maxlen=26), 0, False, False
        self._talk, self._draft_gap = 0, 0.0
        self._words_lock = threading.Lock()
        self._stt = ThreadPoolExecutor(max_workers=3, thread_name_prefix="stt")
        self._judge = ThreadPoolExecutor(max_workers=1, thread_name_prefix="judge")
        self.mic = Mic()
        self._mic_no = self.mic.changed

    def _load_models(self):
        """Both run on this PC. Without the wake model he is called with the hotkey only; the room is never streamed out."""
        try:
            import openwakeword
            from openwakeword.model import Model
            try:
                openwakeword.utils.download_models(model_names=["none"])     # only the small shared files, once
            except Exception as e:
                log.warning(f"wake word support files: {e}")
            self.ww = Model(wakeword_models=[str(HERE / "assets" / "hey_sigi.onnx")], inference_framework="onnx")
        except Exception as e:
            log.error(f"wake word unavailable, hotkey only: {e}")
        try:
            from openwakeword.vad import VAD
            self.vad = VAD()
            self.vad.predict(np.zeros(CHUNK, dtype=np.int16), frame_size=640)
        except Exception as e:
            self.vad = None
            log.warning(f"neural speech detector unavailable, using volume: {e}")

    # ------------------------------------------------------------------ sound
    @property
    def mic_ok(self):
        return self.mic.alive

    def read(self):
        c = self.mic.read()
        self.last_rms = rms(c)
        if self._mic_no != self.mic.changed:         # another microphone: old loudness means nothing
            self._mic_no, self.noise, self.ref_level = self.mic.changed, None, 0.0
            self._history.clear()
        if self.mic.alive and not self._holding:
            self._learn_noise()
        self._n += 1
        if self._n % 2 == 0:
            ui.level(min(1.0, self.last_rms / 4000))
        return c

    def _learn_noise(self):
        """The quiet moments of the last seconds are the room. Drops at once, rises slowly so talking isn't learnt."""
        self._history.append(self.last_rms)
        low = max(20.0, float(np.percentile(self._history, 20)))
        self.noise = low if self.noise is None or low < self.noise else self.noise + 0.01 * (low - self.noise)

    def flush(self):
        """Forget everything heard so far."""
        self.mic.clear()
        if self.ww:
            self.ww.reset()
        self._ring.clear()
        self._fresh, self._keep = 0, False

    def close(self):
        self.mic.close()
        self._stt.shutdown(wait=False, cancel_futures=True)
        self._judge.shutdown(wait=False, cancel_futures=True)

    def speech_prob(self, chunk):
        """0..1: is this chunk human speech?"""
        if self.vad is not None:
            try:
                return float(self.vad.predict(chunk, frame_size=640))
            except Exception:
                pass
        return 1.0 if rms(chunk) > max(350.0, (self.noise or 0.0) * 2.5) else 0.0

    @staticmethod
    def level_of(pcm):
        """How loud the talking itself was (the louder part of the recording, not its pauses)."""
        x = np.asarray(pcm, dtype=np.float32)
        n = len(x) // CHUNK
        if not n:
            return 0.0
        return float(np.percentile(np.sqrt((x[: n * CHUNK].reshape(n, CHUNK) ** 2).mean(axis=1)), 80))

    def _ref(self):
        return self.ref_level if time.monotonic() - self._ref_at < 300 else 0.0

    def _heard_him(self, level, fresh=False):
        old = 0.0 if fresh else self._ref()
        self.ref_level = 0.7 * old + 0.3 * level if old else level
        self._ref_at = time.monotonic()

    def _near(self, level):
        """Loud enough to be him at the desk, not a TV or someone across the room."""
        ref, floor = self._ref(), 1.6 * (self.noise or 0.0)
        return level >= (max(0.25 * ref, min(floor, 0.5 * ref)) if ref else floor)

    def beep(self, freq=1046, dur=0.09):
        t = np.linspace(0, dur, int(22050 * dur), False)
        tone = (np.sin(2 * np.pi * freq * t) * 0.22 * np.hanning(t.size)).astype(np.float32)
        try:
            with self.mic.lock:
                self.mic.sd.play(tone, 22050)
                self.mic.sd.wait()
        except Exception:
            pass

    # ------------------------------------------------------------------ the name
    def _score(self, chunk):
        return float(max(self.ww.predict(chunk).values()))

    def wait_wake(self, chunk):
        """Feed one chunk from read(). None = nobody called; otherwise the words after "היי סיגי" ("" = only the name),
        or voice_id.DENIED when only his voice is allowed and it was someone else."""
        if not self.ww:
            return None
        self._ring.append(chunk)                     # the last two seconds, so the name itself is in the recording
        self._fresh += 1
        score = self._score(chunk)
        if self._fresh < 6 or score < float(CFG.get("wake_threshold", 0.6)):
            return None
        private = bool(CFG.get("only_my_voice"))
        if score >= self.SURE and not private:
            ui.state("listening")                    # react right away; an unsure call shows nothing until it is checked
        peak, frames, after, quiet = score, list(self._ring), 0, 0
        for _ in range(9):                           # does the sentence go on, or was it only the name?
            c = self.read()
            frames.append(c)
            peak = max(peak, self._score(c))
            if self.speech_prob(c) >= 0.4:
                after, quiet = after + 1, 0
            else:
                quiet += 1
            if quiet >= 4 or after >= 5:
                break
        self.ww.reset()
        self._ring.clear()
        self._fresh = 0
        audio, sure, extra = np.concatenate(frames), peak >= self.SURE, []
        mine = voice_id.allowed(audio, True)         # on this PC, so a stranger's unsure call is never sent out
        if not mine:
            if sure and not private:
                ui.state("idle")
            return voice_id.DENIED if sure else None
        if not sure:
            job, t0 = self._stt.submit(self._wake_text, audio.tobytes()), time.monotonic()
            while not job.done() and time.monotonic() - t0 < self.CHECK_WAIT:
                extra.append(self.read())            # keep recording, nothing is lost
            if not (job.done() and self.NAME_RE.search(job.result() or "")):
                log.info(f"wake: not confirmed ({peak:.2f})")
                self.mic.unread(extra)
                return None
        self._heard_him(self.level_of(audio), fresh=True)
        ui.state("listening")
        going = after >= 5 or quiet < 3 or sum(self.speech_prob(c) >= 0.5 for c in extra) >= 3
        self.mic.unread(extra)
        if not going:
            log.info(f"wake: name only ({peak:.2f})")
            self._keep = True                        # what he starts saying next is already in the buffer
            return ""
        text = self._strip_name(self._capture(frames, voiced=8) or "", called=True)
        log.info(f"wake ({peak:.2f}), {len(text.split())} words")
        if len(re.findall(r"[\u05d0-\u05ea]", text)) >= 2:
            return text
        ui.state("listening")
        self._keep = True
        return ""

    def _strip_name(self, text, called=False):
        """The words after the name; the text itself when there is no name in it."""
        m = self.NAME_RE.search(text)
        if m and len(text[:m.start()].split()) <= 3:
            text = text[m.end():]
        elif called:                                 # the name was clear but written down wrong ("היי שיגי")
            text = re.sub(r"^\s*(היי|הי|אי|hey)[\s,]+\S+", "", text, flags=re.I)
        return text.strip(" ,.!?")

    # ------------------------------------------------------------------ while Sigi is busy
    @classmethod
    def is_stop(cls, text):
        return bool(cls.STOP_NOW.match((text or "").strip(" .,!?")))

    def follow_work(self, done, on_text):
        """While Sigi works: on_text("עצור") or on_text("לא, הטאב השני"). Far talk, other voices and words that aren't
        for Sigi are ignored. Check is_stop(text) first."""
        def judge(audio):
            try:
                if self.level_of(audio) < self._ref() * 0.35 or not voice_id.allowed(audio, True):
                    return                           # not even sent to be written down
                t = (self._wake_text(audio.tobytes()) or "").strip(" .,!?")
                if t and (self.is_stop(t) or self.NAME_RE.search(t) or self.STEER_NOW.match(t)):
                    on_text(t)
            except Exception:
                log.exception("words while working")
        pre, frames, voiced, silent = deque(maxlen=4), [], 0, 0
        while not done.is_set() or (voiced >= 3 and len(frames) < 40):       # let him finish the sentence
            c = self.read()
            if self.speech_prob(c) >= 0.5:
                if not frames:
                    frames = list(pre)
                voiced, silent = voiced + 1, 0
            elif frames:
                silent += 1
            pre.append(c)
            if frames:
                frames.append(c)
                if silent >= 5 or len(frames) > 75:
                    if voiced >= 3:
                        self._judge.submit(judge, np.concatenate(frames))
                    frames, voiced, silent = [], 0, 0
        try:
            self._judge.submit(lambda: None).result(3)
        except Exception:
            pass

    def follow_talk(self, done, stop):
        """While Sigi talks: "היי סיגי" makes him stop and listen (on this PC only). True if that happened."""
        if not self.ww:
            return False
        self.flush()
        n, hit = 0, False
        while not done.is_set() and not hit:
            n += 1
            hit = self._score(self.read()) >= 0.8 and n > 6
        self.ww.reset()
        if hit:
            stop()
        return hit

    # ------------------------------------------------------------------ one sentence
    def listen(self, start_timeout=6.0):
        """One sentence, or None. Starts only on real speech near the microphone and keeps its first syllable."""
        self.last_pcm = None
        if not self._keep:
            time.sleep(0.15)                         # let the beep / his own voice die out
            self.flush()
        self._keep = False
        ui.state("listening")
        pre, recent, waited = deque(maxlen=6), deque(maxlen=3), 0.0
        while waited <= start_timeout:
            c = self.read()
            waited += STEP
            pre.append(c)
            recent.append(self.speech_prob(c) >= 0.5 and self._near(self.last_rms))
            if sum(recent) >= 2:                     # speech in 2 of the last 3 chunks
                return self._capture(list(pre), voiced=2)
        ui.state("idle")
        if not self.mic_ok:
            ui.toast("לא מוצא מיקרופון. בדוק שהוא מחובר.", "warn")
        return None

    def pause_needed(self, text):
        """Seconds of silence that mean "I finished", judged by the words so far."""
        pause = float(CFG.get("pause_seconds", 0.9))
        t = self._strip_name(text or "")
        if self.COMPLETE.fullmatch(t) or (text and not t):       # (only the name: go back to listening, nothing is lost)
            return min(pause, 0.6)
        if not t or self.UNFINISHED.search(t):
            return max(1.8, 2 * pause)
        return pause

    def _capture(self, frames, voiced=0, max_seconds=40.0):
        """Record until the sentence is over and return its text. It is written down already in the first short pause, so
        when the sentence really is over the words are ready."""
        self._holding = True
        try:
            return self._capture_now(frames, voiced, max_seconds)
        finally:
            self._holding = False
            with self._words_lock:
                self._talk += 1                      # drafts still on their way are out of date

    def _capture_now(self, frames, voiced, max_seconds):
        pause = float(CFG.get("pause_seconds", 0.9))
        longest = max(1.8, 2 * pause)
        silent, total, early, draft, draft_at = 0, 0, None, None, 0.0
        loud = self.level_of(np.concatenate(frames))                        # how loud the speaker himself is
        self._draft_gap = 0.6
        while total * STEP < max_seconds:
            c = self.read()
            frames.append(c)
            total += 1
            share = 0.2 if silent < 4 else 0.3       # a TV behind him neither keeps the sentence open nor reopens it
            if self.speech_prob(c) >= 0.35 and self.last_rms >= share * loud:
                loud = max(self.last_rms, 0.98 * loud)
                if early is not None:                # still talking: the early text is out of date
                    early.cancel()
                    early = None
                silent, voiced = 0, voiced + 1
            else:
                silent += 1
            quiet, now = silent * STEP, time.monotonic()
            if voiced >= 5 and silent < 4 and early is None and (draft is None or draft.done()) \
                    and now - draft_at >= max(self._draft_gap, total * STEP / 15):
                draft_at = now                       # one draft at a time, further apart when the net or sentence is long
                draft = self._stt.submit(self._draft, np.concatenate(frames).tobytes(), self._talk)
            if early is None and voiced >= 4 and silent >= 5:
                early = self._stt.submit(self._google, np.concatenate(frames).tobytes())
            if early is not None and early.done():
                need = pause if early.exception() else self.pause_needed(early.result())
                if quiet >= need:
                    break
            elif voiced < 4 and quiet >= pause:      # a cough or a click
                break
            if quiet >= longest:
                break
        self.last_pcm = None
        if voiced < 4:
            ui.state("idle")
            return None
        ui.state("thinking")
        tail = max(0, silent - 3)                    # the recording without the long pause at its end
        self.last_pcm = np.concatenate(frames[:len(frames) - tail] if tail else frames)
        text = self._final(early)
        with self._words_lock:
            self._talk += 1
        if text:
            self._heard_him(self.level_of(self.last_pcm))
            words = self._strip_name(text)
            if words:
                ui.hearing(words, final=True)
        return text

    def _final(self, early):
        if early is not None:
            try:
                return early.result(12)
            except Exception as e:
                log.warning(f"speech recognition, trying again: {e or type(e).__name__}")
        try:
            return self._google(self.last_pcm.tobytes())
        except Exception as e:
            log.error(f"speech recognition failed: {e}")
            ui.toast("זיהוי דיבור צריך חיבור לאינטרנט.", "warn")
            return None

    # ------------------------------------------------------------------ writing down (Google, free)
    def _ask(self, pcm):
        """[{transcript, confidence?}], best first. The only place where sound leaves the PC. Raises when offline."""
        try:
            res = self.rec.recognize_google(self.sr.AudioData(pcm, RATE, 2), language="he-IL", show_all=True)
        except self.sr.UnknownValueError:
            return []
        alts = res.get("alternative") if isinstance(res, dict) else None
        return [a for a in alts or [] if a.get("transcript")]

    def _google(self, pcm):
        """The Hebrew text, or None if it was not clearly Hebrew speech."""
        alts = self._ask(pcm)
        if not alts or alts[0].get("confidence", 1.0) < MIN_CONFIDENCE:
            return None
        return hebrew_only(alts[0]["transcript"].strip())

    def _wake_text(self, pcm):
        """What was said, preferring a guess that has the name in it."""
        try:
            texts = [a["transcript"] for a in self._ask(pcm)]
        except Exception as e:
            log.warning(f"wake check: {e}")
            return ""
        return next((t for t in texts if self.NAME_RE.search(t)), texts[0] if texts else "")

    def _draft(self, pcm, talk):
        """The words so far, only for his eyes."""
        t0 = time.monotonic()
        try:
            alts = self._ask(pcm)
        except Exception:
            self._draft_gap = 3.0                    # offline or blocked: don't hammer
            return
        self._draft_gap = min(3.0, max(0.6, time.monotonic() - t0))
        t = self._strip_name(alts[0]["transcript"]) if alts else ""
        with self._words_lock:
            if t and talk == self._talk:
                ui.hearing(t)
