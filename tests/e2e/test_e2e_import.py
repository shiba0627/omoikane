"""Stage 3-1 in a real browser (Chromium): import of Markdown."""
from pathlib import Path

FIX = Path(__file__).parent.parent / "fixtures"
FITS = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"


def settle(page):
    page.wait_for_load_state("networkidle")


def paste_and_confirm(page, live, text):
    page.goto(live.base + "/import")
    page.fill("#f-paste", text)
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u)


def page_count(live):
    c = live.db()
    try:
        return c.execute("select count(*) from pages").fetchone()[0]
    finally:
        c.close()


def test_paste_confirm_save_view(live, make_page):
    page, w = make_page()
    text = (FIX / "basic.md").read_text(encoding="utf-8")
    paste_and_confirm(page, live, text)
    settle(page)
    assert page.input_value("#f-title") == "鶏むね肉の作り置き3種"
    assert page.input_value("#f-author") == "Muse" and page.is_checked("label:has-text('自炊') input[name=type_id]")
    assert "title:" not in page.inner_text("#preview") and page.locator("#preview table").count() == 1
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    settle(page)
    assert "鶏むね肉の作り置き3種" in page.inner_text("h1") and page_count(live) == 1
    assert w.dialogs == []  # saving does not warn
    w.assert_clean(page)


def test_file_input_is_not_restricted_and_other_extensions_are_refused(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/import")
    assert page.get_attribute("#f-files", "accept") is None and page.get_attribute("#f-files", "multiple") is not None
    page.set_input_files("#f-files", {"name": "a.pdf", "mimeType": "application/pdf", "buffer": b"%PDF"})
    page.click("button.primary")
    page.wait_for_selector("text=対応していない拡張子")
    assert "/import/" not in page.url.replace("/import", "", 1) and page_count(live) == 0
    # the one error response is a 400 navigation, logged by the browser
    w.console[:] = [m for m in w.console if "400" not in m]
    w.assert_clean(page)


def test_pasted_text_survives_an_error(live, make_page):
    page, w = make_page()
    text = "<!doctype html>\n\n\n本文 & <b>太字</b>\n"
    page.goto(live.base + "/import")
    page.fill("#f-paste", text)
    page.set_input_files("#f-files", {"name": "a.md", "mimeType": "text/markdown", "buffer": b"# A"})
    page.click("button.primary")
    page.wait_for_selector("text=どちらか一方")
    assert page.input_value("#f-paste") == text
    assert page_count(live) == 0


def test_multiple_files_in_order_with_one_bad(live, make_page):
    page, w = make_page()
    page.goto(live.base + "/import")
    page.set_input_files("#f-files", [
        {"name": "a.md", "mimeType": "text/markdown", "buffer": "# 一つ目\n本文".encode()},
        {"name": "bad.md", "mimeType": "text/markdown", "buffer": "シフトJIS".encode("cp932")},
        {"name": "c.md", "mimeType": "text/markdown", "buffer": "# 三つ目\n本文".encode()},
    ])
    page.click("button.primary")
    page.wait_for_selector("text=1 / 2")
    assert "bad.md" in page.inner_text("main")
    page.click("button.primary")
    page.wait_for_selector("text=2 / 2")
    assert page.input_value("#f-title") == "三つ目"
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    assert page_count(live) == 2
    w.assert_clean(page)


def test_same_title_choices_and_default(live, make_page):
    page, w = make_page()
    paste_and_confirm(page, live, "# 同じ\n最初")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    paste_and_confirm(page, live, "# 同じ\n二つ目")
    assert page.locator("input[name=mode][value=new]").is_checked()
    assert not page.locator("input[name=mode][value=replace]").is_checked()
    page.check("input[name=mode][value=append]")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    assert page_count(live) == 1
    assert "二つ目" in page.inner_text(".rendered") and "最初" in page.inner_text(".rendered")
    w.assert_clean(page)


def test_409_screen_keeps_edited_fields(live, make_page):
    page, w = make_page()
    paste_and_confirm(page, live, "# 衝突\n最初")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    paste_and_confirm(page, live, "# 衝突\n二つ目")
    page.fill("#f-author", "直した作成者")
    page.check("label:has-text('学習') input[name=type_id]")
    page.check("input[name=mode][value=replace]")
    c = live.db()
    with c:
        c.execute("update pages set version=version+1")
    c.close()
    page.click("button.primary")
    page.wait_for_selector("text=別の場所で変更された")
    assert page.input_value("#f-author") == "直した作成者" and page.is_checked("label:has-text('学習') input[name=type_id]")
    w.console[:] = [m for m in w.console if "409" not in m]
    w.assert_clean(page)


def test_leaving_the_confirm_screen_warns(live, make_page):
    page, w = make_page(dialog="dismiss")
    paste_and_confirm(page, live, "# 警告\n本文")
    url = page.url
    page.click("a:has-text('ゴミ箱')")
    assert [d[0] for d in w.dialogs] == ["confirm"] and page.url == url
    # beforeunload is armed as well (closing or reloading the tab)
    ev = "(() => { const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented; })()"
    assert page.evaluate(ev) is True
    # cancelling is a deliberate action: no warning
    page.click("button:has-text('取り消す')")
    page.wait_for_url(live.base + "/")
    assert len(w.dialogs) == 1 and page_count(live) == 0


def test_leaving_the_input_screen_warns_only_when_text_was_entered(live, make_page):
    page, w = make_page(dialog="dismiss")
    page.goto(live.base + "/import")
    page.click("a:has-text('ゴミ箱')")
    page.wait_for_url(live.base + "/trash")
    assert w.dialogs == []
    page.goto(live.base + "/import")
    page.fill("#f-paste", "書きかけ")
    page.click("a:has-text('ゴミ箱')")
    assert [d[0] for d in w.dialogs] == ["confirm"] and page.url.endswith("/import")


def test_raw_html_links_in_markdown_open_in_new_tab(live, make_page):
    page, w = make_page()
    paste_and_confirm(page, live, '# リンク\n\n<a href="https://example.invalid/x">外部</a> [二](https://example.invalid/y) <a href="#a">内部</a>\n')
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    for text in ("外部", "二"):
        a = page.locator(".rendered a", has_text=text)
        assert a.get_attribute("target") == "_blank" and a.get_attribute("rel") == "noopener noreferrer"
    assert page.locator(".rendered a", has_text="内部").get_attribute("target") is None
    w.assert_clean(page)


def test_mobile_390(live, make_page):
    page, w = make_page(width=390, height=844)
    page.goto(live.base + "/import")
    settle(page)
    assert page.evaluate(FITS)
    wide = "---\ntitle: " + "長い" * 40 + "\nfoo: 1\n---\n| " + " | ".join(f"列{i}" for i in range(12)) + " |\n|" + "---|" * 12 + "\n\n```\n" + "x" * 200 + "\n```\n"
    paste_and_confirm(page, live, wide)
    settle(page)
    assert page.evaluate(FITS)
    w.assert_clean(page)


def test_unregistered_kind_is_registered_from_the_confirm_screen(live, make_page):
    page, w = make_page()
    paste_and_confirm(page, live, "---\ntitle: 種類つき\ntype: 自炊, ゲーム\n---\n本文")
    assert page.is_checked("label:has-text('自炊') input[name=type_id]")
    assert not page.is_checked("input[name=register]")  # the default is "do not attach"
    page.check("input[name=register]")
    page.click("button.primary")
    page.wait_for_url(lambda u: "/pages/" in u)
    assert "自炊、ゲーム" in page.inner_text("p.meta")
    w.assert_clean(page)
