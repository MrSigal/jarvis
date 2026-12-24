"""The page (sigi/hud.html) in a real browser with a fake pywebview. Skipped where Playwright has no browser."""
import base64
import io
import re
from pathlib import Path

import pytest

sync = pytest.importorskip("playwright.sync_api")
Image = pytest.importorskip("PIL.Image")
PAGE = Path(__file__).resolve().parents[1] / "sigi" / "hud.html"
API = """window.LOG=[];window.CFG=Object.assign({model:'claude-haiku-5-5',daily_cap:1,voice:'he-IL-AvriNeural',speak:true,wake_threshold:.6,
hotkey:'ctrl+alt+space',only_my_voice:false,start_with_windows:true,has_key:true,version:'11.0',spent_today:.37,voice_enrolled:false,mic_ok:true},%s);
window.start=()=>{window.pywebview={api:new Proxy({},{get:(t,k)=>k==='then'?undefined:async(...a)=>{LOG.push([k,...a]);
if(k==='get_settings')return{...CFG};if(k==='save_settings'){if(window.FAIL)return{ok:false,error:FAIL};Object.assign(CFG,a[0])}
if(k==='check_update')return{ok:true,latest:'11.2',available:true};return{ok:true}}})};dispatchEvent(new Event('pywebviewready'))};"""


@pytest.fixture(scope="module")
def browser():
    with sync.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no browser: {e}")
        yield b
        b.close()


@pytest.fixture
def make(browser):
    errors, contexts = [], []

    def go(cfg="{}", start=True, **kw):
        c = browser.new_context(viewport={"width": 720, "height": 260}, **kw)
        contexts.append(c)
        g = c.new_page()
        g.on("pageerror", lambda e: errors.append(str(e)))
        g.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        g.add_init_script(API % cfg)
        g.goto(PAGE.as_uri())
        if start:
            g.evaluate("start()")
            g.wait_for_timeout(60)
        return g
    yield go
    for c in contexts:
        c.close()
    assert errors == []


def words(g):
    return " ".join(g.evaluate("[...document.querySelectorAll('#words span')].filter(e=>e.id!='meter').map(e=>e.textContent)"))


def shapes(g):
    return g.evaluate("LOG.filter(x=>x[0]=='shape')")


def test_no_network_and_only_known_calls():
    src = PAGE.read_text(encoding="utf-8")
    page = re.sub(r"data:font/woff2;base64,[^)]+", "", src)
    assert not re.search(r"""(?:src|href)=["']?https?:|url\(\s*https?:|fetch\(|XMLHttp""", page)
    known = {"ui_ready", "shape", "push_to_talk", "stop", "send_text", "get_settings", "save_settings", "test_voice", "enroll_voice",
             "forget_voice", "check_update", "update_now", "open_link", "quit"}
    assert set(re.findall(r"\b(?:tell|call)\('(\w+)'", page)) == known


def test_api_late(make):
    g = make(start=False)
    g.evaluate("hud.setState('listening');hud.hearing('שלום');hud.level(.5);hud.behind(null,true);hud.setState('thinking')")
    g.wait_for_timeout(250)
    assert g.evaluate("LOG") == []
    g.evaluate("start()")
    g.wait_for_timeout(100)
    assert g.evaluate("LOG[0][0]") == "ui_ready" and shapes(g)[0][1] == "strip"


def test_live_words_stay_and_settle(make):
    g = make()
    g.evaluate("hud.setState('listening');hud.hearing('תפתח לי את')")
    assert g.evaluate("document.querySelectorAll('#words .draft').length") == 3
    g.evaluate("window.first=document.querySelector('#words span');hud.hearing('תפתח לי את Google Flights')")
    assert g.evaluate("first===document.querySelector('#words span') && !first.classList.contains('draft')")
    assert g.evaluate("document.querySelectorAll('#words .draft').length") == 2
    x = g.evaluate("first.getBoundingClientRect().right")
    g.evaluate("hud.hearing('תפתח לי את Google Maps עכשיו',true)")
    assert words(g) == "תפתח לי את Google Maps עכשיו"
    assert g.evaluate("document.querySelectorAll('#words .draft').length") == 0
    assert abs(x - g.evaluate("first.getBoundingClientRect().right")) < 60          # only the entrance moves it


def test_mixed_text_keeps_english_order(make):
    g = make()
    g.evaluate("hud.setState('speaking');hud.say('sigi','פותח את Google Flights עכשיו')")
    left = g.evaluate("[...document.querySelectorAll('#words span')].map(e=>e.getBoundingClientRect().left)")
    assert left[2] < left[3] < left[1] and left[4] < left[2]


def test_long_text_shows_the_newest(make):
    g = make(reduced_motion="reduce")
    g.evaluate("hud.setState('listening');hud.hearing('מילה ארוכה ועוד English word '.repeat(20))")
    g.wait_for_timeout(200)
    assert g.evaluate("view.offsetHeight") == 120
    assert g.evaluate("view.scrollTop+view.offsetHeight>=words.offsetHeight-1")
    assert shapes(g)[-1][2] <= 260


def test_grows_then_leaves(make):
    g = make()
    g.evaluate("hud.setState('listening')")
    g.wait_for_timeout(700)
    small = shapes(g)[-1][2]
    g.evaluate("hud.setState('speaking');hud.say('sigi','תשובה ארוכה '.repeat(9))")
    g.wait_for_timeout(700)
    assert shapes(g)[-1][2] > small
    g.evaluate("hud.setState('working');hud.action('פותח')")
    g.wait_for_timeout(900)
    assert shapes(g)[-1] == ["shape", "strip", small]
    g.evaluate("hud.setState('idle')")
    g.wait_for_timeout(1600)
    assert shapes(g)[-1][1] == "off" and words(g) == ""


