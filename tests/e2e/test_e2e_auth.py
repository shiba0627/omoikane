"""Stage 5 in real browsers: the login expires while a screen is open (Chromium and WebKit).

What must hold: the text that was typed is not lost, the login screen never ends up inside the
search list, the preview or a frame, and a form is sent once, with the button that was pressed.
"""
import re
from urllib.parse import quote, urlencode

import pytest
from playwright.sync_api import expect

import authhelp
import isolation_harness as H
from conftest import ui_login
from omoikane import auth, db, pages


@pytest.fixture(scope="module", params=["chromium", "webkit"])
def browser_name(request):
    return request.param


@pytest.fixture(scope="module")
def browser(pw, browser_name):
    # Each test gets a fresh browser.new_context() (cookies, storage, routes, init scripts are isolated).
    b = getattr(pw, browser_name).launch()  # a launch failure is a failure, never a skip
    yield b
    b.close()


def conn_of(live):
    return db.connect(live.data_dir / "notes.db")


def make_md(live, title="下書き", body="最初の本文"):
    conn = conn_of(live)
    try:
        return pages.create(conn, title=title, body=body, author=None, type_="未分類")
    finally:
        conn.close()


def end_all_sessions(live):
    """The login ends for every device (what a password change or a logout elsewhere does)."""
    conn = conn_of(live)
    try:
        with conn:
            conn.execute("DELETE FROM sessions")
    finally:
        conn.close()


def login_in_another_tab(page, live):
    other = page.context.new_page()
    ui_login(other, live)
    other.close()


def banner_visible(page):
    page.wait_for_selector("#session-banner", state="visible", timeout=10000)


# --- login basics -----------------------------------------------------------------------------------

def test_login_logout_and_wrong_password(live, make_page):
    page, w = make_page(login=False)
    page.goto(live.base + "/")
    assert page.url.startswith(live.base + "/login?next=")
    page.fill("#f-password", "wrong-password-xx")
    with page.expect_navigation():
        page.click("button.primary")
    assert "パスワードが違います" in page.inner_text("main")
    page.fill("#f-password", authhelp.TEST_PASSWORD)
    with page.expect_navigation():
        page.click("button.primary")
    assert page.url == live.base + "/"
    with page.expect_navigation():
        page.click("text=ログアウト")
    page.goto(live.base + "/")
    assert page.url.startswith(live.base + "/login")
    assert w.csp(page) == [] and w.errors == [] and w.external == []  # (the 401 itself is logged by the browser)


def test_search_asked_while_logged_out_comes_back_after_login(live, make_page):
    query = "味噌 \\ // % ' \" #"
    page, w = make_page(login=False)
    page.goto(live.base + "/search?" + urlencode({"q": query, "type": "3"}))
    assert page.url.startswith(live.base + "/login")
    page.fill("#f-password", authhelp.TEST_PASSWORD)
    with page.expect_navigation():
        page.click("button.primary")
    assert page.url == live.base + "/search?" + urlencode({"q": query, "type": "3"})
    assert page.input_value("#search-q") == query
    assert page.is_checked("#kind-filter label:has-text('自炊') input")


@pytest.mark.parametrize("target", ["//{ext}/x", "%2F%2F{ext}/x", "/%2F{ext}/x", "/\\{ext}/x", "https://{ext}/x",
                                    "/%5C{ext}/x", "/%0d%0a{ext}/x"])
@pytest.mark.slow
def test_t5_08_next_never_leaves_the_app(live, make_page, target):
    ext = H.ExternalServer()
    try:
        page, w = make_page(login=False)
        ui_login(page, live, next_=quote(target.format(ext=f"127.0.0.1:{ext.port}"), safe="%"))
        page.wait_for_timeout(1000)
        assert page.url == live.base + "/"
        assert ext.hits == []
    finally:
        ext.close()


def test_set_password_logs_out_every_browser_without_a_restart(live, make_page):
    a, _ = make_page()
    b, _ = make_page()
    assert a.url == b.url == live.base + "/"
    auth.set_password(live.settings, "another-password-123")  # what the command does
    for p in (a, b):
        p.goto(live.base + "/")
        assert p.url.startswith(live.base + "/login")
    a.fill("#f-password", authhelp.TEST_PASSWORD)
    with a.expect_navigation():
        a.click("button.primary")
    assert "パスワードが違います" in a.inner_text("main")
    a.fill("#f-password", "another-password-123")
    with a.expect_navigation():
        a.click("button.primary")
    assert a.url == live.base + "/"


