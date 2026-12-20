"""Stage 4 in Chromium: IME, stale answers, conditions kept, clearing, narrow screen."""
import re

from conftest import ui_login

from playwright.sync_api import expect

from urllib.parse import quote

from omoikane import pages
from pagehelp import link_kind

SECRET = "秘密の検索語"
LEAKY = ("<!doctype html><html><body><p id=r>?</p><script>document.getElementById('r').textContent="
         "'[' + document.referrer + ']'</script></body></html>")


def seed(live, items):
    """items: (title, body, format, type, minute)"""
    c = live.db()
    ids = []
    with c:
        for title, body, fmt, type_, n in items:
            text = pages.search_text_for(title, body, fmt)
            cur = c.execute(
                "insert into pages(title,format,body,search_text,created_at,updated_at) values(?,?,?,?,?,?)",
                (title, fmt, body, text, "2026-01-01", f"2026-01-01T{n // 60:02d}:{n % 60:02d}:00+00:00"))
            link_kind(c, cur.lastrowid, type_)
            ids.append(cur.lastrowid)
    c.close()
    return ids


def many(prefix, n, type_="自炊", fmt="markdown", body="x", start=0):
    return [(f"{prefix}{i:03d}", body, fmt, type_, start + i) for i in range(n)]


def KIND(name):
    return f"#kind-filter label:has-text('{name}') input"


def titles_in_list(page):
    return [t.strip() for t in page.locator("#list-area .page-list li:not(.more) a").all_inner_texts()]


def search_requests(page):
    reqs = []
    page.on("request", lambda r: reqs.append(r.url) if "/search" in r.url else None)
    return reqs


def test_ime_composition_does_not_search_until_confirmed(live, make_page):
    seed(live, [("味噌汁", "x", "markdown", "自炊", 1), ("カレー", "x", "markdown", "自炊", 2),
                ("味噌の歴史", "x", "markdown", "学習", 3)])
    page, w = make_page()
    page.goto(live.base + "/")
    reqs = search_requests(page)
    cdp = page.context.new_cdp_session(page)
    page.focus("#search-q")
    cdp.send("Input.imeSetComposition", {"text": "み", "selectionStart": 1, "selectionEnd": 1})
    cdp.send("Input.imeSetComposition", {"text": "みそ", "selectionStart": 2, "selectionEnd": 2})
    page.wait_for_timeout(800)  # longer than the debounce
    assert reqs == [], reqs
    assert len(titles_in_list(page)) == 3
    # Enter during composition must not submit either
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    assert reqs == [] and page.url == live.base + "/"
    cdp.send("Input.insertText", {"text": "味噌"})  # commit
    expect(page.locator("#list-area .page-list li a")).to_have_count(2)
    page.wait_for_timeout(500)
    assert len(reqs) == 1 and "q=%E5%91%B3%E5%99%8C" in reqs[0], reqs
    assert page.input_value("#search-q") == "味噌"
    w.assert_clean(page)


def test_late_answer_of_load_more_does_not_overwrite_a_newer_search(live, make_page):
    seed(live, many("鍋", 150) + [("味噌", "x", "markdown", "学習", 999)])
    page, w = make_page()
    page.goto(live.base + "/")
    held = []

    def handler(route):
        if "after_updated" in route.request.url and not held:
            held.append(route)  # keep it until told
        else:
            route.continue_()

    page.route("**/search?**", handler)
    with page.expect_request(lambda r: "after_updated" in r.url):
        page.click("text=続きを読み込む")
    for _ in range(500):
        if held:
            break
        page.wait_for_timeout(10)
    assert held
    page.fill("#search-q", "味噌")
    expect(page.locator("#list-area .page-list li a")).to_have_count(1)
    held[0].continue_()  # the old answer arrives late
    page.wait_for_timeout(700)
    assert titles_in_list(page) == ["味噌"]
    assert page.locator("#list-area .more").count() == 0
    w.assert_clean(page)


