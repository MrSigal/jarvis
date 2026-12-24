"""Stop and corrections through the real app, brain, screen, voice rules and page calls: fake Claude, ears and Windows."""
import threading
import time

import pytest

pytest.importorskip("numpy")
from sigi import app as A, brain as B, screen as S
from sigi.core import CFG, DEFAULTS
from sigi.ears import Ears
from test_screen import Box, Pc, Pen
from test_threads import Claude, Quiet, Room, Voice, aside, until

LONG = ("wait", 9.0)                              # the answer is still being written


class Hands(Claude):
    """Claude's screen actions carry the name of their toolset."""
    def __init__(self):
        super().__init__()
        self.requests = []

    def stream(self, **k):
        self.requests.append(k["messages"])
        k["messages"][-1] = last = dict(k["messages"][-1])      # after a stop his old and new words are one message: the new count
        said = [i for i, b in enumerate(last["content"]) if str(b.get("text")).startswith("[יום")]
        last["content"] = last["content"][said[-1]:] if said else last["content"]
        return super().stream(**k)

    @staticmethod
    def events(blocks, n):
        for ev in Claude.events(blocks, n):
            d = getattr(getattr(ev, "content_block", None), "d", {})
            if d.get("name") in ("wait", "type", "key", "left_click", "left_click_drag", "left_mouse_down", "hold_key"):
                d["toolset_name"] = "computer"
            yield ev


class He(Room):
    """He says `words` while Sigi works; `script` is what listen() hears."""
    def __init__(self):
        super().__init__()
        self.words, self.script = [], []

    def follow_work(self, done, on_text):
        while not done.is_set():
            self.read()
            if self.words and self.words[0][0]():
                on_text(self.words.pop(0)[1])

    def listen(self, timeout=6.0):
        if self.script:
            self.some(3)
            return self.script.pop(0)
        self.some(1000 if timeout > 5 else 100)


@pytest.fixture
def pc():
    return Pc()


@pytest.fixture
def app(monkeypatch, tmp_path, pc):
    page, pen = Quiet(), Pen()
    pen.clear = lambda: pen.calls.append("clear")
    pen.draw = lambda marks: pen.calls.append("draw")
    pen.cursor_hide = lambda: pen.calls.append("hide")
    monkeypatch.setattr(A, "ui", page)
    monkeypatch.setattr(A, "overlay", pen)
    monkeypatch.setattr(A.apps, "instant", lambda t: None)
    monkeypatch.setattr(A.Assistant, "guide", lambda *a: None)
    monkeypatch.setattr(S, "ui", Box())
    monkeypatch.setattr(S, "overlay", pen)
    monkeypatch.setattr(B, "screen", S.Screen(pc))
    monkeypatch.setattr(B, "overlay", pen)
    monkeypatch.setattr(B, "ui", page)
    monkeypatch.setattr(B, "apps", Quiet())
    monkeypatch.setattr(B.Spend, "FILE", tmp_path / "spend.json")
    monkeypatch.setattr(B, "SPEND", B.Spend())
    CFG.update(DEFAULTS, anthropic_api_key="sk-test", follow_up_seconds=1.0)
    a = A.Assistant()
    a.brain, a.speaker, a.claude, a.page, a.pen = B.Brain(), Voice(), Hands(), page, pen
    a.brain._client = lambda: a.claude
    a.use_ears(He())
    a.ears_, over = a.ears, threading.Event()

    def loop():
        a.thread = threading.current_thread()
        while not over.is_set():
            a.safe_turn()
    t = aside(loop)
    until(lambda: a.phase == "idle")
    yield a
    over.set()
    a.claude.plan = lambda t: [("x", "OK")]
    a.stop()
    a.typed("סוף")
    t.join(5)
    CFG.update(DEFAULTS)
    B.STOP.clear()
    assert not t.is_alive()


def resting(app):
    return app.phase == "idle" and not app.brain.busy and ("state", "idle") == [c for c in app.page.calls if c[0] == "state"][-1]


def clean(app, pc):
    down = set()
    for d in pc.did:
        if d[0] in ("left", "right", "key"):
            k = d[:2] if d[0] == "key" else d[0]
            (down.add if d[2 if d[0] == "key" else 1] else down.discard)(k)
    assert not down and not B.screen.held and app.brain.consent.pending is None and not app.brain.marks
    assert "draw" not in app.pen.calls or app.pen.calls[::-1].index("draw") > app.pen.calls[::-1].index("clear")


def works_again(app):
    app.claude.plan = lambda t: [("x", "הנה")]
    app.ears_.words, app.ears_.script = [], []
    app.speaker.length = 0.02
    app.typed("בקשה חדשה")
    assert until(lambda: app.speaker.heard[-1:] == ["הנה."] or app.speaker.heard[-1:] == ["הנה"])
    assert app.claude.asked[-1] == "בקשה חדשה"
    assert until(lambda: resting(app))


def acted(pc, what):
    return lambda: any(d[0] == what for d in pc.did)


