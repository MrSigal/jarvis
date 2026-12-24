# -*- coding: utf-8 -*-
"""The loop that ties it together: called (name, hotkey or typed) -> does it -> answers -> listens a little longer -> rests.

Threads: one loop thread owns the microphone, the brain and the voice. While it works or talks, one helper thread reads
the microphone beside it and is joined before the loop reads again. Everybody else (page, hotkey, tray) only sets events,
fills queues or calls the stop() methods, so nobody waits for anybody."""
import contextlib
import os
import queue
import re
import sys
import threading
import time
from concurrent.futures import Future

from sigi import apps, core, system
from sigi.core import BACKGROUND_START, CFG, HERE, OS, VERSION, clean_value, log, save_config
from sigi.ears import Ears
from sigi.overlay import HOLD, overlay
from sigi.ui import ui
from sigi.voice import Speaker
from sigi.voiceid import voice_id

BYE = re.compile(r"(?:היי )?(?:סיגי )?(?:זהו|זהו זה|זה הכו?ל|תודה|תודה רבה|לא תודה|זהו תודה|תודה זהו|עזוב|לא משנה|לא צריך|לך לישון)"
                 r"(?: תודה)?(?: סיגי)?(?: זהו)?")
# after "תגיד הבא כשסיימת" he may need a while; in that time only words like these count
NEXT = re.compile(r"^(?:אוקיי |אוקי |טוב |יופי |כן |זהו |הנה )?(?:ה?בא|הלאה|עשיתי|סיימתי|גמרתי|הצלחתי|מצאתי|לחצתי|פתחתי|נכנסתי|בחרתי|"
                  r"כתבתי|הקלדתי|תמשיך|המשך|מה עכשיו|ומה עכשיו|מה הלאה|ואז|ועכשיו|איפה|לא מוצא|לא רואה|אני לא|זה לא|לא עובד)(?=[ ,.?!]|$)")
WAIT = re.compile(r"(?:היי )?(?:סיגי )?רגע(?: רגע| אחד| סיגי)*")            # while he works: stop, and hear what comes next
FIRST, GUIDE, QUESTION = 8.0, 45.0, 12.0          # seconds to wait: after a call, while guiding, after a question
AGREES = re.compile(r"(?:כן|בטח|תמשיך|מאשר|קדימה|יאללה|אוקיי|בסדר|תשלח|שלח|תמחק|תאשר)(?= |$)")       # may permit something
FAR = 0.35                                        # quieter than this part of his own voice = not him
SURELY = 0.5                                      # the same, for a "yes"
OOPS = "משהו השתבש. נסה שוב."


class Interrupted(Exception):
    """The microphone loop has to stop listening now."""


class Mute:
    """When the voice can't start: answers are only written."""
    speaking = False

    def say(self, text, off=None): return False
    preview = say

    def stop(self): pass
    warm = stop


def plain(text):
    return " ".join(re.sub(r"[.,!?]", " ", text or "").split())


