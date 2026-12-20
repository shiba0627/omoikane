"""Stage 8-5: kinds in the export, and kinds in backups (T8-50 to T8-55)."""
import io
import json
import re
import sqlite3
import zipfile

import pytest

import backuphelp as bh
from omoikane import backup, db, importer, kinds, pages
from test_import_routes import ORIGIN, draft_id, upload
from test_migrate_types import EXPECTED_KINDS, make_old

KIND_IDS = {"リサーチ": 1, "Q&A": 2, "自炊": 3, "学習": 4}


@pytest.fixture
def s(tmp_path):
    settings = bh.settings_in(tmp_path / "e")
    db.init_db(settings.db_path)
    return settings


def conn_of(settings):
    return db.connect(settings.db_path)


def mk(settings, title, names=(), fmt="markdown", body="本文\n", **kw):
    """A page with these kinds (registering any that do not exist yet). Returns its id."""
    c = conn_of(settings)
    try:
        ids = []
        for n in names:
            row = c.execute("SELECT id FROM types WHERE name = ?", (n,)).fetchone()
            ids.append(row[0] if row else kinds.add(c, n))
        return pages.create(c, title=title, body=body, author=kw.pop("author", None), type_ids=ids,
                            format=fmt, **kw)
    finally:
        c.close()


def export(settings) -> zipfile.ZipFile:
    f, size, _ = backup.export_zip(settings)
    try:
        return zipfile.ZipFile(io.BytesIO(f.read()))
    finally:
        f.close()


def md_text(z, title):
    return z.read(f"markdown/{title}.md").decode("utf-8")


def front(text):
    return text.split("---\n")[1]


# --- T8-50: the type line --------------------------------------------------------------------

def test_t8_50_none_one_and_several(s):
    mk(s, "なし")
    mk(s, "一つ", ["自炊"])
    mk(s, "複数", ["学習", "自炊"])
    z = export(s)
    assert "type" not in front(md_text(z, "なし"))
    assert "type: 自炊\n" in front(md_text(z, "一つ"))
    assert "type: [自炊, 学習]\n" in front(md_text(z, "複数"))  # list order, one line
    assert "未分類" not in "".join(md_text(z, t) for t in ("なし", "一つ", "複数"))


HOSTILE = ["Q&A", "a: b", "#x", "*star", "&anchor", "[x]", "{b}", "null", "123", "yes", "- dash", "'q'", '"dq"',
           "a、b", "!tag", "@at", "%pct", "|pipe", ">gt", "日本語", "2026-01-01", "a #b", "x]"]


@pytest.mark.parametrize("name", HOSTILE)
def test_t8_50_a_single_name_reads_back(s, name):
    mk(s, "t", [name])
    d = importer.parse_markdown(importer.decode_bytes(export(s).read("markdown/t.md")))
    assert d["types"] == [name] and d["notes"] == []


def test_t8_50_all_hostile_names_together_read_back_in_list_order(s):
    mk(s, "t", HOSTILE)
    d = importer.parse_markdown(importer.decode_bytes(export(s).read("markdown/t.md")))
    names = [r[0] for r in conn_of(s).execute("SELECT name FROM types ORDER BY position, id")]
    assert d["types"] == [n for n in names if n in HOSTILE] and set(d["types"]) == set(HOSTILE)
    assert len(front(md_text(export(s), "t")).splitlines()) <= 4  # title, created, type: one line


# --- T8-51: manifest ---------------------------------------------------------------------------

def test_t8_51_manifest_has_types_for_every_page(s):
    a = mk(s, "m", ["学習", "自炊"])
    b = mk(s, "h", ["Q&A"], fmt="html", body="<p>x</p>")
    c0 = mk(s, "n")
    t = mk(s, "ごみ", ["リサーチ"])
    c = conn_of(s)
    pages.set_trashed(c, t, 1, True)
    c.close()
    m = json.loads(export(s).read("manifest.json"))
    assert m["format"] == 2 and m["page_count"] == 3
    by = {p["id"]: p for p in m["pages"]}
    assert by[a]["types"] == ["自炊", "学習"] and by[b]["types"] == ["Q&A"] and by[c0]["types"] == []
    assert all("type" not in p for p in m["pages"]) and t not in by


# --- T8-54: HTML is the original -----------------------------------------------------------------

