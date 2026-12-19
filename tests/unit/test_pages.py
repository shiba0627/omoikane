import sqlite3

import pytest

from omoikane import db, pages


@pytest.fixture
def conn(data_dir):
    path = data_dir / "notes.db"
    db.init_db(path)
    c = db.connect(path)
    yield c
    c.close()


def _mk(conn, **kw):
    args = dict(title="題", body="本文", author="Muse", type_="自炊")
    args.update(kw)
    return pages.create(conn, **args)


def test_t2_01_lifecycle_versions(conn):
    pid = _mk(conn)
    p = pages.get(conn, pid)
    assert (p["version"], p["format"], p["body"], p["author"], p["type"]) == (1, "markdown", "本文", "Muse", "自炊")
    pages.update(conn, pid, 1, title="題2", body="本文2", author=None, type_="学習")
    p = pages.get(conn, pid)
    assert (p["version"], p["title"], p["body"], p["author"], p["type"]) == (2, "題2", "本文2", None, "学習")
    pages.set_trashed(conn, pid, 2, True)
    p = pages.get(conn, pid)
    assert p["version"] == 3 and p["deleted_at"]
    assert pages.list_recent(conn) == [] and len(pages.list_trashed(conn)) == 1
    pages.set_trashed(conn, pid, 3, False)
    p = pages.get(conn, pid)
    assert p["version"] == 4 and p["deleted_at"] is None and p["body"] == "本文2"


def test_trash_keeps_updated_at(conn):
    pid = _mk(conn)
    before = pages.get(conn, pid)["updated_at"]
    pages.set_trashed(conn, pid, 1, True)
    assert pages.get(conn, pid)["updated_at"] == before


def test_stale_version_conflicts_and_changes_nothing(conn):
    pid = _mk(conn)
    pages.update(conn, pid, 1, title="a", body="A", author=None, type_="自炊")
    with pytest.raises(pages.Conflict):
        pages.update(conn, pid, 1, title="b", body="B", author=None, type_="自炊")
    with pytest.raises(pages.Conflict):
        pages.set_trashed(conn, pid, 1, True)
    p = pages.get(conn, pid)
    assert (p["body"], p["version"], p["deleted_at"]) == ("A", 2, None)


def test_not_found(conn):
    with pytest.raises(pages.NotFound):
        pages.get(conn, 99)
    with pytest.raises(pages.NotFound):
        pages.update(conn, 99, 1, title="x", body="x", author=None, type_="自炊")


def test_newlines_normalized_and_title_derived(conn):
    pid = _mk(conn, title="", body="# 見出し\r\n本文\rend")
    p = pages.get(conn, pid)
    assert p["body"] == "# 見出し\n本文\nend" and p["title"] == "見出し"
    assert pages.get(conn, _mk(conn, title="", body="見出しなし"))["title"] == "無題"


def test_search_text_rebuilt_on_save(conn):
    pid = _mk(conn, title="ＰＣ", body="ABC")
    assert pages.get(conn, pid)["search_text"] == "pc\nabc"
    pages.update(conn, pid, 1, title="新", body="Ｘ", author=None, type_="自炊")
    assert pages.get(conn, pid)["search_text"] == "新\nx"


def test_bad_type_rejected(conn):
    with pytest.raises(ValueError):
        _mk(conn, type_="謎")
    assert sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()[2]).execute(
        "select count(*) from pages").fetchone()[0] == 0