# --- the login ends while a screen is open ------------------------------------------------------------

def test_editing_keeps_the_text_and_the_preview_when_the_login_ends(live, make_page):
    pid = make_md(live)
    page, w = make_page()
    page.goto(f"{live.base}/pages/{pid}/edit")
    page.fill("#f-body", "最初の本文 ふたつめ")
    expect(page.locator("#preview")).to_contain_text("ふたつめ")
    shown = page.inner_html("#preview")
    end_all_sessions(live)
    typed = "最初の本文 ふたつめ\n\n書き足した大事な文章 $x_1$"
    page.fill("#f-body", typed)
    banner_visible(page)
    assert page.input_value("#f-body") == typed
    assert page.inner_html("#preview") == shown               # the login screen was not put into it
    assert page.locator("input[type=password]").count() == 0
    assert page.locator("#preview").inner_text().find("ログイン") < 0
    # pressing Save does not leave the screen either
    page.click("#edit-form button.primary")
    page.wait_for_timeout(500)
    assert page.url == f"{live.base}/pages/{pid}/edit"
    assert page.input_value("#f-body") == typed
    banner_visible(page)
    # log in in another tab (the cookie is shared), come back and save
    login_in_another_tab(page, live)
    with page.expect_navigation():
        page.click("#edit-form button.primary")
    assert page.url == f"{live.base}/pages/{pid}"
    row = live.row(pid)
    assert row["body"] == typed and row["version"] == 2
    # the only things the browser reported are the two 401 answers that were expected
    assert w.csp(page) == [] and w.errors == [] and w.external == []
    assert sorted(u.rsplit("/", 1)[1] for u, st in w.bad_subresources if st == 401) == ["preview", "session"]
    assert all("401" in m for m in w.console)


def test_the_search_list_is_not_replaced_when_the_login_ends(live, make_page):
    make_md(live, "自炊のメモ", "鶏むね")
    make_md(live, "学習のメモ", "数式")
    page, w = make_page()
    page.goto(live.base + "/")
    before = page.inner_html("#list-area")
    end_all_sessions(live)
    page.fill("#search-q", "自炊")
    banner_visible(page)
    assert page.inner_html("#list-area") == before
    assert page.locator("input[type=password]").count() == 0
    assert "検索できませんでした" not in page.inner_text("#search-status")
    # after logging in elsewhere, coming back to the window clears the banner
    login_in_another_tab(page, live)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_selector("#session-banner", state="hidden", timeout=10000)
    page.fill("#search-q", "学習")
    expect(page.locator("#list-area")).to_contain_text("学習のメモ")


def test_import_confirmation_keeps_the_edits_when_the_login_ends(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/import")
    page.fill("#f-paste", "# 取り込む題\n\n本文です")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u and not u.endswith("/import"))
    confirm_url = page.url
    page.fill("#f-title", "直したタイトル")
    end_all_sessions(live)
    page.click("#import-form button.primary")
    page.wait_for_timeout(500)
    banner_visible(page)
    assert page.url == confirm_url and page.input_value("#f-title") == "直したタイトル"
    conn = conn_of(live)
    assert conn.execute("select count(*) from import_drafts").fetchone()[0] == 1  # the draft is still there
    conn.close()
    login_in_another_tab(page, live)
    with page.expect_navigation():
        page.click("#import-form button.primary")
    assert re.fullmatch(r".*/pages/\d+", page.url)
    pid = int(page.url.rsplit("/", 1)[1])
    assert live.row(pid)["title"] == "直したタイトル"


def test_the_html_frame_never_shows_the_login_screen(live, make_page):
    conn = conn_of(live)
    pid = pages.create(conn, title="HTML", body="<!doctype html><title>t</title><p>中身</p>", author=None,
                       type_="未分類", format="html")
    conn.close()
    page, w = make_page()
    page.goto(f"{live.base}/pages/{pid}")
    end_all_sessions(live)
    page.evaluate("(() => { const f = document.querySelector('iframe.html-frame'); f.src = f.src + '?again=1'; })()")
    page.wait_for_timeout(1500)
    frames = [f for f in page.frames if f != page.main_frame]
    assert frames
    for f in frames:
        assert f.locator("input[type=password]").count() == 0
        assert "/login" not in f.url