class Assistant:
    def __init__(self):
        self.ears = self.brain = self.thread = None
        self.speaker = Mute()
        self.phase = "starting"                   # starting | idle | hearing | learning | working | speaking
        self.overheard = False                    # in the follow-up window: words may not be for Sigi
        self.talking = False                      # in a spoken conversation
        self.text_q, self.jobs, self.late = queue.Queue(), queue.Queue(), queue.Queue()
        self.called = threading.Event()           # hotkey, a click, or "היי סיגי" while he talked
        self.cancel = threading.Event()           # ends listening at the next sound chunk
        self.halt = threading.Event()             # stopped by hand: go to rest
        self.stopped = threading.Event()          # this task was stopped (by hand or by voice)
        self.follow = 0.0                         # how long to listen after the last answer
        self.hotkey = None
        self._ears_at, self._ears_wait, self._denied, self._warm_at = 0.0, 5.0, -99.0, -99.0

    # ------------------------------------------------------------------ from other threads
    def call(self):
        """Hotkey or a click on the box: talk; when he is busy, stop."""
        phase, ears = self.phase, self.ears
        if phase in ("working", "speaking", "learning") or (phase == "hearing" and not self.overheard) \
                or (phase == "idle" and getattr(ears, "_holding", False)):    # (the sentence right after "היי סיגי")
            self.stop()
            return
        self.called.set()
        if self.phase == "hearing":
            self.cancel.set()

    def stop(self):
        """Everything ends now, also what was waiting its turn. (The reason is always set before the wake-up: see hear.)"""
        self.halt.set()
        self.stopped.set()
        self.called.clear()
        self.text_q, self.late = queue.Queue(), queue.Queue()
        if self.phase in ("idle", "hearing", "learning"):
            self.cancel.set()
        if self.brain:
            self.brain.stop()
        self.speaker.stop()
        overlay.clear()

    def typed(self, text):
        text = str(text or "").strip()[:4000]
        if not text:
            return
        phase = self.phase
        if Ears.is_stop(text) or (phase == "working" and WAIT.fullmatch(plain(text))):
            self.stop()
        elif phase == "working" and self.brain and self.brain.correct(text):
            log.info("correction, typed")
        else:
            self.text_q.put(text)
            if phase == "speaking":
                self.speaker.stop()
            elif phase == "hearing":
                self.cancel.set()

    def in_loop(self, fn, timeout):
        """Run fn on the loop thread (it owns the microphone) and return its result."""
        job = Future()
        self.jobs.put((job, fn))
        try:
            return job.result(timeout)
        finally:
            if not job.cancel() and not job.done():     # not started by now: don't surprise him later
                self.cancel.set()                 # still listening, but nobody waits for the answer

    def quit(self):
        log.info("quit")
        dog = threading.Timer(3, os._exit, (0,))  # a stuck sound driver must not keep him from leaving
        dog.daemon = True
        dog.start()
        try:
            self.stop()
            from sigi.screen import screen
            screen.release()                      # never leave a mouse button held down
            screen.give_clipboard_back()          # nor a pasted text in place of what he had copied
        except Exception as e:
            log.warning(f"quit: {e}")
        finally:
            system.remove_tray()
            os._exit(0)

    # ------------------------------------------------------------------ parts
    def load_brain(self):
        from sigi.brain import Brain
        self.brain = Brain()

    def open_ears(self):
        """Also called again later when it failed. A microphone that comes and goes is handled inside Ears."""
        try:
            ears = Ears()
        except Exception as e:
            log.warning(f"no ears yet: {type(e).__name__}: {e}")
            self._ears_at, self._ears_wait = time.monotonic() + self._ears_wait, min(60.0, self._ears_wait * 2)
            return
        self.use_ears(ears)

    def use_ears(self, ears):
        """From now on listening can be ended by self.cancel (only on the loop thread; helpers read on)."""
        read = ears.read

        def check():
            if self.cancel.is_set() and threading.current_thread() is self.thread:
                raise Interrupted

        def interruptible():
            check()
            return read()
        ears.read, ears.check, ears.halt = interruptible, check, self.halt
        ears.on_speech = self.warm                # before his sentence ends, so the first request finds an open connection
        self.ears, self._ears_wait = ears, 5.0

    def drop_ears(self):
        ears, self.ears = self.ears, None
        self._ears_at = time.monotonic() + self._ears_wait
        self._ears_wait = min(60.0, self._ears_wait * 2)
        with contextlib.suppress(Exception):
            ears.close()

    def warm(self):
        """Open the connections while he is still talking."""
        self.speaker.warm()
        if self.brain and CFG.get("anthropic_api_key") and time.monotonic() - self._warm_at > 60:
            self._warm_at = time.monotonic()
            threading.Thread(target=self.brain.warm, daemon=True, name="warm").start()

    @contextlib.contextmanager
    def beside(self, name, *args):
        """ears.<name>(done, *args) listens on its own thread as long as the block runs. Yields a list with its result."""
        done, out, t = threading.Event(), [], None
        if self.ears:
            follow = getattr(self.ears, name)

            def run():
                try:
                    out.append(follow(done, *args))
                except Exception:
                    log.exception(name)
            self.ears.flush()
            t = threading.Thread(target=run, daemon=True, name=name)
            t.start()
        try:
            yield out
        finally:
            done.set()
            if t:
                t.join(8)
                if t.is_alive():                  # two readers would tear the sound apart: start over with a new one
                    log.error(f"{name} is stuck")
                    self.drop_ears()

    # ------------------------------------------------------------------ one request
    def heard_working(self, text):
        """Words for him while he works (from the helper thread)."""
        if Ears.is_stop(text) or WAIT.fullmatch(plain(text)):
            self.stopped.set()
            self.brain.stop()
            self.late = queue.Queue()             # what he said before that is off too
        elif self.brain.correct(text):
            ui.hearing(text)
        elif self.brain.consent.pending:
            log.info("said before the question was heard")       # so it is no answer to it
        else:
            self.late.put(text)                   # he had just finished: it is the next request

    def do(self, text):
        """What to say about it: "" = nothing, None = it wasn't meant for him."""
        was, self.follow = self.follow, float(CFG.get("follow_up_seconds", 8.0))
        try:
            act = apps.instant(text)
            if act and not self.stopped.is_set():
                if self.brain:
                    self.brain.consent.pending = None         # he went on to something else
                    self.brain.marks = []
                ui.state("working")
                overlay.clear()
                answer = act()
                if answer is not None:
                    return answer
        except Exception:
            log.exception("instant")
        if self.stopped.is_set():
            return ""
        if not self.brain:
            self.load_brain()
        with self.beside("follow_work", self.heard_working):
            answer = self.brain.ask(text, self.stopped.is_set)
        if self.brain.error == "no_key":
            ui.settings()
        if self.brain.marks:
            threading.Thread(target=self.guide, args=(self.brain.marks,), daemon=True, name="guide").start()
        if self.brain.ignored:
            if self.overheard:
                self.follow = was                 # somebody else talked: he still has all the time he had
            return None
        if self.brain.guiding:
            self.follow = max(self.follow, GUIDE)
        elif (answer or "").rstrip().endswith("?"):
            self.follow = max(self.follow, QUESTION)
        return answer or ""

    def guide(self, marks):
        """Thread: marks leave when he clicked one or they no longer fit the screen; after his click the next step comes."""
        from sigi.brain import CLICKED
        from sigi.screen import screen
        brain = self.brain

        def current():
            return brain.marks is marks
        try:
            what = screen.watch(marks, current, HOLD)
            if not what or not current():
                return
            overlay.clear()
            if what == "click" and brain.click_next:
                if self.phase == "speaking":
                    self.speaker.stop()           # he was faster than the sentence
                time.sleep(0.6)                   # his click opens something
                if not current():
                    return                        # he said "הבא" himself, or stopped
                if self.talking:
                    self.late.put(CLICKED)
                    if self.phase == "hearing":
                        self.cancel.set()
                else:
                    self.text_q.put(CLICKED)
            brain.marks = []
        except Exception:
            log.exception("guide")

    def think(self, text):
        """Do it and answer. False if it wasn't meant for him."""
        self.phase = "working"
        self.stopped.clear()
        if self.halt.is_set():                    # stopped by hand a moment before
            self.stopped.set()
        try:
            ui.state("thinking")
            answer = self.do(text)
            if self.stopped.is_set():
                ui.state("idle")
                ui.toast("עצרתי")
                return True
            if answer is None:
                ui.js("forgetLast")
                ui.state("idle")
                return False
            if answer:
                command = self.brain.consent.command() if self.brain else ""
                ui.say("sigi", f"{answer} {command}".strip())       # he approves the command itself, not its description
                self.phase = "speaking"

                def enough(word):
                    if f" {plain(word)} " not in f" {plain(answer)} ":       # (not his own voice from the speakers)
                        self.stopped.set()
                        self.speaker.stop()
                with self.beside("follow_talk", self.speaker.stop, enough) as hit:
                    self.speaker.say(answer, lambda: self.stopped.is_set() or not self.text_q.empty())
                if any(hit) and not self.halt.is_set() and self.ears:
                    self.ears._keep = True        # what he said right after the name is already in the buffer
                    self.called.set()
            return True
        finally:
            self.phase = "idle"

    # ------------------------------------------------------------------ hearing
    def hear(self, timeout, locked):
        """One spoken sentence or None. locked: only from the owner, if he asked for that."""
        if not self.ears:
            return None
        self.phase, self.ears.last_pcm = "hearing", None
        self.cancel.clear()                       # an old one; who sets it from now on ends listen()
        try:
            if self.halt.is_set() or self.called.is_set() or not self.text_q.empty() or (self.overheard and not self.late.empty()):
                return None                       # stop, hotkey, typing or his click came just now
            q = self.ears.listen(timeout)
        except Interrupted:
            self.cancel.clear()
            return None
        finally:
            self.phase = "idle"
        if q and locked and not voice_id.allowed(self.ears.last_pcm):
            self.ears.last_pcm = None
            ui.js("forgetLast")
            return None
        return q

    def meant_for_me(self, text, ref, waiting):
        """Talk in the follow-up window. Cheap checks on this PC; the brain decides about the rest."""
        if Ears.NAME_RE.search(text):
            return True
        pcm = self.ears.last_pcm
        if pcm is not None and ref and self.ears.level_of(pcm) < ref * FAR:
            log.info("not for me: too far")
            return False
        # a "yes" can send, pay or run something: the television must not say it for him
        if AGREES.match(plain(text)) and pcm is not None \
                and (self.ears.level_of(pcm) < ref * SURELY or not voice_id.allowed(pcm, True)):
            log.info("a yes, but not surely his")
            return False
        return bool(NEXT.search(plain(text))) or not waiting or bool(apps.instant(text))

    def unclear(self):
        """He did speak just now, but no words came out of it."""
        return bool(self.ears and self.ears.last_pcm is not None and not getattr(self.ears, "offline", False) and not self.halt.is_set() and self.text_q.empty())

    def converse(self, words, locked):
        """From the call until it has been quiet for a while."""
        self.overheard = False
        if not (self.ears and self.ears.mic_ok):
            ui.toast("לא מוצא מיקרופון. אפשר לכתוב לי.", "warn")
            ui.write()
            return
        q = words or self.hear(FIRST, locked)
        if not q and self.unclear():
            q = self.hear(FIRST, locked)          # the box goes back to listening: once more
            if not q and self.unclear():
                ui.state("idle")
                ui.toast("לא הבנתי. נסה שוב, או כתוב לי.", "warn")
        if not q:
            return
        ui.js("conversation", True)
        ref, last, self.talking = 0.0, time.monotonic(), True
        try:
            while not self.halt.is_set():
                if q:
                    if BYE.fullmatch(plain(q)) or Ears.is_stop(q):
                        if self.brain:
                            if not Ears.is_stop(q):
                                self.brain.leaving = 0.0      # "תודה" after an approved shutdown doesn't call it off
                            self.brain.stop()     # a question that waits for a yes is off, and so are the marks
                        break
                    waited = time.monotonic() - last
                    if self.overheard and not self.meant_for_me(q, ref, waited > float(CFG.get("follow_up_seconds", 8.0))):
                        ui.js("forgetLast")
                        self.ears.ref_level = ref            # a stranger's loudness is not his
                    elif self.think(q):
                        last = time.monotonic()
                    elif self.overheard and self.ears:
                        self.ears.ref_level = ref
                if self.halt.is_set() or not self.text_q.empty() or not self.ears:
                    break
                if self.called.is_set():
                    self.called.clear()
                    self.overheard, q, last = False, self.hear(FIRST, locked), time.monotonic()
                    continue
                with contextlib.suppress(queue.Empty):     # (never get(): a stop swaps the queue at any moment)
                    q, self.overheard = self.late.get_nowait(), False
                    continue
                left = self.follow - (time.monotonic() - last)
                if left <= 0.5:
                    break
                self.overheard, ref = True, self.ears.ref_level
                q = self.hear(left, locked)
        finally:
            self.overheard = self.talking = False
            ui.js("conversation", False)

    def denied(self):
        ui.state("idle")
        if time.monotonic() - self._denied > 20:  # once, not for every sentence on TV
            self._denied = time.monotonic()
            ui.toast("אני מגיב רק לקול שאני מכיר.", "warn")

    def run_job(self):
        with contextlib.suppress(queue.Empty):
            job, fn = self.jobs.get_nowait()
            if job.set_running_or_notify_cancel():
                try:
                    job.set_result(fn())
                except Exception as e:
                    job.set_exception(e)
                finally:
                    self.phase = "idle"
                    self.cancel.clear()

    def wait_trigger(self):
        """Blocks until ("text", words) | ("voice", "") | ("wake", words or "")."""
        self.phase = "idle"
        self.cancel.clear()
        ui.state("idle")
        if self.ears:
            self.ears.last_pcm = None             # the recording of his last sentence
        if self.ears and self.text_q.empty() and not self.called.is_set():
            self.ears.flush()
        while True:
            self.halt.clear()                     # before taking the next request, so a stop right after it counts
            with contextlib.suppress(queue.Empty):
                return "text", self.text_q.get_nowait()
            if self.called.is_set():
                self.called.clear()
                return "voice", ""
            self.run_job()
            if not self.ears:
                if time.monotonic() >= self._ears_at:
                    self.open_ears()
                time.sleep(0.05)
                continue
            try:
                said = self.ears.wait_wake(self.ears.read())
            except Interrupted:
                self.cancel.clear()
                self.ears.flush()                 # the name is still in there: it would call him again at once
                ui.state("idle")
                continue
            except Exception:
                log.exception("listening")        # typing and the hotkey go on; the microphone is tried again soon
                self.drop_ears()
                continue
            if said == voice_id.DENIED:
                self.denied()
            elif said is not None:
                return "wake", said

    def turn(self):
        kind, words = self.wait_trigger()
        self.late = queue.Queue()                 # words from an older task don't start now
        self.warm()
        if kind == "text":
            self.think(words)
            if self.called.is_set():              # "היי סיגי" while the answer was read out
                self.called.clear()
                words = ""
            else:
                try:
                    words = self.late.get_nowait()
                except queue.Empty:
                    return
        if kind == "voice" and self.ears:
            self.ears._keep = True                # nothing was played, so his first word needn't wait for silence
        self.converse(words, locked=kind == "wake")

    def learn_voice(self):
        """On the loop thread: four short recordings -> the voice print."""
        if not (self.ears and self.ears.mic_ok):
            return {"ok": False, "error": "לא מוצא מיקרופון. בדוק שהוא מחובר."}
        self.phase, clips = "learning", []
        self.halt.clear()
        try:
            for _ in range(6):
                self.ears.beep()
                self.ears.listen(6.0)
                pcm = self.ears.last_pcm
                if pcm is not None and len(pcm) >= 0.7 * 16000:
                    clips.append(pcm)
                if len(clips) == 4:
                    break
        except Interrupted:
            return {"ok": False, "error": "עצרתי. אפשר לנסות שוב."}
        finally:
            ui.state("idle")
        ok, why = voice_id.enroll(clips) if len(clips) >= 3 else (False, "few")
        if ok:
            return {"ok": True}
        return {"ok": False, "error": {"noisy": "היה רעש. נסה שוב במקום שקט.", "few": "לא שמעתי מספיק. נסה שוב, קרוב למיקרופון."}
                .get(why, "לא הצלחתי ללמוד את הקול שלך. נסה שוב.")}

    # ------------------------------------------------------------------ life
    def updates(self):
        told = None
        time.sleep(20)
        while True:
            info = system.check_update()
            if info.get("available") and info["latest"] != told:
                told = info["latest"]
                ui.js("updateAvailable", told)
            time.sleep(12 * 3600)

    def start(self):
        """The loop thread. Starts silently: nothing is shown or said until he is called."""
        self.thread = threading.current_thread()
        if not ui.ready.wait(60):
            log.error("the page did not load")
        self.hotkey = system.Hotkey(CFG.get("hotkey", ""), self.call)
        for name, load in (("voice", lambda: setattr(self, "speaker", Speaker())), ("brain", self.load_brain),
                           ("hotkey", self.hotkey.start), ("apps", apps.warm)):
            try:                                  # whatever fails, the rest goes on
                load()
            except Exception:
                log.exception(name)
        jobs = [lambda: system.set_start_with_windows(bool(CFG.get("start_with_windows", True))), self.updates]
        if CFG.get("only_my_voice"):
            jobs.append(voice_id.ready)
        for job in jobs:
            threading.Thread(target=job, daemon=True).start()
        self.warm()
        self.open_ears()
        log.info(f"Sigi {VERSION} is ready")
        while True:
            self.safe_turn()

    def safe_turn(self):
        try:
            self.turn()
        except Interrupted:
            pass
        except Exception:
            log.exception("turn")
            self.phase = "idle"
            ui.state("idle")
            ui.toast(OOPS, "error")
            time.sleep(0.3)


