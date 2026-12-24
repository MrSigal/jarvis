# -*- coding: utf-8 -*-
"""The brain against a fake Claude server: the real library, real streaming format, no network."""

import json
import threading
import time

import pytest

from sigi import brain as B

anthropic = pytest.importorskip("anthropic")
httpx = pytest.importorskip("httpx2")

PIC = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}


class FakeScreen:
    held = False

    def __init__(self):
        self.did, self.fail, self.slow = [], None, 0

    def picture(self, img=None):
        return dict(PIC)

    def settle(self):
        return None

    def at(self, c):
        return round(c[0] * 2) + 100, round(c[1] * 2)

    def target(self, x, y, w, h, snap=True):
        return (*self.at((x - w / 2, y - h / 2)), round(w * 2), round(h * 2))

    def release(self):
        self.held = False

    def act(self, name, a):
        self.did.append((name, a, time.perf_counter()))
        if self.slow and B.STOP.wait(self.slow):
            raise B.Stopped()
        if name == self.fail:
            raise RuntimeError("boom")
        return [{"type": "text", "text": "OK"}]


class Any:
    """Records every call."""
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*a, **k):
            self.calls.append((name, a))
            return {"ok": True}
        return call


def tool(name, a=None, on_screen=True, raw=None):
    return ("t", name, on_screen, raw if raw is not None else json.dumps(a or {}, ensure_ascii=False))


def say(t):
    return ("x", t)


def sse(blocks, n, reason=None, usage=None):
    ev = [("message_start", {"message": {"id": "m", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
           "content": [], "stop_reason": None, "stop_sequence": None,
           "usage": usage or {"input_tokens": 1000, "output_tokens": 1}}})]
    for i, x in enumerate(blocks):
        if x[0] == "t":
            c = {"type": "tool_use", "id": f"tu{n}_{i}", "name": x[1], "input": {}}
            if x[2]:
                c["toolset_name"] = "computer"
            d = {"type": "input_json_delta", "partial_json": x[3]}
        elif x[0] == "think":
            c = {"type": "thinking", "thinking": "", "signature": ""}
            d = {"type": "signature_delta", "signature": "sig"}
        else:
            c, d = {"type": "text", "text": ""}, {"type": "text_delta", "text": x[1]}
        ev += [("content_block_start", {"index": i, "content_block": c}), ("content_block_delta", {"index": i, "delta": d}),
               ("content_block_stop", {"index": i})]
    reason = reason or ("tool_use" if any(b[0] == "t" for b in blocks) else "end_turn")
    ev += [("message_delta", {"delta": {"stop_reason": reason, "stop_sequence": None}, "usage": {"output_tokens": 50}}),
           ("message_stop", {})]
    return [f"event: {k}\ndata: {json.dumps(dict(type=k, **v))}\n\n".encode() for k, v in ev]


class Server:
    """Each script entry: a list of blocks, an httpx.Response, an exception, or a function(request number) -> byte chunks."""
    def __init__(self, script):
        self.script, self.requests = list(script), []

    def __call__(self, request):
        body = json.loads(request.content)
        check(body)
        self.requests.append(body)
        x = self.script.pop(0)
        if isinstance(x, Exception):
            raise x
        if isinstance(x, httpx.Response):
            return x
        chunks = x(len(self.requests)) if callable(x) else sse(x, len(self.requests))

        class Body(httpx.SyncByteStream):
            def __iter__(self):
                yield from chunks
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())


def check(body):
    """The API's own rules, so a broken history fails here and not on his computer."""
    msgs = body["messages"]
    assert msgs[0]["role"] == "user" and msgs[-1]["role"] == "user"
    waiting = []
    for m in msgs:
        assert m["content"], "empty message"
        results = [b for b in m["content"] if b["type"] == "tool_result"]
        if m["role"] == "user":
            assert [b["tool_use_id"] for b in results] == [b["id"] for b in waiting]
            for r, u in zip(results, waiting):
                assert r.get("toolset_name") == u.get("toolset_name")
                if r.get("is_error") and isinstance(r["content"], list):
                    assert all(c["type"] == "text" for c in r["content"])
            assert m["content"][:len(results)] == results, "results come first"
            waiting = []
        else:
            assert not waiting and "thinking" not in m["content"][-1]["type"]
            waiting = [b for b in m["content"] if b["type"] == "tool_use"]
        assert all(b.get("text") for b in m["content"] if b["type"] == "text")
    assert not waiting
    assert json.dumps(body).count('"cache_control"') <= 4


