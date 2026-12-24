"""Sigi's voice: Microsoft's free neural voices (edge-tts), played while they are still arriving.

How it stays fast and whole:
* one background asyncio loop talks to the voice service and keeps a connection open ahead of time;
* a long silent sound is started once per answer and the arriving audio is written into it just ahead of the play head,
  so there are no files, no gaps between sentences and no waiting for a sentence to finish downloading;
* the output device stays open, so the first syllable is not lost while the speakers wake up.
"""

import asyncio
import io
import queue
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from concurrent.futures import Future

from sigi.core import CFG, log

RATE = 24000                    # what the service sends: mono mp3, 24 kHz, 48 kbit/s
FORMAT = (RATE, -16, 1)
BUFFER = 512                    # 21 ms, so stop() is heard at once
SPEED = "+4%"
LOUD = 60                       # quieter samples than this are the silence around the words
LEAD = int(RATE * 0.05)         # kept before the first loud sample (soft consonants)
TAIL = int(RATE * 0.18)         # kept after the last one; also the pause between sentences
MARGIN = int(RATE * 0.06)       # never write closer than this to the play head
PREBUFFER = int(RATE * 0.25)    # speech in hand before playing starts
FIRST_WAIT, STALL_WAIT = 6.0, 4.0
OFFLINE_PAUSE = 10.0            # after a failure, answers are text only for a moment instead of waiting each time
SAMPLE = "היי, אני סיגי. זה הקול שלי."


# ---------------------------------------------------------------- text
_HE = "\u05d0-\u05ea"
_NUM = r"\d+(?:\.\d+)?"
_MONEY = {"₪": "שקלים", "$": "דולר", "€": "אירו", "£": "פאונד"}
_RULES = [(re.compile(p, f), r) for p, r, f in (
    (r"```.*?(?:```|\Z)", "\n", re.S),                                   # code is never read out
    (r"!?\[([^\]]*)\]\([^)]*\)", r"\1", 0),                              # [text](link)
    (r"<?https?://(?:www\.)?([^\s/<>\"')\]?#:]+)[^\s<>\"')\]]*>?", r"\1", re.I),   # a link -> just the site
    (r"\bwww\.([^\s/<>\"')\]]+)[^\s<>\"')\]]*", r"\1", re.I),
    (r"</?[a-zA-Z][^>\n]*>", " ", 0),
    (r"^[ \t]*(?:[-*_=][ \t]*){3,}$", "", re.M),                         # rules
    (r"^[ \t]*\|?[ \t:|-]*-{2,}[ \t:|-]*$", "", re.M),                   # table separators
    (r"^[ \t]*(?:#{1,6}|>+|[-*+•▪◦‣·])[ \t]+", "", re.M),                # headings, quotes, bullets
    (r"^[ \t]*(\d{1,2})[.)][ \t]+", r"\1, ", re.M),                      # "1. " is not the end of a sentence
    (r"[ \t]*\|[ \t]*", ", ", 0),
    (r"[*`]+|~~|(?<!\w)_+|_+(?!\w)", "", 0),
    (r"[\u2010-\u2015\u2212\u05be]", "-", 0),
    (r"(?<=\d),(?=\d{3}(?!\d))", "", 0),                                 # 1,250 -> 1250
    (rf"([₪$€£])\s?({_NUM})", lambda m: f"{m[2]} {_MONEY[m[1]]}", 0),
    (rf"({_NUM})\s?([₪$€£])", lambda m: f"{m[1]} {_MONEY[m[2]]}", 0),
    (r"[₪$€£]", lambda m: " " + _MONEY[m[0]] + " ", 0),
    (r"%", " אחוז ", 0),
    (r"°\s?[CF]?\b|°", " מעלות ", 0),
    (r"(?<![\d.:/-])([1-9]\d{0,2})\s?-\s?([1-9]\d{0,2})(?![\d.:/-])", r"\1 עד \2", 0),   # ranges, not phones or dates
    (r"(?:(?<=\s)|^)-(?=\d)", "מינוס ", re.M),
    (r"(?<=\d)\s*\+\s*(?=\d)", " ועוד ", 0),
    (r"(?<=\d)\s*[×*]\s*(?=\d)", " כפול ", 0),
    (r"\s=\s|(?<=\d)=(?=\d)", " שווה ", 0),
    (r"(?:(?<=\s)|^)[~≈]\s?(?=\d)", "בערך ", re.M),
    (r"\s*(?:->|=>|[→←⇒⇐➜])\s*", ", ", 0),
    (rf"(?<=[{_HE}])\s?/\s?(?=[{_HE}])", " או ", 0),
    (r"\s&\s", " ו", 0),
    (rf"\"(?![{_HE}])|(?<![{_HE}])\"|[“”„«»]", "", 0),                   # quotes go, the mark inside צה"ל stays
    (r"\s-+\s", ", ", 0),
    (r"[\[\]{}<>\\^|#~=]", " ", 0),
    (r"…|\.{2,}", ".", 0),
    (r"([!?])[!?]+", r"\1", 0),
)]