# ---------------------------------------------------------------- the page's calls
def check_key(key):
    """(key is right, what to tell him or None). Asks for one word: only a real request shows that there is no credit."""
    from sigi import brain
    try:
        import anthropic
        anthropic.Anthropic(api_key=key, max_retries=0, timeout=12).messages.create(
            model=core.MODELS[0], max_tokens=1, messages=[{"role": "user", "content": "hi"}])
    except Exception as e:
        kind = brain.trouble(e)
        log.info(f"key check: {kind}")
        if kind == "bad_key":
            return False, "Claude לא קיבל את המפתח. העתק אותו שוב מהאתר והדבק כאן."
        if kind == "credit":
            return True, "המפתח נכון, אבל אין קרדיט בחשבון. הוסף קרדיט באתר, בעמוד Billing, ונסה שוב."
        if kind in ("offline", "slow"):
            return False, "אין חיבור ל-Claude. בדוק את האינטרנט ונסה שוב."
    return True, None


class Api:
    """Each call comes on its own thread. pywebview publishes every public name here, so the rest is private."""

    def __init__(self, app):
        self._app, self._lock = app, threading.Lock()

    def ui_ready(self):
        ui.flush()
        return True

    def shape(self, mode, height=100):
        ui.shape(mode, height)

    def push_to_talk(self):
        self._app.call()

    def stop(self):
        self._app.stop()

    def send_text(self, text):
        self._app.typed(text)

    def get_settings(self):
        try:
            from sigi.brain import SPEND
            spent = round(SPEND.today(), 4)
        except Exception as e:
            log.warning(f"spend: {e}")
            spent = 0.0
        app = self._app
        return {**{k: v for k, v in CFG.items() if k != "anthropic_api_key"},
                "has_key": bool(CFG.get("anthropic_api_key")), "version": VERSION, "spent_today": spent,
                "voice_enrolled": voice_id.enrolled,
                "mic_ok": app.phase == "starting" or bool(app.ears and app.ears.mic_ok)}

    def save_settings(self, changes):
        with self._lock:
            try:
                return self._save(changes or {})
            except Exception:
                log.exception("settings")
                return {"ok": False, "error": "לא נשמר. נסה שוב."}

    def _save(self, changes):
        new = {}
        for k, v in changes.items():
            v = clean_value(k, v)
            if v is None or (k == "anthropic_api_key" and not v):
                return {"ok": False, "error": "זה לא נשמר. נסה שוב."}
            new[k] = v
        if new.get("only_my_voice") and not voice_id.enrolled:
            return {"ok": False, "error": "קודם אני צריך ללמוד את הקול שלך."}
        error = None
        if "anthropic_api_key" in new:
            good, error = check_key(new["anthropic_api_key"])
            if not good:
                return {"ok": False, "error": error}
        hotkey = self._app.hotkey
        if "hotkey" in new and hotkey and not hotkey.set(new["hotkey"]):
            hotkey.set(CFG.get("hotkey", ""))
            return {"ok": False, "error": "תוכנה אחרת משתמשת בקיצור הזה. סגור אותה ונסה שוב."}
        was = {k: CFG[k] for k in new}
        CFG.update(new)
        if not save_config():
            CFG.update(was)                       # the page goes back to it too
            if "hotkey" in new and hotkey:
                hotkey.set(was["hotkey"])
            return {"ok": False, "error": "לא הצלחתי לשמור. בדוק שיש מקום פנוי במחשב."}
        if new.get("speak") is False:
            self._app.speaker.stop()
        if "start_with_windows" in new:
            threading.Thread(target=system.set_start_with_windows, args=(new["start_with_windows"],), daemon=True).start()
        if "anthropic_api_key" in new:
            self._app._warm_at = -99.0
            self._app.warm()
        return {"ok": False, "error": error} if error else {"ok": True}      # no credit: saved, but he has to know

    def test_voice(self, voice):
        if voice not in core.VOICES:
            return {"ok": False}
        try:
            return {"ok": bool(self._app.speaker.preview(voice))}
        finally:
            if self._app.phase == "idle":         # the voice said "speaking", and no turn will end that
                ui.state("idle")

    def enroll_voice(self):
        if self._app.phase not in ("idle", "starting"):
            return {"ok": False, "error": "אני באמצע משהו. נסה עוד רגע."}
        try:
            return self._app.in_loop(self._app.learn_voice, 90)
        except Exception:
            log.exception("learning the voice")
            return {"ok": False, "error": "לא הצלחתי ללמוד את הקול שלך. נסה שוב."}

    def forget_voice(self):
        if not voice_id.forget():
            raise OSError("not deleted")
        CFG["only_my_voice"] = False
        save_config()
        return {"ok": True}

    def check_update(self):
        info = system.check_update()
        return {"ok": info["ok"], "available": info["available"], "latest": info["latest"], "error": info.get("error", "")}

    def update_now(self):
        return system.update_now()

    def open_link(self, url):
        if re.match(r"https://(console\.anthropic\.com|platform\.claude\.com|github\.com)(/|$)", str(url)):
            import webbrowser
            webbrowser.open(url)

    def quit(self):
        self._app.quit()