def test_correction_while_working(make):
    g = make()
    g.evaluate("hud.setState('working');hud.action('פותח את Chrome');hud.hearing('לא, את Edge',true)")
    assert words(g) == "לא, את Edge"
    g.evaluate("hud.action('פותח את Edge')")
    assert words(g) == "פותח את Edge"
    g.click("#stop")
    assert ["stop"] in g.evaluate("LOG")


def test_typing(make):
    g = make()
    g.evaluate("hud.write()")
    g.wait_for_timeout(200)
    assert shapes(g)[-1][1] == "type"
    g.keyboard.type("פתח YouTube")
    g.keyboard.press("Enter")
    assert ["send_text", "פתח YouTube"] in g.evaluate("LOG") and words(g) == "פתח YouTube"
    g.evaluate("hud.write()")
    g.wait_for_timeout(150)
    g.keyboard.type("טיוטה")
    g.keyboard.press("Escape")
    g.wait_for_timeout(700)
    assert shapes(g)[-1][1] == "off"
    g.evaluate("hud.write()")
    assert g.input_value("#cmd") == "טיוטה"


def test_text_is_never_html(make):
    g = make()
    g.evaluate("hud.say('sigi','<img src=x onerror=alert(1)> <b>a</b>')")
    assert g.evaluate("words.querySelectorAll('img,b').length") == 0


def test_glass_pictures(make):
    g = make()
    buf = io.BytesIO()
    Image.new("RGB", (1080, 390), (200, 30, 30)).save(buf, "JPEG")
    g.evaluate("d=>hud.behind(d,false)", base64.b64encode(buf.getvalue()).decode())
    assert g.evaluate("document.querySelector('#behind').width") == 1080
    g.evaluate("hud.behind('broken',false)")
    g.evaluate("hud.behind(null,true)")
    assert g.evaluate("document.body.classList.contains('plain')")


def test_settings_save_at_once(make):
    g = make()
    g.evaluate("hud.settings()")
    g.wait_for_timeout(100)
    assert shapes(g)[-1][1] == "sheet"
    g.set_viewport_size({"width": 430, "height": 660})
    g.click("[data-v=claude-sonnet-5-6]")
    g.click("#moreCap")
    g.click("#hot")
    g.click("[data-sw=speak]")
    g.evaluate("(e=>{e.value='0.7';e.dispatchEvent(new Event('change'))})(document.querySelector('#wake'))")
    g.wait_for_timeout(50)
    saved = {k: v for x in g.evaluate("LOG.filter(x=>x[0]=='save_settings').map(x=>x[1])") for k, v in x.items()}
    assert saved == {"model": "claude-sonnet-5-6", "daily_cap": 2, "hotkey": "", "speak": False, "wake_threshold": 0.5}
    assert g.inner_text("[data-row=model] .told") == "נשמר"
    g.click("#update")
    g.wait_for_timeout(50)
    assert "11.2" in g.inner_text("#update")
    g.evaluate("window.FAIL='הדיסק מלא'")
    g.click("[data-v=he-IL-HilaNeural]")
    g.wait_for_timeout(50)
    assert g.inner_text("[data-row=voice] .err") == "הדיסק מלא"
    assert g.get_attribute("[data-v=he-IL-AvriNeural]", "aria-checked") == "true"     # back to what is really saved


def test_first_run_and_wrong_key(make):
    g = make("{has_key:false}")
    g.set_viewport_size({"width": 430, "height": 660})
    assert g.is_visible("#welcome") and shapes(g)[-1][1] == "sheet"
    g.fill("#firstKey", "hello")
    g.click("#start")
    assert "sk-ant-" in g.inner_text("#firstErr") and not g.evaluate("LOG.some(x=>x[0]=='save_settings')")
    g.evaluate("window.FAIL='Claude דחה את המפתח'")
    g.fill("#firstKey", "sk-ant-test-000000")
    g.click("#start")
    g.wait_for_timeout(50)
    assert g.inner_text("#firstErr") == "Claude דחה את המפתח"
    g.evaluate("window.FAIL=''")
    g.click("#start")
    g.wait_for_timeout(50)
    assert g.is_visible("#done")
    g.click("#done .btn")
    assert shapes(g)[-1][1] == "off"


def test_calm_motion(make):
    g = make(reduced_motion="reduce")
    g.evaluate("hud.setState('thinking')")
    g.wait_for_timeout(300)
    assert g.evaluate("frame") == 0 and g.evaluate("glass.style.width") == "620px"


def test_writing_a_correction_while_he_works(make):
    g = make()
    g.evaluate("hud.setState('working');hud.write()")
    g.wait_for_timeout(150)
    g.keyboard.type("לא, הטאב ")
    g.evaluate("hud.setState('working');hud.action('לוחץ')")
    g.keyboard.type("השני")
    g.keyboard.press("Enter")
    assert ["send_text", "לא, הטאב השני"] in g.evaluate("LOG")


def test_late_words_do_not_keep_the_box_open(make):
    g = make()
    g.evaluate("hud.setState('working');hud.setState('idle');hud.hearing('לא, השני',true)")
    g.wait_for_timeout(3300)
    assert shapes(g)[-1][1] == "off"
