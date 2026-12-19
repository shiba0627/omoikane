"""Kinds of pages ("種類"). No web code here.

Stage 8-1: the screens still give a page one kind (or none). The tables already allow more
(SPEC2 5.7); the registration screens and several kinds per page come in 8-2.
"""
from __future__ import annotations

import sqlite3

from .db import name_key

NO_TYPE = "未分類"  # shown for a page with no kind; never stored as a kind

# SQL for the one kind a page shows in 8-1 (the first by position), or 未分類 if it has none.
# Use it as a column of a query on `pages`: SELECT ..., {TYPE_SQL} AS type FROM pages
TYPE_SQL = ("COALESCE((SELECT t.name FROM page_types pt JOIN types t ON t.id = pt.type_id "
            f"WHERE pt.page_id = pages.id ORDER BY t.position, t.id LIMIT 1), '{NO_TYPE}')")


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


__all__ = ["NO_TYPE", "TYPE_SQL", "name_key", "names", "options", "resolve", "set_page_kind"]
