"""Stage 3-2 without a browser: T3-09, T3-13 .. T3-15, T3-17, T3-18, the search text, format switch."""
import re
import sqlite3
from pathlib import Path

import pytest

from omoikane import importer
from pagehelp import WITH_TYPE
from omoikane.render import (RAW_CSP, IFRAME_SANDBOX, html_to_text, is_external_url, prepare_raw)

FIX = Path(__file__).parent.parent / "fixtures"
ORIGIN = {"origin": "http://localhost:8765"}

# The text of SPEC.md 7.1 item 3, copied here on purpose: the app's constant is checked against it.
SPEC_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; "
            "font-src data:; form-action 'none'; base-uri 'none'; "
            "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox")
SPEC_SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox"


def upload(client, name, data, paste=None):
    parts = [("files", (name, data if isinstance(data, bytes) else data.encode("utf-8")))] if name else []
    if paste is not None:
        parts.append(("paste", (None, paste.encode("utf-8"))))
    return client.post("/import", files=parts, headers=ORIGIN, follow_redirects=False)


def did(r):
    assert r.status_code == 303, r.text
    return r.headers["location"].rsplit("/", 1)[1]


def import_html(client, text, name="a.html", **form):
    d = did(upload(client, name, text))
    form.setdefault("mode", "new")
    if "type" in form:  # a kind by name: the form sends the ids of the kinds a new database starts with
        form["type_id"] = [{"リサーチ": 1, "Q&A": 2, "自炊": 3, "学習": 4}[form.pop("type")]]
    r = client.post(f"/import/{d}", data=form, headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def rows(data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    try:
        return c.execute(WITH_TYPE + " order by id").fetchall()
    finally:
        c.close()


# --- T3-09: information from the HTML --------------------------------------------

def test_html_info_from_the_interactive_fixture():
    text = (FIX / "interactive.html").read_text(encoding="utf-8")
    d = importer.parse_html(text)
    assert (d["title"], d["author"], d["types"], d["created_at"]) == ("対話型テスト資料", "Muse", ["リサーチ"], "2026-12-01")
    assert d["format"] == "html" and d["body"] == text and d["notes"] == []


def test_html_title_falls_back_to_h1_then_filename_then_untitled():
    assert importer.parse_html("<h1>見出し <b>1</b></h1>")["title"] == "見出し 1"
    assert importer.parse_html("<p>x", filename="メモ.html")["title"] == "メモ"
    assert importer.parse_html("<p>x")["title"] == "無題"
    # an SVG <title> is not the page title
    assert importer.parse_html("<svg><title>図</title></svg><h1>本題</h1>")["title"] == "本題"


def test_html_defaults_and_notes():
    d = importer.parse_html("<title>t</title>", now="2026-01-02T03:04:05+00:00")
    assert (d["author"], d["types"], d["created_at"]) == ("", [], "2026-01-02T03:04:05+00:00")
    d = importer.parse_html('<meta name="note-type" content="謎"><meta name="created" content="昨日"><title>t</title>')
    # the unknown kind name is kept for the confirmation screen (8-3); only the date is noted
    assert d["types"] == ["謎"] and len(d["notes"]) == 1


def test_paste_detection_and_files_by_extension(client, data_dir):
    d = did(upload(client, None, b"", paste="  <!DOCTYPE HTML>\n<title>貼り付け</title>"))
    assert 'value="貼り付け"' in client.get(f"/import/{d}").text
    # a .md file is Markdown even if it looks like HTML
    d = did(upload(client, "x.md", "<!doctype html><title>t</title>"))
    assert "/raw" not in client.get(f"/import/{d}").text


def test_html_is_stored_unchanged(client, data_dir):
    text = (FIX / "interactive.html").read_text(encoding="utf-8")
    pid = import_html(client, text.replace("\n", "\r\n"))
    (row,) = rows(data_dir)
    assert row["body"] == text and row["format"] == "html" and row["imported_at"]
    assert pid == row["id"]


# --- format switch on the confirmation screen (SPEC 5.1) -------------------------------

def post_format(client, d, fmt):
    return client.post(f"/import/{d}/format", data={"format": fmt}, headers=ORIGIN, follow_redirects=False)


def test_switch_markdown_to_html_and_back_keeps_the_text(client, data_dir):
    md = "---\ntitle: 題\nauthor: Muse\n---\n\n# 本文\n"
    d = did(upload(client, "a.md", md))
    assert post_format(client, d, "html").status_code == 303
    page = client.get(f"/import/{d}").text
    assert 'src="/import/%s/raw"' % d in page and 'value="html" checked' in page
    assert client.get(f"/import/{d}/raw").text == md  # the front matter is part of the text again
    assert post_format(client, d, "markdown").status_code == 303
    page = client.get(f"/import/{d}").text
    assert 'value="題"' in page and "/raw" not in page
    # saving after the round trip gives back the original text
    client.post(f"/import/{d}", data={"mode": "new"}, headers=ORIGIN)
    (row,) = rows(data_dir)
    assert row["format"] == "markdown" and row["body"] == "\n# 本文\n"


def test_switch_html_to_markdown_saves_markdown(client, data_dir):
    d = did(upload(client, "a.html", "<title>題</title><p>x</p>"))
    post_format(client, d, "markdown")
    client.post(f"/import/{d}", data={"mode": "new"}, headers=ORIGIN)
    (row,) = rows(data_dir)
    assert row["format"] == "markdown" and row["body"] == "<title>題</title><p>x</p>"


def test_switch_keeps_position_in_a_series_and_rejects_bad_values(client):
    first = did(client.post("/import", files=[("files", ("a.md", b"# A")), ("files", ("b.md", b"# B"))],
                            headers=ORIGIN, follow_redirects=False))
    post_format(client, first, "html")
    assert "（1 / 2）" in client.get(f"/import/{first}").text
    assert post_format(client, first, "pdf").status_code == 400
    assert post_format(client, "nope", "html").status_code == 404


def test_same_title_options_with_html(client, data_dir):
    md_id = client.post("/pages/new", data={"title": "同じ", "body": "元"}, headers=ORIGIN,
                        follow_redirects=False).headers["location"]
    # HTML draft against a Markdown page: no append
    d = did(upload(client, "a.html", "<title>同じ</title><p>新"))
    page = client.get(f"/import/{d}").text
    assert 'value="replace"' in page and 'value="append"' not in page
    r = client.post(f"/import/{d}", data={"mode": "append", "existing_id": md_id.rsplit("/", 1)[1],
                                          "existing_version": "1"}, headers=ORIGIN)
    assert r.status_code == 400
    # replace turns the page into an HTML page and keeps the title and created_at
    before = rows(data_dir)[0]
    d = did(upload(client, "a.html", "<title>同じ</title><p>新"))
    client.post(f"/import/{d}", data={"mode": "replace", "existing_id": md_id.rsplit("/", 1)[1],
                                      "existing_version": "1"}, headers=ORIGIN)
    (row,) = rows(data_dir)
    assert row["format"] == "html" and row["body"] == "<title>同じ</title><p>新"
    assert row["created_at"] == before["created_at"] and row["version"] == 2
    assert "新" in row["search_text"]


# --- T3-13 .. T3-15: isolated delivery ------------------------------------------------

def test_constants_match_the_spec():
    assert RAW_CSP == SPEC_CSP and IFRAME_SANDBOX == SPEC_SANDBOX


def test_raw_headers_for_page_and_draft(client):
    text = (FIX / "interactive.html").read_text(encoding="utf-8")
    d = did(upload(client, "a.html", text))
    pid = import_html(client, text)
    for url in (f"/pages/{pid}/raw", f"/import/{d}/raw"):
        r = client.get(url)
        assert r.status_code == 200 and r.headers["content-type"] == "text/html; charset=utf-8"
        assert r.headers["content-security-policy"] == SPEC_CSP
        assert r.headers["referrer-policy"] == "no-referrer"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-dns-prefetch-control"] == "off"
        assert r.headers["cache-control"] == "no-store"
    # the HEAD-less error answers carry the same headers, not the app's
    for url in ("/pages/999/raw", "/import/none/raw"):
        r = client.get(url)
        assert r.status_code == 404 and r.headers["content-security-policy"] == SPEC_CSP


def test_iframe_attributes_and_parent_csp(client):
    pid = import_html(client, "<title>t</title><p>x")
    d = did(upload(client, "a.html", "<title>u</title>"))
    for url, src in ((f"/pages/{pid}", f"/pages/{pid}/raw"), (f"/import/{d}", f"/import/{d}/raw")):
        r = client.get(url)
        (tag,) = re.findall(r"<iframe[^>]*>", r.text)
        assert f'src="{src}"' in tag and f'sandbox="{SPEC_SANDBOX}"' in tag
        assert "srcdoc" not in tag and "allow-same-origin" not in r.text
        assert "frame-src 'self'" in r.headers["content-security-policy"]
    # the page itself is not put into the app's page
    assert "<p>x" not in client.get(f"/pages/{pid}").text


def test_markdown_and_trash_have_no_raw(client):
    r = client.post("/pages/new", data={"title": "m", "body": "b"}, headers=ORIGIN, follow_redirects=False)
    assert client.get(r.headers["location"] + "/raw").status_code == 404


def test_direct_open_goes_to_the_page_and_without_header_is_served_with_csp(client):
    pid = import_html(client, "<title>t</title><script>1</script>")
    r = client.get(f"/pages/{pid}/raw", headers={"sec-fetch-dest": "document"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/pages/{pid}"
    assert "<script>" not in r.text and r.headers["content-security-policy"] == SPEC_CSP
    d = did(upload(client, "a.html", "<title>u</title>"))
    r = client.get(f"/import/{d}/raw", headers={"sec-fetch-dest": "document"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/import/{d}"
    for dest in ("iframe", None):
        r = client.get(f"/pages/{pid}/raw", headers={"sec-fetch-dest": dest} if dest else {})
        assert r.status_code == 200 and "<script>1</script>" in r.text
        assert r.headers["content-security-policy"] == SPEC_CSP


def test_raw_trashed_page_still_served_for_its_view(client):
    pid = import_html(client, "<title>t</title><p>x")
    client.post(f"/pages/{pid}/trash", data={"version": "1"}, headers=ORIGIN)
    assert client.get(f"/pages/{pid}/raw").status_code == 200


# --- T3-17: the changes made while sending ----------------------------------------------

def test_prepare_raw_changes_only_external_link_and_a():
    src = (FIX / "interactive.html").read_text(encoding="utf-8")
    out = prepare_raw(src)
    assert "preconnect" not in out and "fonts.googleapis.com" not in out
    assert '<link rel="icon" href="data:,">' in out  # not external: stays
    assert ('<a id="ext" href="http://external.invalid/source" target="_blank" '
            'rel="noopener noreferrer">') in out
    assert '<a id="inpage" href="#s1">' in out and '<a id="toc1" href="#s1">' in out
    # everything else is byte for byte the same
    removed = re.sub(r"<link[^>]*(googleapis|gstatic)[^>]*>", "", src)
    assert out == removed.replace('<a id="ext" href="http://external.invalid/source">',
                                  '<a id="ext" href="http://external.invalid/source" target="_blank" rel="noopener noreferrer">')


@pytest.mark.parametrize("href,external", [
    ("https://x.example/", True), ("HTTPS://X.example/", True), ("http://x/", True), ("//x.example/p", True),
    ("  https://x/", True), ("ht\ttps://x/", True), ("\nhttps://x/", True), ("/\\x.example", True),
    ("\\\\x.example", True), ("#top", False), ("#", False), ("", False), ("page.html", False),
    ("/pages/1", False), ("mailto:a@b.c", False), ("data:text/html,x", False), ("javascript:void(0)", False),
])
def test_external_url_judgement(href, external):
    assert is_external_url(href) is external


def test_prepare_raw_rewrites_a_with_existing_target_and_rel():
    out = prepare_raw('<a href="https://x/" target="_self" rel="opener" class="c">x</a>')
    assert out == '<a href="https://x/" class="c" target="_blank" rel="noopener noreferrer">x</a>'
    assert prepare_raw('<a href="//x/" onclick="a&quot;b">').startswith('<a href="//x/" onclick="a&quot;b" target')


def test_prepare_raw_leaves_text_inside_script_style_and_comments():
    src = ('<script>var s = \'<a href="https://x/">\'; var l = \'<link href="https://y/">\';</script>'
           '<style>/* <a href="https://x/"> */</style><!-- <a href="https://x/"> -->')
    assert prepare_raw(src) == src


def test_prepare_raw_removes_link_with_any_attributes_and_keeps_line_positions():
    src = 'a\n<LINK rel="stylesheet"\n   href="https://x/s.css">\n<p>b</p>\n<link href=\'//y/\' rel=preconnect>\nz'
    assert prepare_raw(src) == "a\n\n<p>b</p>\n\nz"
    assert prepare_raw("<p>変更なし</p>") == "<p>変更なし</p>"


def test_stored_original_is_not_changed_by_delivery(client, data_dir):
    src = (FIX / "interactive.html").read_text(encoding="utf-8")
    pid = import_html(client, src)
    served = client.get(f"/pages/{pid}/raw").text
    assert served != src and "preconnect" not in served
    assert rows(data_dir)[0]["body"] == src


# --- search text (IMPLEMENTATION 2.10) ---------------------------------------------------

def test_html_to_text():
    src = ('<html><head><title>題名</title><style>.cssword{}</style><script>var jsword=1</script></head>'
           '<body><template><p>tmpword</p></template><noscript>nsword</noscript>'
           '<p>視線<strong>入力</strong>の<span>話</span></p><table><tr><td>セルA</td><td>セルB</td></tr></table>'
           '<ul><li>一</li><li>二</li></ul><p>a&amp;b 　 c</p></body></html>')
    text = html_to_text(src)
    assert "視線入力の話" in text.split("\n")
    assert {"セルA", "セルB", "一", "二"} <= set(text.split("\n"))
    for hidden in ("題名", "cssword", "jsword", "tmpword", "nsword"):
        assert hidden not in text
    assert "a&b c" in text


def test_search_text_saved_for_html(client, data_dir):
    import_html(client, "<title>題</title><style>.cssword{}</style><p>視線<b>入力</b></p><script>jsword</script>")
    st = rows(data_dir)[0]["search_text"]
    assert "視線入力" in st and "題" in st and "cssword" not in st and "jsword" not in st


# --- T3-18: replace the file ------------------------------------------------------------

def replace(client, pid, version, name="n.html", data="<title>別</title><p>新しい"):
    return client.post(f"/pages/{pid}/replace?version={version}", headers=ORIGIN,
                       files=[("files", (name, data.encode("utf-8") if isinstance(data, str) else data))],
                       follow_redirects=False)


def test_replace_changes_body_only(client, data_dir):
    pid = import_html(client, "<title>元題</title><p>古い</p>", author="自分", type="学習")
    before = rows(data_dir)[0]
    r = replace(client, pid, 1)
    assert r.status_code == 303 and r.headers["location"] == f"/pages/{pid}"
    row = rows(data_dir)[0]
    assert row["body"] == "<title>別</title><p>新しい" and row["version"] == 2
    assert (row["title"], row["author"], row["type"], row["created_at"]) == ("元題", "自分", "学習", before["created_at"])
    assert "新しい" in row["search_text"] and "古い" not in row["search_text"] and "元題" in row["search_text"]
    assert row["imported_at"] >= before["imported_at"]


@pytest.mark.parametrize("name", ["n.md", "n.txt", "n.pdf", "n"])
def test_replace_refuses_non_html(client, data_dir, name):
    pid = import_html(client, "<p>古い")
    r = replace(client, pid, 1, name=name)
    assert r.status_code == 400 and "置き換え" in r.text
    assert rows(data_dir)[0]["body"] == "<p>古い" and rows(data_dir)[0]["version"] == 1


def test_replace_refuses_bad_encoding_markdown_pages_trash_and_stale_version(client, data_dir):
    pid = import_html(client, "<p>古い")
    assert replace(client, pid, 1, data=(FIX / "sjis.md").read_bytes()).status_code == 400
    assert replace(client, pid, 1, data="<p>x".encode("shift_jis") + "あ".encode("shift_jis")).status_code == 400
    mid = int(client.post("/pages/new", data={"title": "m", "body": "b"}, headers=ORIGIN,
                          follow_redirects=False).headers["location"].rsplit("/", 1)[1])
    assert replace(client, mid, 1).status_code == 404
    assert replace(client, pid, 5).status_code == 409  # stale version
    client.post(f"/pages/{pid}/trash", data={"version": "1"}, headers=ORIGIN)
    assert replace(client, pid, 2).status_code == 400
    assert rows(data_dir)[0]["body"] == "<p>古い"


def test_replace_needs_exactly_one_file(client):
    pid = import_html(client, "<p>古い")
    r = client.post(f"/pages/{pid}/replace?version=1", headers=ORIGIN,
                    files=[("files", ("a.html", b"<p>1")), ("files", ("b.html", b"<p>2"))])
    assert r.status_code == 400
    r = client.post(f"/pages/{pid}/replace?version=1", headers=ORIGIN,
                    files=[("paste", (None, b"<p>1"))])
    assert r.status_code == 400


# --- information edit (SPEC 5.2) -------------------------------------------------------

def test_html_info_edit_keeps_the_body(client, data_dir):
    pid = import_html(client, "<title>元</title><p>本文")
    page = client.get(f"/pages/{pid}/edit")
    assert page.status_code == 200 and 'name="body"' not in page.text
    r = client.post(f"/pages/{pid}/edit", headers=ORIGIN, follow_redirects=False,
                    data={"version": "1", "title": "新題", "author": "私", "type": "Q&A", "body": "改ざん"})
    assert r.status_code == 303
    row = rows(data_dir)[0]
    # An edit does not touch the kinds (8-2): a stray `type` field is ignored.
    assert (row["title"], row["author"], row["type"], row["body"], row["version"]) == (
        "新題", "私", "未分類", "<title>元</title><p>本文", 2)
    qa = sqlite3.connect(data_dir / "notes.db").execute("SELECT id FROM types WHERE name='Q&A'").fetchone()[0]
    r = client.post(f"/pages/{pid}/types", headers=ORIGIN, follow_redirects=False,
                    data={"version": "2", "type_id": str(qa)})
    assert r.status_code == 303
    row = rows(data_dir)[0]
    assert (row["type"], row["body"], row["version"]) == ("Q&A", "<title>元</title><p>本文", 3)
    assert "新題" in row["search_text"] and "本文" in row["search_text"]


def test_html_info_edit_conflict_shows_latest(client, data_dir):
    pid = import_html(client, "<p>本文")
    data = {"version": "1", "title": "A", "author": "", "type": "未分類"}
    assert client.post(f"/pages/{pid}/edit", data=data, headers=ORIGIN).status_code in (200, 303)
    r = client.post(f"/pages/{pid}/edit", data={**data, "title": "B"}, headers=ORIGIN)
    assert r.status_code == 409 and "自分の内容で保存" in r.text
    assert rows(data_dir)[0]["title"] == "A"


def test_view_html_page_and_index(client):
    pid = import_html(client, "<title>t</title><p>x")
    text = client.get(f"/pages/{pid}").text
    assert f'src="/pages/{pid}/raw"' in text and "ファイルを置き換える" in text and "情報を編集" in text
    # v1.2: "/" is the home screen; it lists the page and no longer shows a page's content
    home = client.get("/").text
    assert f'href="/pages/{pid}"' in home and "<iframe" not in home