def clean(text):
    """What should be heard: no markdown, links, emoji or symbols. '' when nothing is left to say."""
    text = str(text or "").replace("\r", "\n")
    text = "".join(c for c in text if c == "\n" or unicodedata.category(c) not in ("Cf", "Cc", "Cs", "Co", "Cn"))
    for rule, new in _RULES:
        text = rule.sub(new, text)
    # emoji and leftover drawing characters, with the marks that colour or join them
    text = "".join(" " if unicodedata.category(c) in ("So", "Sk", "Me") or "\ufe00" <= c <= "\ufe0f" else c for c in text)
    lines = [re.sub(r"\s+", " ", ln).strip(" ,") for ln in text.split("\n")]
    lines = [ln if ln[-1] in ".!?:;" else ln + "." for ln in lines if re.search(r"\w", ln)]
    text = " ".join(lines)
    text = re.sub(r"\s+([,.!?:;])", r"\1", text)
    return re.sub(r",(?:\s*,)+", ",", re.sub(r",([.!?])", r"\1", text)).strip()


def split(text, longest=220):
    """Whole sentences: the first one alone so it starts at once, the others in larger groups."""
    out = []
    for part in re.split(r"(?<=[.!?])\s+", text.strip()):
        while len(part) > longest:                       # a sentence without an end: cut at a comma, else a space
            cut = max(part.rfind(", ", 60, longest) + 1, 0) or part.rfind(" ", 60, longest)
            cut = cut if cut > 0 else longest
            out.append(part[:cut].strip())
            part = part[cut:].strip()
        if not part:
            continue
        if out and (len(out[-1]) < 12 if len(out) == 1 else len(out[-1]) + len(part) < longest):
            out[-1] += " " + part
        else:
            out.append(part)
    return out


# ---------------------------------------------------------------- output device
class _Device:
    """Opens the speakers through pygame on one thread of its own, so a stuck sound driver can't freeze Sigi."""

    def __init__(self):
        self.opened = 0.0
        self._names = None
        self._jobs = queue.Queue()
        threading.Thread(target=self._work, name="sigi-sound", daemon=True).start()

    def open(self, timeout=2.5):
        """True when there is somewhere to play. Notices a device that was plugged in or removed."""
        done = Future()
        self._jobs.put(done)
        try:
            return done.result(timeout)
        except Exception as e:
            log.warning("no sound device: %s", e or type(e).__name__)
            return False

    def _work(self):
        while True:
            done = self._jobs.get()
            try:
                done.set_result(self._ensure())
            except BaseException as e:
                done.set_exception(e)

    @staticmethod
    def _list():
        try:
            from pygame._sdl2 import audio
            return sorted(audio.get_audio_device_names(False))
        except Exception:
            return None

    def _ensure(self):
        import pygame
        mixer = pygame.mixer
        if mixer.get_init() == FORMAT and self._list() == self._names:
            return True
        mixer.quit()
        mixer.init(*FORMAT, BUFFER, allowedchanges=0)
        mixer.set_reserved(1)
        self._names = self._list()
        self.opened = time.perf_counter()
        return True


def _decode(mp3):
    """mp3 bytes so far -> int16 samples. Whole frames decode the same whether or not more follows."""
    import numpy as np
    import pygame
    return np.frombuffer(pygame.mixer.Sound(file=io.BytesIO(mp3)).get_raw(), np.int16)


