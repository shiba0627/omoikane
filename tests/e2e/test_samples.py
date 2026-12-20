"""The real HTML in samples/ (not in Git), in Chromium and WebKit. Skipped when it is absent.

Data goes to a temporary folder (the `live` fixture); samples/ is only read.
"""
import re
import time
from html.parser import HTMLParser
from pathlib import Path

import pytest
from playwright.sync_api import expect

SAMPLE = Path(__file__).parent.parent.parent / "samples" / "sample.html"
pytestmark = pytest.mark.skipif(not SAMPLE.exists(), reason="samples/sample.html がない")


def title_of(path: Path) -> str:
    """The <title> of the file, read here with the standard library (not with the app's importer)."""
    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.on, self.title = False, None

        def handle_starttag(self, tag, attrs):
            self.on = self.on or (tag == "title" and self.title is None)
            if self.on and tag == "title":
                self.title = ""

        def handle_endtag(self, tag):
            if tag == "title":
                self.on = False

        def handle_data(self, data):
            if self.on:
                self.title += data

    p = P()
    p.feed(path.read_text(encoding="utf-8"))
    return " ".join((p.title or "").split())


@pytest.fixture(scope="module", params=["chromium", "webkit"])
def browser_name(request):
    return request.param


@pytest.fixture(scope="module")
def browser(pw, browser_name):
    # Each test gets a fresh browser.new_context().
    b = getattr(pw, browser_name).launch()
    yield b
    b.close()


def frame_of(page):
    end = time.time() + 10
    while time.time() < end:
        for f in page.frames:
            if f != page.main_frame and re.split(r"[?#]", f.url)[0].endswith("/raw"):
                return f
        time.sleep(0.1)
    raise AssertionError("no isolated frame")


@pytest.mark.slow
def test_real_sample_works_and_makes_no_external_request(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/import")
    page.set_input_files("#f-files", str(SAMPLE))
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u)
    expected = title_of(SAMPLE)
    assert expected  # the sample has a title, so this compares something
    assert page.input_value("#f-title") == expected
    page.click("#import-form button.primary")
    page.wait_for_url(re.compile(r".*/pages/\d+$"))
    frame = frame_of(page)
    fl = page.frame_locator("iframe.html-frame")
    # table of contents: every link moves the page
    links = fl.locator(".topnav a[href^='#']")
    n = links.count()
    assert n >= 9
    last_y = -1
    for i in (3, n - 1):  # "国内製品" and the last one
        href = links.nth(i).get_attribute("href")
        links.nth(i).click()
        frame.wait_for_function("([h, ly]) => location.hash === h && window.scrollY > 0 && window.scrollY !== ly",
                                arg=[href, last_y])
        y = frame.evaluate("window.scrollY")
        assert frame.evaluate("location.hash") == href and y > 0 and y != last_y
        last_y = y
    # filter: domestic products = 4
    fl.locator("button[data-filter=jp]").click()
    expect(fl.locator("#filterNote")).to_contain_text("表示中：4件")
    shown = frame.evaluate("Array.from(document.querySelectorAll('#cmpTable tbody tr')).filter(r => r.style.display !== 'none').length")
    assert shown == 4
    fl.locator("button[data-filter=all]").click()
    expect(fl.locator("#filterNote")).to_contain_text("表示中：20件")
    # open / close
    summary = fl.locator("summary", has_text="確認できなかったこと")
    assert frame.evaluate("document.querySelector('details').open") is False
    summary.click()
    assert frame.evaluate("document.querySelector('details').open") is True
    summary.click()
    assert frame.evaluate("document.querySelector('details').open") is False
    # no external traffic, external links open in a new tab
    page.wait_for_timeout(2000)
    assert w.external == []
    assert frame.evaluate("Array.from(document.querySelectorAll('a[href^=http]')).filter(a => a.target !== '_blank' || !/noopener/.test(a.rel)).length") == 0
    served = page.request.get(page.url + "/raw").text()
    assert "fonts.googleapis.com" not in served and "preconnect" not in served
    w.assert_clean(page)
