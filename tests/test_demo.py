"""The photo walk-through and the build files agree with each other and with the package."""
import re
from pathlib import Path
from unittest.mock import MagicMock

from sigi import demo

ROOT = Path(__file__).resolve().parent.parent


def test_every_state_is_shown_and_reported(monkeypatch, tmp_path):
    ui, overlay, seen = MagicMock(), MagicMock(), []
    monkeypatch.setattr(demo, "ui", ui)
    monkeypatch.setattr(demo, "overlay", overlay)
    monkeypatch.setenv("SIGI_DEMO_STATE", str(tmp_path / "s.txt"))
    monkeypatch.setattr(demo.time, "sleep", lambda s: s == 7 and seen.append((tmp_path / "s.txt").read_text()))
    demo.run(hold=7)
    assert seen == [name for name, _ in demo.STATES] and (tmp_path / "s.txt").read_text() == "done"
    ui.settings.assert_called_once()
    assert {m["kind"] for m in overlay.draw.call_args[0][0]} >= {"circle", "arrow", "note"}
    assert ui.state.call_args[0] == ("idle",)


def test_button_is_where_the_marks_go():
    desk = (ROOT / ".github/photo_desk.py").read_text(encoding="utf-8")
    assert tuple(map(float, re.search(r"BUTTON = \((.*?)\)", desk)[1].split(","))) == demo.TARGET


def test_bundled_files_exist():
    build = (ROOT / ".github/workflows/build.yml").read_text(encoding="utf-8")
    files = re.findall(r'--add-data "(.*?);', build)
    assert "sigi/hud.html" in files and "assets/overlay_font.ttf" in files
    assert [f for f in files if not (ROOT / f).is_file()] == []
