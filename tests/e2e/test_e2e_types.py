"""Stage 8-2 in a real browser: the kinds screen and attaching kinds to a page."""
from test_e2e_pages import create_via_ui


def html_page(live, body="<title>H</title><p>原本"):
    c = live.db()
    with c:
        cur = c.execute("INSERT INTO pages (title, format, body, search_text, version, created_at, updated_at) "
                        "VALUES ('H', 'html', ?, 'h', 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                        (body,))
    c.close()
    return cur.lastrowid


def test_manage_add_refuse_rename_delete(live, make_page):
    page, w = make_page()
    pid = create_via_ui(page, live, "本文", title="ページ", type_="自炊")
    page.goto(live.base + "/types")
    assert "ゴミ箱を含む" in page.inner_text("main")
    assert "1ページ（ゴミ箱を含む）" in page.inner_text("main")
    # added, and refused with a reason
    page.fill("#new-type", "<b>テスト</b>")
    with page.expect_navigation():
        page.click("button:has-text('追加')")
    assert "<b>テスト</b>の名前" in page.inner_text("main")  # the name itself, as text
    assert page.locator("input.rn-x, input[id^=rn-]").last.input_value() == "<b>テスト</b>"
    assert page.locator("main b").count() == 0
    for bad, reason in (("あ" * 21, "20文字まで"), ("a,b", "カンマ"), ("未分類", "未分類")):
        page.fill("#new-type", bad)
        with page.expect_navigation():
            page.click("button:has-text('追加')")
        assert reason in page.inner_text("main [role=alert]")
    # rename changes the page's display, not its place
    row = page.locator("li", has=page.locator("input[value='自炊']"))
    row.locator("input[type=text]").fill("料理")
    with page.expect_navigation():
        row.locator("button:has-text('名前を変える')").click()
    page.goto(f"{live.base}/pages/{pid}")
    assert "料理" in page.inner_text("p.meta")
    # delete: the count is shown, the page stays
    page.goto(live.base + "/types")
    page.locator("li", has=page.locator("input[value='料理']")).locator("a:has-text('削除')").click()
    assert "1ページ" in page.inner_text("main")
    with page.expect_navigation():
        page.click("button:has-text('削除する')")
    page.goto(f"{live.base}/pages/{pid}")
    assert "未分類" in page.inner_text("p.meta") and "ページ" in page.inner_text("h1")
    # the three 400s above are the refusals asked for; nothing else may be wrong
    assert not w.errors and not w.external and not w.bad_subresources
    assert page.evaluate("window.__csp") == []


def test_attach_two_and_none_markdown_and_html(live, make_page):
    page, w = make_page()
    md = create_via_ui(page, live, "本文", title="M", type_="未分類")
    h = html_page(live)
    for pid in (md, h):
        page.goto(f"{live.base}/pages/{pid}")
        page.click("summary:has-text('種類を付け外しする')")
        page.check(".kinds-edit label:has-text('自炊') input")
        page.check(".kinds-edit label:has-text('学習') input")
        with page.expect_navigation():
            page.click("button:has-text('種類を保存')")
        assert "自炊、学習" in page.inner_text("p.meta")
        page.click("summary:has-text('種類を付け外しする')")
        page.uncheck(".kinds-edit label:has-text('自炊') input")
        page.uncheck(".kinds-edit label:has-text('学習') input")
        with page.expect_navigation():
            page.click("button:has-text('種類を保存')")
        assert "未分類" in page.inner_text("p.meta")
    w.assert_clean(page)


def test_stale_screen_gets_a_warning(live, make_page):
    pc, w1 = make_page()
    phone, w2 = make_page(width=390, height=800)
    pid = create_via_ui(pc, live, "本文", title="共有")
    phone.goto(f"{live.base}/pages/{pid}")
    pc.goto(f"{live.base}/pages/{pid}")
    pc.click("summary:has-text('種類を付け外しする')")
    pc.check(".kinds-edit label:has-text('学習') input")
    with pc.expect_navigation():
        pc.click("button:has-text('種類を保存')")
    phone.click("summary:has-text('種類を付け外しする')")
    phone.check(".kinds-edit label:has-text('自炊') input")
    with phone.expect_navigation() as nav:
        phone.click("button:has-text('種類を保存')")
    assert nav.value.status == 409
    assert "別の場所で変更された" in phone.inner_text("main [role=alert]")
