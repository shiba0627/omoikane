"""Stage 6: a restore that is cut short anywhere leaves the old or the new database (T6-10).

Three kinds of current database: clean, healthy with an un-merged -wal (as after a crash), and
damaged (integrity_check fails, with a -wal and -shm next to it). The process is stopped at every
step, in two ways: an exception that skips all `except Exception` clean-up (SimulatedCrash), and a
real os._exit in another process.
"""
import subprocess
import sys

import pytest

import backuphelp as bh
from omoikane import backup, db

POINTS = ["work-copied", "validated", "journal", "saved", "sidecars-clear", "before-replace",
          "after-replace", "verified"]
AFTER_SWAP = {"after-replace", "verified"}
HAS_SAVED = {"saved", "sidecars-clear", "before-replace", "after-replace", "verified"}
KINDS = ["clean", "unclean-wal", "damaged"]

WAL_WRITER = (
    "import sqlite3, sys, os\n"
    "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA wal_autocheckpoint=0')\n"
    "c.execute(\"INSERT INTO pages (title,format,body,search_text,created_at,updated_at) "
    "VALUES ('in-the-wal','markdown','b','b','x','x')\"); c.commit(); os._exit(0)\n")


def build(tmp_path, kind):
    live = bh.settings_in(tmp_path / "live")
    bh.fill(live, 20, "old", size=3000)
    other = bh.settings_in(tmp_path / "other")
    bh.fill(other, 5, "new")
    src = backup.create_backup(other)
    if kind == "unclean-wal":
        subprocess.run([sys.executable, "-c", WAL_WRITER, str(live.db_path)], check=True)
        assert live.db_path.with_name("notes.db-wal").stat().st_size > 0
    elif kind == "damaged":
        ba = bytearray(live.db_path.read_bytes())
        ba[8192:8192 + 3000] = b"\xff" * 3000
        live.db_path.write_bytes(bytes(ba))
        live.db_path.with_name("notes.db-wal").write_bytes(b"not a real wal" * 50)
        live.db_path.with_name("notes.db-shm").write_bytes(b"not a real shm" * 50)
        assert bh.state(live.db_path)[0] == "bytes"  # really damaged
    return live, src, bh.state(other.db_path)


def sidecar_bytes(live):
    return {s: p.read_bytes() for s in ("-wal", "-shm") if (p := live.db_path.with_name("notes.db" + s)).exists()}


def check_after_stop(live, kind, point, old_state, new_state, old_files, old_sidecars):
    """The state a restore stopped at `point` must be recovered to: old, or new."""
    backup.recover(live)
    assert bh.no_leftovers(live) == []
    got = bh.state(live.db_path)
    if point in AFTER_SWAP:
        assert got == new_state
        assert not any(live.data_dir.glob("notes.db-*"))
    else:
        assert got == old_state
        if kind == "damaged":
            assert live.db_path.read_bytes() == old_files  # the damaged file is exactly as it was
            assert sidecar_bytes(live) == old_sidecars  # ... and so are its -wal and -shm
    saved = [b for b in backup.list_backups(live) if b["kind"] == "復元の前"]
    if point in HAS_SAVED:
        assert len(saved) == 1
        path = live.backups_dir / saved[0]["name"]
        if kind == "damaged":
            assert path.read_bytes() == old_files  # a whole copy, -wal and -shm included
            for s, b in old_sidecars.items():
                assert (live.backups_dir / (path.name + s)).read_bytes() == b
        else:
            assert bh.state(path) == old_state or kind == "unclean-wal"
            if kind == "unclean-wal":
                titles = [r[1] for r in bh.rows(path)]
                assert "in-the-wal" in titles  # the un-merged write was kept in the copy
    else:
        assert saved == []
    assert not any(p.suffix == ".tmp" for p in live.backups_dir.glob("*")) if live.backups_dir.exists() else True
    if got[0] == "rows":
        db.init_db(live.db_path)  # the app can start on it
    # and the restore can simply be done again
    result = backup.restore(live, src_holder["src"])
    assert bh.state(live.db_path) == new_state
    assert result.pages == 5


src_holder: dict = {}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("point", POINTS)
def test_t6_10_stopped_at_every_step_leaves_the_old_or_the_new_database(tmp_path, kind, point):
    live, src, new_state = build(tmp_path, kind)
    src_holder["src"] = src
    old_state, old_files, old_sidecars = bh.state(live.db_path), live.db_path.read_bytes(), sidecar_bytes(live)

    def crash(p):
        if p == point:
            raise bh.SimulatedCrash(p)

    with pytest.raises(bh.SimulatedCrash):
        backup.restore(live, src, crash=crash)
    # the process "died": its locks must not be held by anything any more
    assert live.db_path.exists()  # notes.db was never absent
    check_after_stop(live, kind, point, old_state, new_state, old_files, old_sidecars)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("point", ["journal", "saved", "before-replace", "after-replace"])
