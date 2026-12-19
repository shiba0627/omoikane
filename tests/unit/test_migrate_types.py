"""Stage 8-1: the move from pages.type (v1.0, database version 2) to `types` and `page_types` (v1.1, version 3).

Every database here lives in a pytest temporary folder. Old databases are made with the frozen
db._v1 and db._v2, so they are what the v1.0 app made.
"""
import os
import sqlite3
import subprocess
import sys
import time

import pytest

import backuphelp as bh
from omoikane import backup, db

OLD_PAGES = [
    # title, format, body, author, type, version, created, updated, imported, deleted
    ("リサーチの題", "markdown", "# 本文\n数式 $a_1$", "Muse", "リサーチ", 3, "2026-01-01", "2026-01-02T00:00:00+00:00", None, None),
    ("Q&Aの題", "markdown", "質問と答え", None, "Q&A", 1, "2026-02-01T09:00:00+09:00", "2026-02-01T00:00:00+00:00", None, None),
    ("自炊の題", "markdown", "鶏むね肉", "自分", "自炊", 7, "2026-03-01", "2026-03-02T00:00:00+00:00", None, None),
    ("学習の題", "html", "<h1>学習</h1><script>1</script>", "Claude", "学習", 2, "2026-04-01", "2026-04-02T00:00:00+00:00",
     "2026-04-01T00:00:00+00:00", None),
    ("未分類の題", "markdown", "本文だけ", None, "未分類", 1, "2026-05-01", "2026-05-02T00:00:00+00:00", None, None),
    ("ゴミ箱の自炊", "markdown", "消した", "Muse", "自炊", 4, "2026-06-01", "2026-06-02T00:00:00+00:00", None,
     "2026-06-03T00:00:00+00:00"),
    ("ゴミ箱の未分類", "html", "<p>x</p>", None, "未分類", 2, "2026-07-01", "2026-07-02T00:00:00+00:00", None,
     "2026-07-03T00:00:00+00:00"),
]
EXPECTED_KINDS = ["リサーチ", "Q&A", "自炊", "学習", "未分類", "自炊", "未分類"]


def make_old(path, version=2, pages=OLD_PAGES):
    """A database as the v1.0 app (version 2) or a stage 1-4 build (version 1) made it."""
    c = sqlite3.connect(path)
    db._v1(c)
    if version >= 2:
        db._v2(c)
    c.executemany(
        "INSERT INTO pages (title, format, body, search_text, author, type, version, created_at, updated_at, "
        "imported_at, deleted_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [(t, f, b, f"{t}\n{b}", a, ty, v, cr, up, im, de) for t, f, b, a, ty, v, cr, up, im, de in pages])
    if version >= 2:
        c.execute("INSERT INTO sessions (token_hash, expires_at, pw_id) VALUES ('V2SESSION', '2099-01-01T00:00:00Z', 'x')")
    else:
        c.execute("INSERT INTO sessions (token_hash, expires_at) VALUES ('V1SESSION', '2099-01-01T00:00:00Z')")
    c.execute(f"PRAGMA user_version={version}")
    c.commit()
    c.close()


def logical(path):
    """Everything in the database as text, plus its version. Equal before and after = nothing changed."""
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return c.execute("PRAGMA user_version").fetchone()[0], list(c.iterdump())
    finally:
        c.close()


def tables(path):
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        c.close()


def version_of(path):
    return db.read_user_version(path)


@pytest.fixture
def s(tmp_path):
    return bh.settings_in(tmp_path / "data")


# --- T8-01 / T8-02: the start-up migration ------------------------------------------------------

def test_t8_01_version_2_database_is_migrated_with_a_backup_first(s):
    make_old(s.db_path)
    want = bh.rows(s.db_path)
    before = logical(s.db_path)
    db.init_db(s.db_path, s.backups_dir)

    (copy,) = list(s.backups_dir.glob("before-migrate-v2-to-v3-*.db"))
    assert version_of(copy) == 2
    assert bh.rows(copy) == want  # the copy is the database as it was
    assert bh.kinds_of(copy) == list(enumerate(EXPECTED_KINDS, start=1))
    assert sqlite3.connect(copy).execute("SELECT count(*) FROM sessions").fetchone()[0] == 0  # no logins in backups
    assert before[0] == 2

    assert version_of(s.db_path) == 3
    assert bh.rows(s.db_path) == want  # id, title, body, author, dates, version: all as they were
    assert bh.kinds_of(s.db_path) == list(enumerate(EXPECTED_KINDS, start=1))
    c = db.connect(s.db_path)
    try:
        assert [r["name"] for r in c.execute("SELECT name FROM types ORDER BY position")] == list(db.SEED_TYPES)
        assert [r["position"] for r in c.execute("SELECT position FROM types ORDER BY id")] == [1, 2, 3, 4]
        # a page with 未分類 has no row at all, and no kind is called 未分類
        assert c.execute("SELECT count(*) FROM page_types").fetchone()[0] == 5
        assert c.execute("SELECT count(*) FROM types WHERE name = '未分類'").fetchone()[0] == 0
        assert "type" not in {r[1] for r in c.execute("PRAGMA table_info(pages)")}
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # normal connections enforce them
        assert c.execute("SELECT token_hash FROM sessions").fetchone()[0] == "V2SESSION"  # logins are not touched
    finally:
        c.close()


def test_t8_01_the_table_still_checks_the_format(s):
    make_old(s.db_path)
    db.init_db(s.db_path, s.backups_dir)
    c = db.connect(s.db_path)
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO pages (title, format, body, search_text, created_at, updated_at) "
                  "VALUES ('x', 'pdf', '', '', 'a', 'b')")
    c.close()


