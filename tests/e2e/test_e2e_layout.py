"""v1.2 5.8.2 / 5.8.3 in Chromium: Markdown uses the full width, HTML pages fill the window (T9-06, T9-07)."""
from pathlib import Path

from test_e2e_search import seed

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

TABLE = "| " + " | ".join(f"列{i}" for i in range(40)) + " |\n|" + "---|" * 40 + "\n| " + " | ".join("あ" * 8 for _ in range(40)) + " |\n"
LONG_CODE = "```\n" + "x" * 600 + "\n```\n"
BODY = "# 題\n\n" + "長い文章です。" * 200 + "\n\n" + TABLE + "\n" + LONG_CODE


def no_page_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")


def test_t9_06_markdown_uses_the_width(live, make_page):
    (pid,) = seed(live, [("題", BODY, "markdown", "自炊", 1)])
    page, w = make_page(width=1600, height=900)
    page.goto(f"{live.base}/pages/{pid}")
    box = page.locator(".rendered").bounding_box()
    assert box["x"] + box["width"] >= 1600 - 60, box           # to near the right edge (padding stays)
    assert box["width"] > 1000                                 # the old cap was 960px for the whole column
    assert no_page_scroll(page)
    # the table and the code scroll in their own box
    assert page.locator(".rendered table").evaluate("e => e.scrollWidth > e.clientWidth")
    assert page.locator(".rendered pre").evaluate("e => e.scrollWidth > e.clientWidth")
    w.assert_clean(page)


def test_t9_06_editor_preview_fills_its_column(live, make_page):
    (pid,) = seed(live, [("題", BODY, "markdown", "自炊", 1)])
    page, w = make_page(width=1600, height=900)
    page.goto(f"{live.base}/pages/{pid}/edit")
    pane = page.locator(".pane-preview").bounding_box()
    inner = page.locator("#preview").bounding_box()
    assert abs(inner["width"] - pane["width"]) < 2
    assert pane["x"] + pane["width"] >= 1600 - 60
    assert no_page_scroll(page)


def test_t9_07_html_frame_fills_window(live, make_page):
    html = (FIXTURES / "interactive.html").read_text(encoding="utf-8")
    (pid,) = seed(live, [("HTMLの題", html, "html", "自炊", 1)])
    for width, height in ((1280, 800), (390, 800)):
        page, w = make_page(width=width, height=height)
        page.goto(f"{live.base}/pages/{pid}")
        fb = page.locator("iframe.html-frame").bounding_box()
        assert fb["x"] + fb["width"] >= width - 45, (width, fb)
        assert fb["y"] + fb["height"] >= height - 45, (width, fb)    # to the bottom edge
        assert fb["y"] > 60                                           # below the title and the buttons
        # the isolation attributes are not touched
        assert page.locator("iframe.html-frame").get_attribute("sandbox") == \
            "allow-scripts allow-popups allow-popups-to-escape-sandbox"
        # the page inside still works (a <details> opens)
        frame = page.frame_locator("iframe.html-frame")
        assert frame.locator("details").count() >= 1