class _Track:
    """A silent sound that is filled with speech while it plays."""

    def __init__(self, seconds, lead_in=0.0):
        import numpy as np
        import pygame
        self._np = np
        self.sound = pygame.mixer.Sound(buffer=bytes(int(RATE * seconds) * 2))
        self.pcm = np.frombuffer(self.sound, np.int16)   # the mixer's own memory, writable
        self.end = self.loud = int(RATE * lead_in)
        self.started = None

    def start(self):
        import pygame
        pygame.mixer.Channel(0).play(self.sound)
        self.started = time.perf_counter()

    def head(self):
        return 0 if self.started is None else int((time.perf_counter() - self.started) * RATE)

    def put(self, pcm):
        if self.started is not None:
            self.end = max(self.end, self.head() + MARGIN)
        n = max(0, min(len(pcm), len(self.pcm) - self.end))
        if n < len(pcm):
            log.warning("voice: answer longer than its buffer")
        self.pcm[self.end:self.end + n] = pcm[:n]
        loud = self._np.flatnonzero(self._np.abs(pcm[:n].astype(self._np.int32)) > LOUD)
        if loud.size:
            self.loud = self.end + int(loud[-1]) + 1
        self.end += n

    def close_sentence(self):
        """Drops the long silence the service adds after each piece."""
        end = min(self.end, self.loud + TAIL)
        self.pcm[end:self.end] = 0
        self.end = end


# ---------------------------------------------------------------- speaking
class _Feed:
    """One piece of text on its way to becoming sound."""

    def __init__(self, text, voice):
        self.text, self.key = text, (voice, text)
        self.mp3 = bytearray()
        self.pcm = None                                  # ready samples, when it came from the cache
        self.done = self.ok = False
        self.task = None