def pictures(body):
    return json.dumps(body["messages"]).count('"type": "image"')


def error(status, kind, message="x"):
    return httpx.Response(status, json={"type": "error", "error": {"type": kind, "message": message}})


@pytest.fixture
def make(monkeypatch, tmp_path):
    monkeypatch.setattr(B.Spend, "FILE", tmp_path / "spend.json")
    monkeypatch.setattr(B, "SPEND", B.Spend())
    for k, v in {"anthropic_api_key": "sk-ant-test", "model": "claude-haiku-5-5", "daily_cap": 1.0}.items():
        monkeypatch.setitem(B.CFG, k, v)
    for name in ("apps", "overlay", "ui"):
        monkeypatch.setattr(B, name, Any())
    monkeypatch.setattr(B, "screen", FakeScreen())
    monkeypatch.setattr(B, "RETRY_WAIT", 0.01)
    B.STOP.clear()

    def build(*script):
        b, s = B.Brain(), Server(script)
        b.client = anthropic.Anthropic(api_key="x", max_retries=0,
                                       http_client=httpx.Client(transport=httpx.MockTransport(s)))
        return b, s
    yield build
    B.STOP.clear()


def test_does_a_batch_and_stays_silent(make):
    b, s = make([("think",), tool("left_click", {"coordinate": [7, 1]}), tool("type", {"text": "רומא"}), tool("key", {"text": "Return"})],
                [say("OK")])
    assert b.ask("תחפש טיסות לרומא") == "" and not b.error
    assert [d[0] for d in B.screen.did] == ["left_click", "type", "key"]
    first, second = s.requests
    assert [c["type"] for c in first["messages"][0]["content"]] == ["text", "image"]
    assert first["output_config"] == {"effort": "low"} and first["model"] == "claude-haiku-5-5"
    assert first["tools"] == second["tools"] and first["system"] == second["system"]
    last = second["messages"][-1]["content"][-1]
    assert last["cache_control"] and last["content"][-1]["type"] == "image"      # the fresh picture comes by itself
    assert second["messages"][1]["content"][0]["type"] == "thinking"
    assert B.SPEND.today() > 0


def test_actions_run_while_the_answer_is_still_being_written(make):
    sent = []

    def slowly(n):
        for c in sse([tool("left_click", {"coordinate": [1, 2]}), tool("key", {"text": "a"})], n):
            if b'"index": 1' in c and not sent:
                time.sleep(0.25)
                sent.append(time.perf_counter())
            yield c
    b, _ = make(slowly, [say("OK")])
    b.ask("תלחץ שם")
    assert B.screen.did[0][2] < sent[0]


def test_failure_skips_the_rest(make):
    b, s = make([tool("left_click", {"coordinate": [1, 2]}), tool("key", {"text": "a"}), tool("open_app", {"name": "x"}, False)],
                [say("לא הצלחתי.")])
    B.screen.fail = "left_click"
    assert b.ask("תלחץ") == "לא הצלחתי."
    assert len(B.screen.did) == 1 and not B.apps.calls
    r = [c for c in s.requests[1]["messages"][-1]["content"] if c["type"] == "tool_result"]
    assert all(c["is_error"] for c in r) and "earlier" in r[1]["content"]


def test_nothing_is_clicked_blindly_after_opening_a_program(make):
    b, _ = make([tool("open_app", {"name": "chrome"}, False), tool("type", {"text": "סוד"})], [say("OK")])
    b.ask("תפתח כרום ותכתוב")
    assert B.apps.calls == [("open_app", ("chrome",))] and not B.screen.did


