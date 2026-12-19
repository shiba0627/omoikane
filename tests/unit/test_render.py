import re
from pathlib import Path

import pytest

from omoikane.render import render_markdown as r

FIX = Path(__file__).parent.parent / "fixtures"


def maths(html):
    return re.findall(r'<(?:span|div) class="math-(?:inline|block)">(.*?)</(?:span|div)>', html, re.S)


def test_t2_03_four_kinds_keep_delimiters():
    out = maths(r("$a_1 + b_1$ と \\(x_2*y*z\\)\n\n$$\n\\int x\n$$\n\n\\[\na_k\n\\]\n"))
    assert out == ["$a_1 + b_1$", "\\(x_2*y*z\\)", "$$\n\\int x\n$$", "\\[\na_k\n\\]"]


def test_math_fixture():
    html = r((FIX / "math.md").read_text(encoding="utf-8"))
    assert len(maths(html)) == 4
    assert "<em>" not in html.split("<pre>")[0]  # underscores did not become emphasis


@pytest.mark.parametrize("src", ["$399と$699", "$985／$2,650", "US$339", "$ x $"])
def test_t2_04_money_is_text(src):
    html = r(src)
    assert maths(html) == [] and src in html


def test_t2_05_code_is_not_math():
    html = r("`$x$` と `\\(y\\)`\n\n```\n$z$\n\\[w\\]\n```")
    assert maths(html) == []


def test_math_is_escaped():
    out = maths(r("$a<b>c$"))
    assert out == ["$a&lt;b&gt;c$"]


def test_t2_07_hostile():
    html = r((FIX / "hostile.md").read_text(encoding="utf-8"))
    low = html.lower()
    for bad in ("<script", "onerror=", "onclick=", 'href="javascript', "<iframe", "<img", "<style",
                "<link", "style=", "<div onclick"):
        assert bad not in low, bad
    assert "<script" not in low and "alert(&#x27;script" not in low  # script content removed
    assert '<a href="http://external.invalid/b.png" target="_blank"' in html  # image -> link
    # an external link written as raw HTML also opens in a new tab (IMPLEMENTATION.md 2.8 item 6)
    assert 'href="http://external.invalid/page" target="_blank" rel="noopener noreferrer"' in html


def test_links_policy():
    html = r("[a](https://e.com) [b](#x) [c](mailto:a@b.c) [d](/pages/1) [e](//evil.com) [f](ftp://x)")
    assert 'href="https://e.com" target="_blank"' in html
    assert 'href="#x"' in html and 'href="#x" target' not in html
    assert 'href="mailto:a@b.c"' in html
    assert 'href="/pages/1"' not in html and "//evil.com" not in html and "ftp:" not in html


def test_table_details_and_br_allowed():
    html = r("|a|b|\n|-|-|\n|1|2|\n\n<details><summary>s</summary>x<br>y</details>")
    assert "<table>" in html and "<details>" in html and "<br>" in html


def test_code_language_class_whitelist():
    assert 'class="language-python"' in r("```python\nx\n```")
    assert "language-evil" not in r("```evil\nx\n```")


def test_raw_html_links_get_target_and_rel():
    html = r('文中の <a href="https://e.com/a?x=1&y=2">一</a> と <a href="HTTPS://E.com" target="_self" class="x">二</a>。\n\n'
             '<div><a href="http://e.com">三</a> <a\n  href="https://e.com/z"\n  title="t">四</a></div>')
    for text in ("一", "二", "三", "四"):
        m = re.search(r"<a [^>]*>" + text, html)
        assert m and 'target="_blank"' in m.group(0) and 'rel="noopener noreferrer"' in m.group(0), (text, html)
    assert "x=1&amp;y=2" in html and 'target="_self"' not in html and 'class=' not in html


def test_raw_html_internal_links_get_no_target():
    html = r('<a href="#p" target="_blank">p</a> <a href="mailto:a@b.c" target="_blank">m</a> '
             '<a href="//evil.com/x">e</a> <a href="javascript:alert(1)">j</a> <a href="/pages/1">r</a>\n\n'
             '<p><a href="#q">q</a></p>')
    assert "target=" not in html and "javascript" not in html and "//evil.com" not in html
    assert 'href="#p"' in html and 'href="mailto:a@b.c"' in html


def test_raw_html_link_in_code_is_untouched():
    html = r('`<a href="https://e.com">x</a>`\n\n```\n<a href="https://e.com">y</a>\n```')
    assert "target=" not in html and "&lt;a href=" in html


def test_markdown_links_still_work_next_to_raw_ones():
    html = r('[m](https://e.com) <a href="https://f.com">h</a>')
    assert html.count('target="_blank"') == 2 and html.count('rel="noopener noreferrer"') == 2
