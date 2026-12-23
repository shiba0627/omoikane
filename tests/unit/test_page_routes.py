import re
from pagehelp import WITH_TYPE
import sqlite3

import pytest

ORIGIN = {"origin": "http://localhost:8765"}


def post(client, url, data=None, **kw):
    return client.post(url, data=data or {}, headers=ORIGIN, follow_redirects=False, **kw)


def new_page(client, **over):
    data = {"title": "題", "type": "自炊", "author": "Muse", "body": "本文"}
    data.update(over)
    r = post(client, "/pages/new", data)
    assert r.status_code == 303
    return int(r.headers["location"].rsplit("/", 1)[1])


def db_row(data_dir, pid):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    try:
        return c.execute(WITH_TYPE + " where id=?", (pid,)).fetchone()
    finally:
        c.close()


def test_t2_02_view_has_preview_only(client):
    pid = new_page(client, body="# 見出し\n\n本文")
    html = client.get(f"/pages/{pid}").text
    assert "<textarea" not in html and "<h1>見出し</h1>" in html


def test_edit_page_has_editor_and_preview(client):
    pid = new_page(client, body="# 見出し")
    html = client.get(f"/pages/{pid}/edit").text
    assert "<textarea" in html and 'id="preview"' in html and "<h1>見出し</h1>" in html


def test_index_is_the_home_screen(client):
    # v1.2 (SPEC 5.9): "/" guides to the import when empty; afterwards it lists pages, not their text
    assert "ページはまだありません" in client.get("/").text
    pid = new_page(client, title="最新のページ", body="本文だよ")
    html = client.get("/").text
    assert "最新のページ" in html and f'href="/pages/{pid}"' in html and "本文だよ" not in html


def test_crlf_posts_are_stored_as_lf(client, data_dir):
    pid = new_page(client, body="a\r\nb\r\n\r\nc")
    assert db_row(data_dir, pid)["body"] == "a\nb\n\nc"


@pytest.mark.parametrize("body", ["\n\n本文", "\n本文\n", "本文\n\n\n", "\n"])
def test_leading_newlines_survive_textarea_parsing(client, data_dir, body):
    pid = new_page(client, body=body)
    html = client.get(f"/pages/{pid}/edit").text
    m = re.search(r'<textarea name="body"[^>]*>(.*?)</textarea>', html, re.S)
    # HTML parsers drop exactly one newline right after <textarea>; the page adds one.
    assert m.group(1)[1:] == body if m.group(1).startswith("\n") else False


def test_t2_08_stale_save_is_409_with_both_contents(client, data_dir):
    pid = new_page(client)
    ok = post(client, f"/pages/{pid}/edit", {"version": 1, "title": "A", "type": "自炊", "author": "", "body": "先の保存"})
    assert ok.status_code == 303
    r = post(client, f"/pages/{pid}/edit", {"version": 1, "title": "B", "type": "自炊", "author": "", "body": "後の保存"})
    assert r.status_code == 409
    assert "先の保存" in r.text and "後の保存" in r.text
    assert db_row(data_dir, pid)["body"] == "先の保存"


def test_t2_09_keep_mine_uses_latest_version_and_can_conflict_again(client, data_dir):
    pid = new_page(client)
    post(client, f"/pages/{pid}/edit", {"version": 1, "title": "A", "type": "自炊", "author": "", "body": "先"})
    own = {"title": "B", "type": "自炊", "author": "", "body": "自分"}
    r = post(client, f"/pages/{pid}/edit", {"version": 1, **own})
    assert r.status_code == 409
    latest = int(re.search(r'name="version" value="(\d+)"', r.text).group(1))
    assert latest == 2
    # someone else saves in the meantime -> the "keep mine" save conflicts again
    post(client, f"/pages/{pid}/edit", {"version": 2, "title": "C", "type": "自炊", "author": "", "body": "第三者"})
    again = post(client, f"/pages/{pid}/edit", {"version": latest, **own})
    assert again.status_code == 409 and db_row(data_dir, pid)["body"] == "第三者"
    latest = int(re.search(r'name="version" value="(\d+)"', again.text).group(1))
    done = post(client, f"/pages/{pid}/edit", {"version": latest, **own})
    assert done.status_code == 303
    row = db_row(data_dir, pid)
    assert row["body"] == "自分" and row["version"] == latest + 1


def test_rebase_shows_latest_in_editor_and_own_for_reference(client):
    pid = new_page(client)
    post(client, f"/pages/{pid}/edit", {"version": 1, "title": "A", "type": "自炊", "author": "", "body": "最新の本文"})
    r = post(client, f"/pages/{pid}/edit/rebase", {"title": "B", "type": "自炊", "author": "", "body": "自分の本文"})
    assert r.status_code == 200
    assert "最新の本文" in r.text and "自分の本文" in r.text and "data-unsaved" in r.text
    assert 'name="version" value="2"' in r.text


def test_trash_and_restore_check_version(client, data_dir):
    pid = new_page(client)
    assert post(client, f"/pages/{pid}/trash", {"version": 5}).status_code == 409
    assert db_row(data_dir, pid)["deleted_at"] is None
    assert post(client, f"/pages/{pid}/trash", {"version": 1}).status_code == 303
    assert "題" in client.get("/trash").text
    assert client.get("/").text.count("題") == 0 or "ページはまだありません" in client.get("/").text
    assert post(client, f"/pages/{pid}/restore", {"version": 1}).status_code == 409
    assert post(client, f"/pages/{pid}/restore", {"version": 2}).status_code == 303
    assert db_row(data_dir, pid)["deleted_at"] is None


def test_preview_endpoint_echoes_seq_and_sanitizes(client):
    r = post(client, "/preview", {"body": "$x$\r\n<script>1</script>", "seq": "7"})
    assert r.status_code == 200 and r.headers["x-preview-seq"] == "7"
    assert "math-inline" in r.text and "<script" not in r.text


def test_unknown_page_and_bad_type(client):
    assert client.get("/pages/999").status_code == 404
    assert client.get("/pages/999/edit").status_code == 404
    assert post(client, "/pages/new", {"title": "x", "type": "謎", "body": "x"}).status_code == 400
