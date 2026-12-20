import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import expect

FIX = Path(__file__).parent.parent / "fixtures"

CHECK_MD = """# 確認用ページ

文中の数式は $E = mc^2$ です。

$$
\\int_0^1 x^2 \\, dx = \\frac{1}{3}
$$

価格は $399 と $699 です。

| 料理 | 時間 |
|---|---|
| 味噌汁 | 10分 |

<script>alert("動いたら失敗")</script>
"""


def create_via_ui(page, live, body, title="", type_="自炊"):
    page.goto(live.base + "/pages/new")
    page.fill("#f-title", title)
    page.select_option("#f-type", type_)
    page.fill("#f-body", body)
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u and "/new" not in u)
    return int(page.url.rsplit("/", 1)[1])


def settle(page):
    page.wait_for_load_state("networkidle")


def test_t2_checklist_flow(live, make_page):
    page, w = make_page()
    pid = create_via_ui(page, live, CHECK_MD)
    settle(page)
    # math rendered, money untouched, table shown, script not run
    assert page.locator(".rendered .katex").count() == 2
    assert page.locator(".rendered .katex-display").count() == 1
    text = page.inner_text(".rendered")
    assert "$399 と $699" in text
    assert page.locator(".rendered table td", has_text="味噌汁").count() == 1
    assert w.dialogs == []
    # T2-02: only the preview on open
    assert page.locator("textarea").count() == 0
    # edit: editor and preview side by side; save returns to preview only
    page.click("text=編集")
    page.wait_for_selector("#f-body")
    box_e, box_p = page.locator(".pane-edit").bounding_box(), page.locator(".pane-preview").bounding_box()
    assert box_e["x"] < box_p["x"] and abs(box_e["y"] - box_p["y"]) < 5
    assert page.locator("#preview .katex").count() == 2
    page.fill("#f-body", CHECK_MD + "\n追記です。")
    page.click("button.primary")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    assert page.locator("textarea").count() == 0 and "追記です" in page.inner_text(".rendered")
    # trash and restore
    page.click("text=ゴミ箱へ移す")
    page.wait_for_url(f"{live.base}/trash")
    assert "確認用ページ" in page.inner_text("main")
    page.click("text=元に戻す")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    assert live.row(pid)["deleted_at"] is None and live.row(pid)["version"] == 4
    settle(page)
    w.assert_clean(page)  # T2-12


@pytest.mark.parametrize("body", [
    "本文",
    "\n\n本文\n",
    "\n",
    "行1\n\n\n行2\n\n",
    "  先頭に空白\n\t字下げ\n",
    "$x$\n\n\\(y\\)\n",
])
def test_open_and_save_without_changes_keeps_body_exactly(live, make_page, body):
    page, w = make_page()
    # create through the DB so the starting body is exactly `body`
    c = live.db()
    with c:
        c.execute("insert into pages(title,format,body,search_text,created_at,updated_at) "
                  "values('t','markdown',?,'t','2026-01-01','2026-01-01')", (body,))
    pid = c.execute("select max(id) from pages").fetchone()[0]
    c.close()
    page.goto(f"{live.base}/pages/{pid}/edit")
    assert page.input_value("#f-body") == body.replace("\r\n", "\n")
    page.click("button.primary")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    row = live.row(pid)
    assert row["body"] == body and row["version"] == 2


def test_typed_body_with_blank_lines_is_stored_as_lf(live, make_page):
    page, _ = make_page()
    body = "\n\n先頭に空行\n\n途中\n"
    pid = create_via_ui(page, live, body, title="t")
    assert live.row(pid)["body"] == body
    page.goto(f"{live.base}/pages/{pid}/edit")
    assert page.input_value("#f-body") == body
    assert "\r" not in live.row(pid)["body"]


def test_math_failures_show_original_text(live, make_page):
    page, w = make_page()
    pid = create_via_ui(page, live, (FIX / "math_bad.md").read_text(encoding="utf-8"))
    settle(page)
    failed = page.locator(".rendered .math-failed")
    assert failed.count() == 4
    texts = [failed.nth(i).inner_text() for i in range(4)]
    assert texts == ["$\\badcmd$", "\\(\\badcmd\\)", "$$\n\\badcmd\n$$", "\\[\n\\badcmd\n\\]"]
    assert "この文は表示される" in page.inner_text(".rendered")
    assert page.locator(".rendered .katex").count() == 0
    w.assert_clean(page)


