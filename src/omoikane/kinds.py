"""Kinds of pages ("種類"). No web code here.

Stage 8-2: names are checked here (SPEC2 5.7), kinds are added, renamed and deleted here, and a
page may carry several kinds. Importing and filtering by several kinds come in 8-3 and 8-4.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

from .db import name_key

NO_TYPE = "未分類"  # shown for a page with no kind; never stored as a kind

MAX_NAME = 20
SEPARATOR = "、"

# SQL for the kinds a page shows: all of them in position order joined with 、, or 未分類 if it
# has none. Use it as a column of a query on `pages`: SELECT ..., {TYPE_SQL} AS type FROM pages
TYPE_SQL = ("COALESCE((SELECT group_concat(name, '" + SEPARATOR + "') FROM ("
            "SELECT t.name AS name FROM page_types pt JOIN types t ON t.id = pt.type_id "
            f"WHERE pt.page_id = pages.id ORDER BY t.position, t.id)), '{NO_TYPE}')")


class NameError_(ValueError):
    """A kind name that is not allowed. The message says why, in Japanese."""


class NotFound(Exception):
    pass


def validate_name(name: str) -> str:
    """The name without surrounding spaces, or NameError_ with the reason (SPEC2 5.7)."""
    name = name.strip()
    if not name:
        raise NameError_("名前を入力してください。")
    if len(name) > MAX_NAME:
        raise NameError_(f"名前は{MAX_NAME}文字までです（{len(name)}文字あります）。")
    if "," in name or "，" in name:
        raise NameError_("名前にカンマ（,）は使えません。")
    if any(ord(c) < 32 or 0x7f <= ord(c) < 0xa0 or c in "\u2028\u2029" for c in name):
        raise NameError_("名前に改行や制御文字は使えません。")
    if name_key(name) == name_key(NO_TYPE):
        raise NameError_("「未分類」は、種類がないことを表す言葉なので使えません。")
    return name


def get(conn: sqlite3.Connection, type_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT id, name FROM types WHERE id = ?", (type_id,)).fetchone()
    if row is None:
        raise NotFound(type_id)
    return row


def _duplicate(conn, name: str, except_id: int | None = None) -> bool:
    row = conn.execute("SELECT id FROM types WHERE name_key = ?", (name_key(name),)).fetchone()
    return row is not None and row["id"] != except_id


def with_counts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """id, name and the number of pages that carry each kind. The trash is counted too."""
    return conn.execute(
        "SELECT t.id, t.name, (SELECT count(*) FROM page_types pt WHERE pt.type_id = t.id) AS pages "
        "FROM types t ORDER BY t.position, t.id").fetchall()


def count_pages(conn: sqlite3.Connection, type_id: int) -> int:
    return conn.execute("SELECT count(*) FROM page_types WHERE type_id = ?", (type_id,)).fetchone()[0]


def add(conn: sqlite3.Connection, name: str) -> int:
    name = validate_name(name)
    try:
        with conn:
            return _insert(conn, name)
    except sqlite3.IntegrityError:
        raise NameError_("同じ名前の種類がすでにあります（全角と半角、大文字と小文字は区別しません）。") from None


def _insert(conn, name: str) -> int:
    if _duplicate(conn, name):
        raise NameError_("同じ名前の種類がすでにあります（全角と半角、大文字と小文字は区別しません）。")
    if True:
        pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM types").fetchone()[0]
        cur = conn.execute("INSERT INTO types (name, name_key, position, created_at) VALUES (?, ?, ?, ?)",
                           (name, name_key(name), pos, datetime.now(timezone.utc).isoformat(timespec="seconds")))
        return cur.lastrowid


def rename(conn: sqlite3.Connection, type_id: int, name: str) -> None:
    """Only the name changes. No page is touched (version and updated_at stay)."""
    name = validate_name(name)
    get(conn, type_id)
    try:
        with conn:
            if _duplicate(conn, name, type_id):
                raise NameError_("同じ名前の種類がすでにあります（全角と半角、大文字と小文字は区別しません）。")
            conn.execute("UPDATE types SET name = ?, name_key = ? WHERE id = ?", (name, name_key(name), type_id))
    except sqlite3.IntegrityError:
        raise NameError_("同じ名前の種類がすでにあります（全角と半角、大文字と小文字は区別しません）。") from None


def delete(conn: sqlite3.Connection, type_id: int) -> None:
    """Remove the kind. Its page_types rows go with it (ON DELETE CASCADE); no page is deleted."""
    get(conn, type_id)
    with conn:
        conn.execute("DELETE FROM page_types WHERE type_id = ?", (type_id,))  # explicit; cascade is a backstop
        conn.execute("DELETE FROM types WHERE id = ?", (type_id,))


@dataclass
class Match:
    """A kind name read from a file, set against the kinds registered right now."""
    index: int            # position in the draft's names (what `register` refers to)
    name: str
    type_id: int | None   # the registered kind with the same name_key, or None
    problem: str | None   # why it cannot be registered (only when type_id is None)


def match_names(conn: sqlite3.Connection, names: list[str]) -> list[Match]:
    by_key = {r["name_key"]: r["id"] for r in conn.execute("SELECT id, name_key FROM types")}
    out = []
    for i, name in enumerate(names):
        type_id = by_key.get(name_key(name))
        problem = None
        if type_id is None:
            try:
                validate_name(name)
            except NameError_ as e:
                problem = str(e)
        out.append(Match(i, name, type_id, problem))
    return out


def register(conn: sqlite3.Connection, name: str) -> int:
    """Register the kind inside the caller's transaction (no commit). If a kind with the same
    name_key exists by now, that one is returned. NameError_ if the name is not allowed."""
    name = validate_name(name)
    row = conn.execute("SELECT id FROM types WHERE name_key = ?", (name_key(name),)).fetchone()
    return row["id"] if row else _insert(conn, name)


NONE = "none"  # the filter value for 未分類 (pages with no kind)
MAX_FILTER = 50


def parse_filter(conn: sqlite3.Connection, values: list[str]) -> tuple[str, ...]:
    """The kinds a list is filtered by, from the `type` values of the address (kind ids, or `none`).

    Anything else (not a number, a number that is no kind now, repeats, too many) is ignored, so
    a bad address shows the unfiltered list instead of an error. Order of first appearance."""
    have = {r[0] for r in conn.execute("SELECT id FROM types")}
    out: list[str] = []
    for v in values[:MAX_FILTER]:
        v = v.strip()
        if v == NONE or (v.isascii() and v.isdigit() and int(v) in have):
            v = NONE if v == NONE else str(int(v))
            if v not in out:
                out.append(v)
    return tuple(out)


def filter_options(conn: sqlite3.Connection) -> tuple[list[sqlite3.Row], int]:
    """(kinds with the number of live pages, the number of live pages with no kind).
    The trash is not counted (the kinds screen counts it)."""
    rows = conn.execute(
        "SELECT t.id, t.name, (SELECT count(*) FROM page_types pt JOIN pages p ON p.id = pt.page_id "
        "WHERE pt.type_id = t.id AND p.deleted_at IS NULL) AS pages FROM types t ORDER BY t.position, t.id"
    ).fetchall()
    none = conn.execute("SELECT count(*) FROM pages p WHERE p.deleted_at IS NULL AND NOT EXISTS "
                        "(SELECT 1 FROM page_types pt WHERE pt.page_id = p.id)").fetchone()[0]
    return rows, none


def page_type_ids(conn: sqlite3.Connection, page_id: int) -> set[int]:
    return {r[0] for r in conn.execute("SELECT type_id FROM page_types WHERE page_id = ?", (page_id,))}


def set_page_kinds(conn: sqlite3.Connection, page_id: int, type_ids: list[int]) -> None:
    """Give the page exactly these kinds. The caller owns the transaction and checked the ids."""
    conn.execute("DELETE FROM page_types WHERE page_id = ?", (page_id,))
    for t in dict.fromkeys(type_ids):
        conn.execute("INSERT INTO page_types (page_id, type_id) VALUES (?, ?)", (page_id, t))


def names(conn: sqlite3.Connection) -> list[str]:
    """Registered kinds, in the order they were added."""
    return [r["name"] for r in conn.execute("SELECT name FROM types ORDER BY position, id")]


def options(conn: sqlite3.Connection) -> list[str]:
    """What a kind <select> offers: the registered kinds, then 未分類 (no kind)."""
    return [*names(conn), NO_TYPE]


def resolve(conn: sqlite3.Connection, name: str) -> int | None:
    """The id of the registered kind `name`; None for 未分類. ValueError if it is not registered."""
    if name == NO_TYPE:
        return None
    row = conn.execute("SELECT id FROM types WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise ValueError(f"unknown type: {name!r}")
    return row["id"]


def set_page_kind(conn: sqlite3.Connection, page_id: int, type_id: int | None) -> None:
    """Give the page exactly this kind (None: no kind). The caller owns the transaction."""
    conn.execute("DELETE FROM page_types WHERE page_id = ?", (page_id,))
    if type_id is not None:
        conn.execute("INSERT INTO page_types (page_id, type_id) VALUES (?, ?)", (page_id, type_id))


__all__ = ["NO_TYPE", "TYPE_SQL", "NameError_", "NotFound", "name_key", "names", "options", "resolve",
           "set_page_kind", "set_page_kinds", "NONE", "parse_filter", "filter_options", "Match", "match_names", "register", "validate_name", "with_counts", "count_pages", "add", "rename",
           "delete", "get", "page_type_ids"]
