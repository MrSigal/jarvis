# -*- coding: utf-8 -*-
"""Build server only (env SIGI_DEMO=1): walks the real window and overlay through every state, with no
microphone, key or network, so the workflow can photograph them. The current state's name is written to
the file in SIGI_DEMO_STATE (default: DATA_DIR/demo_state.txt)."""

import os
import time
from pathlib import Path

from sigi.core import DATA_DIR, log
from sigi.overlay import overlay
from sigi.ui import ui

HOLD = 6.0                                  # seconds each state stays up
TARGET = (0.60, 0.56, 0.17, 0.075)          # the button drawn by .github/photo_desk.py (parts of the screen)
WORDS = "תראה לי איפה מזמינים את הטיסה לרומא".split()


def _screen_size():
    try:
        u = ui.u32()
        return int(u.GetSystemMetrics(0)) or 1024, int(u.GetSystemMetrics(1)) or 768
    except Exception:
        return 1024, 768


def _close_sheet():
    ui.window.evaluate_js("document.querySelector('[data-close]').click()")
    time.sleep(0.6)


def _welcome():
    """Without a key the page opens this by itself."""


def _settings():
    _close_sheet()                          # the welcome was seen, so now the full settings open
    ui.settings()


def _listening():
    _close_sheet()
    ui.state("listening")
    for n in range(1, len(WORDS) + 1):
        ui.hearing(" ".join(WORDS[:n]))
        for level in (0.3, 0.8, 0.5):
            ui.level(level)
            time.sleep(0.08)


def _working():
    ui.say("user", " ".join(WORDS))
    ui.state("working")
    ui.action("מחפש את הכפתור")


def _speaking():
    ui.state("speaking")
    ui.say("sigi", "הנה, הכפתור הכחול מימין. ללחוץ עליו?")


def _marks():
    w, h = _screen_size()
    x, y, bw, bh = int(w * TARGET[0]), int(h * TARGET[1]), int(w * TARGET[2]), int(h * TARGET[3])
    overlay.draw([
        {"kind": "circle", "x": x, "y": y, "w": bw, "h": bh, "text": ""},
        {"kind": "arrow", "x": x - 12, "y": y + bh // 2, "w": 0, "h": 0, "text": ""},
        {"kind": "underline", "x": int(w * .42), "y": int(h * .305), "w": int(w * .16), "h": int(h * .04), "text": ""},
        {"kind": "note", "x": x + bw // 2, "y": y + bh + 50, "w": 0, "h": 0, "text": "כאן מזמינים"},
    ])
    overlay.cursor_to(x + bw // 2, y + bh // 2)


def _rest():
    overlay.clear()
    overlay.cursor_hide()
    ui.state("idle")


STATES = (("welcome", _welcome), ("settings", _settings), ("listening", _listening), ("working", _working),
          ("speaking", _speaking), ("marks", _marks), ("rest", _rest))


def run(hold=HOLD):
    """Started by app.run next to the window. One pass through all states; blocking. A state that fails is logged and named 'error'."""
    out = Path(os.environ.get("SIGI_DEMO_STATE") or DATA_DIR / "demo_state.txt")
    ui.ready.wait(60)
    time.sleep(2.0 if hold else 0)
    for name, show in STATES:
        try:
            show()
        except Exception:
            log.exception("demo state %s", name)
            name += " error"
        log.info("demo: %s", name)
        out.write_text(name, encoding="ascii")
        time.sleep(hold)
    out.write_text("done", encoding="ascii")
