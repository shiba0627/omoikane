"""Backups, restore, the work lock and the ZIP export (IMPLEMENTATION.md 2.12).

The rules that keep the data safe:

* Every copy of the database goes through db.snapshot() (no login sessions in it).
* restore() never touches notes.db until a finished, checked file is ready next to it, the old
  database is saved, and notes.db has no -wal / -shm. Then one os.replace() swaps it in.
  notes.db exists at every moment. Clean-up never decides what is correct: recover() does.
* Two byte locks in omoikane.lock: byte 0 = the app is running, byte 1 = some job (restore,
  backup command, set-password, start-up) is working on the data. The OS frees them when a
  process dies, however it dies.
"""
from __future__ import annotations

import hashlib
import json
import msvcrt
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import time
import unicodedata
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

import yaml

from . import db

LOCK_NAME = "omoikane.lock"
JOURNAL_NAME = "restore.journal"
WORK_NAME = "restore-work.db"
TMP_DIR = "tmp"
SIDECARS = ("-wal", "-shm")
# The columns of `pages` by database version: v1.0 (version 2 and older) has `type`; v1.1 (3) does not.
PAGE_COLUMNS_V1 = {"id", "title", "format", "body", "search_text", "author", "type", "version",
                   "created_at", "updated_at", "imported_at", "deleted_at"}
PAGE_COLUMNS = PAGE_COLUMNS_V1 - {"type"}
KINDS_VERSION = 3  # the first version with `types` and `page_types`


def page_columns_for(version: int) -> set[str]:
    return PAGE_COLUMNS if version >= KINDS_VERSION else PAGE_COLUMNS_V1


def kinds_problem(c: sqlite3.Connection, version: int) -> str | None:
    """Why the kinds of a database (version 3 or newer) are not usable, or None. Older versions
    have no kind tables yet (the migration makes them), so they are not asked."""
    if version < KINDS_VERSION:
        return None
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"types", "page_types"} <= have:
        return "種類の表（types、page_types）がありません。"
    if c.execute("PRAGMA foreign_key_check").fetchall():
        return "ページと種類の結び付きに、存在しないページや種類を指すものがあります。"
    return None


class BackupError(Exception):
    """The message is shown to the user as it is."""


class AppRunning(BackupError):
    pass


class WorkBusy(BackupError):
    pass


class RestoreRefused(BackupError):
    """The file cannot be restored. Nothing was changed."""


class RestoreFailed(BackupError):
    """Something failed during the swap. notes.db is as it was (or verified); the message says where the saved copy is."""


def _no_crash(point: str) -> None:  # the real restore never stops anywhere; tests pass their own
    return None


# --- locks -------------------------------------------------------------------------------------

