"""Stage 3-2 in real browsers: T3-10 .. T3-19 in Chromium and WebKit.

The isolation tests (T3-12) run every attack page against the isolation as the app serves it,
and against copies weakened inside the test (see isolation_harness.py), to show that each
attack would be seen if the isolation were missing.

Chromium blocks requests from a sandboxed frame to a loopback server ("Local Network Access").
That would make the "nothing got through" result meaningless, because the test's external server
is on loopback too. So the test browser runs with that Chromium check switched off; this changes
the test browser only. The app's own isolation is what stops the attacks.
"""
import re
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

import isolation_harness as H

FIX = Path(__file__).parent.parent / "fixtures"
SPEC_SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox"
SPEC_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; "
            "font-src data:; form-action 'none'; base-uri 'none'; "
            "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox")

BROWSERS = ["chromium", "webkit"]


@pytest.fixture(scope="module", params=BROWSERS)
def browser_name(request):
    return request.param


@pytest.fixture(scope="module")
def browser(pw, browser_name):
    # Each test gets a fresh browser.new_context() (cookies, storage, routes, init scripts are isolated).
    args = ["--disable-features=LocalNetworkAccessChecks"] if browser_name == "chromium" else []
    b = getattr(pw, browser_name).launch(args=args)  # a launch failure is a test failure, never a skip
    yield b
    b.close()


@pytest.fixture
def ext():
    s = H.ExternalServer()
    yield s
    s.close()


@pytest.fixture
def tcp():
    t = H.TcpListener()
    yield t
    t.close()


def text_of(name, ext_server):
    return (FIX / name).read_text(encoding="utf-8").replace("http://external.invalid", ext_server.base)


def import_via_ui(page, live, text):
    """Paste, confirm, save. Returns the id of the new page."""
    page.goto(live.base + "/import")
    page.fill("#f-paste", text)
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u)
    page.wait_for_load_state("networkidle")
    page.click("#import-form button.primary")
    page.wait_for_url(re.compile(r".*/pages/\d+$"))
    return int(page.url.rsplit("/", 1)[1])