def test_t8_54_html_is_written_as_it_was_and_kinds_are_only_in_the_manifest(s):
    original = '<!doctype html>\n<meta name="note-type" content="ゲーム, 自炊">\n<title>H</title>\n<p>本文</p>\n'
    h = mk(s, "H", ["学習"], fmt="html", body=original)
    z = export(s)
    assert z.read("html/H.html") == original.encode("utf-8")
    assert json.loads(z.read("manifest.json"))["pages"][0]["types"] == ["学習"]
    c = conn_of(s)
    pages.set_types(c, h, 1, [KIND_IDS["Q&A"]])
    c.close()
    assert export(s).read("html/H.html") == original.encode("utf-8")  # still the same bytes


def import_zip_entry(client, z, path):
    return draft_id(upload(client, files=[(path.split("/")[-1], z.read(path))]))


def checked_ids(html):
    return sorted(int(m) for m in re.findall(r'name="type_id" value="(\d+)" checked', html))


def test_t8_54_reimporting_the_html_shows_only_the_original_meta(client, data_dir):
    s = client.app.state.settings
    original = '<!doctype html>\n<meta name="note-type" content="ゲーム, 自炊">\n<title>H</title>\n<p>本文</p>\n'
    mk(s, "H", ["学習"], fmt="html", body=original)
    z = export(s)
    c = conn_of(s)
    pid = c.execute("SELECT id FROM pages").fetchone()[0]
    pages.set_trashed(c, pid, 1, True)
    c.close()
    did = import_zip_entry(client, z, "html/H.html")
    html = client.get(f"/import/{did}").text
    assert checked_ids(html) == [3]  # 自炊 is registered; 学習 (set in the app) does not come back
    assert "「ゲーム」を種類として登録して付ける" in html and "学習を種類として" not in html
    assert json.loads(z.read("manifest.json"))["pages"][0]["types"] == ["学習"]


# --- T8-52 / T8-53: .md comes back with its kinds ---------------------------------------------