STATES = {  # name: (Claude's plan, when to stop)
    "thinking": ([LONG], lambda app, pc: app.claude.asked),
    "drag": ([("left_click_drag", {"start_coordinate": [10, 10], "coordinate": [900, 500]}), LONG], lambda app, pc: any(d[:2] == ("left", True) for d in pc.did)),
    "button held": ([("left_mouse_down", {"coordinate": [50, 50]}), LONG], lambda app, pc: B.screen.held),
    "key held": ([("hold_key", {"text": "ctrl+a", "duration": 9}), LONG], lambda app, pc: B.screen.held),
    "typing": ([("type", {"text": "שלום " * 20}), ("key", {"text": "a", "repeat": 100})] * 9 + [LONG], lambda app, pc: acted(pc, "write")()),
    "waiting": ([("wait", {"duration": 9})], lambda app, pc: ("action", B.LABELS["wait"]) in app.page.calls),
    "drawing": ([("draw_on_screen", {"kind": "circle", "x": 50, "y": 50}), LONG], lambda app, pc: "draw" in app.pen.calls),
    "speaking": ([("x", "תשובה ארוכה")], lambda app, pc: app.speaker.heard),
    "question": ([("power", {"action": "shutdown"})], lambda app, pc: app.phase == "speaking"),
}


@pytest.mark.parametrize("how", ["voice", "hotkey", "button", "typed"])
@pytest.mark.parametrize("state", STATES)
def test_stop_in_every_state(app, pc, state, how):
    if how == "voice" and state in ("speaking", "question"):
        pytest.skip("while he talks only his name is listened for")
    plan, when = STATES[state]
    app.claude.plan, app.speaker.length = lambda t: plan, 9
    if how == "voice":
        app.ears_.words = [(lambda: when(app, pc), "עצור")]
    app.typed("תעשה משהו")
    assert until(lambda: not app.ears_.words if how == "voice" else when(app, pc))
    {"voice": lambda: None, "hotkey": app.call, "button": A.Api(app).stop, "typed": lambda: app.typed("עצור!")}[how]()
    t0 = time.monotonic()
    assert until(lambda: resting(app), 2) and time.monotonic() - t0 < 0.6
    n = len(pc.did)
    time.sleep(0.05)
    assert len(pc.did) == n                       # nothing more reaches his computer
    clean(app, pc)
    works_again(app)


@pytest.mark.parametrize("how", ["call", "stop"])
def test_stop_while_listening(app, pc, how):
    app.call()
    assert until(lambda: app.phase == "hearing")
    time.sleep(0.02)
    getattr(app, how)()
    assert until(lambda: resting(app), 0.5) and app.claude.asked == []
    works_again(app)


@pytest.mark.parametrize("words", ["לא, לא זה", "לא, הטאב השני"])
@pytest.mark.parametrize("state", ["thinking", "waiting", "button held"])
def test_correction_goes_on_from_there(app, pc, state, words):
    plan, when = STATES[state]
    app.claude.plan = lambda t: plan if app.claude.n < 2 else [("x", "OK")]
    app.ears_.words = [(lambda: when(app, pc), words)]
    t0 = time.monotonic()
    app.typed("תסגור את הטאב")
    assert until(lambda: len(app.claude.requests) == 2, 3) and time.monotonic() - t0 < 3
    first, second = app.claude.requests
    assert second[0]["content"][0] == first[0]["content"][0] and "[תוך כדי] " + words in str(second[-1])     # same task, not a new one
    assert until(lambda: resting(app))
    clean(app, pc)
    works_again(app)


def test_wait_a_moment_stops_and_then_listens(app, pc):
    app.claude.plan = lambda t: [LONG] if t == "תסגור" else [("x", "OK")]
    app.ears_.words, app.ears_.script = [(lambda: app.claude.asked, "רגע")], ["תסגור", "רק את השני"]
    app.call()
    assert until(lambda: app.claude.asked == ["תסגור", "רק את השני"], 2)
    assert "לעצור" in str(app.brain.history)


def test_correction_beats_the_question(app):
    real = app.brain.consent.ask_for
    app.brain.consent.ask_for = lambda *a: (app.brain.correct("לא, רק לנעול"), real(*a))[1]
    app.claude.plan = lambda t: [("power", {"action": "shutdown"})] if app.claude.n < 2 else [("x", "OK")]
    app.typed("תכבה")
    assert until(lambda: len(app.claude.requests) == 2 and resting(app), 2)
    assert app.brain.consent.pending is None and app.speaker.heard == []


def test_an_approved_shutdown_can_be_stopped(app):
    app.claude.plan = lambda t: [("power", {"action": "shutdown"})]
    app.typed("תכבה")
    assert until(lambda: app.brain.consent.pending and app.phase == "idle")
    app.typed("כן")
    assert until(lambda: ("power", "shutdown") in B.apps.calls)
    app.typed("עצור")
    assert until(lambda: ("power", "cancel") in B.apps.calls)


def test_quit_lets_go_and_returns_his_clipboard(app, pc, monkeypatch):
    left = threading.Event()
    monkeypatch.setattr(A.os, "_exit", lambda c: left.set())
    monkeypatch.setattr(S, "screen", B.screen)
    app.claude.plan = lambda t: [("type", {"text": "א" * 300}), ("left_mouse_down", {"coordinate": [9, 9]}), LONG]
    app.typed("תכתוב")
    assert until(lambda: ("button", "left") in B.screen._down)
    app.quit()
    assert left.is_set() and pc.clip[S.CF_TEXT] == b"his"
    clean(app, pc)


@pytest.mark.parametrize("text,yes", [
    ("סיגי, עצור!", True), ("זיגי עצור", True), ("עצור עצור", True), ("לא עצור", True), ("רגע, תעצור", True), ("עזוב", True),
    ("לא משנה", True), ("Stop", True), ("עצור את המוזיקה", False), ("לא, לא זה", False), ("סיגי", False), ("", False)])
def test_what_means_stop(text, yes):
    assert Ears.is_stop(text) is yes