def test_t8_02_version_1_database_goes_through_both_steps(s):
    make_old(s.db_path, version=1)
    want = bh.rows(s.db_path)
    db.init_db(s.db_path, s.backups_dir)
    (copy,) = list(s.backups_dir.glob("before-migrate-v1-to-v3-*.db"))
    assert version_of(copy) == 1
    assert version_of(s.db_path) == 3
    assert bh.rows(s.db_path) == want
    assert bh.kinds_of(s.db_path) == list(enumerate(EXPECTED_KINDS, start=1))
    assert "pw_id" in {r[1] for r in sqlite3.connect(s.db_path).execute("PRAGMA table_info(sessions)")}


def test_a_new_database_starts_at_version_3_with_the_four_kinds_and_no_backup(s):
    db.init_db(s.db_path, s.backups_dir)
    assert version_of(s.db_path) == 3
    c = db.connect(s.db_path)
    assert [r["name"] for r in c.execute("SELECT name FROM types ORDER BY position")] == list(db.SEED_TYPES)
    c.close()
    assert not s.backups_dir.exists() or list(s.backups_dir.iterdir()) == []


# --- T8-03: no backup, no migration -------------------------------------------------------------

def test_t8_03_if_the_backup_cannot_be_made_nothing_is_migrated(s, monkeypatch):
    make_old(s.db_path)
    before_bytes = s.db_path.read_bytes()

    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(db, "snapshot", fail)
    with pytest.raises(OSError):
        db.init_db(s.db_path, s.backups_dir)
    assert s.db_path.read_bytes() == before_bytes
    assert version_of(s.db_path) == 2
    assert not list(s.backups_dir.glob("*")) if s.backups_dir.exists() else True


# --- T8-04 / T8-05: a failure leaves the database as it was -------------------------------------

STEP_NAMES = [f.__name__ for f in db._V3_STEPS]


def _fail_after(step_index, monkeypatch):
    """Run every step up to and including `step_index`, then raise: the database is half built."""
    steps = list(db._V3_STEPS)
    real = steps[step_index]

    def boom(conn):
        real(conn)
        raise sqlite3.OperationalError(f"stopped after {real.__name__}")
    steps[step_index] = boom
    monkeypatch.setattr(db, "_V3_STEPS", steps)


def _assert_unchanged(path, before):
    assert version_of(path) == 2
    assert logical(path) == before
    assert not {"types", "page_types", "pages_new"} & tables(path)
    c = sqlite3.connect(path)
    assert "type" in {r[1] for r in c.execute("PRAGMA table_info(pages)")}
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()