def test_math_fixture_renders(live, make_page):
    page, w = make_page()
    create_via_ui(page, live, (FIX / "math.md").read_text(encoding="utf-8"))
    settle(page)
    assert page.locator(".rendered .katex").count() == 4
    assert page.locator(".rendered .math-failed").count() == 0
    text = page.inner_text(".rendered")
    assert "$399と$699" in text and "US$339" in text and "$985／$2,650" in text
    assert "$x$" in text and "\\(z\\)" in text  # code stays literal
    w.assert_clean(page)


class _Counter(BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        _Counter.hits.append(self.path)
        self.send_response(200)
        self.end_headers()

    do_POST = do_GET

    def log_message(self, *a):
        pass


@pytest.mark.slow
def test_t2_07_hostile_markdown(live, make_page):
    srv = HTTPServer(("127.0.0.1", 0), _Counter)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Counter.hits.clear()
    try:
        body = (FIX / "hostile.md").read_text(encoding="utf-8").replace(
            "http://external.invalid", f"http://127.0.0.1:{srv.server_address[1]}")
        page, w = make_page(dialog="accept")
        create_via_ui(page, live, body)
        page.wait_for_timeout(1500)
        assert w.dialogs == []
        assert page.evaluate("window.__pwned") is None
        assert _Counter.hits == [] and w.external == []
        assert page.locator(".rendered img, .rendered iframe, .rendered script").count() == 0
        assert page.locator(".rendered a", has_text="画像：外部画像").count() == 1
        # the editor preview is sanitized too
        page.goto(live.base + "/pages/1/edit")
        page.wait_for_timeout(800)
        page.fill("#f-body", body + "\n追加")
        page.wait_for_timeout(1200)
        assert w.dialogs == [] and _Counter.hits == [] and w.external == []
        assert page.locator("#preview img, #preview iframe").count() == 0
        w.assert_clean(page)
    finally:
        srv.shutdown()


def test_t2_10_unsaved_warning_own_confirm_once(live, make_page):
    page, w = make_page()
    pid = create_via_ui(page, live, "元の本文", title="警告")
    page.goto(f"{live.base}/pages/{pid}/edit")
    # clean form: no prompt
    page.fill("#f-body", "書きかけ")
    # first click: user cancels the app's own confirm -> stays
    page.click("a:has-text('ゴミ箱')")
    assert [d[0] for d in w.dialogs] == ["confirm"]
    assert "/edit" in page.url
    # second click: user accepts -> navigates, and no beforeunload prompt follows
    w.dialogs.clear()
    page2, w2 = make_page(dialog="accept")
    page2.goto(f"{live.base}/pages/{pid}/edit")
    page2.fill("#f-body", "書きかけ")
    page2.click("a:has-text('ゴミ箱')")
    page2.wait_for_url(f"{live.base}/trash")
    assert [d[0] for d in w2.dialogs] == ["confirm"]  # exactly one, no beforeunload


def test_beforeunload_handler_and_no_warning_after_save(live, make_page):
    page, w = make_page(dialog="accept")
    pid = create_via_ui(page, live, "元", title="b")
    page.goto(f"{live.base}/pages/{pid}/edit")
    ev = "(() => { const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented; })()"
    assert page.evaluate(ev) is False
    page.fill("#f-body", "変更")
    assert page.evaluate(ev) is True
    page.click("button.primary")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    page.click("a:has-text('ゴミ箱')")
    page.wait_for_url(f"{live.base}/trash")
    assert w.dialogs == []


def test_unsaved_warning_covers_conflict_screen(live, make_page):
    page, w = make_page(dialog="dismiss")
    pid = create_via_ui(page, live, "元", title="衝突")
    page.goto(f"{live.base}/pages/{pid}/edit")
    page.fill("#f-body", "自分の内容")
    # someone else saves first
    c = live.db()
    with c:
        c.execute("update pages set body='他の人', version=version+1 where id=?", (pid,))
    c.close()
    with page.expect_navigation() as nav:
        page.click("button.primary")
    assert nav.value.status == 409
    assert page.locator("textarea[readonly]").first.input_value() == "自分の内容"
    assert "他の人" in page.inner_text("main")
    w.dialogs.clear()
    page.click("a:has-text('ゴミ箱')")  # leaving the conflict screen asks
    assert [d[0] for d in w.dialogs] == ["confirm"] and "/edit" in page.url
    # "rebase": latest in the editor, own text kept below, and still guarded
    page.click("text=最新の内容をもとに直す")
    page.wait_for_selector("#f-body")
    assert page.input_value("#f-body") == "他の人"
    assert page.input_value("#own-body") == "自分の内容"
    w.dialogs.clear()
    page.click("a:has-text('ゴミ箱')")
    assert [d[0] for d in w.dialogs] == ["confirm"]
    # "keep mine" saves with the latest version (fresh page: the old one is deliberately dirty)
    page, w = make_page()
    page.goto(f"{live.base}/pages/{pid}/edit")
    page.fill("#f-body", "自分の内容2")
    c = live.db()
    with c:
        c.execute("update pages set body='他の人2', version=version+1 where id=?", (pid,))
    c.close()
    page.click("button.primary")
    page.click("text=自分の内容で保存する")
    page.wait_for_url(f"{live.base}/pages/{pid}")
    assert live.row(pid)["body"] == "自分の内容2"


def test_preview_ignores_out_of_order_responses_typing(live, make_page):
    page, w = make_page()
    pid = create_via_ui(page, live, "初期", title="p")
    page.goto(f"{live.base}/pages/{pid}/edit")
    held = []

    def handler(route):
        if "FIRST" in (route.request.post_data or ""):
            held.append(route)
        else:
            route.continue_()

    page.route("**/preview", handler)
    with page.expect_request(lambda r: "/preview" in r.url and "FIRST" in (r.post_data or "")):
        page.fill("#f-body", "FIRST 古い内容")
    for _ in range(500):
        if held:
            break
        page.wait_for_timeout(10)
    assert len(held) == 1
    page.fill("#f-body", "SECOND 新しい内容")
    expect(page.locator("#preview")).to_contain_text("SECOND")
    try:
        held[0].continue_()  # the old response arrives late
    except Exception:
        pass
    page.wait_for_timeout(800)
    txt = page.inner_text("#preview")
    assert "SECOND" in txt and "FIRST" not in txt


def test_preview_seq_guard_without_hx_sync(live, make_page):
    """Two requests in flight at once (no hx-sync): the older response must be dropped."""
    page, w = make_page()
    pid = create_via_ui(page, live, "初期", title="p")
    page.goto(f"{live.base}/pages/{pid}/edit")
    held = []

    def handler(route):
        if "FIRST" in (route.request.post_data or ""):
            held.append(route)
        else:
            route.continue_()

    page.route("**/preview", handler)
    with page.expect_request(lambda r: "/preview" in r.url and "FIRST" in (r.post_data or "")):
        page.evaluate("() => { htmx.ajax('POST', '/preview', {source: '#f-title', target: '#preview', swap: 'innerHTML', values: {body: 'FIRST'}}); }")
    for _ in range(500):
        if held:
            break
        page.wait_for_timeout(10)
    assert len(held) == 1
    page.evaluate("() => { htmx.ajax('POST', '/preview', {source: '#f-type', target: '#preview', swap: 'innerHTML', values: {body: 'SECOND'}}); }")
    expect(page.locator("#preview")).to_contain_text("SECOND")
    held[0].continue_()
    page.wait_for_timeout(800)
    txt = page.inner_text("#preview")
    assert "SECOND" in txt and "FIRST" not in txt


def test_t2_11_mobile_390(live, make_page):
    page, w = make_page(width=390, height=844)
    wide = ("# 狭い画面\n\n| " + " | ".join(f"列{i}" for i in range(12)) + " |\n|" + "---|" * 12 + "\n| "
            + " | ".join("データデータ" for _ in range(12)) + " |\n\n```\n" + "x" * 200 + "\n```\n\n"
            "$$\n" + "+".join(f"a_{i}" for i in range(60)) + "\n$$\n\nhttps://example.com/" + "a" * 200 + "\n")
    pid = create_via_ui(page, live, wide)
    settle(page)
    fits = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    assert page.evaluate(fits)
    page.goto(f"{live.base}/pages/{pid}/edit")
    settle(page)
    assert page.evaluate(fits)
    assert page.locator(".pane-edit").is_visible() and not page.locator(".pane-preview").is_visible()
    page.click(".tabs [data-tab=preview]")
    assert page.locator(".pane-preview").is_visible() and not page.locator(".pane-edit").is_visible()
    assert page.evaluate(fits)
    page.click(".tabs [data-tab=edit]")
    assert page.locator(".pane-edit").is_visible()
    # conflict screen fits too
    c = live.db()
    with c:
        c.execute("update pages set version=version+1 where id=?", (pid,))
    c.close()
    page.click("button.primary")
    page.wait_for_selector("text=保存できませんでした")
    assert page.evaluate(fits)
    # the 409 navigation above is expected; it is logged by the browser console
    w.console[:] = [m for m in w.console if "409" not in m]
    w.assert_clean(page)


def test_every_screen_clean(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/")
    pid = create_via_ui(page, live, "# 画面巡回\n\n$a$\n", title="巡回")
    for url in ("/", f"/pages/{pid}", f"/pages/{pid}/edit", "/trash", "/pages/new"):
        page.goto(live.base + url)
        settle(page)
    w.assert_clean(page)