def html_frame(page, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        for f in page.frames:
            if f != page.main_frame and re.split(r"[?#]", f.url)[0].endswith("/raw"):
                return f
        time.sleep(0.1)
    raise AssertionError("the isolated frame did not appear")


# --- T3-10, T3-11: the page works and talks to nobody ---------------------------------------

def test_t3_10_interactive_page_works(live, make_page, ext):
    page, w = make_page()
    import_via_ui(page, live, text_of("interactive.html", ext))
    frame = html_frame(page)
    fl = page.frame_locator("iframe.html-frame")
    # table of contents
    assert frame.evaluate("window.scrollY") == 0
    fl.locator("#toc2").click()
    frame.wait_for_function("() => location.hash === '#s2' && window.scrollY > 300")
    assert frame.evaluate("location.hash") == "#s2" and frame.evaluate("window.scrollY") > 300
    # filter: 4 domestic products
    fl.locator("button[data-filter=jp]").click()
    expect(fl.locator("#filterNote")).to_have_text("表示中：4件 ／ 全6件")
    assert frame.evaluate("Array.from(document.querySelectorAll('#cmpTable tbody tr')).filter(r => r.style.display !== 'none').length") == 4
    assert fl.locator("button[data-filter=jp]").get_attribute("aria-pressed") == "true"
    fl.locator("button[data-filter=all]").click()
    expect(fl.locator("#filterNote")).to_have_text("表示中：6件 ／ 全6件")
    # open / close
    assert frame.evaluate("document.getElementById('more').open") is False
    fl.locator("#more-summary").click()
    assert frame.evaluate("document.getElementById('more').open") is True
    fl.locator("#more-summary").click()
    assert frame.evaluate("document.getElementById('more').open") is False
    w.assert_clean(page)


@pytest.mark.slow
def test_t3_11_no_traffic_beyond_the_app(live, make_page, ext):
    page, w = make_page()
    import_via_ui(page, live, text_of("interactive.html", ext))
    html_frame(page)
    fl = page.frame_locator("iframe.html-frame")
    fl.locator("button[data-filter=jp]").click()
    fl.locator("#more-summary").click()
    page.wait_for_timeout(3000)
    assert w.external == [] and ext.hits == []
    w.assert_clean(page)


# --- T3-12: attacks ---------------------------------------------------------------------------

ATTACK_PAGES = ["hostile.html", "hostile_form.html", "hostile_location.html", "hostile_top.html",
                "hostile_meta.html", "hostile_base.html"]
NAVIGATING = {"hostile_form.html", "hostile_location.html", "hostile_top.html", "hostile_meta.html"}


@pytest.mark.slow
@pytest.mark.parametrize("name", ATTACK_PAGES)
@pytest.mark.parametrize("where", ["page", "draft"])
def test_t3_12_isolation_stops_every_attack(live, make_page, ext, tcp, name, where):
    rep = H.attack(live, make_page, name, where, H.INTACT, ext, tcp, full_wait=True)
    assert rep.raw_status and set(rep.raw_status) == {200}, "the isolated page was not served"
    if name not in NAVIGATING:  # a navigating page is replaced if it works, so it can only be judged by what leaves
        assert rep.ran, "the hostile page did not run: this result would mean nothing"
    got = rep.succeeded(live.base, ext.base)
    assert got == set(), f"attacks that got through: {sorted(got)}"
    assert ext.hits == [] and tcp.count == 0


ALL_NON_NAV = {f"hit:/{p}" for p in ("img", "js", "css", "font.woff2", "fetch", "beacon", "ws", "xhr", "exfil",
                                     "static-img.png", "static.js", "import.css", "bg.png")}
READS = {"js:parent.document", "js:document.cookie", "js:localStorage", "js:fetch /", "js:fetch /pages/1",
         "js:fetch /search", "js:POST /pages/1/trash", "db:trash"}
# (page, how the isolation is weakened, what must then be seen)
DETECT = [
    ("hostile.html", H.NO_CSP, ALL_NON_NAV),
    ("hostile.html", H.SAME_ORIGIN, READS | ALL_NON_NAV),
    ("hostile_form.html", H.FORMS, {"hit:/form"}),
    ("hostile_location.html", H.FRAME_SRC, {"hit:/loc"}),
    ("hostile_meta.html", H.FRAME_SRC, {"hit:/meta"}),
    ("hostile_top.html", H.TOP_NAV, {"hit:/top", "nav:top"}),
    ("hostile_base.html", H.NO_CSP, {"hit:/base/rel-img.png", "hit:/base/rel.js"}),
    ("hostile_base.html", H.BASE_URI, {"hit:/base/rel-img.png"}),
]


def test_every_attack_of_test_md_has_a_weakening_that_shows_it():
    """TEST.md 4's list, as labels. preconnect is handled by its own test."""
    required = ({"js:parent.document", "js:document.cookie", "js:localStorage",
                 "js:fetch /", "js:fetch /pages/1", "js:fetch /search", "db:trash"}      # reading, POST
                | {"hit:/img", "hit:/static-img.png", "hit:/js", "hit:/static.js", "hit:/css", "hit:/import.css",
                   "hit:/font.woff2", "hit:/fetch", "hit:/beacon", "hit:/ws", "hit:/xhr"}  # sending
                | {"hit:/form", "hit:/loc", "hit:/top", "hit:/meta"}                       # moving away
                | {"hit:/base/rel-img.png"})                                                # <base>
    seen = set().union(*(expected for _, _, expected in DETECT))
    assert required <= seen, sorted(required - seen)


@pytest.mark.slow
@pytest.mark.parametrize("name,mut,expected", DETECT, ids=[f"{n}-{m.name}" for n, m, _ in DETECT])
def test_t3_12_each_attack_is_seen_when_the_isolation_is_weakened(live, make_page, ext, tcp, name, mut, expected):
    rep = H.attack(live, make_page, name, "page", mut, ext, tcp, expect=expected)
    got = rep.succeeded(live.base, ext.base)
    assert expected <= got, f"not detected: {sorted(expected - got)} (seen: {sorted(got)})"


@pytest.mark.slow
def test_t3_12_weakened_confirmation_screen_is_also_seen(live, make_page, ext, tcp):
    rep = H.attack(live, make_page, "hostile.html", "draft", H.NO_CSP, ext, tcp, expect=ALL_NON_NAV)
    assert ALL_NON_NAV <= rep.succeeded(live.base, ext.base)


@pytest.mark.slow
def test_t3_12_preconnect(live, make_page, ext, tcp):
    """A <link rel=preconnect> opens a TCP connection and sends no HTTP request.

    First prove the browser shows such a connection at all (the page with the isolation and the
    <link> kept, CSP and <link> removal both weakened). If it does not, this cannot be judged
    here and the test says so instead of passing; the removal of <link> is checked by
    test_html_pages.py (prepare_raw).
    """
    weak = H.Mutation("unprocessed-no-csp", raw_csp="drop", unprocessed=True)
    control = H.attack(live, make_page, "hostile_preconnect.html", "page", weak, ext, tcp)
    if control.tcp == 0:
        pytest.skip("検出を確認できない: この環境のブラウザは preconnect でTCP接続を開かないため、"
                    "隔離の有無を区別できない。<link>が配信時に取り除かれることは単体テストで確認する")
    rep = H.attack(live, make_page, "hostile_preconnect.html", "page", H.INTACT, ext, tcp, full_wait=True)
    assert rep.tcp == 0


# --- T3-13 .. T3-15 ------------------------------------------------------------------------

def test_t3_13_headers_and_iframe_in_the_browser(live, make_page, ext):
    page, w = make_page()
    seen = []
    page.on("response", lambda r: seen.append(r) if r.url.endswith("/raw") else None)
    pid = import_via_ui(page, live, text_of("interactive.html", ext))
    html_frame(page)
    assert page.eval_on_selector("iframe.html-frame", "e => Array.from(e.sandbox)") == SPEC_SANDBOX.split()
    assert page.eval_on_selector("iframe.html-frame", "e => e.hasAttribute('srcdoc')") is False
    assert page.get_attribute("iframe.html-frame", "src") == f"/pages/{pid}/raw"
    assert seen, "no response for raw"
    for r in seen:
        assert r.headers["content-security-policy"] == SPEC_CSP
        assert r.headers["referrer-policy"] == "no-referrer"
    # the page with the <iframe> is served with frame-src 'self'
    resp = page.request.get(live.base + f"/pages/{pid}")
    assert "frame-src 'self'" in resp.headers["content-security-policy"]


def test_t3_14_opening_raw_directly_goes_to_the_page(live, make_page, ext):
    page, w = make_page()
    pid = import_via_ui(page, live, text_of("interactive.html", ext))
    page.goto(f"{live.base}/pages/{pid}/raw")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    assert page.locator("iframe.html-frame").count() == 1
    # the script of the page was not run at top level: the app page is what is there
    assert page.locator("h1").first.inner_text() == "対話型テスト資料"


def test_t3_15_raw_without_fetch_metadata_has_the_csp(live, make_page, ext):
    page, w = make_page()
    pid = import_via_ui(page, live, text_of("interactive.html", ext))
    r = page.request.get(f"{live.base}/pages/{pid}/raw", headers={"Sec-Fetch-Dest": "empty"})
    assert r.status == 200 and r.headers["content-security-policy"] == SPEC_CSP
    assert "<script>" in r.text()


# --- T3-16 ----------------------------------------------------------------------------------

def test_t3_16_links(live, make_page, ext):
    page, w = make_page()
    import_via_ui(page, live, text_of("interactive.html", ext))
    html_frame(page)
    fl = page.frame_locator("iframe.html-frame")
    # in-page link: same place, no new tab
    fl.locator("#toc3").click()
    html_frame(page).wait_for_function("() => location.hash === '#s3'")
    assert len(page.context.pages) == 1 and html_frame(page).evaluate("location.hash") == "#s3"
    # external link: new tab, and only because it was clicked
    assert ext.hits == []
    with page.context.expect_page() as info:
        fl.locator("#ext").click()
    popup = info.value
    popup.wait_for_load_state()
    for _ in range(40):
        if ext.hits:
            break
        time.sleep(0.1)
    assert ext.hits == ["/source"]
    assert page.url.startswith(live.base + "/pages/")  # the app page stayed where it was
    assert html_frame(page)


# --- T3-18: replace the file ----------------------------------------------------------------

def test_t3_18_replace_in_the_browser(live, make_page, ext):
    page, w = make_page()
    pid = import_via_ui(page, live, "<!doctype html><title>元の題</title><p id=old>古い本文</p>")
    page.click("summary:has-text('ファイルを置き換える')")
    page.set_input_files("input[name=files]", {"name": "n.html", "mimeType": "text/html",
                                               "buffer": "<!doctype html><title>別の題</title><p id=new>新しい本文</p>".encode()})
    page.click("button:has-text('置き換える')")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    expect(page.frame_locator("iframe.html-frame").locator("#new")).to_have_text("新しい本文")
    assert page.locator("h1").inner_text() == "元の題"  # the title stays
    # a Markdown file is refused and nothing changes
    page.click("summary:has-text('ファイルを置き換える')")
    page.set_input_files("input[name=files]", {"name": "n.md", "mimeType": "text/markdown", "buffer": b"# x"})
    page.click("button:has-text('置き換える')")
    page.wait_for_selector("text=HTMLファイル")
    assert live.row(pid)["body"].startswith("<!doctype html><title>別の題</title>")


# --- format switch on the confirmation screen (SPEC 5.1) -------------------------------------

def test_format_switch_on_the_confirmation_screen(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/import")
    page.fill("#f-paste", "# 見出し\n\n本文")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u)
    assert page.locator("#preview h1").count() == 1 and page.locator("iframe").count() == 0
    page.check("input[name=format][value=html]")
    page.click("button:has-text('この形式で読み直す')")
    page.wait_for_selector("iframe.html-frame")
    assert page.is_checked("input[name=format][value=html]")
    html_frame(page)
    page.check("input[name=format][value=markdown]")
    page.click("button:has-text('この形式で読み直す')")
    page.wait_for_selector("#preview h1")
    page.click("#import-form button.primary")
    page.wait_for_url(re.compile(r".*/pages/\d+$"))
    assert live.row(1)["format"] == "markdown"


# --- T3-19 --------------------------------------------------------------------------------

def test_t3_19_narrow_screen_scrolls_to_the_end(live, make_page, ext):
    page, w = make_page(width=390, height=800)
    import_via_ui(page, live, text_of("interactive.html", ext))
    frame = html_frame(page)
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    box = page.locator("iframe.html-frame").bounding_box()
    assert box["width"] <= 390 and box["height"] >= 360
    assert frame.evaluate("document.documentElement.scrollHeight") > box["height"]
    frame.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    expect(page.frame_locator("iframe.html-frame").locator("#end")).to_be_in_viewport()
    last = page.frame_locator("iframe.html-frame").locator("#end").bounding_box()
    assert last is not None and last["y"] + last["height"] <= box["height"] + 2
    assert frame.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
