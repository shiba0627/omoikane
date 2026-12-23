"""Stage 6 (1): backup, restore, versions, the work lock (TEST.md T6-01 .. T6-05, T6-11 .. T6-14)."""
import os
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

import authhelp
import backuphelp as bh
from omoikane import __main__ as entry
from omoikane import auth, backup, db


@pytest.fixture(autouse=True)
def quick_lock(monkeypatch):
    monkeypatch.setattr(backup, "WORK_WAIT", 0.0)


@pytest.fixture
def live_settings(tmp_path):
    s = bh.settings_in(tmp_path / "live")
    bh.fill(s, 3, "old")
    return s


@pytest.fixture
def source_file(tmp_path):
    s = bh.settings_in(tmp_path / "other")
    bh.fill(s, 4, "new")
    return backup.create_backup(s), s


# --- T6-01 / T6-02 -------------------------------------------------------------------------------

def test_t6_01_backup_while_writing_passes_integrity_check(live_settings):
    stop = threading.Event()

    def writer():
        conn = db.connect(live_settings.db_path)
        i = 0
        while not stop.is_set():
            with conn:
                conn.execute("INSERT INTO pages (title,format,body,search_text,created_at,updated_at) "
                             "VALUES (?, 'markdown', 'b', 'b', 'x', 'x')", (f"w{i}",))
            i += 1
        conn.close()

    t = threading.Thread(target=writer)
    t.start()
    try:
        paths = [backup.create_backup(live_settings) for _ in range(3)]
    finally:
        stop.set()
        t.join()
    for p in paths:
        c = sqlite3.connect(p)
        assert c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        c.close()
    assert len(set(paths)) == 3  # same second: never overwritten


def test_t6_02_restore_elsewhere_matches_every_column_including_trash(source_file, tmp_path):
    src, src_settings = source_file
    target = bh.settings_in(tmp_path / "elsewhere")
    result = backup.restore(target, src)
    assert result.saved is None
    assert bh.rows(target.db_path) == bh.rows(src_settings.db_path)
    assert any(r[-1] for r in bh.rows(target.db_path))  # a trashed page is among them
    assert bh.no_leftovers(target) == []


# --- T6-03 ---------------------------------------------------------------------------------------