class Speaker:
    CACHE_ITEMS, CACHE_CHARS = 40, 45

    def __init__(self):
        self._news = threading.Condition()               # new audio, end of a piece, or stop
        self._lock = threading.Lock()                    # one answer at a time
        self._gen = 0                                    # stop() raises it; older answers end
        self._cache = OrderedDict()
        self._tidy = threading.Timer(300, self._cache.clear)
        self._quiet_until = 0.0
        self._warm_at = 0.0
        self._connector = None
        self._speaking = False
        self._device = _Device()
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="sigi-voice", daemon=True).start()
        threading.Thread(target=self._device.open, args=(10,), daemon=True).start()
        self.warm()

    @property
    def speaking(self):
        """True while her voice is coming out of the speakers."""
        return self._speaking

    def say(self, text, off=None):
        """Reads the text out and returns when it ends. False if it stayed silent (off, offline, no speakers).
        off(): was it cancelled already? (a stop() that came before this call)"""
        return self._run(text, CFG.get("voice"), off) if CFG.get("speak", True) else False

    def preview(self, voice):
        """A short sample of a voice, for the settings page."""
        self.stop()
        return self._run(SAMPLE, voice)

    def stop(self):
        """Silence now, from any thread. Also ends an answer that is still waiting its turn."""
        with self._news:
            self._gen += 1
            self._silence()
            self._news.notify_all()

    def warm(self):
        """Opens the connection before it is needed (call when she is woken). Returns at once."""
        if time.monotonic() - self._warm_at > 45 and CFG.get("speak", True):
            self._warm_at = time.monotonic()
            asyncio.run_coroutine_threadsafe(self._knock(), self._loop)

    # ---- one answer
    def _run(self, text, voice, off=None):
        gen = self._gen                                  # first this, then off(): no stop falls in between
        pieces = split(clean(text))
        if not pieces or (off and off()):
            return False
        with self._lock:
            feeds = []
            try:
                if self._gen != gen:
                    return False
                feeds = [self._feed(p, voice) for p in pieces]
                if time.monotonic() < self._quiet_until and not feeds[0].done:
                    return False
                for f in feeds:                          # ask for the voice first, the device check runs meanwhile
                    if not f.done:
                        f.task = asyncio.run_coroutine_threadsafe(self._fetch(f, voice), self._loop)
                if not self._device.open():
                    return False
                return self._play(feeds, gen)
            except Exception:
                log.exception("voice failed")
                return False
            finally:
                for f in feeds:
                    if f.task:
                        f.task.cancel()
                with self._news:
                    self._silence()
                    self._speaking = False
                self.warm()
                self._tidy.cancel()                      # after 5 quiet minutes no answer stays in memory
                self._tidy = threading.Timer(300, self._cache.clear)
                self._tidy.daemon = True
                self._tidy.start()

    def _play(self, feeds, gen):
        chars = sum(len(f.text) + 8 * sum(c.isdigit() for c in f.text) for f in feeds)
        fresh = time.perf_counter() - self._device.opened < 0.6       # speakers that were just opened swallow the start
        track = _Track(10 + chars / 6, 0.25 if fresh else 0.0)
        for f in feeds:
            if not self._pour(f, track, gen):
                break
        if track.started is None:
            return False
        with self._news:                                 # let the last syllable leave the buffers
            left = (track.end - track.head() + 2 * BUFFER) / RATE + 0.1
            self._news.wait_for(lambda: self._gen != gen, max(0.0, left))
        return True

    def _pour(self, feed, track, gen):
        """Moves one piece into the track as it arrives. False when there is no point in going on."""
        import numpy as np
        used = written = 0                               # mp3 bytes decoded, samples already in the track
        lead, pcm = None, np.empty(0, np.int16)
        limit = FIRST_WAIT
        while True:
            need = used + max(1200, used // 12)          # about 0.2 s more
            with self._news:
                self._news.wait_for(lambda: self._gen != gen or feed.done or len(feed.mp3) >= need, limit)
                if self._gen != gen:
                    return False
                last = feed.done or len(feed.mp3) < need             # finished, or the line went dead
                mp3 = bytes(feed.mp3)
            limit = STALL_WAIT
            if feed.pcm is not None:
                pcm = feed.pcm
            elif len(mp3) > max(used, 600):
                pcm, used = _decode(mp3), len(mp3)
            if lead is None and pcm.size:
                loud = np.flatnonzero(np.abs(pcm.astype(np.int32)) > LOUD)
                if loud.size:
                    lead = written = max(0, int(loud[0]) - LEAD)
            if lead is not None:
                track.put(pcm[written:])
                written = len(pcm)
            if last:
                track.close_sentence()
            if track.started is None and lead is not None and (last or track.end >= PREBUFFER):
                with self._news:
                    if self._gen != gen:
                        return False
                    track.start()
                    self._speaking = True
                self._show_speaking()
            if last:
                break
        if lead is None:
            log.warning("voice: no sound for %d letters", len(feed.text))
            self._quiet_until = time.monotonic() + OFFLINE_PAUSE
            return False
        if feed.ok and feed.pcm is None and len(feed.text) <= self.CACHE_CHARS:
            loud = np.flatnonzero(np.abs(pcm.astype(np.int32)) > LOUD)
            self._cache[feed.key] = pcm[lead:int(loud[-1]) + TAIL].copy()
            while len(self._cache) > self.CACHE_ITEMS:
                self._cache.popitem(last=False)
        return feed.ok

    def _feed(self, text, voice):
        feed = _Feed(text, voice)
        if feed.key in self._cache:
            self._cache.move_to_end(feed.key)
            feed.pcm = self._cache[feed.key]
            feed.done = feed.ok = True
        return feed

    @staticmethod
    def _silence():
        try:
            import pygame
            if pygame.mixer.get_init():
                pygame.mixer.Channel(0).stop()
        except Exception as e:
            log.debug("stop: %s", e)

    @staticmethod
    def _show_speaking():
        try:
            from sigi.ui import ui
            ui.state("speaking")
        except Exception as e:
            log.debug("ui: %s", e)

    # ---- network, on the asyncio thread only
    def _line(self):
        """The shared connector: a connection opened by _knock is reused by the next piece of speech."""
        import aiohttp
        if self._connector is None or self._connector.closed:
            self._connector = aiohttp.TCPConnector(keepalive_timeout=60, ttl_dns_cache=600)
        return self._connector

    async def _knock(self):
        try:
            import aiohttp
            from edge_tts import communicate
            url = re.sub(r"^ws", "http", communicate.WSS_URL).split("?")[0]
            async with aiohttp.ClientSession(connector=self._line(), connector_owner=False, trust_env=True,
                                             timeout=aiohttp.ClientTimeout(total=5)) as session:
                # GET, not HEAD: aiohttp never keeps a connection after HEAD. The answer (an error page) doesn't matter.
                async with session.get(url, ssl=communicate.SSL_CTX, allow_redirects=False) as r:
                    await r.read()
        except Exception as e:
            self._warm_at = 0.0
            log.debug("voice warm-up: %s", type(e).__name__)

    async def _fetch(self, feed, voice):
        try:
            import aiohttp
            import edge_tts
            for again in (True, False):
                self._warm_at = 0.0                      # this uses up the waiting connection
                try:
                    speech = edge_tts.Communicate(feed.text, voice, rate=SPEED, connector=self._line(),
                                                  connect_timeout=4, receive_timeout=8)
                    async for chunk in speech.stream():
                        if chunk["type"] == "audio":
                            with self._news:
                                feed.mp3 += chunk["data"]
                                self._news.notify_all()
                    feed.ok = True
                    return
                except aiohttp.ClientConnectorError:     # offline: a second try only wastes time
                    raise
                except Exception:
                    if feed.mp3 or not again:
                        raise
        except Exception as e:
            log.warning("voice service: %s", type(e).__name__)
        finally:
            with self._news:
                feed.done = True
                self._news.notify_all()