# ---------------------------------------------------------------- start
def run():
    if "--selftest" in sys.argv:
        code = selftest()
        os._exit(code)                            # helper threads must not keep the build server waiting
    try:
        if system.already_running():
            if not BACKGROUND_START:
                system.signal_first()
            return
        if OS == "Windows":
            import ctypes
            with contextlib.suppress(Exception):  # own icon and group on the taskbar
                ctypes.WinDLL("shell32").SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(core.APP_ID))
        app = Assistant()
        ui.create(Api(app))
        if os.environ.get("SIGI_DEMO") == "1":    # build server: only show the pictures
            from sigi import demo
            ui.start(demo.run)
            os._exit(0)
        system.start_tray(ui.settings, ui.write, app.quit)
        system.watch_signal(ui.settings)
        ui.start(app.start)
    except Exception as e:
        log.exception("fatal")
        if OS == "Windows" and os.environ.get("SIGI_DEMO") != "1":              # never disappear without a word
            import ctypes
            why = "חסר רכיב של Windows בשם WebView2 Runtime. מתקינים אותו מהאתר של Microsoft ומפעילים את סיגי שוב." \
                if "WebView2" in str(e) else "סיגי לא הצליח לעלות. כדאי להפעיל את המחשב מחדש ולנסות שוב."
            ctypes.WinDLL("user32").MessageBoxW(None, ctypes.c_wchar_p(why), ctypes.c_wchar_p("Sigi"), 0x50030)
        os._exit(1)
    app.quit()


