"""Stage 4: the search words in the URL must not be readable from an imported HTML page."""
from urllib.parse import quote

import pytest

from omoikane import pages

BROWSERS = ["chromium", "webkit"]
SECRET = "秘密の検索語"
HTML = ("<!doctype html><html><head><title>R</title></head><body><p id=r>?</p>"
        "<script>document.getElementById('r').textContent='[' + document.referrer + ']' + "
        "'[' + location.href + ']'</script></body></html>")


@pytest.fixture(scope="module", params=BROWSERS)
def browser_name(request):
    return request.param


@pytest.fixture(scope="module")
def browser(pw, browser_name):
    # Each test gets a fresh browser.new_context().
    b = getattr(pw, browser_name).launch()
    yield b
    b.close()


def seed_html(live):
    c = live.db()
    with c:
        cur = c.execute(
            "insert into pages(title,format,body,search_text,created_at,updated_at) values(?,?,?,?,?,?)",
            (SECRET + "の題", "html", HTML, pages.search_text_for(SECRET + "の題", HTML, "html"),
             "2026-01-01", "2026-01-01T00:00:00+00:00"))
    c.close()
    return cur.lastrowid


def test_html_page_cannot_read_search_words_from_the_referrer(live, make_page):
    pid = seed_html(live)
    page, w = make_page()
    page.goto(f"{live.base}/pages/{pid}?q={SECRET}&type=none")
    assert quote(SECRET) in page.url
    fl = page.frame_locator("iframe.html-frame")
    fl.locator("#r").wait_for()
    page.wait_for_function("document.querySelector('iframe').contentWindow !== null")
    text = fl.locator("#r").inner_text()
    assert text.startswith("[]["), text  # document.referrer is empty
    assert SECRET not in text and quote(SECRET) not in text and "q=" not in text
    assert page.locator("iframe.html-frame").get_attribute("referrerpolicy") == "no-referrer"