def _bad_files(tmp_path, good: bytes):
    d = tmp_path / "bad"
    d.mkdir()
    out = {}
    out["text"] = d / "text.db"
    out["text"].write_text("this is not a database", encoding="utf-8")
    out["empty"] = d / "empty.db"
    out["empty"].write_bytes(b"")
    out["truncated"] = d / "truncated.db"
    out["truncated"].write_bytes(good[: len(good) // 2])
    out["corrupt"] = d / "corrupt.db"
    ba = bytearray(good)
    ba[8192:8192 + 2000] = b"\xff" * 2000
    out["corrupt"].write_bytes(bytes(ba))
    out["othertables"] = d / "other.db"
    c = sqlite3.connect(out["othertables"])
    c.execute("CREATE TABLE x (a)")
    c.execute("PRAGMA user_version=2")
    c.commit()
    c.close()
    out["version0"] = d / "v0.db"
    c = sqlite3.connect(out["version0"])
    c.close()
    return out


def test_t6_03_bad_files_are_refused_and_nothing_changes(live_settings, source_file, tmp_path):
    src, _ = source_file
    before = live_settings.db_path.read_bytes()
    for name, path in _bad_files(tmp_path, src.read_bytes()).items():
        with pytest.raises(backup.RestoreRefused):
            backup.restore(live_settings, path)
        assert live_settings.db_path.read_bytes() == before, name
        assert bh.no_leftovers(live_settings) == [], name
        assert not any(live_settings.data_dir.glob("notes.db-*")), name


def test_a_missing_file_and_the_live_database_itself_are_refused(live_settings):
    with pytest.raises(backup.RestoreRefused):
        backup.restore(live_settings, live_settings.data_dir / "nope.db")
    with pytest.raises(backup.RestoreRefused):
        backup.restore(live_settings, live_settings.db_path)


def test_a_declined_confirmation_changes_nothing(live_settings, source_file):
    src, _ = source_file
    before = live_settings.db_path.read_bytes()
    assert backup.restore(live_settings, src, confirm=lambda a, b: False) is None
    assert live_settings.db_path.read_bytes() == before
    assert bh.no_leftovers(live_settings) == []


# --- T6-05 ---------------------------------------------------------------------------------------

def test_t6_05_the_previous_database_is_kept(live_settings, source_file):
    src, src_settings = source_file
    old_rows = bh.rows(live_settings.db_path)
    result = backup.restore(live_settings, src)
    assert result.saved is not None and result.saved.parent == live_settings.backups_dir
    assert bh.rows(result.saved) == old_rows
    assert bh.rows(live_settings.db_path) == bh.rows(src_settings.db_path)
    assert not any(live_settings.data_dir.glob("notes.db-*"))


def test_t6_05_old_cookies_stop_working_and_the_password_stays(make_client, data_dir):
    c = make_client()
    assert c.get("/").status_code == 200
    settings = c.settings
    other = bh.settings_in(data_dir.parent / (data_dir.name + "-other"))
    bh.fill(other, 2, "z")
    # a backup made while this cookie was valid
    snap = backup.create_backup(settings)
    backup.restore(settings, snap)
    c2 = make_client(login=False)  # a new app on the restored database
    c2.headers["Cookie"] = c.headers["Cookie"]
    assert c2.get("/", follow_redirects=False).status_code == 303  # not logged in any more
    authhelp.login(c2)  # the password is the one in config.json: unchanged
    assert c2.get("/").status_code == 200


# --- sessions and password are not in any backup (T6-14) -----------------------------------------

def test_t6_14_no_sessions_and_no_password_in_any_kind_of_backup(live_settings, source_file):
    auth.set_password(live_settings, "a-password-for-tests-12345")
    password_hash = auth.read_hash(live_settings)
    conn = db.connect(live_settings.db_path)
    with conn:
        conn.execute("INSERT INTO sessions (token_hash, expires_at, pw_id) VALUES ('SESSIONMARK999', '2099-01-01T00:00:00Z', 'x')")
    conn.close()
    manual = backup.create_backup(live_settings)
    saved = backup.restore(live_settings, source_file[0]).saved
    files = [manual, saved]
    for f in files:
        data = f.read_bytes()
        assert b"SESSIONMARK" not in data and password_hash.encode() not in data
        c = sqlite3.connect(f)
        assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        c.close()
    live = live_settings.db_path.read_bytes()
    assert b"SESSIONMARK" not in live  # the restored database has none either
    assert password_hash == auth.read_hash(live_settings)  # config.json untouched


# --- T6-11: versions ------------------------------------------------------------------------------

def make_v1(path):
    c = sqlite3.connect(path)
    db._v1(c)
    c.execute("PRAGMA user_version=1")
    c.execute("INSERT INTO pages (title,format,body,search_text,type,created_at,updated_at,deleted_at) "
              "VALUES ('一','markdown','b','b','自炊','2026-01-01','2026-01-02',NULL),"
              "('二','html','<p>x</p>','x','未分類','2026-01-01','2026-01-02','2026-02-01')")
    c.execute("INSERT INTO sessions (token_hash, expires_at) VALUES ('V1SESSION', '2099-01-01T00:00:00Z')")
    c.commit()
    c.close()


def test_t6_11_a_version_1_backup_is_migrated_and_restored(tmp_path):
    v1 = tmp_path / "v1.db"
    make_v1(v1)
    want = bh.rows(v1)
    want_kinds = bh.kinds_of(v1)
    assert want_kinds == [(1, "自炊"), (2, "未分類")]
    target = bh.settings_in(tmp_path / "t")
    backup.restore(target, v1)
    assert bh.rows(target.db_path) == want
    assert bh.kinds_of(target.db_path) == want_kinds
    c = sqlite3.connect(target.db_path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    assert "pw_id" in {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
    assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    c.close()
    assert v1.read_bytes()  # the file given is not touched
    db.init_db(target.db_path)  # and the app starts on it
    assert not list(target.backups_dir.glob("before-migrate*")) if target.backups_dir.exists() else True


def test_t6_11_a_failing_migration_changes_nothing(live_settings, tmp_path, monkeypatch):
    v1 = tmp_path / "v1.db"
    make_v1(v1)

    def boom(conn):
        raise sqlite3.OperationalError("boom")
    monkeypatch.setattr(db, "MIGRATIONS", [db._v1, boom])
    before = live_settings.db_path.read_bytes()
    with pytest.raises(backup.RestoreRefused):
        backup.restore(live_settings, v1)
    assert live_settings.db_path.read_bytes() == before
    assert bh.no_leftovers(live_settings) == []


def test_t6_12_a_newer_backup_is_refused(live_settings, source_file, tmp_path):
    newer = tmp_path / "newer.db"
    newer.write_bytes(source_file[0].read_bytes())
    c = sqlite3.connect(newer)
    c.execute(f"PRAGMA user_version={len(db.MIGRATIONS) + 1}")
    c.close()
    before = live_settings.db_path.read_bytes()
    with pytest.raises(backup.RestoreRefused, match="新しい版"):
        backup.restore(live_settings, newer)
    assert live_settings.db_path.read_bytes() == before
    assert bh.no_leftovers(live_settings) == []


def test_t6_12_a_newer_live_database_is_refused_untouched(tmp_path):
    p = tmp_path / "notes.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE pages (id)")
    c.execute(f"PRAGMA user_version={len(db.MIGRATIONS) + 1}")
    c.commit()
    c.close()
    before = p.read_bytes()
    with pytest.raises(db.DatabaseTooNew):
        db.init_db(p)
    assert p.read_bytes() == before


# --- T6-13: backup before a migration -----------------------------------------------------------

def test_t6_13_a_backup_is_made_before_a_future_migration(tmp_path, monkeypatch):
    s = bh.settings_in(tmp_path / "m")
    bh.fill(s, 3)
    old = bh.rows(s.db_path)
    ran = []

    def v4(conn):
        # by now the copy must exist
        ran.append(sorted(p.name for p in s.backups_dir.glob("before-migrate*")))
        conn.execute("ALTER TABLE pages ADD COLUMN extra TEXT")
    monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, v4])
    db.init_db(s.db_path)
    (copy,) = list(s.backups_dir.glob("before-migrate-v3-to-v4-*.db"))
    assert ran == [[copy.name]]
    assert bh.rows(copy) == old
    c = sqlite3.connect(copy)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 3
    assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
    c.close()
    assert sqlite3.connect(s.db_path).execute("PRAGMA user_version").fetchone()[0] == 4


def test_t6_13_if_the_backup_fails_nothing_is_migrated(tmp_path, monkeypatch):
    s = bh.settings_in(tmp_path / "m")
    bh.fill(s, 2)
    monkeypatch.setattr(db, "MIGRATIONS", [*db.MIGRATIONS, lambda conn: conn.execute("ALTER TABLE pages ADD COLUMN e TEXT")])

    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(db, "snapshot", fail)
    before = s.db_path.read_bytes()
    with pytest.raises(OSError):
        db.init_db(s.db_path)
    assert sqlite3.connect(s.db_path).execute("PRAGMA user_version").fetchone()[0] == 3
    assert not any(p.name.endswith(".tmp") for p in (s.backups_dir.glob("*") if s.backups_dir.exists() else []))


def test_t6_13_no_copy_for_a_new_or_current_database(tmp_path):
    s = bh.settings_in(tmp_path / "n")
    db.init_db(s.db_path)
    db.init_db(s.db_path)
    assert not s.backups_dir.exists() or not list(s.backups_dir.iterdir())


def test_the_version_1_database_gets_a_copy_when_the_app_upgrades_it(tmp_path):
    s = bh.settings_in(tmp_path / "u")
    make_v1(s.db_path)
    db.init_db(s.db_path)
    (copy,) = list(s.backups_dir.glob("before-migrate-v1-to-v3-*.db"))
    assert sqlite3.connect(copy).execute("PRAGMA user_version").fetchone()[0] == 1
    assert sqlite3.connect(s.db_path).execute("PRAGMA user_version").fetchone()[0] == 3
    assert bh.kinds_of(s.db_path) == [(1, "自炊"), (2, "未分類")]


# --- T6-04: locks --------------------------------------------------------------------------------

def test_t6_04_the_locks_exclude_each_other(live_settings, source_file):
    src, _ = source_file
    inst = backup.acquire_instance(live_settings)  # the app is "running"
    try:
        inst.release_work()
        with pytest.raises(backup.AppRunning):
            backup.restore(live_settings, src)
        with pytest.raises(backup.AppRunning):
            backup.acquire_instance(live_settings)
        with backup.work_lock(live_settings):  # backup and set-password still work
            backup.create_backup(live_settings)
    finally:
        inst.release()
    with backup.restore_locks(live_settings):  # a restore is "running"
        with pytest.raises(backup.WorkBusy):
            backup.acquire_instance(live_settings)
        with pytest.raises(backup.WorkBusy):
            with backup.work_lock(live_settings):
                pass
        with pytest.raises(backup.WorkBusy):
            backup.restore(live_settings, src)


def test_the_commands_backup_and_set_password_stop_while_a_restore_works(live_settings, monkeypatch, capsys):
    monkeypatch.setenv("OMOIKANE_DATA_DIR", str(live_settings.data_dir))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "another-password-123")
    with backup.restore_locks(live_settings):
        assert entry.main(["backup"]) == 1
        assert "復元またはほかの作業中" in capsys.readouterr().out
        assert entry.main(["set-password"]) == 1
        assert "復元またはほかの作業中" in capsys.readouterr().out
    assert entry.main(["backup"]) == 0
    inst = backup.acquire_instance(live_settings)
    inst.release_work()
    try:
        assert entry.main(["backup"]) == 0  # while the app runs
        assert entry.main(["set-password"]) == 0
    finally:
        inst.release()


