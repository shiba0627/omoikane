"""Stage 8-2: managing kinds and attaching them to pages (TEST.md T8-20 to T8-29)."""
import sqlite3
from html import unescape

import pytest

from pagehelp import WITH_TYPE

ORIGIN = {"origin": "http://localhost:8765"}


def post(client, url, data=None):
    return client.post(url, data=data or {}, headers=ORIGIN, follow_redirects=False)


def db(data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def kind_id(data_dir, name):
    c = db(data_dir)
    try:
        return c.execute("SELECT id FROM types WHERE name=?", (name,)).fetchone()[0]
    finally:
        c.close()


def names(data_dir):
    c = db(data_dir)
    try:
        return [r[0] for r in c.execute("SELECT name FROM types ORDER BY position, id")]
    finally:
        c.close()


def new_page(client, title="題", body="本文", type="未分類"):
    r = post(client, "/pages/new", {"title": title, "type": type, "author": "", "body": body})
    assert r.status_code == 303
    return int(r.headers["location"].rsplit("/", 1)[1])


def page_row(data_dir, pid):
    c = db(data_dir)
    try:
        return c.execute(WITH_TYPE + " WHERE id=?", (pid,)).fetchone()
    finally:
        c.close()


def html_page(data_dir, client, body="<title>H</title><p>原本"):
    # Insert an HTML page directly (the import screens are not what is tested here).
    c = db(data_dir)
    with c:
        cur = c.execute("INSERT INTO pages (title, format, body, search_text, version, created_at, updated_at) "
                        "VALUES ('H', 'html', ?, 'h', 1, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
                        (body,))
    c.close()
    return cur.lastrowid


# --- T8-20 / T8-21: adding, the name rules --------------------------------------------------

def test_t8_20_add_and_list_in_order(client, data_dir):
    assert post(client, "/types", {"name": "新しい"}).status_code == 303
    assert post(client, "/types", {"name": "もう一つ"}).status_code == 303
    assert names(data_dir) == ["リサーチ", "Q&A", "自炊", "学習", "新しい", "もう一つ"]
    html = client.get("/types").text
    pos = [html.index(f'value="{n}"') for n in ("学習", "新しい", "もう一つ")]
    assert pos == sorted(pos)


@pytest.mark.parametrize("name", [
    "", "   ", "あ" * 21, "a,b", "a，b", "a\nb", "a\x00b", "a\x07b", "未分類", " 未分類 ",
    "Ｑ＆Ａ", "q&a", "Q&A", "ＲＥＳＥＡＲＣＨ".replace("ＲＥＳＥＡＲＣＨ", "自炊 "),
])
def test_t8_21_refused_with_a_reason(client, data_dir, name):
    before = names(data_dir)
    r = post(client, "/types", {"name": name})
    assert r.status_code == 400 and "エラー：" in r.text
    assert names(data_dir) == before


def test_t8_21_twenty_chars_and_trimming_pass(client, data_dir):
    assert post(client, "/types", {"name": "あ" * 20}).status_code == 303
    assert post(client, "/types", {"name": "  余白  "}).status_code == 303
    assert "あ" * 20 in names(data_dir) and "余白" in names(data_dir)
    assert post(client, "/types", {"name": "ａｂｃ"}).status_code == 303
    assert post(client, "/types", {"name": "ABC"}).status_code == 400  # width and case only


# --- T8-22: rename ----------------------------------------------------------------------------

def test_t8_22_rename_changes_no_page(client, data_dir):
    a = new_page(client, type="自炊")
    h = html_page(data_dir, client)
    c = db(data_dir)
    with c:
        c.execute("INSERT INTO page_types VALUES (?, ?)", (h, kind_id(data_dir, "自炊")))
    c.close()
    t = new_page(client, title="ごみ", type="自炊")
    assert post(client, f"/pages/{t}/trash", {"version": 1}).status_code == 303
    before = {p: dict(page_row(data_dir, p)) for p in (a, h, t)}
    assert post(client, f"/types/{kind_id(data_dir, '自炊')}/rename", {"name": "料理"}).status_code == 303
    for p in (a, h, t):
        after = dict(page_row(data_dir, p))
        assert after.pop("type") == "料理" and before[p].pop("type") == "自炊"
        assert after == before[p]  # version, updated_at, body, search_text: all the same
    # renaming to a clash is refused; renaming to itself (other case) is fine
    assert post(client, f"/types/{kind_id(data_dir, '料理')}/rename", {"name": "学習"}).status_code == 400
    assert post(client, f"/types/{kind_id(data_dir, '料理')}/rename", {"name": "ＲＥ料理"}).status_code == 303
    assert post(client, "/types/9999/rename", {"name": "x"}).status_code == 404


# --- T8-23 / T8-13: delete ---------------------------------------------------------------------

def test_t8_23_delete_keeps_pages(client, data_dir):
    a = new_page(client, type="自炊")
    b = new_page(client, title="2", type="自炊")
    post(client, f"/pages/{b}/types", {"version": 1, "type_id": [kind_id(data_dir, "自炊"), kind_id(data_dir, "学習")]})
    t = new_page(client, title="ごみ", type="自炊")
    post(client, f"/pages/{t}/trash", {"version": 1})
    sid = kind_id(data_dir, "自炊")
    confirm = client.get(f"/types/{sid}/delete").text
    assert "3ページ" in confirm and "ゴミ箱を含めて" in confirm
    before = {p: dict(page_row(data_dir, p)) for p in (a, b, t)}
    assert client.get(f"/types/{sid}/delete").status_code == 200 and "自炊" in names(data_dir)  # GET changes nothing
    assert post(client, f"/types/{sid}/delete").status_code == 303
    assert "自炊" not in names(data_dir)
    for p, want in ((a, "未分類"), (b, "学習"), (t, "未分類")):
        row = dict(page_row(data_dir, p))
        assert row.pop("type") == want
        before[p].pop("type")
        assert row == before[p]
    # restoring from the trash does not bring the kind back
    post(client, f"/pages/{t}/restore", {"version": before[t]["version"]})
    assert page_row(data_dir, t)["type"] == "未分類"
    assert post(client, "/types/9999/delete").status_code == 404


# --- T8-24 / T8-25: attach and detach ----------------------------------------------------------

@pytest.mark.parametrize("fmt", ["markdown", "html"])
def test_t8_24_t8_25_attach_detach(client, data_dir, fmt):
    pid = new_page(client) if fmt == "markdown" else html_page(data_dir, client)
    c = db(data_dir)
    with c:  # an old date, so that "updated" can be seen within the same second
        c.execute("UPDATE pages SET updated_at='2026-01-01T00:00:00+00:00' WHERE id=?", (pid,))
    c.close()
    before = dict(page_row(data_dir, pid))
    ids = [kind_id(data_dir, "学習"), kind_id(data_dir, "自炊")]
    r = post(client, f"/pages/{pid}/types", {"version": 1, "type_id": ids})
    assert r.status_code == 303 and r.headers["location"] == f"/pages/{pid}"
    row = dict(page_row(data_dir, pid))
    assert row["type"] == "自炊、学習"  # position order, not the order sent
    assert row["version"] == 2 and row["updated_at"] > before["updated_at"]
    assert row["body"] == before["body"] and row["search_text"] == before["search_text"]
    html = client.get(f"/pages/{pid}").text
    assert "自炊、学習" in html and html.count("checked") == 2
    # a stale version is a conflict and changes nothing
    r = post(client, f"/pages/{pid}/types", {"version": 1, "type_id": ids[:1]})
    assert r.status_code == 409 and dict(page_row(data_dir, pid)) == row
    # none at all: 未分類
    assert post(client, f"/pages/{pid}/types", {"version": 2}).status_code == 303
    row = dict(page_row(data_dir, pid))
    assert row["type"] == "未分類" and row["version"] == 3
    assert "未分類" in client.get(f"/pages/{pid}").text


def test_attach_to_missing_page_and_bad_input(client, data_dir):
    assert post(client, "/pages/999/types", {"version": 1}).status_code == 404
    pid = new_page(client)
    assert post(client, f"/pages/{pid}/types", {"version": "x"}).status_code == 422
    assert post(client, f"/pages/{pid}/types", {"version": 1, "type_id": "abc"}).status_code == 422
    assert page_row(data_dir, pid)["version"] == 1


def test_trashed_page_refuses_kinds(client, data_dir):
    pid = new_page(client, type="自炊")
    post(client, f"/pages/{pid}/trash", {"version": 1})
    before = dict(page_row(data_dir, pid))
    r = post(client, f"/pages/{pid}/types", {"version": before["version"], "type_id": [kind_id(data_dir, "学習")]})
    assert r.status_code == 409 and "ゴミ箱にあるページの種類は変えられません" in r.text
    assert dict(page_row(data_dir, pid)) == before
    assert "種類を付け外しする" not in client.get(f"/pages/{pid}").text


def test_edit_does_not_touch_kinds(client, data_dir):
    pid = new_page(client)
    post(client, f"/pages/{pid}/types", {"version": 1, "type_id": [kind_id(data_dir, "学習"), kind_id(data_dir, "自炊")]})
    r = post(client, f"/pages/{pid}/edit", {"version": 2, "title": "新", "author": "", "body": "x", "type": "Q&A"})
    assert r.status_code == 303 and page_row(data_dir, pid)["type"] == "自炊、学習"
    assert 'id="f-type"' not in client.get(f"/pages/{pid}/edit").text


# --- T8-26: a kind deleted while the page was open ----------------------------------------------

def test_t8_26_deleted_kind_is_skipped_and_told(client, data_dir):
    pid = new_page(client)
    old_screen = [kind_id(data_dir, "学習"), kind_id(data_dir, "自炊")]
    post(client, f"/types/{old_screen[1]}/delete")  # someone else deletes 自炊
    r = post(client, f"/pages/{pid}/types", {"version": 1, "type_id": old_screen})
    assert r.status_code == 303 and r.headers["location"] == f"/pages/{pid}?notice=skipped_types"
    assert "自炊" not in r.headers["location"]  # a fixed word only, no free text in the address
    assert page_row(data_dir, pid)["type"] == "学習"
    html = client.get(r.headers["location"]).text
    assert "削除された種類は付けませんでした" in html
    assert "削除された種類" not in client.get(f"/pages/{pid}?notice=<b>x</b>").text  # unknown values: nothing
    assert "<b>x</b>" not in client.get(f"/pages/{pid}?notice=<b>x</b>").text


# --- T8-27: hostile names -----------------------------------------------------------------------

HOSTILE = '<script>alert(1)</script>"&'


def test_t8_27_names_are_shown_as_text(client, data_dir):
    assert post(client, "/types", {"name": HOSTILE[:20]}).status_code == 303
    name = HOSTILE[:20]
    kid = kind_id(data_dir, name)
    pid = new_page(client, title="見出しだけ")
    post(client, f"/pages/{pid}/types", {"version": 1, "type_id": kid})
    for url in ("/types", f"/types/{kid}/delete", f"/pages/{pid}", f"/pages/{pid}/edit", "/", "/trash", "/search"):
        html = client.get(url).text
        assert "<script>alert(1)" not in html, url
    assert "&lt;script&gt;" in client.get("/types").text
    assert "&lt;script&gt;" in client.get(f"/pages/{pid}").text
    assert "&lt;script&gt;" in client.get("/").text  # the list shows the page's kinds
    assert "&lt;script&gt;" in client.get("/search").text
    # an error screen echoes the refused text; it is escaped too
    r = post(client, "/types", {"name": HOSTILE})
    assert r.status_code == 400 and "<script>alert(1)" not in r.text and "&lt;script&gt;" in r.text
    assert unescape("&lt;b&gt;") == "<b>"
    assert "<b>テスト</b>" not in client.get("/types").text


# --- T8-28: Origin ------------------------------------------------------------------------------

@pytest.mark.parametrize("headers", [{}, {"origin": "null"}, {"origin": "http://evil.example"}])
def test_t8_28_posts_need_an_origin(client, data_dir, headers):
    pid = new_page(client)
    sid = kind_id(data_dir, "自炊")
    before = (names(data_dir), dict(page_row(data_dir, pid)))
    for url, data in (("/types", {"name": "悪"}), (f"/types/{sid}/rename", {"name": "悪"}),
                      (f"/types/{sid}/delete", {}), (f"/pages/{pid}/types", {"version": 1, "type_id": sid})):
        r = client.post(url, data=data, headers=headers, follow_redirects=False)
        assert r.status_code == 403, url
    assert (names(data_dir), dict(page_row(data_dir, pid))) == before


# --- T8-29: counts -------------------------------------------------------------------------------

def test_t8_29_counts_and_labels(client, data_dir):
    new_page(client, type="自炊")
    t = new_page(client, title="ごみ", type="自炊")
    post(client, f"/pages/{t}/trash", {"version": 1})
    html = client.get("/types").text
    assert "ゴミ箱を含む" in html
    row = html[html.index("rn-%d" % kind_id(data_dir, "自炊")):]
    assert "2ページ（ゴミ箱を含む）" in row
    # The sidebar's own counts (trash excluded) come with 8-4; this screen counts the trash.
    assert "ゴミ箱のページを含む数" in html
