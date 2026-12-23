"""v1.2 5.8.1: the first h1 equal to the title is left out of the display only (T9-01 .. T9-05)."""
import io
import zipfile

import pytest

from omoikane import backup, db, pages
from omoikane.render import render_markdown
import backuphelp as bh

ORIGIN = {"origin": "http://localhost:8765"}


def post(client, url, data=None):
    return client.post(url, data=data or {}, headers=ORIGIN, follow_redirects=False)


def new_page(client, title, body):
    r = post(client, "/pages/new", {"title": title, "type": "未分類", "author": "", "body": body})
    return int(r.headers["location"].rsplit("/", 1)[1])


def test_t9_01_same_title_is_shown_once(client):
    pid = new_page(client, "鶏むね肉", "# 鶏むね肉\n\n本文です")
    html = client.get(f"/pages/{pid}").text
    assert html.count("鶏むね肉") == 3 or "<h1>鶏むね肉</h1>" in html  # the app's own title is an h1
    assert html.count("<h1>鶏むね肉</h1>") == 1
    assert "本文です" in html


def test_t9_01_setext_heading(client):
    pid = new_page(client, "題名", "題名\n====\n\n本文")
    assert client.get(f"/pages/{pid}").text.count("<h1>題名</h1>") == 1


def test_t9_01_blank_lines_before_the_heading_do_not_matter(client):
    pid = new_page(client, "題名", "\n\n\n# 題名\n本文")
    assert client.get(f"/pages/{pid}").text.count("<h1>題名</h1>") == 1


@pytest.mark.parametrize("body,h1_count,needle", [
    ("# 別の見出し\n\n本文", 1, "<h1>別の見出し</h1>"),   # different text: both appear
    ("本文が先\n\n# 題名", 2, "本文が先"),               # the first element is not a heading
    ("## 題名\n\n本文", 1, "<h2>題名</h2>"),             # h2 is not covered
    ("<!-- c -->\n# 題名", 2, "<h1>題名</h1>"),           # something else comes first
    ("- 項目\n\n# 題名", 2, "項目"),
    ("# 題名 です", 0, "<h1>題名 です</h1>"),               # not an exact match
])
def test_t9_02_nothing_is_hidden(client, body, h1_count, needle):
    pid = new_page(client, "題名", body)
    html = client.get(f"/pages/{pid}").text
    assert html.count("<h1>題名</h1>") == (h1_count if h1_count else 1) or h1_count == 0
    assert needle in html
    # the app's own title heading is always there
    assert "<h1>題名</h1>" in html


def test_t9_02_only_the_first_h1_is_hidden():
    out = render_markdown("# 題名\n\n本文\n\n# 題名\n", "題名")
    assert out.count("<h1>題名</h1>") == 1 and "本文" in out


def test_t9_02_html_pages_are_untouched(client):
    c = client
    html_body = "<!doctype html><html><head><title>題名</title></head><body><h1>題名</h1></body></html>"
    # an HTML page is shown in an iframe (the app never touches its content)
    conn = db.connect(c.settings.db_path)
    conn.execute("INSERT INTO pages(title,format,body,search_text,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                 ("題名", "html", html_body, "題名", "2026-01-01", "2026-01-01T00:00:00+00:00"))
    conn.commit()
    pid = conn.execute("SELECT max(id) FROM pages").fetchone()[0]
    conn.close()
    page = c.get(f"/pages/{pid}").text
    assert 'class="html-frame"' in page and page.count("<h1>題名</h1>") == 1
    assert c.get(f"/pages/{pid}/raw").text == html_body


def test_t9_03_marks_are_dropped_before_comparing():
    assert "<h1>" not in render_markdown("# **太字**と`コード`と[リンク](https://example.com)\n本文", "太字とコードとリンク")
    assert "<h1>" not in render_markdown("#   題名   \n本文", "  題名 ")
    # width and case still differ: not the same
    assert "<h1>Ａ</h1>" in render_markdown("# Ａ\n", "A")
    assert "<h1>abc</h1>" in render_markdown("# abc\n", "ABC")


def test_t9_03_no_title_means_no_hiding():
    assert "<h1>題名</h1>" in render_markdown("# 題名\n")


def test_t9_04_original_is_kept(client, data_dir):
    pid = new_page(client, "題名", "# 題名\n\n本文")
    conn = db.connect(data_dir / "notes.db")
    try:
        row = conn.execute("SELECT body, search_text FROM pages WHERE id=?", (pid,)).fetchone()
        assert row["body"].startswith("# 題名")
        assert "題名" in row["search_text"]
    finally:
        conn.close()
    edit = client.get(f"/pages/{pid}/edit").text
    assert "# 題名" in edit  # the editor keeps the heading
    # in the preview of the edit screen the heading is hidden: the field + the page heading only
    assert edit.count("<h1>題名</h1>") == 0
    zf, size, name = backup.export_zip(client.settings)
    data = zf.read()
    zf.close()
    z = zipfile.ZipFile(io.BytesIO(data))
    md = [n for n in z.namelist() if n.endswith(".md")][0]
    assert "# 題名" in z.read(md).decode("utf-8")
    assert client.get("/search?q=題名").text.count("題名") >= 1


def test_t9_05_preview_follows_the_same_rule(client):
    same = post(client, "/preview", {"body": "# 題名\n\n本文", "title": "題名", "seq": "1"})
    assert "<h1>" not in same.text and "本文" in same.text
    other = post(client, "/preview", {"body": "# 題名\n\n本文", "title": "別", "seq": "1"})
    assert "<h1>題名</h1>" in other.text
    # an empty title field: the title will be taken from the first heading, so it is hidden too
    empty = post(client, "/preview", {"body": "# 題名\n\n本文", "title": "", "seq": "1"})
    assert "<h1>" not in empty.text
    # no title sent (old pages): nothing hidden is not required, but it must not fail
    assert post(client, "/preview", {"body": "# 題名"}).status_code == 200
