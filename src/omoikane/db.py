"""SQLite connection and schema (versioned via PRAGMA user_version)."""
from __future__ import annotations

import os
import secrets
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

# The kinds registered when the database moves to v1.1, in this order (SPEC2 6.1).
SEED_TYPES = ("リサーチ", "Q&A", "自炊", "学習")
# What the v1.0 pages.type column allowed. Frozen: _v1 builds the v1.0 table, and tests use it
# to make old databases. Never change it.
_V1_TYPES = (*SEED_TYPES, "未分類")


def name_key(name: str) -> str:
    """What decides that two kind names are the same: width and case are ignored (SPEC2 5.7)."""
    return unicodedata.normalize("NFKC", name).casefold()


def connect(path: Path, *, foreign_keys: bool = True) -> sqlite3.Connection:
    # One connection per request, used one step at a time. FastAPI may run the dependency and
    # the endpoint on different worker threads, so the thread check is turned off.
    conn = sqlite3.connect(path, timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    # A migration that rebuilds a table connects with foreign_keys=False (see _v3).
    conn.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    return conn


def _v1(conn: sqlite3.Connection) -> None:
    types = ",".join("'" + t + "'" for t in _V1_TYPES)
    conn.execute(
        f"""CREATE TABLE pages (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            format TEXT NOT NULL CHECK (format IN ('markdown','html')),
            body TEXT NOT NULL,
            search_text TEXT NOT NULL,
            author TEXT NULL,
            type TEXT NOT NULL CHECK (type IN ({types})),
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            imported_at TEXT NULL,
            deleted_at TEXT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE import_drafts (
            id TEXT PRIMARY KEY,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        )"""
    )
    conn.execute(
        """CREATE TABLE sessions (
            token_hash TEXT PRIMARY KEY,
            expires_at TEXT NOT NULL
        )"""
    )


def _v2(conn: sqlite3.Connection) -> None:
    # pw_id: which password the session was made for. Old rows ('') never match.
    conn.execute("ALTER TABLE sessions ADD COLUMN pw_id TEXT NOT NULL DEFAULT ''")


class MigrationCheckFailed(sqlite3.DatabaseError):
    """A check inside a migration did not hold. The migration is rolled back."""


_PAGE_COLUMNS_V3 = ("id", "title", "format", "body", "search_text", "author", "version",
                    "created_at", "updated_at", "imported_at", "deleted_at")
_COLS = ", ".join(_PAGE_COLUMNS_V3)


def _v3_create_types(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE types (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            name_key TEXT NOT NULL UNIQUE,
            position INTEGER NOT NULL,
            created_at TEXT NOT NULL
        )""")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for position, name in enumerate(SEED_TYPES, start=1):
        conn.execute("INSERT INTO types (name, name_key, position, created_at) VALUES (?, ?, ?, ?)",
                     (name, name_key(name), position, now))


def _v3_create_page_types(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE page_types (
            page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
            type_id INTEGER NOT NULL REFERENCES types(id) ON DELETE CASCADE,
            PRIMARY KEY (page_id, type_id)
        )""")
    conn.execute("CREATE INDEX page_types_by_type ON page_types (type_id, page_id)")


def _v3_assign_types(conn: sqlite3.Connection) -> None:
    # '未分類' matches no row of `types`, so those pages get no kind (trashed pages are moved too).
    conn.execute("INSERT INTO page_types (page_id, type_id) "
                 "SELECT p.id, t.id FROM pages p JOIN types t ON t.name = p.type")


def _v3_copy_pages(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE pages_new (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            format TEXT NOT NULL CHECK (format IN ('markdown','html')),
            body TEXT NOT NULL,
            search_text TEXT NOT NULL,
            author TEXT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            imported_at TEXT NULL,
            deleted_at TEXT NULL
        )""")
    conn.execute(f"INSERT INTO pages_new ({_COLS}) SELECT {_COLS} FROM pages")


def _v3_verify(conn: sqlite3.Connection) -> None:
    """While the old `pages` still exists: the copy and the kinds must match it exactly."""
    def one(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    old, new = one("SELECT count(*) FROM pages"), one("SELECT count(*) FROM pages_new")
    if old != new:
        raise MigrationCheckFailed(f"page count differs: {old} -> {new}")
    if conn.execute(f"SELECT {_COLS} FROM pages EXCEPT SELECT {_COLS} FROM pages_new").fetchone() \
            or conn.execute(f"SELECT {_COLS} FROM pages_new EXCEPT SELECT {_COLS} FROM pages").fetchone():
        raise MigrationCheckFailed("page contents differ")
    if one("SELECT count(*) FROM types") != len(SEED_TYPES):
        raise MigrationCheckFailed("kinds differ")
    bad = one("""SELECT count(*) FROM pages p WHERE NOT (
        (p.type = '未分類' AND NOT EXISTS (SELECT 1 FROM page_types pt WHERE pt.page_id = p.id))
        OR (p.type <> '未分類'
            AND (SELECT count(*) FROM page_types pt WHERE pt.page_id = p.id) = 1
            AND EXISTS (SELECT 1 FROM page_types pt JOIN types t ON t.id = pt.type_id
                        WHERE pt.page_id = p.id AND t.name = p.type)))""")
    if bad:
        raise MigrationCheckFailed(f"{bad} page(s) got the wrong kind")
    if one("SELECT count(*) FROM page_types") != one("SELECT count(*) FROM pages WHERE type <> '未分類'"):
        raise MigrationCheckFailed("page_types count differs")


def _v3_swap(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE pages")
    conn.execute("ALTER TABLE pages_new RENAME TO pages")


def _v3_final_checks(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA foreign_key_check").fetchall():
        raise MigrationCheckFailed("foreign key check failed")
    if [r[0] for r in conn.execute("PRAGMA integrity_check")] != ["ok"]:  # rows may be sqlite3.Row
        raise MigrationCheckFailed("integrity check failed")
    if [r[1] for r in conn.execute("PRAGMA table_info(pages)")] != list(_PAGE_COLUMNS_V3):
        raise MigrationCheckFailed("pages columns differ")


_V3_STEPS = [_v3_create_types, _v3_create_page_types, _v3_assign_types, _v3_copy_pages,
             _v3_verify, _v3_swap, _v3_final_checks]


def _v3(conn: sqlite3.Connection) -> None:
    """v1.1: pages.type (one of five fixed values) becomes `types` and `page_types` (SPEC2 6.1).

    `pages` has to be rebuilt (it carried a CHECK on `type`), the way SQLite documents it:
    build the new table, copy, check, drop the old one, rename. migrate() runs this inside one
    transaction with foreign_keys OFF, so any failure leaves the database as it was.
    """
    for step in _V3_STEPS:
        step(conn)


MIGRATIONS = [_v1, _v2, _v3]


class DatabaseTooNew(Exception):
    """The database was made by a newer Omoikane than this one."""

    def __init__(self, found: int, supported: int) -> None:
        super().__init__(f"found {found}, supported {supported}")
        self.found, self.supported = found, supported


def too_new_message(found: int, supported: int) -> str:
    return (f"このデータは、より新しい版のOmoikane（DBの版 {found}）で作られています。"
            f"このアプリはDBの版 {supported} までです。アプリを更新してください。")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def snapshot(src: Path, dest: Path) -> Path:
    """A consistent copy of the database `src` (VACUUM INTO) at `dest`, without login sessions.

    Every backup the app makes goes through here. The copy is built under a temporary name,
    stripped of `sessions` (and compacted, so the deleted rows are not left in free pages),
    checked with integrity_check and only then renamed. If `dest` exists, "-2", "-3"... is
    added to the name; an existing file is never overwritten. Returns the final path.
    On any failure the temporary file is removed and no file with a final name appears.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f"{dest.name}.{secrets.token_hex(4)}.tmp"
    try:
        src_conn = sqlite3.connect(src, timeout=5)
        try:
            src_conn.execute("VACUUM INTO ?", (str(tmp),))
        finally:
            src_conn.close()
        c = sqlite3.connect(tmp)
        try:
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                c.execute("DELETE FROM sessions")
                c.commit()
            c.execute("VACUUM")
            c.execute("PRAGMA journal_mode=DELETE")
            if c.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("integrity_check failed")
        finally:
            c.close()
        _fsync_file(tmp)
        n = 1
        while True:
            final = dest if n == 1 else dest.with_name(f"{dest.stem}-{n}{dest.suffix}")
            try:
                os.rename(tmp, final)  # never replaces an existing file (it raises on Windows)
                return final
            except FileExistsError:
                n += 1
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def migrate(conn: sqlite3.Connection, current: int) -> None:
    """Raise the schema from version `current` to the newest, one step at a time.

    Each step is ONE explicit transaction (BEGIN IMMEDIATE ... COMMIT) that includes the new
    user_version. Python's sqlite3 does not open a transaction before CREATE / DROP / ALTER, so
    `with conn:` is not enough for a step that rebuilds a table. If a step raises, it is rolled
    back (the file is as it was before the step) and the exception goes on.
    The connection is left with foreign_keys OFF and isolation_level None.
    """
    if conn.in_transaction:
        raise RuntimeError("migrate() needs a connection with no open transaction")
    conn.isolation_level = None
    conn.execute("PRAGMA foreign_keys=OFF")  # no effect inside a transaction, so set it first
    for i, fn in enumerate(MIGRATIONS[current:], start=current + 1):
        conn.execute("BEGIN IMMEDIATE")
        try:
            fn(conn)
            conn.execute(f"PRAGMA user_version={i}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def read_user_version(path: Path) -> int:
    c = sqlite3.connect(path)  # does not change the journal mode
    try:
        return c.execute("PRAGMA user_version").fetchone()[0]
    finally:
        c.close()


def init_db(path: Path, backups_dir: Path | None = None) -> None:
    """Create or upgrade the schema.

    A database that is NEWER than this app is refused untouched (DatabaseTooNew). An existing
    database that needs a migration is first copied to backups/before-migrate-vN-to-vM-*.db;
    if that copy cannot be made, nothing is migrated. A brand new database needs no copy.
    """
    target = len(MIGRATIONS)
    current = read_user_version(path) if path.exists() else 0
    if current > target:
        raise DatabaseTooNew(current, target)
    if 1 <= current < target:
        folder = backups_dir if backups_dir is not None else path.parent / "backups"
        snapshot(path, folder / f"before-migrate-v{current}-to-v{target}-{stamp()}.db")
    conn = connect(path, foreign_keys=False)
    try:
        migrate(conn, current)
    finally:
        conn.close()