def test_query_and_type_combine_and_survive_load_more(live, make_page):
    seed(live, many("鍋", 130, "自炊") + many("鍋", 20, "学習", start=500) + [("別", "x", "markdown", "自炊", 900)])
    page, w = make_page()
    page.goto(live.base + "/")
    page.fill("#search-q", "鍋")
    expect(page.locator("#list-area .page-list li:not(.more)")).to_have_count(100)
    page.check(KIND("自炊"))
    expect(page.locator("#list-area .page-list li:not(.more) .small").first).to_have_text("自炊")
    expect(page.locator("#list-area .more")).to_have_count(1)
    page.click("text=続きを読み込む")
    expect(page.locator("#list-area .page-list li:not(.more)")).to_have_count(130)
    assert set(page.locator("#list-area .page-list li:not(.more) .small").all_inner_texts()) == {"自炊"}
    assert len(set(titles_in_list(page))) == 130
    # a type change while a search word is set keeps the word
    page.uncheck(KIND("自炊"))
    page.check(KIND("学習"))
    expect(page.locator("#list-area .page-list li:not(.more)")).to_have_count(20)
    assert page.input_value("#search-q") == "鍋"
    w.assert_clean(page)


def test_conditions_stay_after_opening_a_result(live, make_page):
    ids = seed(live, [("味噌A", "a", "markdown", "自炊", 1), ("味噌B", "b", "markdown", "自炊", 2),
                      ("味噌C", "c", "markdown", "自炊", 3), ("他", "d", "markdown", "学習", 4)])
    page, w = make_page()
    page.goto(live.base + "/")
    page.fill("#search-q", "味噌")
    page.check(KIND("自炊"))
    expect(page.locator("#list-area .page-list li a")).to_have_count(3)
    page.click("#list-area >> text=味噌B")
    page.wait_for_url(re.compile(r"/pages/\d+\?"))
    assert page.input_value("#search-q") == "味噌" and page.is_checked(KIND("自炊"))
    assert titles_in_list(page) == ["味噌C", "味噌B", "味噌A"]
    page.click("#list-area >> text=味噌A")
    page.wait_for_url(re.compile(r"/pages/\d+\?"))
    assert "味噌A" in page.inner_text("main h1") and titles_in_list(page) == ["味噌C", "味噌B", "味噌A"]
    w.assert_clean(page)


def test_clear_restores_the_list_without_leaving_the_page(live, make_page):
    ids = seed(live, [("あ", "x", "markdown", "自炊", 1), ("い", "x", "markdown", "学習", 2)])
    page, w = make_page()
    page.goto(f"{live.base}/pages/{ids[0]}?q=存在しない語&type=4")
    expect(page.locator("#list-area")).to_contain_text("条件に合うページはありません")
    url = page.url
    page.click("#clear-search")
    expect(page.locator("#list-area .page-list li a")).to_have_count(2)
    assert page.url == url and page.input_value("#search-q") == "" and page.locator("#kind-filter input:checked").count() == 0
    assert "あ" in page.inner_text("main h1")
    # on an edit screen with unsaved text: nothing leaves, no warning
    page.goto(f"{live.base}/pages/{ids[0]}/edit")
    page.fill("#f-body", "書きかけ")
    page.fill("#search-q", "ない語ない")
    expect(page.locator("#clear-search")).to_be_visible()
    page.click("#clear-search")
    expect(page.locator("#list-area .page-list li a")).to_have_count(2)
    assert page.url.endswith("/edit") and page.input_value("#f-body") == "書きかけ"
    assert w.dialogs == []
    w.assert_clean(page)


def test_clear_is_a_plain_link_without_javascript(live, browser):
    seed(live, [("あ", "x", "markdown", "自炊", 1)])
    ctx = browser.new_context(java_script_enabled=False)
    page = ctx.new_page()
    ui_login(page, live)  # the login form is a plain form: it works without scripts as well
    page.goto(live.base + "/search?q=ない語")
    assert "条件に合うページはありません" in page.inner_text("#list-area")
    page.click("#clear-search")
    page.wait_for_url(live.base + "/")
    assert "あ" in page.inner_text("#list-area")
    # the form works without scripts too
    page.fill("#search-q", "あ")
    page.click("#search-form button")
    page.wait_for_url(re.compile(r"/search\?q="))
    assert "あ" in page.inner_text("#list-area")
    ctx.close()