@pytest.mark.parametrize("raw", ['{"text": "חצי', '{"text": ""}', '[]', '{}', '{"text": }'])
def test_broken_input_never_runs(make, raw):
    b, _ = make([tool("type", raw=raw)], [say("OK")], [say("OK")])
    b.ask("תכתוב משהו")
    assert not B.screen.did and not b.error


def test_shows_where_with_one_request_and_goes_on(make):
    draw = tool("draw_on_screen", {"kind": "circle", "x": 50, "y": "40", "w": 20, "h": 20, "text": "כאן"}, False)
    b, s = make([say("לחץ כאן, ותגיד הבא כשסיימת."), draw], [draw, say("עכשיו פה.")], [say("זהו, סיימנו.")])
    assert b.ask("איך משנים רקע?") == "לחץ כאן, ותגיד הבא כשסיימת."
    assert b.guiding and len(s.requests) == 1 and not B.screen.did
    marks = [c[1][0] for c in B.overlay.calls if c[0] == "draw"][0]
    assert marks == [{"kind": "circle", "x": 180, "y": 60, "w": 40, "h": 40, "text": "כאן"}]
    assert b.ask("הבא") == "עכשיו פה." and b.guiding
    assert b.ask("עשיתי") == "זהו, סיימנו." and not b.guiding


def test_draw_without_words_asks_for_them(make):
    b, s = make([tool("draw_on_screen", {"kind": "arrow", "x": 5, "y": 5}, False)], [say("הנה.")])
    assert b.ask("איפה זה?") == "הנה." and b.guiding and len(s.requests) == 2


def test_permission(make):
    cmd = tool("run_powershell", {"command": "Get-Date", "explain": "אבדוק את התאריך."}, False)
    b, s = make([cmd], [cmd], [say("היום חמישי.")])
    assert b.ask("תבדוק") == "אבדוק את התאריך. להמשיך?" and not B.apps.calls
    assert ("action", ("PowerShell: Get-Date",)) in B.ui.calls
    assert b.ask("לא יודע, כן אולי") == "אבדוק את התאריך. להמשיך?" and not B.apps.calls
    assert b.ask("כן, תמשיך") == "היום חמישי."
    assert B.apps.calls == [("run_powershell", ("Get-Date",))]


def test_power_needs_yes_and_no_second_request(make):
    b, s = make([tool("power", {"action": "shutdown"}, False)], [say("בסדר.")], [tool("power", {"action": "shutdown"}, False)])
    assert b.ask("תכבה") == "לכבות את המחשב?"
    b.ask("לא")
    assert b.ask("תכבה") == "לכבות את המחשב?" and not B.apps.calls
    assert b.ask("כן") == "" and B.apps.calls == [("power", ("shutdown",))] and len(s.requests) == 3


def later(sec, fn):
    threading.Timer(sec, fn).start()


@pytest.mark.parametrize("where", ["action", "stream", "tool"])
def test_stop_is_immediate_and_history_stays_valid(make, where, monkeypatch):
    def hang(n):
        c = sse([tool("key", {"text": "a"}), tool("key", {"text": "b"})], n)
        yield from c[:4]
        time.sleep(1)
        yield from c[4:]
    b, s = make({"stream": hang, "action": [tool("key", {"text": "a"}), tool("key", {"text": "b"})],
                 "tool": [tool("read_window", {}, False)]}[where], [say("כן.")])
    if where == "action":
        B.screen.slow = 2
    monkeypatch.setattr(B.eyes, "read_window_text", lambda: time.sleep(1), raising=False)
    at = []
    later(0.3, lambda: (at.append(time.perf_counter()), b.stop()))
    assert b.ask("תעשה") == "" and not b.error
    assert time.perf_counter() - at[0] < 0.05
    B.screen.slow = 0
    assert b.ask("אתה פה?") == "כן."                  # check() verifies what was sent
    assert "לעצור" in json.dumps(s.requests[1], ensure_ascii=False)