def test_the_login_screen_cannot_be_put_into_a_frame(live, make_page):
    page, w = make_page()
    page.evaluate("(() => { const f = document.createElement('iframe'); f.id = 'x'; f.src = '/login'; "
                  "document.body.appendChild(f); })()")
    page.wait_for_timeout(1500)
    for f in page.frames:
        if f != page.main_frame:
            assert f.locator("input[type=password]").count() == 0


# --- a form is checked once, sent once, with the button that was pressed --------------------------------

def add_probe_form(page):
    """A POST form with two buttons that differ in name, value and destination."""
    page.evaluate("""(() => {
        const f = document.createElement('form');
        f.method = 'post'; f.action = '/preview'; f.id = 'probe';
        f.innerHTML = '<input type="hidden" name="body" value="x">' +
          '<button type="submit" id="b1" name="seq" value="first">one</button>' +
          '<button type="submit" id="b2" name="seq" value="second" formaction="/preview?via=second">two</button>';
        document.querySelector('main').appendChild(f);
    })()""")


def record(page):
    seen = []
    page.on("request", lambda r: seen.append((r.method, r.url.split("//", 1)[1].split("/", 1)[1],
                                              r.post_data or "")))
    return seen


def test_the_pressed_button_is_kept_when_the_form_is_sent_again(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/trash")
    add_probe_form(page)
    seen = record(page)
    with page.expect_navigation():
        page.click("#b2")
    posts = [s for s in seen if s[0] == "POST"]
    assert len(posts) == 1 and posts[0][1] == "preview?via=second" and "seq=second" in posts[0][2]
    assert [s for s in seen if s[1] == "session"].__len__() == 1       # checked once, not again and again


def test_a_double_click_sends_the_form_once(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/trash")
    add_probe_form(page)
    seen = record(page)
    with page.expect_navigation():
        page.click("#b1", click_count=3, delay=20)
    page.wait_for_timeout(500)
    assert len([s for s in seen if s[0] == "POST"]) == 1
    assert len([s for s in seen if s[1] == "session"]) == 1


def test_confirmation_screen_buttons_each_do_their_own_thing(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/import")
    page.fill("#f-paste", "# 題\n\n本文")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u and not u.endswith("/import"))
    seen = record(page)
    # "read again as this format": the form with the format choice
    page.check("input[name=format][value=html]")
    with page.expect_navigation():
        page.click("#format-form button")
    assert page.locator("iframe#preview").count() == 1
    assert [s[1].rsplit("/", 1)[-1] for s in seen if s[0] == "POST"] == ["format"]
    # "cancel": another form, another destination
    with page.expect_navigation():
        page.click("form[action$='/cancel'] button")
    assert [s[1].rsplit("/", 1)[-1] for s in seen if s[0] == "POST"] == ["format", "cancel"]
    assert page.url == live.base + "/import" or page.url == live.base + "/"


def test_conflict_screen_buttons_each_do_their_own_thing(live, make_page):
    pid = make_md(live)
    page, w = make_page(dialog="accept")  # leaving a screen with unsaved text asks first

    def conflict():
        page.goto(f"{live.base}/pages/{pid}/edit")
        page.fill("#f-body", "自分の内容")
        conn = conn_of(live)
        with conn:
            conn.execute("update pages set version = version + 1, body = '他の端末の内容' where id = ?", (pid,))
        conn.close()
        with page.expect_navigation():
            page.click("#edit-form button.primary")
        assert "保存できませんでした" in page.inner_text("h1")

    conflict()
    with page.expect_navigation():
        page.click("text=最新の内容をもとに直す")
    assert page.url == f"{live.base}/pages/{pid}/edit/rebase"
    assert page.input_value("#f-body") == "他の端末の内容"
    conflict()
    with page.expect_navigation():
        page.click("text=自分の内容で保存する")
    assert page.url == f"{live.base}/pages/{pid}"
    assert live.row(pid)["body"] == "自分の内容"
