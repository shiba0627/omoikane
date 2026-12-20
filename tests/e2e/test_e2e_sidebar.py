"""The sidebar: menu items stay on one line at 390, 768 and 1280 px; the list scrolls, the bottom links stay."""
import pytest

from test_e2e_search import seed, many

LONG = "とても長いタイトル" * 12

LINES = """(el) => {
  const r = document.createRange(); r.selectNodeContents(el);
  return new Set(Array.from(r.getClientRects()).filter(x => x.width > 0).map(x => Math.round(x.top))).size;
}"""


def open_menu(page, width):
    if width < 768:
        page.click("#menu-toggle")
    assert page.locator("#sidebar").is_visible()


def lines(page, selector):
    return page.locator(selector).evaluate_all(f"els => els.map({LINES})")


@pytest.mark.parametrize("width,height", [(390, 800), (768, 900), (1280, 800)])
def test_menu_items_fit_on_one_line(live, make_page, width, height):
    seed(live, many("一覧", 60) + [(LONG, "x", "markdown", "自炊", 500)])
    page, w = make_page(width=width, height=height)
    for path in ("/", "/pages/new", "/import", "/types", "/trash", "/data"):
        page.goto(live.base + path)
        open_menu(page, width)
        top = page.locator("#sidebar .side-top .side-link")
        bottom = page.locator("#sidebar .side-bottom .side-link")
        assert top.all_inner_texts() == ["新規", "取り込み"]
        assert bottom.all_inner_texts() == ["種類", "ゴミ箱", "データ", "ログアウト"]
        assert lines(page, "#sidebar .side-top .side-link, #sidebar .side-bottom .side-link") == [1] * 6, path
        # same width, side by side
        a, b = top.nth(0).bounding_box(), top.nth(1).bounding_box()
        assert abs(a["width"] - b["width"]) < 1 and abs(a["y"] - b["y"]) < 1 and a["x"] < b["x"]
        # the bottom items are stacked, in this order
        ys = [bottom.nth(i).bounding_box()["y"] for i in range(4)]
        assert ys == sorted(ys) and len(set(ys)) == 4
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    w.assert_clean(page)


@pytest.mark.parametrize("width,height", [(390, 800), (768, 900), (1280, 800)])
def test_long_title_is_cut_after_two_lines(live, make_page, width, height):
    seed(live, [(LONG, "x", "markdown", "自炊", 1)])
    page, _ = make_page(width=width, height=height)
    open_menu(page, width)
    a = page.locator("#list-area .page-list a").first
    assert a.inner_text().startswith("とても長い")  # the whole title is in the page; only the display is cut
    n = page.evaluate("""(el) => { const s = getComputedStyle(el);
        return Math.round(el.getBoundingClientRect().height - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom))
               / parseFloat(s.lineHeight); }""", a.element_handle())
    assert 1.9 <= n <= 2.1, n
    assert a.evaluate("el => el.scrollHeight > el.clientHeight")  # something was cut


def test_desktop_list_scrolls_and_bottom_links_stay(live, make_page):
    seed(live, many("一覧", 100))
    page, _ = make_page(width=1280, height=800)
    lst = page.locator("#list-area")
    assert lst.evaluate("el => el.scrollHeight > el.clientHeight + 100")
    box = page.locator("#sidebar .side-bottom").bounding_box()
    assert box["y"] + box["height"] <= 800  # the bottom links are on the screen without scrolling
    lst.evaluate("el => el.scrollTop = el.scrollHeight")
    assert page.locator("#sidebar .side-bottom .side-link").nth(2).is_visible()
    assert page.evaluate("window.scrollY") == 0  # the page itself did not move


def test_low_screen_keeps_list_and_bottom_usable(live, make_page):
    seed(live, many("一覧", 100))
    page, _ = make_page(width=1280, height=420)
    lst = page.locator("#list-area")
    assert lst.bounding_box()["height"] >= 100  # the list is not squeezed away
    page.locator("#sidebar .side-bottom .side-link").nth(2).scroll_into_view_if_needed()
    assert page.locator("#sidebar .side-bottom .side-link").nth(2).is_visible()
    page.locator("#list-area .page-list a").nth(1).click()  # and a list item can still be opened
    assert "/pages/" in page.url


def test_narrow_menu_list_scrolls_inside(live, make_page):
    seed(live, many("一覧", 100))
    page, _ = make_page(width=390, height=700)
    open_menu(page, 390)
    assert page.locator("#list-area").evaluate("el => el.scrollHeight > el.clientHeight + 100")
    page.locator("#sidebar .side-bottom .side-link").nth(2).scroll_into_view_if_needed()
    assert page.locator("#sidebar .side-bottom .side-link").nth(2).is_visible()


@pytest.mark.parametrize("path,selector,text", [
    ("/pages/new", "#sidebar .side-top [aria-current=page]", "新規"),
    ("/import", "#sidebar .side-top [aria-current=page]", "取り込み"),
    ("/trash", "#sidebar .side-bottom [aria-current=page]", "ゴミ箱"),
    ("/data", "#sidebar .side-bottom [aria-current=page]", "データ"),
])
def test_current_screen_is_marked_not_only_by_colour(live, make_page, path, selector, text):
    page, _ = make_page(width=1280, height=800)
    page.goto(live.base + path)
    cur = page.locator("#sidebar [aria-current=page]")
    assert cur.count() == 1 and cur.inner_text() == text
    assert page.locator(selector).count() == 1
    st = cur.evaluate("el => ({w: getComputedStyle(el).fontWeight, b: getComputedStyle(el).borderLeftWidth})")
    assert int(st["w"]) >= 700  # bold as well as a different look
    other = page.locator("#sidebar .side-link:not([aria-current])").first
    assert other.evaluate("el => getComputedStyle(el).fontWeight") != st["w"]


def test_current_page_in_the_list_is_marked_also_after_loading_more(live, make_page):
    ids = seed(live, many("一覧", 130))
    target = ids[0]  # the oldest: only on the second batch
    page, _ = make_page(width=1280, height=800)
    page.goto(live.base + f"/pages/{target}")
    assert page.locator("#list-area [aria-current=page]").count() == 0
    page.click("#list-area .more button")
    page.wait_for_selector("#list-area .page-list li:not(.more) >> nth=120")
    cur = page.locator("#list-area [aria-current=page]")
    assert cur.count() == 1 and cur.inner_text().startswith("一覧000")
    assert int(cur.evaluate("el => getComputedStyle(el).fontWeight")) >= 700
    page.goto(live.base + f"/pages/{ids[-1]}/edit")
    assert page.locator("#list-area [aria-current=page]").inner_text().startswith("一覧129")


def test_logout_is_still_a_post_form(live, make_page):
    page, _ = make_page(width=1280, height=800)
    f = page.locator("#sidebar form[action='/logout']")
    assert f.get_attribute("method") == "post"
    f.locator("button").click()
    page.wait_for_url("**/login*")


def test_the_open_page_is_scrolled_into_view_in_the_list(live, make_page):
    ids = seed(live, many("一覧", 60))
    page, _ = make_page(width=1280, height=800)
    page.goto(live.base + f"/pages/{ids[10]}")  # far down the list
    page.wait_for_load_state("load")
    cur = page.locator("#list-area [aria-current=page]")
    assert cur.inner_text().startswith("一覧010")
    box, area = cur.bounding_box(), page.locator("#list-area").bounding_box()
    assert area["y"] <= box["y"] and box["y"] + box["height"] <= area["y"] + area["height"]