@pytest.mark.parametrize("names", [[], ["自炊"], ["学習", "自炊"], ["a、b"], ["Q&A", "a: b", "#x"]])
def test_t8_52_an_exported_md_comes_back_with_its_kinds(client, names):
    s = client.app.state.settings
    pid = mk(s, "往復", names, body="# 見出し\n本文\n", author="Muse", created_at="2026-12-19T01:02:03+00:00")
    z = export(s)
    c = conn_of(s)
    want = [r[0] for r in c.execute("SELECT t.name FROM page_types pt JOIN types t ON t.id = pt.type_id "
                                    "WHERE pt.page_id = ? ORDER BY t.position", (pid,))]
    pages.set_trashed(c, pid, 1, True)  # the title is free again
    c.close()
    did = import_zip_entry(client, z, "markdown/往復.md")
    html = client.get(f"/import/{did}").text
    assert "まだ登録されていない種類" not in html
    assert "Muse" in html  # the confirm screen carries the author
    ids = checked_ids(html)
    r = client.post(f"/import/{did}", data={"mode": "new", "title": "往復", "author": "Muse", "type_id": ids}, headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303
    new_id = int(r.headers["location"].rsplit("/", 1)[1])
    c = conn_of(s)
    got = [r[0] for r in c.execute("SELECT t.name FROM page_types pt JOIN types t ON t.id = pt.type_id "
                                   "WHERE pt.page_id = ? ORDER BY t.position", (new_id,))]
    row = c.execute("SELECT title, author, body, created_at FROM pages WHERE id = ?", (new_id,)).fetchone()
    c.close()
    assert got == want == names or sorted(got) == sorted(want) == sorted(names)
    assert tuple(row) == ("往復", "Muse", "# 見出し\n本文\n", "2026-12-19T01:02:03+00:00")


def test_t8_52_a_kind_deleted_after_the_export_is_offered_for_registration(client):
    s = client.app.state.settings
    pid = mk(s, "消えた種類", ["自炊", "学習"])
    z = export(s)
    c = conn_of(s)
    pages.set_trashed(c, pid, 1, True)
    kinds.delete(c, 4)
    c.close()
    did = import_zip_entry(client, z, "markdown/消えた種類.md")
    html = client.get(f"/import/{did}").text
    assert checked_ids(html) == [3] and "「学習」を種類として登録して付ける" in html


@pytest.mark.parametrize("line,want", [("type: 未分類", []), ("type: 自炊", [3]), ("type: Q&A", [2])])
def test_t8_53_v1_0_files_are_read(client, line, want):
    did = draft_id(upload(client, files=[("x.md", f"---\ntitle: V1\ncreated: '2026-12-19'\n{line}\n---\n本文\n")]))
    html = client.get(f"/import/{did}").text
    assert checked_ids(html) == want and "まだ登録されていない種類" not in html


# --- T8-55: backups and restore ------------------------------------------------------------------

def live_settings(tmp_path):
    live = bh.settings_in(tmp_path / "live")
    bh.fill(live, 2)
    return live


def kind_state(path):
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return (c.execute("SELECT id, name, name_key, position FROM types ORDER BY id").fetchall(),
                c.execute("SELECT page_id, type_id FROM page_types ORDER BY page_id, type_id").fetchall(),
                c.execute("SELECT id, deleted_at FROM pages ORDER BY id").fetchall())
    finally:
        c.close()


def restore_and_compare(tmp_path, src_settings):
    """Back up `src_settings`, restore it into another live app, and compare the kinds."""
    path = backup.create_backup(src_settings)
    live = live_settings(tmp_path)
    before = db.snapshot(live.db_path, tmp_path / "live-before.db")
    assert backup.restore(live, path) is not None
    assert kind_state(live.db_path) == kind_state(src_settings.db_path)
    c = sqlite3.connect(live.db_path)
    assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    c.close()
    db.init_db(live.db_path, live.backups_dir)  # the app starts on it
    return live, before


def test_t8_55_the_production_path_v2_database_migrated_then_backed_up_then_restored(tmp_path):
    src = bh.settings_in(tmp_path / "prod")
    make_old(src.db_path, version=2)  # what the v1.0 app made
    db.init_db(src.db_path, src.backups_dir)  # the real migration (8-1)
    assert list(src.backups_dir.glob("before-migrate-v2-to-v3-*.db"))
    assert bh.kinds_of(src.db_path) == list(enumerate(EXPECTED_KINDS, start=1))
    live, _ = restore_and_compare(tmp_path, src)
    assert bh.kinds_of(live.db_path) == list(enumerate(EXPECTED_KINDS, start=1))


def test_t8_55_the_version_1_path_too(tmp_path):
    src = bh.settings_in(tmp_path / "prod")
    make_old(src.db_path, version=1)
    db.init_db(src.db_path, src.backups_dir)
    restore_and_compare(tmp_path, src)


def test_t8_55_a_fresh_database(tmp_path):
    src = bh.settings_in(tmp_path / "fresh")
    db.init_db(src.db_path)
    restore_and_compare(tmp_path, src)


def test_t8_55_added_deleted_renamed_and_several_kinds_with_the_trash(tmp_path):
    src = bh.settings_in(tmp_path / "busy")
    db.init_db(src.db_path)
    a = mk(src, "A", ["自炊", "学習", "新しい"])
    b = mk(src, "B", ["Q&A"])
    mk(src, "C")
    c = conn_of(src)
    kinds.rename(c, 3, "料理")
    kinds.delete(c, 1)
    pages.set_trashed(c, b, 1, True)
    c.close()
    restore_and_compare(tmp_path, src)


def test_t8_55_no_kinds_at_all(tmp_path):
    src = bh.settings_in(tmp_path / "none")
    db.init_db(src.db_path)
    mk(src, "A", ["自炊"])
    c = conn_of(src)
    for t in [r[0] for r in c.execute("SELECT id FROM types")]:
        kinds.delete(c, t)
    c.close()
    restore_and_compare(tmp_path, src)


def broken_copy(src, tmp_path, name, sql, fk_off=True):
    path = backup.create_backup(src)
    copy = tmp_path / name
    copy.write_bytes(path.read_bytes())
    c = sqlite3.connect(copy)
    c.execute("PRAGMA foreign_keys=OFF")
    c.execute(sql)
    c.commit()
    c.close()
    return copy


@pytest.mark.parametrize("sql", ["DROP TABLE page_types", "DROP TABLE types",
                                 "INSERT INTO page_types (page_id, type_id) VALUES (999, 1)",
                                 "INSERT INTO page_types (page_id, type_id) VALUES (1, 999)"])
def test_t8_55_a_backup_with_broken_kinds_is_refused_and_nothing_changes(tmp_path, sql):
    src = bh.settings_in(tmp_path / "src")
    db.init_db(src.db_path)
    mk(src, "A", ["自炊"])
    bad = broken_copy(src, tmp_path, "bad.db", sql)
    live = live_settings(tmp_path)
    before = live.db_path.read_bytes()
    kept = bad.read_bytes()
    with pytest.raises(backup.RestoreRefused):
        backup.restore(live, bad)
    assert live.db_path.read_bytes() == before and bad.read_bytes() == kept
    assert bh.no_leftovers(live) == []