@pytest.mark.parametrize("index", range(len(STEP_NAMES)), ids=STEP_NAMES)
def test_t8_04_a_failure_at_any_step_is_rolled_back(s, monkeypatch, index):
    make_old(s.db_path)
    before = logical(s.db_path)
    _fail_after(index, monkeypatch)
    with pytest.raises(sqlite3.OperationalError, match="stopped after"):
        db.init_db(s.db_path, s.backups_dir)
    _assert_unchanged(s.db_path, before)
    assert len(list(s.backups_dir.glob("before-migrate-v2-to-v3-*.db"))) == 1  # the copy was made first


def test_t8_04_a_failure_just_before_the_version_is_set_is_rolled_back(s, monkeypatch):
    make_old(s.db_path)
    before = logical(s.db_path)

    def late(conn):
        raise sqlite3.OperationalError("stopped after everything")
    monkeypatch.setattr(db, "_V3_STEPS", [*db._V3_STEPS, late])
    with pytest.raises(sqlite3.OperationalError):
        db.init_db(s.db_path, s.backups_dir)
    _assert_unchanged(s.db_path, before)


def test_t8_04_after_a_failure_the_next_start_migrates(s, monkeypatch):
    make_old(s.db_path)
    want = bh.rows(s.db_path)
    with monkeypatch.context() as m:
        _fail_after(3, m)
        with pytest.raises(sqlite3.OperationalError):
            db.init_db(s.db_path, s.backups_dir)
    db.init_db(s.db_path, s.backups_dir)
    assert version_of(s.db_path) == 3
    assert bh.rows(s.db_path) == want
    assert len(list(s.backups_dir.glob("before-migrate-v2-to-v3-*.db"))) == 2  # one per attempt; none overwritten


def _corrupt(step_name, sql, monkeypatch):
    steps = list(db._V3_STEPS)
    i = STEP_NAMES.index(step_name)
    real = steps[i]

    def run(conn):
        real(conn)
        conn.execute(sql)
    steps[i] = run
    monkeypatch.setattr(db, "_V3_STEPS", steps)


@pytest.mark.parametrize("step, sql", [
    ("_v3_copy_pages", "UPDATE pages_new SET body = body || 'x' WHERE id = 1"),        # a body differs
    ("_v3_copy_pages", "UPDATE pages_new SET version = version + 1 WHERE id = 3"),      # a version differs
    ("_v3_copy_pages", "UPDATE pages_new SET updated_at = '2000-01-01' WHERE id = 2"),  # a date differs
    ("_v3_copy_pages", "DELETE FROM pages_new WHERE id = 7"),                           # a page is missing
    ("_v3_assign_types", "DELETE FROM page_types WHERE page_id = 3"),                   # a kind is missing
    ("_v3_assign_types", "UPDATE page_types SET type_id = 1 WHERE page_id = 3"),        # the wrong kind
    ("_v3_assign_types", "INSERT INTO page_types (page_id, type_id) VALUES (5, 1)"),    # 未分類 got a kind
    ("_v3_assign_types", "INSERT INTO page_types (page_id, type_id) VALUES (3, 1)"),    # a second kind
    ("_v3_create_types", "UPDATE types SET name = 'リサーチ2' WHERE id = 1"),            # the kinds are wrong
], ids=lambda v: v if isinstance(v, str) and v.startswith("_v3") else None)
def test_t8_05_a_failed_check_cancels_the_migration(s, monkeypatch, step, sql):
    make_old(s.db_path)
    before = logical(s.db_path)
    _corrupt(step, sql, monkeypatch)
    with pytest.raises(db.MigrationCheckFailed):
        db.init_db(s.db_path, s.backups_dir)
    _assert_unchanged(s.db_path, before)


KILL = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "from omoikane import db\n"
    "steps = list(db._V3_STEPS)\n"
    "swap = steps[-2]\n"
    "def die(conn):\n"
    "    swap(conn)\n"
    "    os._exit(7)  # the process stops dead, inside the open transaction\n"
    "steps[-2] = die\n"
    "db._V3_STEPS = steps\n"
    "db.init_db(Path(sys.argv[1]), Path(sys.argv[2]))\n")


