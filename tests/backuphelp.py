"""Helpers for the stage 6 tests. Everything happens inside a temporary folder."""
import os
import sqlite3
from pathlib import Path

from omoikane import db, pages
from omoikane.config import Settings


class SimulatedCrash(BaseException):
    """A process that stops dead: not an Exception, so no `except Exception` clean-up runs."""


def settings_in(folder: Path, **kw) -> Settings:
    folder.mkdir(parents=True, exist_ok=True)
    return Settings(data_dir=folder, **kw)


def fill(settings, n: int = 3, tag: str = "p", size: int = 2000, trash_last: bool = True) -> None:
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    try:
        for i in range(n):
            pid = pages.create(conn, title=f"{tag}{i}", body=(f"{tag}{i} " * size)[:size], author="Muse",
                               type_="自炊")
            if trash_last and i == n - 1:
                pages.set_trashed(conn, pid, 1, True)
        with conn:
            conn.execute("INSERT INTO sessions (token_hash, expires_at, pw_id) VALUES ('SESSIONMARK123', '2099-01-01T00:00:00Z', 'x')")
    finally:
        conn.close()


# `pages` without the v1.0 `type` column: these are the columns every version has. The kinds are
# compared separately with kinds_of().
COMMON = ("id, title, format, body, search_text, author, version, created_at, updated_at, "
          "imported_at, deleted_at")


def rows(path: Path):
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        return c.execute(f"SELECT {COMMON} FROM pages ORDER BY id").fetchall()
    finally:
        c.close()


def kinds_of(path: Path):
    """[(page id, kind name or '未分類')] for every page, whichever version the database is."""
    c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if "type" in {r[1] for r in c.execute("PRAGMA table_info(pages)")}:  # v1.0
            return c.execute("SELECT id, type FROM pages ORDER BY id").fetchall()
        return c.execute(
            "SELECT p.id, COALESCE((SELECT t.name FROM page_types pt JOIN types t ON t.id = pt.type_id "
            "WHERE pt.page_id = p.id ORDER BY t.position), '未分類') FROM pages p ORDER BY p.id").fetchall()
    finally:
        c.close()


def state(path: Path):
    """The rows if the database opens and passes integrity_check, else the file's bytes."""
    try:
        c = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            if c.execute("PRAGMA integrity_check").fetchall() == [("ok",)]:
                return ("rows", c.execute(f"SELECT {COMMON} FROM pages ORDER BY id").fetchall())
        finally:
            c.close()
    except sqlite3.Error:
        pass
    return ("bytes", path.read_bytes())


def no_leftovers(settings) -> list[str]:
    left = [p.name for p in settings.data_dir.glob("restore-work*")]
    left += [p.name for p in settings.data_dir.glob("restore.journal*")]
    if settings.backups_dir.is_dir():
        left += [p.name for p in settings.backups_dir.glob("*.tmp")]
    return left