def selftest():
    """Build server: can the packaged program load and use everything? One OK/FAIL line each; 0 = all good."""
    from pathlib import Path
    out = Path(os.environ.get("JARVIS_SELFTEST_OUT") or core.DATA_DIR / "selftest.txt")
    lines, now = [], ["start"]

    def write(result):
        out.write_text("\n".join([*lines, f"VERSION {VERSION}  FROZEN {core.FROZEN}  RESULT {result}"]), encoding="utf-8")

    def too_long():
        lines.append(f"FAIL {now[0]}: still running after 4 minutes")
        write("FAIL")
        os._exit(1)
    dog = threading.Timer(240, too_long)
    dog.daemon = True
    dog.start()

    def step(name, fn):
        now[0] = name
        try:
            note = fn()
            lines.append(f"OK   {name}" + (f" ({note})" if isinstance(note, str) and note else ""))
        except Exception as e:
            lines.append(f"FAIL {name}: {type(e).__name__}: {e}")

    def peaks():
        import wave
        import numpy as np
        from openwakeword.model import Model
        from sigi.ears import CHUNK
        m = Model(wakeword_models=[str(HERE / "assets" / "hey_sigi.onnx")], inference_framework="onnx")

        def peak(name):
            with wave.open(str(HERE / "assets" / name)) as w:
                x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            m.reset()
            return max(float(max(m.predict(x[i:i + CHUNK]).values())) for i in range(0, len(x) - CHUNK, CHUNK))
        yes, no = peak("test_call.wav"), peak("test_other.wav")
        assert yes >= 0.5 > no, (yes, no)
        return f"call {yes:.2f}, other speech {no:.2f}"

    def ears():
        e = Ears()
        try:
            assert e.ww and e.vad, "models missing"
            return "microphone found" if e.mic_ok else "no microphone here, fine"
        finally:
            e.close()

    def speaker_model():
        import numpy as np
        v = voice_id.embed(np.random.default_rng(1).normal(0, 3000, 32000).astype(np.int16))
        assert v is not None and v.shape == (256,) and abs(float(np.linalg.norm(v)) - 1) < 1e-3

    def config():
        real, was = core.CONFIG_FILE, dict(CFG)
        core.CONFIG_FILE = real.with_name("selftest.json")
        try:
            CFG.update(daily_cap=2.5, anthropic_api_key="test-key-123456")
            assert save_config(), "not saved"
            raw = core.CONFIG_FILE.read_text(encoding="utf-8")
            assert OS != "Windows" or "test-key-123456" not in raw, "the key is readable"
            core.load_config()
            assert CFG["daily_cap"] == 2.5 and CFG["anthropic_api_key"] == "test-key-123456", "came back different"
        finally:
            core.CONFIG_FILE.unlink(missing_ok=True)
            core.CONFIG_FILE = real
            CFG.update(was)
            core.load_config()

    def dpapi():
        locked = core.protect_secret("test-key-123")
        assert locked.startswith("dpapi:") and core.unprotect_secret(locked) == "test-key-123"

    def sound():
        os.environ["SDL_AUDIODRIVER"] = "dummy"
        import aiohttp, edge_tts, pygame                                         # noqa: E401, F401
        from sigi import voice
        pygame.mixer.init(*voice.FORMAT, voice.BUFFER, allowedchanges=0)
        assert pygame.mixer.Sound(buffer=bytes(4800)).get_length() > 0
        pygame.mixer.quit()

    def google():
        import speech_recognition as sr
        assert sr.AudioData(bytes(32000), 16000, 2).get_flac_data()

    def commands():
        for t in ("תפתח כרום", "תגביר", "היי סיגי, תפתח יוטיוב"):
            assert apps.instant(t), t
        for t in ("מה השעה", "תפתח כרום ותחפש טיסות לרומא"):
            assert not apps.instant(t), t

    def page():
        import webview                                                          # noqa: F401
        assert "window.hud" in (HERE / "sigi" / "hud.html").read_text(encoding="utf-8")
        if OS == "Windows":
            import webview.platforms.winforms                                   # noqa: F401

    def look():
        from sigi.screen import screen
        pic = screen.picture()
        assert pic["type"] == "image", pic["type"]
        x, y = screen.at((100, 80))
        screen.act("mouse_move", {"coordinate": [100, 80]})
        with screen.pc.physical():
            px, py = screen.pc.cursor()
        assert abs(px - x) <= 2 and abs(py - y) <= 2, (px, py, x, y)
        return f"picture {len(pic['source']['data']) * 3 // 4096} KB"

    def uia():
        import uiautomation
        from sigi.screen import uia_call
        assert uia_call(lambda: bool(uiautomation.GetRootControl())), "no desktop"

    def draw():
        from sigi import overlay as o
        return str(o.selftest())

    modules = "numpy sounddevice speech_recognition edge_tts pygame webview anthropic httpx onnxruntime openwakeword PIL pystray".split()
    for mod in modules + (["comtypes", "uiautomation"] if OS == "Windows" else []):
        step(f"import {mod}", lambda m=mod: __import__(m) and None)
    step("brain", lambda: __import__("sigi.brain", fromlist=["Brain"]).Brain() and None)
    step("icon", lambda: (HERE / "assets" / "jarvis.ico").read_bytes()[:4] and None)
    step("settings file", config)
    step("wake name", peaks)
    step("ears", ears)
    step("voice lock model", speaker_model)
    step("voice output", sound)
    step("speech recognition", google)
    step("instant commands", commands)
    step("window page", page)
    if OS == "Windows":
        step("key encryption", dpapi)
        step("see and point at the screen", look)
        step("UI automation", uia)
        step("drawing on the screen", draw)
    dog.cancel()
    good = not any(line.startswith("FAIL") for line in lines)
    write("PASS" if good else "FAIL")
    return 0 if good else 1