def test_correction_cancels_the_plan(make):
    b, s = make([tool("left_click", {"coordinate": [1, 1]}), tool("key", {"text": "b"})], [say("OK")])
    act = B.screen.act

    def corrected(name, a):
        assert b.correct("לא, בטאב השני")
        return act(name, a)
    B.screen.act = corrected
    b.ask("תלחץ")
    assert len(B.screen.did) == 1
    assert s.requests[1]["messages"][-1]["content"][-1]["text"] == "[תוך כדי] לא, בטאב השני"
    assert not b.correct("עוד משהו")                   # finished: this is a new request


def test_background_talk_leaves_no_trace(make):
    b, _ = make([say("שלום.")], [say("IGNORE")])
    b.ask("היי")
    before = json.dumps(b.history)
    assert b.ask("אמא מה יש לאכול") == "" and b.ignored and json.dumps(b.history) == before


def test_old_pictures_are_dropped_together_with_thinking(make):
    steps = [[("think",), tool("key", {"text": "a"})] for _ in range(25)]
    b, s = make(*steps, [say("OK")])
    b.ask("משימה ארוכה")
    counts = [pictures(r) for r in s.requests]
    drops = [i for i in range(1, len(counts)) if counts[i] < counts[i - 1]]
    assert max(counts) <= 12 and len(drops) == 2       # rarely, so the cache keeps working
    assert "thinking" not in json.dumps(s.requests[drops[0]]["messages"])
    for i in range(1, len(counts)):                    # otherwise only additions
        if i not in drops:
            a, z = (json.loads(json.dumps(r["messages"]).replace(', "cache_control": {"type": "ephemeral"}', "")) for r in s.requests[i - 1:i + 1])
            assert z[:len(a)] == a


@pytest.mark.parametrize("answer, spoken", [("OK", ""), ("OK.\n\nהשיר מתנגן.", "השיר מתנגן."), ("**OK**", ""), ("IGNORE - זה לא אליי", "")])
def test_code_words_are_never_read_aloud(make, answer, spoken):
    b, _ = make([say(answer)])
    assert b.ask("משהו") == spoken and b.ignored == answer.startswith("IGNORE")


def test_a_long_plan_still_reads_the_cache(make):
    b, s = make([tool("key", {"text": "a"})] * 15, [say("OK")])
    b.ask("משהו")
    before, after = (r["messages"] for r in s.requests)
    assert before[0]["content"][-1]["cache_control"] and after[0] == before[0] and after[-1]["content"][-1]["cache_control"]


def test_going_round_in_circles_is_pointed_out(make):
    click = [tool("left_click", {"coordinate": [5, 5]})]
    b, s = make(click, click, click, [say("הכפתור לא מגיב.")])
    assert b.ask("תלחץ") == "הכפתור לא מגיב."
    assert ["3 פעמים" in json.dumps(r, ensure_ascii=False) for r in s.requests] == [False, False, False, True]


def test_spaces_in_an_address(make):
    b, _ = make([tool("open_website", {"url": "https://www.youtube.com/results?search_query=עומר אדם"}, False)], [say("OK")])
    b.ask("תפתח שיר")
    assert B.apps.calls == [("open_website", ("https://www.youtube.com/results?search_query=עומר%20אדם",))]


def test_limits(make, monkeypatch):
    b, s = make(*[[tool("key", {"text": "a"})]] * 5)
    monkeypatch.setattr(B, "MAX_STEPS", 3)
    assert "הסתבך" in b.ask("לנצח") and len(s.requests) == 3
    B.SPEND.add("claude-sonnet-5-6", {"output_tokens": 100_000})
    assert "תקרת" in b.ask("עוד") and b.error == "cap" and len(s.requests) == 3


def test_cap_is_checked_between_steps(make):
    b, s = make(lambda n: sse([tool("key", {"text": "a"})], n, usage={"input_tokens": 90_000_000, "output_tokens": 1}))
    assert "תקרת" in b.ask("משהו") and len(s.requests) == 1