def test_t8_06_a_process_killed_in_the_middle_leaves_the_old_database(s):
    make_old(s.db_path)
    want = bh.rows(s.db_path)
    before = logical(s.db_path)
    r = subprocess.run([sys.executable, "-c", KILL, str(s.db_path), str(s.backups_dir)],
                       capture_output=True, text=True, env={**os.environ, "OMOIKANE_DATA_DIR": str(s.data_dir)})
    assert r.returncode == 7, r.stderr
    _assert_unchanged(s.db_path, before)  # opening the file rolls the cut-short transaction back
    db.init_db(s.db_path, s.backups_dir)  # and the next start migrates it
    assert version_of(s.db_path) == 3
    assert bh.rows(s.db_path) == want
    assert bh.kinds_of(s.db_path) == list(enumerate(EXPECTED_KINDS, start=1))


# --- T8-07 .. T8-09: restoring an old backup ----------------------------------------------------

@pytest.mark.parametrize("version", [2, 1])
def test_t8_07_08_an_old_backup_is_migrated_when_restored(tmp_path, version):
    old = tmp_path / f"v{version}.db"
    make_old(old, version=version)
    want, want_kinds = bh.rows(old), bh.kinds_of(old)
    old_bytes = old.read_bytes()
    live = bh.settings_in(tmp_path / "live")
    bh.fill(live, 2)  # a database in use, so the restore has something to save
    live_rows = bh.rows(live.db_path)

    result = backup.restore(live, old)
    assert result.from_version == version
    assert bh.rows(live.db_path) == want
    assert bh.kinds_of(live.db_path) == want_kinds == list(enumerate(EXPECTED_KINDS, start=1))
    assert version_of(live.db_path) == 3
    c = sqlite3.connect(live.db_path)
    assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    assert [r[0] for r in c.execute("SELECT name FROM types ORDER BY position")] == list(db.SEED_TYPES)
    c.close()
    assert old.read_bytes() == old_bytes  # the file given is not touched
    (saved,) = list(live.backups_dir.glob("before-restore-*.db"))  # the database in use was kept
    assert bh.rows(saved) == live_rows
    assert not list(live.backups_dir.glob("before-migrate*"))  # the restore does its own saving
    assert bh.no_leftovers(live) == []
    db.init_db(live.db_path, live.backups_dir)  # and the app starts on it without another migration
    assert not list(live.backups_dir.glob("before-migrate*"))


def test_t8_09_a_failing_migration_during_restore_changes_nothing(tmp_path, monkeypatch):
    old = tmp_path / "v2.db"
    make_old(old)
    live = bh.settings_in(tmp_path / "live")
    bh.fill(live, 2)
    before_bytes = live.db_path.read_bytes()
    before = logical(live.db_path)
    _fail_after(4, monkeypatch)
    with pytest.raises(backup.RestoreRefused):
        backup.restore(live, old)
    assert live.db_path.read_bytes() == before_bytes
    assert logical(live.db_path) == before
    assert bh.no_leftovers(live) == []


def test_t8_09_a_backup_whose_check_fails_is_refused_and_changes_nothing(tmp_path, monkeypatch):
    old = tmp_path / "v2.db"
    make_old(old)
    live = bh.settings_in(tmp_path / "live")
    bh.fill(live, 2)
    before_bytes = live.db_path.read_bytes()
    _corrupt("_v3_copy_pages", "UPDATE pages_new SET body = 'changed' WHERE id = 1", monkeypatch)
    with pytest.raises(backup.RestoreRefused):
        backup.restore(live, old)
    assert live.db_path.read_bytes() == before_bytes
    assert bh.no_leftovers(live) == []


# --- T8-10 / T8-11 / T8-12 ----------------------------------------------------------------------

