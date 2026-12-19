def test_empty_screen_has_no_csp_violations(live, make_page):
    page, w = make_page()
    resp = page.goto(live.base + "/")
    assert resp.status == 200
    assert "ページはまだありません" in page.inner_text("main")
    assert page.locator("#sidebar").is_visible()
    page.wait_for_load_state("networkidle")
    w.assert_clean(page)


def test_empty_screen_narrow(live, make_page):
    page, w = make_page(width=390, height=800)
    page.goto(live.base + "/")
    assert not page.locator("#sidebar").is_visible()
    page.click("#menu-toggle")
    assert page.locator("#sidebar").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    w.assert_clean(page)