def test_idle_and_model_change_start_over(make, monkeypatch):
    b, s = make([say("א")], [say("ב")], [say("ג")], [say("ד")])
    b.ask("ראשון")
    b.ask("שני")
    b.used -= 301
    b.ask("שלישי")
    monkeypatch.setitem(B.CFG, "model", "claude-sonnet-5-6")
    b.ask("רביעי")
    assert [len(r["messages"]) for r in s.requests] == [1, 3, 1, 1]
    assert s.requests[3]["model"] == "claude-sonnet-5-6"


def test_talk_leaves_the_memory_by_itself(make, monkeypatch):
    monkeypatch.setattr(B, "IDLE", 0.3)
    b, s = make([tool("power", {"action": "shutdown"}, on_screen=False)])
    b.ask("תכבה את המחשב")
    B.screen.seen = "his screen"
    assert b.history and b.consent.pending
    time.sleep(0.6)
    assert not b.history and b.consent.pending is None and B.screen.seen is None


@pytest.mark.parametrize("answer, kind", [
    (error(401, "authentication_error"), "bad_key"),
    (error(400, "invalid_request_error", "Your credit balance is too low"), "credit"),
    (error(402, "billing_error"), "credit"),
    (httpx.ConnectError("no"), "offline"),
    (httpx.ReadTimeout("no"), "slow"),
    (error(529, "overloaded_error"), "busy"),
    (error(404, "not_found_error"), "error"),
])
def test_errors_in_hebrew(make, answer, kind):
    b, s = make(answer, answer)
    assert b.ask("משהו") == B.SAY[kind] and b.error == kind and b.history == []
    assert len(s.requests) == (2 if kind in ("offline", "slow", "busy") else 1)


def test_no_key_and_bad_key(make, monkeypatch):
    b, s = make()
    monkeypatch.setitem(B.CFG, "anthropic_api_key", "")
    assert b.ask("משהו") == B.SAY["no_key"]
    monkeypatch.setitem(B.CFG, "anthropic_api_key", "מפתח")
    assert b.ask("משהו") == B.SAY["bad_key"] and not s.requests


def test_one_retry_is_enough(make):
    b, _ = make(httpx.ConnectError("no"), [say("הנה.")])
    assert b.ask("משהו") == "הנה." and not b.error


def test_connection_lost_after_an_action(make):
    def cut(n):
        yield from sse([tool("key", {"text": "a"}), tool("key", {"text": "b"})], n)[:4]
        raise httpx.ReadError("gone")
    b, s = make(cut, [say("OK")], cut, httpx.ConnectError("no"), [say("כן.")])
    assert b.ask("משהו") == "" and len(B.screen.did) == 1      # it went on from there, without repeating
    assert b.ask("שוב").endswith("חלק כבר בוצע.") and b.error == "offline"
    assert b.ask("אתה פה?") == "כן."


def test_refused_thinking_is_repaired(make):
    b, s = make([("think",), say("א")], error(400, "invalid_request_error", "thinking block is bound to a different conversation"), [say("ב")])
    b.ask("ראשון")
    assert b.ask("שני") == "ב"
    assert len(s.requests[2]["messages"]) == 3 and "thinking" not in json.dumps(s.requests[2]["messages"])


def test_spend_file(make, tmp_path):
    B.SPEND.add("claude-haiku-5-5", {"input_tokens": 50_000, "cache_read_input_tokens": 40_000, "output_tokens": 1000})
    assert abs(B.SPEND.today() - (0.005 + 0.0004 + 0.0005)) < 1e-9
    assert set(json.loads((tmp_path / "spend.json").read_text())) == {"date", "usd"}
    assert abs(B.Spend().today() - B.SPEND.today()) < 1e-6
    (tmp_path / "spend.json").write_text('{"2026-12-24": 0.3}')      # the old program's file
    assert B.Spend().today() == 0