def test_t8_10_a_version_4_backup_and_database_are_refused(tmp_path):
    new = tmp_path / "v4.db"
    db.init_db(new)
    c = sqlite3.connect(new)
    c.execute("PRAGMA user_version=4")
    c.close()
    live = bh.settings_in(tmp_path / "live")
    bh.fill(live, 1)
    live_bytes = live.db_path.read_bytes()
    with pytest.raises(backup.RestoreRefused, match="新しい版"):
        backup.restore(live, new)
    assert live.db_path.read_bytes() == live_bytes
    before = new.read_bytes()
    with pytest.raises(db.DatabaseTooNew):
        db.init_db(new)
    assert new.read_bytes() == before


def test_t8_11_the_v1_0_app_refuses_a_migrated_database_and_the_copy_is_in_its_form(s, monkeypatch):
    make_old(s.db_path)
    want = bh.rows(s.db_path)
    db.init_db(s.db_path, s.backups_dir)
    (copy,) = list(s.backups_dir.glob("before-migrate-v2-to-v3-*.db"))
    with monkeypatch.context() as m:
        m.setattr(db, "MIGRATIONS", db.MIGRATIONS[:2])  # what the v1.0 app knows
        before = s.db_path.read_bytes()
        with pytest.raises(db.DatabaseTooNew):
            db.init_db(s.db_path, s.backups_dir)
        assert s.db_path.read_bytes() == before  # refused without a change
        # the copy is a plain version 2 database with pages.type: the v1.0 app restores and opens it
        assert version_of(copy) == 2
        assert "type" in {r[1] for r in sqlite3.connect(copy).execute("PRAGMA table_info(pages)")}
        assert bh.rows(copy) == want
        v10 = bh.settings_in(s.data_dir / "v10")
        backup.restore(v10, copy)  # accepted by an app that has only two migrations
        assert version_of(v10.db_path) == 2
        assert bh.kinds_of(v10.db_path) == list(enumerate(EXPECTED_KINDS, start=1))


def test_t8_12_a_migrated_database_is_not_touched_again(s):
    make_old(s.db_path)
    db.init_db(s.db_path, s.backups_dir)
    first = logical(s.db_path)
    names = sorted(p.name for p in s.backups_dir.iterdir())
    db.init_db(s.db_path, s.backups_dir)
    db.init_db(s.db_path, s.backups_dir)
    assert logical(s.db_path) == first
    assert sorted(p.name for p in s.backups_dir.iterdir()) == names


# --- T8-13: deleting a kind never deletes a page ------------------------------------------------

def test_t8_13_deleting_a_kind_removes_only_its_links(s):
    make_old(s.db_path)
    db.init_db(s.db_path, s.backups_dir)
    c = db.connect(s.db_path)
    try:
        with c:
            c.execute("DELETE FROM types WHERE name = '自炊'")
        assert c.execute("SELECT count(*) FROM pages").fetchone()[0] == len(OLD_PAGES)
        assert c.execute("SELECT count(*) FROM page_types WHERE type_id NOT IN (SELECT id FROM types)").fetchone()[0] == 0
        assert [k for _, k in bh.kinds_of(s.db_path)] == [
            "リサーチ", "Q&A", "未分類", "学習", "未分類", "未分類", "未分類"]
    finally:
        c.close()


# --- T8-14: size --------------------------------------------------------------------------------

def test_t8_14_5000_pages(s, capsys):
    kinds = ["リサーチ", "Q&A", "自炊", "学習", "未分類"]
    pages = [(f"ページ{i}", "html" if i % 7 == 0 else "markdown", ("本文" * 400) + str(i), None if i % 3 else "Muse",
              kinds[i % 5], 1 + i % 4, "2026-01-01", f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00",
              None, "2026-02-01T00:00:00+00:00" if i % 11 == 0 else None) for i in range(5000)]
    make_old(s.db_path, pages=pages)
    want, want_kinds = bh.rows(s.db_path), bh.kinds_of(s.db_path)
    t = time.perf_counter()
    db.init_db(s.db_path, s.backups_dir)
    took = time.perf_counter() - t
    with capsys.disabled():
        print(f"\n[T8-14] 5,000 pages migrated in {took:.2f} s (including the backup)")
    assert bh.rows(s.db_path) == want
    assert bh.kinds_of(s.db_path) == want_kinds
    assert version_of(s.db_path) == 3
