"""v1.2 5.10: empty the trash (T9-30 .. T9-36)."""
import re
import sqlite3

import pytest

import backuphelp as bh
from omoikane import backup, db, pages

ORIGIN = {"origin": "http://localhost:8765"}


def post(client, url, data=None, headers=ORIGIN):
    return client.post(url, data=data or {}, headers=headers, follow_redirects=False)


def new_page(client, title, type_="未分類"):
    r = post(client, "/pages/new", {"title": title, "type": type_, "author": "", "body": f"{title}の本文"})
    return int(r.headers["location"].rsplit("/", 1)[1])


def version(client, pid):
    c = db.connect(client.settings.db_path)
    try:
        return c.execute("SELECT version FROM pages WHERE id=?", (pid,)).fetchone()[0]
    finally:
        c.close()


def trash(client, pid):
    assert post(client, f"/pages/{pid}/trash", {"version": version(client, pid)}).status_code == 303


def restore(client, pid):
    assert post(client, f"/pages/{pid}/restore", {"version": version(client, pid)}).status_code == 303


def digest_of(html):
    return re.search(r'name="digest" value="([0-9a-f]+)"', html).group(1)


def table(client, sql):
    c = db.connect(client.settings.db_path)
    try:
        return [tuple(r) for r in c.execute(sql)]
    finally:
        c.close()


@pytest.fixture
def world(client):
    keep = new_page(client, "残る", "自炊")
    gone1 = new_page(client, "消える1", "自炊")
    gone2 = new_page(client, "消える2", "学習")
    trash(client, gone1)
    trash(client, gone2)
    return client, keep, gone1, gone2


def test_t9_30_button_is_disabled_when_empty(client):
    html = client.get("/trash").text
    assert 'id="empty-trash" disabled' in html and 'href="/trash/empty"' not in html
    assert post(client, "/trash/empty", {"digest": "x"}).status_code in (303, 409)
    assert client.get("/trash/empty", follow_redirects=False).status_code == 303   # nothing to confirm
    assert table(client, "SELECT count(*) FROM pages") == [(0,)]


def test_t9_31_confirmation_screen(world):
    client, keep, g1, g2 = world
    assert 'href="/trash/empty"' in client.get("/trash").text
    before = table(client, "SELECT id, version, deleted_at FROM pages ORDER BY id")
    html = client.get("/trash/empty").text
    assert "ゴミ箱の2件を完全に消します。元に戻せません。" in html
    assert "最後にバックアップを作った日時：まだ作っていません" in html
    assert 'href="/trash"' in html and 'id="cancel-empty"' in html
    # GET changes nothing; following "cancel" changes nothing
    client.get("/trash")
    assert table(client, "SELECT id, version, deleted_at FROM pages ORDER BY id") == before
    # the date of the last backup is shown
    assert post(client, "/data/backup").status_code == 303
    html = client.get("/trash/empty").text
    assert re.search(r"最後にバックアップを作った日時：\d{4}-\d\d-\d\d \d\d:\d\d", html)


def test_t9_32_what_goes_and_what_stays(world):
    client, keep, g1, g2 = world
    types_before = table(client, "SELECT * FROM types ORDER BY id")
    kept_before = table(client, f"SELECT * FROM pages WHERE id={keep}")
    kept_kinds = table(client, f"SELECT * FROM page_types WHERE page_id={keep}")
    html = client.get("/trash/empty").text
    r = post(client, "/trash/empty", {"digest": digest_of(html)})
    assert r.status_code == 303 and r.headers["location"] == "/trash?emptied=2"
    assert "ゴミ箱の2件を完全に消しました" in client.get(r.headers["location"]).text
    assert table(client, "SELECT id FROM pages ORDER BY id") == [(keep,)]
    assert table(client, "SELECT * FROM page_types WHERE page_id NOT IN (SELECT id FROM pages)") == []
    assert table(client, f"SELECT * FROM page_types WHERE page_id IN ({g1},{g2})") == []
    assert table(client, f"SELECT * FROM pages WHERE id={keep}") == kept_before
    assert table(client, f"SELECT * FROM page_types WHERE page_id={keep}") == kept_kinds
    assert table(client, "SELECT * FROM types ORDER BY id") == types_before   # 学習 has 0 pages now, and stays
    # gone from the trash, from search, from the home screen
    assert "消える" not in client.get("/trash").text
    found = client.get("/search?q=消える").text
    assert f'href="/pages/{g1}' not in found and f'href="/pages/{g2}' not in found and "条件に合うページはありません" in found
    assert "消える" not in client.get("/").text and "ゴミ箱に0件" in client.get("/").text


