"""The tab icon (SVG) and the iPhone home-screen icon (PNG): before login and after, no CSP errors."""
import pytest

ICONS = {"icon": ("/static/favicon.svg", "image/svg+xml"),
         "apple-touch-icon": ("/static/apple-touch-icon.png", "image/png")}


def icon_links(page):
    return page.eval_on_selector_all(
        "head link[rel~=icon], head link[rel=apple-touch-icon]",
        "els => els.map(e => [e.rel, e.getAttribute('href')])")


@pytest.mark.parametrize("login", [False, True])
def test_icons_are_declared_and_load_without_csp_errors(live, make_page, login):
    page, w = make_page(login=login)
    if not login:
        page.goto(live.base + "/login")
        assert page.locator("#f-password").count() == 1
    links = dict(icon_links(page))
    assert links == {rel: href for rel, (href, _) in ICONS.items()}
    # the icons are fetched as a browser does it, here without a login in the login case
    ctx = page.context if login else page.context.browser.new_context()
    for href, ctype in ICONS.values():
        r = ctx.request.get(live.base + href)
        assert r.status == 200 and r.headers["content-type"].startswith(ctype), (href, r.status)
    # the page itself, loading the icon through the <link> (an <img> with the same CSP rule)
    ok = page.evaluate("""async () => Promise.all([...document.querySelectorAll('link[rel~=icon],link[rel=apple-touch-icon]')]
        .map(l => new Promise(res => { const i = new Image(); i.onload = () => res(true); i.onerror = () => res(false); i.src = l.href; })))""")
    assert ok == [True, True]
    w.assert_clean(page)