def test_every_token_is_counted_once_even_when_stopped(make):
    use = {"input_tokens": 100, "cache_creation_input_tokens": 4000, "cache_read_input_tokens": 9000, "output_tokens": 1}
    prompt = (100 * .1 + 4000 * .125 + 9000 * .01) / 1e6
    seen = []

    def hang(n):
        c = sse([say("x" * 3000), say("b")], n, usage=use)
        yield from c[:4]
        time.sleep(0.3)
        seen.append(B.Spend().today())                  # already on the disk while the answer is being written
        yield from c[4:]
    b, _ = make(lambda n: sse([say("כן.")], n, usage=use), hang)
    b.ask("משהו")
    assert abs(B.SPEND.today() - prompt - 50 * .5e-6) < 1e-12
    later(0.15, b.stop)
    assert b.ask("עוד") == ""
    time.sleep(0.5)
    assert seen[0] > 2 * prompt
    assert abs(B.SPEND.today() - 2 * prompt - (50 + 1000) * .5e-6) < 1e-8


def test_new_day_starts_from_zero(make, monkeypatch):
    B.SPEND.add("claude-sonnet-5-6", {"output_tokens": 200_000})
    assert B.SPEND.over() and B.Spend().over()          # also after a restart

    class Tomorrow(B.datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + B_DAY
    B_DAY = __import__("datetime").timedelta(days=1)
    monkeypatch.setattr(B, "datetime", Tomorrow)
    assert not B.SPEND.over() and B.SPEND.today() == 0
    B.SPEND.add("claude-haiku-5-5", {"output_tokens": 1000})
    assert abs(B.SPEND.today() - 0.0005) < 1e-12


def test_no_second_picture_after_a_screenshot(make):
    b, s = make([tool("left_click", {"coordinate": [1, 1]}), tool("screenshot")], [say("OK")])
    act = B.screen.act
    B.screen.act = lambda name, a: [dict(PIC)] if name == "screenshot" else act(name, a)
    b.ask("תלחץ")
    assert [pictures(r) for r in s.requests] == [1, 2]


def test_nothing_private_in_the_log(make, caplog):
    B.log.propagate = True
    b, _ = make([tool("type", {"text": "סודי"}), tool("open_app", {"name": "פרטי"}, False)], [say("OK")])
    with caplog.at_level("INFO"):
        b.ask("בקשה אישית")
    assert "action type" in caplog.text and not any(w in caplog.text for w in ("סודי", "פרטי", "אישית"))


def test_real_client_is_built_once_per_key(make, monkeypatch):
    b = B.Brain()
    one = b._client()
    assert b._client() is one and one.max_retries == 0
    monkeypatch.setitem(B.CFG, "anthropic_api_key", "sk-ant-other")
    assert b._client() is not one


def test_marks_add_up_leave_before_an_action_and_survive_other_talk(make):
    def draw(x, **k):
        return tool("draw_on_screen", {"kind": "circle", "x": x, "y": 40, "w": 20, "h": 20, **k}, False)
    b, _ = make([draw(50)], [draw(90, click_next=True), say("שני הכפתורים האלה.")], [say("IGNORE")],
                [draw(50), tool("left_click", {"coordinate": [5, 5]})], [say("OK")])
    b.ask("איפה הכפתורים?")
    marks = b.marks
    assert [m["x"] for m in marks] == [180, 260] and b.click_next and b.guiding
    assert ("make_way", (marks,)) in B.ui.calls
    b.ask("אמא, מה יש לאכול")
    assert b.ignored and b.guiding and b.click_next and b.marks == marks and b.marks is not marks
    assert B.overlay.calls[-2] == ("draw", (marks,))                            # (the last one hides the cursor)
    b.ask("תלחץ אתה")
    assert not b.marks and not b.click_next and not b.guiding


def test_locked_screen_is_told_to_claude(monkeypatch):
    class Locked:
        def picture(self, img=None):
            raise RuntimeError("locked")
    monkeypatch.setattr(B, "screen", Locked())
    B.STOP.clear()
    out = B.Brain()._picture()
    assert out[0]["type"] == "text" and "נעול" in out[0]["text"]