class ByteLock:
    def __init__(self, path: Path, byte: int) -> None:
        self.path, self.byte, self.fd = path, byte, None

    def acquire(self, timeout: float = 0.0) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + timeout
        while True:
            try:
                os.lseek(fd, self.byte, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                self.fd = fd
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return False
                time.sleep(0.05)

    def release(self) -> None:
        if self.fd is None:
            return
        try:
            os.lseek(self.fd, self.byte, os.SEEK_SET)
            msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        os.close(self.fd)
        self.fd = None


def _lock_path(settings) -> Path:
    return settings.data_dir / LOCK_NAME


WORK_WAIT = 5.0  # seconds a command waits for the work lock (tests set 0)
BUSY_MESSAGE = "復元またはほかの作業中です。終わってから、もう一度お試しください。"


@contextmanager
def work_lock(settings, timeout: float | None = None):
    """Byte 1. Taken by backup, set-password and restore. Works while the app runs."""
    lock = ByteLock(_lock_path(settings), 1)
    if not lock.acquire(WORK_WAIT if timeout is None else timeout):
        raise WorkBusy(BUSY_MESSAGE)
    try:
        yield
    finally:
        lock.release()


@contextmanager
def restore_locks(settings):
    """Byte 1, then byte 0: the app must not be running, and nothing else may be working."""
    work = ByteLock(_lock_path(settings), 1)
    if not work.acquire():
        raise WorkBusy(BUSY_MESSAGE)
    app = ByteLock(_lock_path(settings), 0)
    if not app.acquire():
        work.release()
        raise AppRunning("アプリが起動中です。アプリを止めてから（Ctrl+C）、もう一度実行してください。")
    try:
        yield
    finally:
        app.release()
        work.release()


class Instance:
    """What serve() holds while the app runs."""

    def __init__(self, app: ByteLock, work: ByteLock) -> None:
        self.app, self.work = app, work

    def release_work(self) -> None:
        self.work.release()

    def release(self) -> None:
        self.work.release()
        self.app.release()


def acquire_instance(settings) -> Instance:
    """Byte 0 for as long as the app runs, byte 1 for start-up work (recover, init_db)."""
    app = ByteLock(_lock_path(settings), 0)
    if not app.acquire():
        probe = ByteLock(_lock_path(settings), 1)
        if probe.acquire():
            probe.release()
            raise AppRunning("Omoikaneはすでに起動しています。")
        raise WorkBusy("復元またはほかの作業中のため、起動できません。終わってから、もう一度起動してください。")
    work = ByteLock(_lock_path(settings), 1)
    if not work.acquire(WORK_WAIT):
        app.release()
        raise WorkBusy("復元またはほかの作業中のため、起動できません。終わってから、もう一度起動してください。")
    return Instance(app, work)


# --- files -------------------------------------------------------------------------------------

def _retry(fn, tries: int = 30, pause: float = 0.1):
    """Windows can refuse a rename or delete for a moment (virus scanners, indexers)."""
    for i in range(tries):
        try:
            return fn()
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(pause)


def _replace(src: Path, dst: Path) -> None:
    _retry(lambda: os.replace(src, dst))


def _unlink(path: Path) -> None:
    try:
        _retry(path.unlink)
    except FileNotFoundError:
        pass


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _copy_checked(src: Path, dest: Path) -> None:
    """Copy and prove the copy is whole (same size and SHA-256), then fsync."""
    shutil.copyfile(src, dest)
    if dest.stat().st_size != src.stat().st_size or _sha(dest) != _sha(src):
        raise OSError(f"コピーを確認できませんでした: {dest}")
    db._fsync_file(dest)


def _sidecar(db_path: Path, suffix: str) -> Path:
    return db_path.with_name(db_path.name + suffix)


def clear_sidecars(db_path: Path) -> None:
    """notes.db-wal and -shm must not exist when notes.db is swapped or first opened.

    Deletes them WITHOUT opening the database, and checks that they are gone. If one cannot
    be removed, raises (the caller stops before touching anything else).
    """
    for suffix in SIDECARS:
        p = _sidecar(db_path, suffix)
        try:
            _unlink(p)
        except OSError:
            pass
        if p.exists():
            raise RestoreFailed(f"{p.name} を消せませんでした。ほかのプログラムが使っていないか確かめてください。"
                                "何も変えずに中止しました。")


def put_back_sidecars(live: Path, saved: Path | None) -> None:
    """The old database's -wal / -shm were removed after a raw copy was made. If the swap did
    not happen, copy them back so notes.db is exactly what it was."""
    if saved is None:
        return
    for s in SIDECARS:
        copy = _sidecar(saved, s)
        if copy.exists() and not _sidecar(live, s).exists():
            shutil.copyfile(copy, _sidecar(live, s))


def sweep_tmp(settings) -> None:
    """Start-up: nothing the app wrote to its tmp folder may stay (the app lock is held)."""
    d = settings.data_dir / TMP_DIR
    if d.is_dir():
        for p in d.iterdir():
            try:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
            except OSError:
                pass


# --- backups -----------------------------------------------------------------------------------

_NAME = re.compile(r"^(?P<kind>notes|before-restore|before-migrate-v\d+-to-v\d+)-(?P<ts>\d{8}-\d{6})(?:-\d+)?\.db$")
KIND_LABEL = {"notes": "手動", "before-restore": "復元の前", "before-migrate": "DBの更新の前"}


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def list_backups(settings) -> list[dict]:
    """Backup files, newest first. Only complete files with a recognised name (no .tmp, -wal...)."""
    out = []
    d = settings.backups_dir
    if not d.is_dir():
        return out
    for p in d.iterdir():
        m = _NAME.match(p.name)
        if not m or not p.is_file():
            continue
        try:
            when = datetime.strptime(m["ts"], "%Y%m%d-%H%M%S")
        except ValueError:
            continue
        kind = m["kind"].split("-v")[0] if m["kind"].startswith("before-migrate") else m["kind"]
        out.append({"name": p.name, "kind": KIND_LABEL[kind], "when": when,
                    "when_text": when.strftime("%Y-%m-%d %H:%M:%S"), "size": p.stat().st_size,
                    "size_text": human_size(p.stat().st_size)})
    out.sort(key=lambda x: (x["when"], x["name"]), reverse=True)
    return out


STALE_DAYS = 7


def last_manual_backup(settings) -> dict | None:
    """The newest backup made on purpose (screen, command, tray icon: `notes-…db`). The ones made
    automatically before a restore or a migration are not counted (SPEC 5.9)."""
    try:
        items = [i for i in list_backups(settings) if i["kind"] == KIND_LABEL["notes"]]
    except OSError:
        return None
    return items[0] if items else None


def backup_status(settings, now: datetime) -> dict:
    """{"last": text or "", "stale": bool}. stale: none yet, or the last one is STALE_DAYS or more old."""
    last = last_manual_backup(settings)
    if last is None:
        return {"last": "", "stale": True}
    return {"last": last["when"].strftime("%Y-%m-%d %H:%M"), "stale": (now - last["when"]).days >= STALE_DAYS}


def create_backup(settings) -> Path:
    if not settings.db_path.exists():
        raise BackupError("データベースがまだありません。")
    return db.snapshot(settings.db_path, settings.backups_dir / f"notes-{db.stamp()}.db")


def create_backup_locked(settings) -> Path:
    """What `uv run omoikane backup` does, also for the tray icon: take the work lock, finish a
    restore that was cut short (if any), then make the backup. The app may be running."""
    with work_lock(settings):
        recover(settings)
        return create_backup(settings)


def describe_db(path: Path) -> dict:
    """Page count and newest update, read without changing anything."""
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        n, latest = c.execute("SELECT count(*), max(updated_at) FROM pages").fetchone()
        return {"pages": n, "latest": latest}
    finally:
        c.close()


# --- restore -----------------------------------------------------------------------------------

def verify_db(path: Path, version: int) -> None:
    """Open read-only (creates no -wal), integrity_check, version and the pages columns."""
    try:
        c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            ok = c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            v = c.execute("PRAGMA user_version").fetchone()[0]
            cols = {r[1] for r in c.execute("PRAGMA table_info(pages)")}
            problem = kinds_problem(c, v)
        finally:
            c.close()
    except sqlite3.Error as e:
        raise RestoreFailed(f"データベースを確認できませんでした（{e}）") from e
    if not ok or v != version or cols != page_columns_for(v) or problem:
        raise RestoreFailed("データベースの検査に合格しませんでした。" + (problem or ""))


def _prepare_work(work: Path, source: Path) -> dict:
    """Check the copy of the backup, migrate it if old, strip the sessions. Raises RestoreRefused."""
    with open(work, "rb") as f:
        head = f.read(16)
    if head != b"SQLite format 3\x00":
        raise RestoreRefused("SQLiteのデータベースではありません。")
    wal = _sidecar(source, "-wal")
    if wal.exists() and wal.stat().st_size > 0:
        raise RestoreRefused("このファイルには、書き込みの途中の記録（-wal）が付いています。"
                             "アプリが作ったバックアップ（backupsの中のファイル）を指定してください。")
    target = len(db.MIGRATIONS)
    try:
        c = sqlite3.connect(work)
        try:
            if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RestoreRefused("ファイルが壊れています（検査に合格しませんでした）。")
            version = c.execute("PRAGMA user_version").fetchone()[0]
            cols = {r[1] for r in c.execute("PRAGMA table_info(pages)")}
            if version == 0 or cols != page_columns_for(version):
                raise RestoreRefused("Omoikaneのバックアップではありません。")
            if version > target:
                raise RestoreRefused(db.too_new_message(version, target).replace(
                    "このデータは", "このバックアップは") + "復元はしていません。")
            if version < target:
                db.migrate(c, version)
            problem = kinds_problem(c, len(db.MIGRATIONS))  # after the migration: every version is checked
            if problem:
                raise RestoreRefused("バックアップの種類のデータが正しくありません。" + problem)
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                c.execute("DELETE FROM sessions")
            c.commit()
            c.execute("VACUUM")
            c.execute("PRAGMA journal_mode=DELETE")
            if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RestoreRefused("移行したあとの検査に合格しませんでした。")
        finally:
            c.close()
    except sqlite3.Error as e:
        raise RestoreRefused(f"データベースとして読めません（{e}）。") from e
    db._fsync_file(work)
    verify_db(work, target)
    info = describe_db(work)
    info["from_version"] = version
    return info


def _write_json_atomic(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    db._fsync_file(tmp)
    _replace(tmp, path)


def _free_base(folder: Path) -> Path:
    """before-restore-<time>.db whose -wal and -shm names are free too."""
    n = 1
    while True:
        name = f"before-restore-{db.stamp()}" + ("" if n == 1 else f"-{n}") + ".db"
        p = folder / name
        if not any(_sidecar(p, s).exists() for s in ("", *SIDECARS)):
            return p
        n += 1


def _save_original(settings, final: Path) -> str:
    """Keep the current database in backups/ before it is replaced. notes.db is only read.

    Healthy (a read-only integrity_check passes): checkpoint it (so -wal and -shm go away) and
    snapshot it -> "snapshot".
    Otherwise (damaged, or a -wal that cannot be merged): without writing anything, copy notes.db, -wal and -shm as they
    are, check each copy by SHA-256, and name them together -> "raw". notes.db is never moved.
    """
    path = settings.db_path
    try:
        # Look first, read-only: even a checkpoint writes to the file, and a damaged database
        # (with a -wal that may hold the only copy of recent changes) must not be written to.
        ro = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            if ro.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("not healthy")
        finally:
            ro.close()
        c = sqlite3.connect(path, timeout=2)
        try:
            busy = c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy or c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("not healthy")
            if c.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
                raise sqlite3.DatabaseError("journal mode")
        finally:
            c.close()
        if any(_sidecar(path, s).exists() for s in SIDECARS):
            raise sqlite3.DatabaseError("sidecars remain")
        saved = db.snapshot(path, final)
        if saved != final:  # a same-second name existed: the journal must name the real file
            raise OSError("name taken")
        return "snapshot"
    except (sqlite3.Error, OSError):
        pass
    tmps = []
    try:
        for suffix in ("", *SIDECARS):
            src = _sidecar(path, suffix)
            if src.exists():
                t = final.with_name(final.name + suffix + f".{secrets.token_hex(4)}.tmp")
                tmps.append((t, final.with_name(final.name + suffix)))
                _copy_checked(src, t)
        # .db is renamed last: the list shows a backup only when the whole set is in place
        for t, dest in sorted(tmps, key=lambda x: x[1].name == final.name):
            os.rename(t, dest)
        return "raw"
    except BaseException:
        for t, _ in tmps:
            try:
                t.unlink()
            except OSError:
                pass
        raise


@dataclass
class RestoreResult:
    saved: Path | None
    pages: int
    from_version: int


def restore(settings, source: Path, *, confirm: Callable[[dict, dict | None], bool] | None = None,
            crash: Callable[[str], None] = _no_crash) -> RestoreResult | None:
    """Restore `source` as the database. Returns None if `confirm` said no.

    `crash(point)` is called between the steps; tests use it to stop the process at each one.
    """
    source = Path(source)
    if not source.is_file():
        raise RestoreRefused(f"ファイルが見つかりません: {source}")
    with restore_locks(settings):
        recover(settings)
        live = settings.db_path
        if live.exists() and os.path.samefile(source, live):
            raise RestoreRefused("いま使っているデータベースそのものは、復元できません。")
        work = settings.data_dir / WORK_NAME
        journal = settings.data_dir / JOURNAL_NAME
        saved_path: Path | None = None
        swapped = False
        try:
            _copy_checked(source, work)
            crash("work-copied")
            info = _prepare_work(work, source)
            crash("validated")
            current = None
            if live.exists():
                try:
                    current = describe_db(live)
                except sqlite3.Error:
                    current = {"pages": None, "latest": None}
            if confirm is not None and not confirm(info, current):
                _unlink(work)
                return None
            final = _free_base(settings.backups_dir) if live.exists() else None
            settings.backups_dir.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(journal, {"work": WORK_NAME, "saved": final.name if final else None,
                                         "target_version": len(db.MIGRATIONS)})
            crash("journal")
            if final is not None:
                _save_original(settings, final)
                saved_path = final
                crash("saved")
                # old -wal / -shm must be gone before the swap; if they cannot be removed, stop here
                clear_sidecars(live)
            crash("sidecars-clear")
            crash("before-replace")
            try:
                _replace(work, live)
            except OSError as e:
                raise RestoreFailed(
                    f"データベースを差し替えられませんでした（{e}）。元のデータベースは変わっていません。"
                    + (f"\n元のデータベースのコピーは残してあります: {saved_path}" if saved_path else "")) from e
            swapped = True
            crash("after-replace")
            clear_sidecars(live)  # not opened yet; nothing from the old database may stay next to it
            verify_db(live, len(db.MIGRATIONS))
            crash("verified")
            _unlink(journal)
            return RestoreResult(saved_path, info["pages"], info["from_version"])
        except Exception as e:
            kept = f"\n元のデータベースのコピーは残してあります: {saved_path}" if saved_path else ""
            if swapped:
                # The new database is in place. The journal stays: the next start (or restore)
                # runs recover(), which checks it and goes back to the saved copy if it is bad.
                raise RestoreFailed(f"差し替えのあとの確認に失敗しました（{e}）。次に起動するときに、もう一度確認します。"
                                    + kept) from e
            # notes.db was not replaced: it is still the old database. Remove what we made.
            for p in (work, journal):
                try:
                    p.unlink()
                except OSError:
                    pass
            try:
                put_back_sidecars(live, saved_path)
            except OSError:
                pass
            if isinstance(e, BackupError):
                if saved_path is None or str(saved_path) in str(e):
                    raise
                raise type(e)(f"{e}{kept}") from e
            raise RestoreFailed(f"復元に失敗しました（{e}）。元のデータベースは変わっていません。{kept}") from e


def recover(settings) -> None:
    """Finish or undo a restore that was cut short. Call it with the work lock held.

    notes.db always exists, so there are only two cases:
      work file still there -> the swap did not happen: delete it (notes.db is the old database).
      work file gone        -> the swap happened: remove stale -wal/-shm (without opening the DB),
                               check the database, and go back to the saved copy if it is bad.
    """
    d = settings.data_dir
    journal = d / JOURNAL_NAME
    work = d / WORK_NAME
    live = settings.db_path
    if journal.exists():
        try:
            info = json.loads(journal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        saved = settings.backups_dir / info["saved"] if info.get("saved") else None
        if work.exists():
            if not live.exists():  # cannot happen by design; never leave the app without a database
                clear_sidecars(live)
                _replace(work, live)
            else:
                _unlink(work)
                put_back_sidecars(live, saved)
        else:
            clear_sidecars(live)
            target = info.get("target_version", len(db.MIGRATIONS))
            try:
                verify_db(live, target)
            except RestoreFailed:
                if saved is None or not saved.exists() or any(_sidecar(saved, s).exists() for s in SIDECARS):
                    raise
                _unlink(work)
                shutil.copyfile(saved, work)
                clear_sidecars(live)
                _replace(work, live)
        _unlink(journal)
    for p in d.glob("restore-work*"):
        _unlink(p)
    if settings.backups_dir.is_dir():
        old = time.time() - 3600
        for p in settings.backups_dir.glob("*.tmp"):
            try:
                if p.stat().st_mtime < old:
                    p.unlink()
            except OSError:
                pass


# --- export ------------------------------------------------------------------------------------

_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
MAX_NAME = 80


def safe_stem(title: str) -> str:
    s = unicodedata.normalize("NFC", title)
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", s).strip().rstrip(" .")
    if not s:
        s = "無題"
    if s.split(".")[0].strip().upper() in _RESERVED:
        s = "_" + s
    return s


def _fit(stem: str, suffix: str) -> str:
    cut = stem[: MAX_NAME - len(suffix)].rstrip(" .")
    return (cut or "無題") + suffix


def unique_path(folder: str, title: str, ext: str, page_id: int, used: set[str]) -> str:
    """folder/title.ext; if that final name is taken (by any page, case-insensitively: Windows),
    try title-id, then title-id-2, title-id-3... until the FINAL name is free. The name is
    added to `used`, so two pages never get the same name, whatever the other titles are
    (for example two pages "a" and one page "a-2")."""
    stem = safe_stem(title)
    k = 0
    while True:
        suffix = "" if k == 0 else (f"-{page_id}" if k == 1 else f"-{page_id}-{k}")
        path = f"{folder}/{_fit(stem, suffix)}{ext}"
        if path.casefold() not in used:
            used.add(path.casefold())
            return path
        k += 1


def _dump(value, flow: bool) -> str:
    return yaml.safe_dump(value, allow_unicode=True, default_flow_style=flow, width=10**6).rstrip("\n")


def markdown_bytes(row, names: list[str]) -> bytes:
    """`names`: the page's kinds in list order. None: no `type` line; one: `type: 自炊`;
    several: `type: [自炊, 学習]` (one line). Quoted by YAML where a name needs it."""
    meta = {"title": row["title"]}
    if row["author"]:
        meta["author"] = row["author"]
    meta["created"] = row["created_at"]
    front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False, width=10**6)
    if len(names) == 1:
        front += "type: " + _dump(names[0], False) + "\n"
    elif names:
        front += "type: " + _dump(list(names), True) + "\n"
    # the body follows the closing --- directly: the importer takes everything after it as the body
    return ("---\n" + front + "---\n" + row["body"]).encode("utf-8")


def _page_bytes(row) -> bytes:
    """`row` is a dict with the page's columns and `types` (its kind names)."""
    # An HTML page is written as it was imported; its kinds are only in manifest.json.
    return markdown_bytes(row, row["types"]) if row["format"] == "markdown" else row["body"].encode("utf-8")


def export_zip(settings):
    """-> (file object positioned at 0, size, download name). The file is a delete-on-close
    temporary file in the app's own tmp folder: closing it, or the process ending, removes it."""
    tmp_dir = settings.data_dir / TMP_DIR
    tmp_dir.mkdir(parents=True, exist_ok=True)
    f = tempfile.TemporaryFile(dir=tmp_dir)
    try:
        conn = db.connect(settings.db_path)
        try:
            conn.execute("BEGIN")  # one snapshot of the whole database
            rows = conn.execute(
                "SELECT id, title, format, body, author, version, created_at, "
                "updated_at, imported_at FROM pages WHERE deleted_at IS NULL ORDER BY id").fetchall()
            # the real names, in list order (not the 、-joined display text: a name may contain 、)
            names_of: dict[int, list[str]] = {}
            for r in conn.execute("SELECT pt.page_id, t.name FROM page_types pt JOIN types t ON t.id = pt.type_id "
                                  "ORDER BY pt.page_id, t.position, t.id"):
                names_of.setdefault(r[0], []).append(r[1])
            used: set[str] = set()
            entries = []
            with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
                for row in rows:
                    ext = ".md" if row["format"] == "markdown" else ".html"
                    path = unique_path("markdown" if row["format"] == "markdown" else "html",
                                       row["title"], ext, row["id"], used)
                    z.writestr(path, _page_bytes({**dict(row), "types": names_of.get(row["id"], [])}))
                    entries.append({"id": row["id"], "path": path, "title": row["title"],
                                    "format": row["format"], "author": row["author"], "types": names_of.get(row["id"], []),
                                    "version": row["version"], "created_at": row["created_at"],
                                    "updated_at": row["updated_at"], "imported_at": row["imported_at"]})
                manifest = {"app": "Omoikane", "format": 2,
                            "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                            "page_count": len(entries), "pages": entries}
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        finally:
            conn.close()
        with zipfile.ZipFile(f) as z:  # a broken ZIP is never sent
            if z.testzip() is not None or len(z.namelist()) != len(entries) + 1:
                raise OSError("書き出したファイルの検査に合格しませんでした。")
        size = f.seek(0, os.SEEK_END)
        f.seek(0)
        return f, size, f"omoikane-export-{db.stamp()}.zip"
    except BaseException:
        f.close()
        raise


def iter_file(f, chunk: int = 65536):
    try:
        while True:
            data = f.read(chunk)
            if not data:
                return
            yield data
    finally:
        f.close()