def test_narrow_screen_search_and_open(live, make_page):
    seed(live, [("味噌汁", "本文", "markdown", "自炊", 1), ("味噌の歴史", "本文", "html", "学習", 2),
                ("カレー", "x", "markdown", "自炊", 3)])
    page, w = make_page(width=390, height=800)
    page.goto(live.base + "/")
    page.click("#menu-toggle")
    box = page.locator("#search-q").bounding_box()
    assert box["height"] >= 40 and box["x"] >= 0 and box["x"] + box["width"] <= 390
    for sel in ("#kind-filter label >> nth=0", "#search-form button"):
        b = page.locator(sel).bounding_box()
        assert b["height"] >= 40 and b["x"] + b["width"] <= 390, sel
    assert int(page.evaluate("parseFloat(getComputedStyle(document.getElementById('search-q')).fontSize)")) >= 16
    page.fill("#search-q", "味噌")
    expect(page.locator("#list-area .page-list li a")).to_have_count(2)
    link = page.locator("#list-area >> text=味噌汁")
    b = link.bounding_box()
    assert b["height"] >= 40
    link.click()
    page.wait_for_url(re.compile(r"/pages/\d+\?"))
    assert not page.locator("#sidebar").is_visible()
    assert "味噌汁" in page.inner_text("main h1")
    page.click("#menu-toggle")
    assert page.input_value("#search-q") == "味噌" and titles_in_list(page) == ["味噌の歴史", "味噌汁"]
    page.click("#list-area >> text=味噌の歴史")
    page.wait_for_url(re.compile(r"/pages/\d+\?"))
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    w.assert_clean(page)


def test_narrow_no_results_and_full_search_page(live, make_page):
    seed(live, [("あ", "x", "markdown", "自炊", 1)])
    page, w = make_page(width=390, height=800)
    page.goto(live.base + "/search?q=ない語")
    assert page.locator("#sidebar").is_visible()  # opened on the search screen
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    page.click("#clear-search")
    expect(page.locator("#list-area .page-list li a")).to_have_count(1)
    w.assert_clean(page)


def test_search_failure_is_reported_in_words(live, make_page):
    seed(live, [("あ", "x", "markdown", "自炊", 1)])
    page, w = make_page()
    page.goto(live.base + "/")
    page.route("**/search?**", lambda r: r.fulfill(status=500, body="x"))
    page.fill("#search-q", "あ")
    expect(page.locator("#search-status")).to_contain_text("検索できませんでした")
    w.console.clear()  # the browser logs the 500 itself


def test_the_check_would_notice_a_leak(live, make_page):
    """Control (Chromium): without the attribute the page sees the words, so the referrer test can fail."""
    pid = seed(live, [(SECRET + 'の題', LEAKY, 'html', '未分類', 1)])[0]
    page, w = make_page()
    page.goto(f"{live.base}/pages/{pid}?q={quote(SECRET)}")
    page.evaluate("""() => { const f = document.querySelector('iframe.html-frame');
        f.removeAttribute('referrerpolicy'); f.src = f.src + '?x=1'; }""")
    fl = page.frame_locator("iframe.html-frame")
    page.wait_for_function("document.querySelector('iframe').getAttribute('src').includes('x=1')")
    expect(fl.locator("#r")).to_contain_text(quote(SECRET))


def test_several_kinds_and_uncategorized_in_the_sidebar(live, make_page):
    seed(live, [("自炊の本", "x", "markdown", "自炊", 1), ("学習の本", "x", "markdown", "学習", 2),
                ("研究の本", "x", "html", "リサーチ", 3), ("なし", "x", "markdown", "未分類", 4)])
    page, w = make_page(width=390, height=800)
    page.goto(live.base + "/")
    page.click("#menu-toggle")
    assert "ゴミ箱のページを除いた数です" in page.inner_text("#kind-filter")
    assert "自炊（1）" in page.inner_text(KIND("自炊") + " >> xpath=..")
    for sel in (KIND("自炊") + " >> xpath=..", KIND("未分類") + " >> xpath=.."):
        assert page.locator(sel).bounding_box()["height"] >= 40
    page.check(KIND("自炊"))
    expect(page.locator("#list-area .page-list li a")).to_have_count(1)
    page.check(KIND("学習"))
    expect(page.locator("#list-area .page-list li a")).to_have_count(2)
    page.check(KIND("未分類"))
    expect(page.locator("#list-area .page-list li a")).to_have_count(3)
    page.fill("#search-q", "の本")
    expect(page.locator("#list-area .page-list li a")).to_have_count(2)
    w.assert_clean(page)