def test_t9_33_changed_trash_is_not_deleted(world):
    client, keep, g1, g2 = world
    for change in ("add", "restore", "restore_and_trash_again"):
        digest = digest_of(client.get("/trash/empty").text)
        n = table(client, "SELECT count(*) FROM pages WHERE deleted_at IS NOT NULL")[0][0]
        if change == "add":
            trash(client, keep)
        elif change == "restore":
            restore(client, g1)
        else:
            restore(client, g2)
            trash(client, g2)
        pages_before = table(client, "SELECT id, version, deleted_at FROM pages ORDER BY id")
        r = post(client, "/trash/empty", {"digest": digest})
        assert r.status_code == 409, change
        assert "何も消していません" in r.text and "ゴミ箱の" in r.text
        assert table(client, "SELECT id, version, deleted_at FROM pages ORDER BY id") == pages_before
        new_n = table(client, "SELECT count(*) FROM pages WHERE deleted_at IS NOT NULL")[0][0]
        assert f"ゴミ箱の{new_n}件を完全に消します" in r.text
        # and the new screen's digest works
        assert digest_of(r.text) == pages.trash_fingerprint(db.connect(client.settings.db_path))[1]
    # confirming again with the screen's own digest now deletes exactly what it showed
    r = post(client, "/trash/empty", {"digest": digest_of(client.get("/trash/empty").text)})
    assert r.status_code == 303


def test_t9_33_wrong_digest_or_none(world):
    client, *_ = world
    before = table(client, "SELECT * FROM pages ORDER BY id")
    assert post(client, "/trash/empty", {"digest": "0" * 64}).status_code == 409
    assert post(client, "/trash/empty", {}).status_code == 409
    assert table(client, "SELECT * FROM pages ORDER BY id") == before


def test_t9_34_failure_rolls_everything_back(world):
    client, keep, g1, g2 = world
    digest = digest_of(client.get("/trash/empty").text)
    c = sqlite3.connect(client.settings.db_path)
    # the second page cannot be deleted: the whole operation must undo the page_types and the first delete
    c.execute(f"CREATE TRIGGER stop BEFORE DELETE ON pages WHEN old.id = {g2} BEGIN SELECT RAISE(ABORT, 'no'); END")
    c.commit()
    c.close()
    before = (table(client, "SELECT * FROM pages ORDER BY id"), table(client, "SELECT * FROM page_types ORDER BY 1,2"),
              table(client, "SELECT * FROM types ORDER BY id"))
    r = post(client, "/trash/empty", {"digest": digest})
    assert r.status_code == 500 and "何も消していません" in r.text
    after = (table(client, "SELECT * FROM pages ORDER BY id"), table(client, "SELECT * FROM page_types ORDER BY 1,2"),
             table(client, "SELECT * FROM types ORDER BY id"))
    assert after == before


def test_t9_35_not_without_origin_or_post_or_login(world, make_client):
    client, keep, g1, g2 = world
    digest = digest_of(client.get("/trash/empty").text)
    before = table(client, "SELECT * FROM pages ORDER BY id")
    assert post(client, "/trash/empty", {"digest": digest}, headers={}).status_code == 403
    assert post(client, "/trash/empty", {"digest": digest}, headers={"origin": "null"}).status_code == 403
    assert post(client, "/trash/empty", {"digest": digest}, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.get(f"/trash/empty?digest={digest}").status_code == 200       # GET only shows the screen
    assert client.get("/trash").status_code == 200
    assert table(client, "SELECT * FROM pages ORDER BY id") == before
    anon = make_client(login=False)
    r = anon.post("/trash/empty", data={"digest": digest}, headers=ORIGIN, follow_redirects=False)
    assert r.status_code in (401, 303) and "login" in (r.headers.get("location", "login") + r.headers.get("x-login-required", "login"))
    assert table(client, "SELECT * FROM pages ORDER BY id") == before


def test_t9_36_restore_brings_the_pages_back(world, tmp_path):
    client, keep, g1, g2 = world
    s = client.settings
    path = backup.create_backup(s)
    kinds_before = bh.kinds_of(path)
    post(client, "/trash/empty", {"digest": digest_of(client.get("/trash/empty").text)})
    assert table(client, "SELECT count(*) FROM pages") == [(1,)]
    target = bh.settings_in(tmp_path / "restored")
    backup.restore(target, path)
    rows = bh.rows(target.db_path)
    assert len(rows) == 3
    assert bh.kinds_of(target.db_path) == kinds_before