def test_t6_10_the_process_really_dies(tmp_path, kind, point):
    live, src, new_state = build(tmp_path, kind)
    src_holder["src"] = src
    old_state, old_files, old_sidecars = bh.state(live.db_path), live.db_path.read_bytes(), sidecar_bytes(live)
    code = (
        "import os, sys\nfrom pathlib import Path\nfrom omoikane import backup\nfrom omoikane.config import Settings\n"
        "s = Settings(data_dir=Path(sys.argv[1]))\n"
        "backup.restore(s, Path(sys.argv[2]), crash=lambda p: os._exit(9) if p == sys.argv[3] else None)\n")
    done = subprocess.run([sys.executable, "-c", code, str(live.data_dir), str(src), point],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 9, done.stdout + done.stderr
    with backup.restore_locks(live):  # the dead process's locks are gone
        pass
    check_after_stop(live, kind, point, old_state, new_state, old_files, old_sidecars)


@pytest.mark.parametrize("kind", KINDS)
def test_t6_10_a_failing_os_replace_keeps_the_old_database_and_the_copy(tmp_path, monkeypatch, kind):
    live, src, _ = build(tmp_path, kind)
    old_state, old_files, old_sidecars = bh.state(live.db_path), live.db_path.read_bytes(), sidecar_bytes(live)
    real = backup._replace

    def deny(a, b):
        if b == live.db_path:
            raise PermissionError("in use")
        return real(a, b)
    monkeypatch.setattr(backup, "_replace", deny)
    with pytest.raises(backup.RestoreFailed) as e:
        backup.restore(live, src)
    saved = [b for b in backup.list_backups(live) if b["kind"] == "復元の前"]
    assert len(saved) == 1
    assert str(live.backups_dir / saved[0]["name"]) in str(e.value)  # the place is shown
    assert bh.no_leftovers(live) == []
    assert bh.state(live.db_path) == old_state
    if kind == "damaged":
        assert live.db_path.read_bytes() == old_files
        assert sidecar_bytes(live) == old_sidecars  # put back: exactly as it was
    assert (live.backups_dir / saved[0]["name"]).exists()


@pytest.mark.parametrize("kind", ["damaged"])  # a healthy database has its -wal merged and removed by SQLite itself
def test_t6_10_sidecars_that_cannot_be_removed_stop_before_the_swap(tmp_path, monkeypatch, kind):
    live, src, _ = build(tmp_path, kind)
    old_state = bh.state(live.db_path)
    real_unlink = backup._unlink
    swaps = []

    def stuck(p):
        if p.name.endswith("-wal") and p.parent == live.data_dir:
            raise PermissionError("in use")
        return real_unlink(p)
    monkeypatch.setattr(backup, "_unlink", stuck)
    real_replace = backup._replace
    monkeypatch.setattr(backup, "_replace", lambda a, b: swaps.append((a, b)) if b == live.db_path else real_replace(a, b))
    with pytest.raises(backup.RestoreFailed, match="notes.db-wal"):
        backup.restore(live, src)
    assert swaps == []  # os.replace was never reached
    assert bh.state(live.db_path) == old_state
    assert len([b for b in backup.list_backups(live) if b["kind"] == "復元の前"]) == 1  # the copy stays


def test_t6_10_recover_checks_for_sidecars_before_it_opens_the_database(tmp_path, monkeypatch):
    live, src, new_state = build(tmp_path, "clean")

    def crash(p):
        if p == "after-replace":
            raise bh.SimulatedCrash(p)
    with pytest.raises(bh.SimulatedCrash):
        backup.restore(live, src, crash=crash)
    stale = live.db_path.with_name("notes.db-wal")
    stale.write_bytes(b"old changes that must not be mixed in")
    real_unlink = backup._unlink
    monkeypatch.setattr(backup, "_unlink", lambda p: (_ for _ in ()).throw(PermissionError("x")) if p == stale else real_unlink(p))
    opened = []
    real_verify = backup.verify_db
    monkeypatch.setattr(backup, "verify_db", lambda *a: (opened.append(1), real_verify(*a)))
    with pytest.raises(backup.RestoreFailed):
        backup.recover(live)
    assert opened == []  # the database was not opened with a stale -wal beside it
    monkeypatch.undo()
    backup.recover(live)  # now it can be removed
    assert not stale.exists()
    assert bh.state(live.db_path) == new_state