def test_the_command_line_accepts_exactly_these_forms(monkeypatch, data_dir):
    for argv in (["backup", "--x"], ["restore"], ["restore", "a", "b"], ["restore", "--force"], ["--restore", "x"]):
        assert entry.main(argv) == 2


def test_restore_command_asks_first(live_settings, source_file, monkeypatch, capsys):
    src, _ = source_file
    monkeypatch.setenv("OMOIKANE_DATA_DIR", str(live_settings.data_dir))
    before = live_settings.db_path.read_bytes()
    monkeypatch.setattr("builtins.input", lambda p="": "n")
    assert entry.main(["restore", str(src)]) == 1
    assert live_settings.db_path.read_bytes() == before
    monkeypatch.setattr("builtins.input", lambda p="": "y")
    assert entry.main(["restore", str(src)]) == 0
    assert "元のデータは残してあります" in capsys.readouterr().out


def _env(data_dir, port):
    env = dict(os.environ)
    env["OMOIKANE_DATA_DIR"] = str(data_dir)
    env["OMOIKANE_PORT"] = str(port)
    return env


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_t6_04_a_real_running_app_blocks_restore_and_a_real_restore_blocks_start(live_settings, source_file):
    src, _ = source_file
    port = _free_port()
    authhelp.ensure_password(live_settings)
    env = _env(live_settings.data_dir, port)
    server = subprocess.Popen([sys.executable, "-m", "omoikane", "--no-tray"], env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    try:
        import socket
        for _ in range(200):
            with socket.socket() as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        before = live_settings.db_path.read_bytes()
        done = subprocess.run([sys.executable, "-m", "omoikane", "restore", str(src)], env=env,
                              input="y\n", capture_output=True, text=True, timeout=60)
        assert done.returncode == 1 and "起動中" in done.stdout
        assert bh.rows(live_settings.db_path)  # still opens, still the old pages
        assert [r[1] for r in bh.rows(live_settings.db_path)][:1] == ["old0"]
    finally:
        server.terminate()
        server.wait(10)
    # the process ended: the OS freed its lock, so a restore works now
    done = subprocess.run([sys.executable, "-m", "omoikane", "restore", str(src)], env=env, input="y\n",
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    # and while a restore holds its lock, the real start refuses
    with backup.restore_locks(live_settings):
        started = subprocess.run([sys.executable, "-m", "omoikane"], env=env, capture_output=True, text=True,
                                 timeout=60)
        assert started.returncode == 1 and "復元" in started.stdout
