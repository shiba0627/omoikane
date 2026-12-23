"""Page storage (no web code here)."""
from __future__ import annotations

import hashlib
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

from . import kinds
from .render import html_to_text


class Conflict(Exception):
    """The page changed since the caller read it (version mismatch)."""


class NotFound(Exception):
    pass


class TrashChanged(Exception):
    """The trash is not what the person confirmed (SPEC 5.10). Nothing was deleted."""


class InTrash(Exception):
    """The page is in the trash; its kinds cannot be changed there."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_text(s: str) -> str:
    """Unify newlines to LF (form posts arrive as CRLF)."""
    return s.replace("\r\n", "\n").replace("\r", "\n")


def normalize_line(s: str) -> str:
    return " ".join(normalize_text(s).split("\n")).strip()


def make_search_text(title: str, body: str) -> str:
    return unicodedata.normalize("NFKC", f"{title}\n{body}").casefold()


def search_text_for(title: str, body: str, fmt: str) -> str:
    """Search text of a page. HTML pages are searched by their sentences only."""
    return make_search_text(title, html_to_text(body) if fmt == "html" else body)


def derive_title(title: str, body: str) -> str:
    title = normalize_line(title)
    if title:
        return title
    for line in body.split("\n"):
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading
    return "無題"


def clean_type(conn: sqlite3.Connection, value: str) -> str:
    """`value` if it is a registered kind or 未分類; ValueError otherwise."""
    kinds.resolve(conn, value)
    return value


PAGE_SIZE = 100
MAX_TERMS = 8
MAX_QUERY_LEN = 200


@dataclass
class Listing:
    items: list
    has_more: bool
    q: str = ""
    types: tuple = ()  # the kind filter: kind ids as text, and "none"

    @property
    def last(self):
        return self.items[-1] if self.items else None


def search_terms(q: str) -> list[str]:
    """Words of a query, normalised like search_text. Full-width spaces split too (NFKC)."""
    q = unicodedata.normalize("NFKC", q[:MAX_QUERY_LEN]).casefold()
    return q.split()[:MAX_TERMS]


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search(conn: sqlite3.Connection, q: str = "", types: tuple[str, ...] = (), *,
           after: tuple[str, int] | None = None, limit: int = PAGE_SIZE) -> Listing:
    """Live pages, newest update first. The body column is never read (only search_text is
    compared). `after` is the (updated_at, id) of the last row already shown."""
    where, args = ["deleted_at IS NULL"], []
    if types:  # any of them (OR); `none` means a page with no kind
        ids = [int(t) for t in types if t != kinds.NONE]
        any_of = []
        if kinds.NONE in types:
            any_of.append("NOT EXISTS (SELECT 1 FROM page_types pt WHERE pt.page_id = pages.id)")
        if ids:
            any_of.append("EXISTS (SELECT 1 FROM page_types pt WHERE pt.page_id = pages.id AND pt.type_id IN ("
                          + ",".join("?" * len(ids)) + "))")
            args += ids
        where.append("(" + " OR ".join(any_of) + ")")
    for term in search_terms(q):
        where.append("search_text LIKE ? ESCAPE '\\'")
        args.append(_like(term))
    if after:
        where.append("(updated_at < ? OR (updated_at = ? AND id < ?))")
        args += [after[0], after[0], after[1]]
    rows = conn.execute(
        f"SELECT id, title, format, {kinds.TYPE_SQL} AS type, updated_at FROM pages WHERE " + " AND ".join(where)
        + " ORDER BY updated_at DESC, id DESC LIMIT ?", (*args, limit + 1)).fetchall()
    return Listing(rows[:limit], len(rows) > limit, q, tuple(types))


def list_recent(conn: sqlite3.Connection, limit: int = PAGE_SIZE) -> list[sqlite3.Row]:
    return search(conn, limit=limit).items


def list_trashed(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        f"SELECT id, title, format, {kinds.TYPE_SQL} AS type, version, deleted_at FROM pages "
        "WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC, id DESC"
    ).fetchall()


def get(conn: sqlite3.Connection, page_id: int) -> sqlite3.Row:
    row = conn.execute(f"SELECT *, {kinds.TYPE_SQL} AS type FROM pages WHERE id = ?", (page_id,)).fetchone()
    if row is None:
        raise NotFound(page_id)
    return row


def create(conn, *, title: str, body: str, author: str | None, type_: str | None = None,
           type_ids: list[int] | None = None, created_at: str | None = None, imported_at: str | None = None,
           format: str = "markdown") -> int:
    if format not in ("markdown", "html"):
        raise ValueError("format")
    body = normalize_text(body)
    title = derive_title(title, body) if format == "markdown" else (normalize_line(title) or "無題")
    author = normalize_line(author or "") or None
    now = now_iso()
    if type_ids is None:
        type_ids = [t] if (t := kinds.resolve(conn, type_ or kinds.NO_TYPE)) is not None else []
    with conn:
        cur = conn.execute(
            "INSERT INTO pages (title, format, body, search_text, author, version, "
            "created_at, updated_at, imported_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)",
            (title, format, body, search_text_for(title, body, format), author,
             created_at or now, now, imported_at),
        )
        kinds.set_page_kinds(conn, cur.lastrowid, _existing(conn, type_ids))
    return cur.lastrowid


def _existing(conn, type_ids: list[int]) -> list[int]:
    have = {r[0] for r in conn.execute("SELECT id FROM types")}
    return [t for t in dict.fromkeys(type_ids) if t in have]


def find_by_title(conn, title: str) -> sqlite3.Row | None:
    """Live page whose title equals `title` after trimming spaces. Newest first if several."""
    return conn.execute(
        f"SELECT *, {kinds.TYPE_SQL} AS type FROM pages WHERE deleted_at IS NULL AND trim(title) = ? "
        "ORDER BY updated_at DESC, id DESC LIMIT 1",
        (title.strip(),),
    ).fetchone()


def join_for_append(existing: str, added: str) -> str:
    """Join with exactly one blank line between; both texts are kept as they are."""
    trailing = len(existing) - len(existing.rstrip("\n"))
    return existing + "\n" * max(0, 2 - trailing) + added


def append_body(conn, page_id: int, expected_version: int, added: str) -> None:
    """Append Markdown to a live Markdown page. Title, author, type, dates stay as they are."""
    row = get(conn, page_id)
    body = join_for_append(row["body"], normalize_text(added))
    with conn:
        cur = conn.execute(
            "UPDATE pages SET body=?, search_text=?, updated_at=?, version = version + 1 "
            "WHERE id = ? AND version = ? AND format = 'markdown' AND deleted_at IS NULL",
            (body, make_search_text(row["title"], body), now_iso(), page_id, expected_version),
        )
        _check(conn, cur, page_id)


def replace_imported(conn, page_id: int, expected_version: int, *, body: str,
                     author: str | None, type_: str | None = None,
                     type_ids: list[int] | None = None, imported_at: str,
                     format: str = "markdown") -> None:
    """Replace body, format, author, type and imported_at. Title and created_at stay."""
    row = get(conn, page_id)
    body = normalize_text(body)
    author = normalize_line(author or "") or None
    if type_ids is None:
        type_ids = [t] if (t := kinds.resolve(conn, type_ or kinds.NO_TYPE)) is not None else []
    with conn:
        cur = conn.execute(
            "UPDATE pages SET body=?, format=?, search_text=?, author=?, "
            "imported_at=?, updated_at=?, version = version + 1 "
            "WHERE id = ? AND version = ? AND deleted_at IS NULL",
            (body, format, search_text_for(row["title"], body, format), author,
             imported_at, now_iso(), page_id, expected_version),
        )
        _check(conn, cur, page_id)
        kinds.set_page_kinds(conn, page_id, _existing(conn, type_ids))


def replace_html_body(conn, page_id: int, expected_version: int, body: str, imported_at: str) -> None:
    """New HTML file for an HTML page. Only body (and what comes from it) and imported_at change."""
    row = get(conn, page_id)
    body = normalize_text(body)
    with conn:
        cur = conn.execute(
            "UPDATE pages SET body=?, search_text=?, imported_at=?, updated_at=?, version = version + 1 "
            "WHERE id = ? AND version = ? AND format = 'html' AND deleted_at IS NULL",
            (body, search_text_for(row["title"], body, "html"), imported_at, now_iso(),
             page_id, expected_version),
        )
        _check(conn, cur, page_id)


def update_info(conn, page_id: int, expected_version: int, *, title: str, author: str | None) -> None:
    """Title and author of an HTML page. The body and the kinds are not touched."""
    title = normalize_line(title) or "無題"
    author = normalize_line(author or "") or None
    row = get(conn, page_id)
    with conn:
        cur = conn.execute(
            "UPDATE pages SET title=?, search_text=?, author=?, updated_at=?, "
            "version = version + 1 WHERE id = ? AND version = ? AND format = 'html'",
            (title, search_text_for(title, row["body"], "html"), author,
             now_iso(), page_id, expected_version),
        )
        _check(conn, cur, page_id)


def _check(conn, cur, page_id: int) -> None:
    if cur.rowcount == 0:
        get(conn, page_id)  # raises NotFound if the page does not exist
        raise Conflict(page_id)


def update(conn, page_id: int, expected_version: int, *, title: str, body: str,
           author: str | None) -> None:
    body = normalize_text(body)
    title = derive_title(title, body)
    author = normalize_line(author or "") or None
    with conn:
        cur = conn.execute(
            "UPDATE pages SET title=?, body=?, search_text=?, author=?, "
            "updated_at=?, version = version + 1 "
            "WHERE id = ? AND version = ? AND format = 'markdown'",
            (title, body, make_search_text(title, body), author,
             now_iso(), page_id, expected_version),
        )
        _check(conn, cur, page_id)


def set_trashed(conn, page_id: int, expected_version: int, trashed: bool) -> None:
    """Move to / restore from the trash. updated_at is left unchanged."""
    with conn:
        cur = conn.execute(
            "UPDATE pages SET deleted_at = ?, version = version + 1 WHERE id = ? AND version = ?",
            (now_iso() if trashed else None, page_id, expected_version),
        )
        _check(conn, cur, page_id)


def set_types(conn, page_id: int, expected_version: int, type_ids: list[int]) -> list[int]:
    """Give the page exactly these kinds (none: 未分類). Counts as a save: version + 1, updated_at.

    Ids of kinds that no longer exist are not attached; they are returned so the caller can say so.
    The body, the search text and an HTML original are not touched. A page in the trash is refused
    (InTrash) and nothing changes."""
    with conn:
        existing = {r[0] for r in conn.execute("SELECT id FROM types")}
        wanted = [t for t in dict.fromkeys(type_ids) if t in existing]
        skipped = [t for t in dict.fromkeys(type_ids) if t not in existing]
        cur = conn.execute(
            "UPDATE pages SET updated_at=?, version = version + 1 "
            "WHERE id = ? AND version = ? AND deleted_at IS NULL",
            (now_iso(), page_id, expected_version))
        if cur.rowcount == 0:
            row = get(conn, page_id)  # NotFound if there is no such page
            if row["deleted_at"]:
                raise InTrash(page_id)
            raise Conflict(page_id)
        kinds.set_page_kinds(conn, page_id, wanted)
    return skipped


RECENT_UPDATED = 10
RECENT_IMPORTED = 5


def home_summary(conn: sqlite3.Connection) -> dict:
    """The numbers of the home screen (SPEC 5.9). Read only. Pages in the trash are counted only
    as `trash`; every other number leaves them out, like the sidebar."""
    total = {r["format"]: r["n"] for r in conn.execute(
        "SELECT format, count(*) AS n FROM pages WHERE deleted_at IS NULL GROUP BY format")}
    updated = conn.execute(
        f"SELECT id, title, format, {kinds.TYPE_SQL} AS type, updated_at FROM pages WHERE deleted_at IS NULL "
        "ORDER BY updated_at DESC, id DESC LIMIT ?", (RECENT_UPDATED,)).fetchall()
    imported = conn.execute(
        f"SELECT id, title, format, {kinds.TYPE_SQL} AS type, imported_at FROM pages "
        "WHERE deleted_at IS NULL AND imported_at IS NOT NULL ORDER BY imported_at DESC, id DESC LIMIT ?",
        (RECENT_IMPORTED,)).fetchall()
    trash = conn.execute("SELECT count(*) FROM pages WHERE deleted_at IS NOT NULL").fetchone()[0]
    kind_rows, none_count = kinds.filter_options(conn)
    return {"total": sum(total.values()), "markdown": total.get("markdown", 0), "html": total.get("html", 0),
            "updated": updated, "imported": imported, "trash": trash,
            "kinds": kind_rows, "none_count": none_count}


def trash_fingerprint(conn: sqlite3.Connection) -> tuple[int, str]:
    """(number of pages in the trash, a digest of exactly which ones). The digest covers each page's
    id, version and deleted_at, so moving a page in or out, or out and in again, changes it."""
    rows = conn.execute(
        "SELECT id, version, deleted_at FROM pages WHERE deleted_at IS NOT NULL ORDER BY id").fetchall()
    digest = hashlib.sha256("\n".join(f"{r[0]}|{r[1]}|{r[2]}" for r in rows).encode("utf-8")).hexdigest()
    return len(rows), digest


def empty_trash(conn: sqlite3.Connection, confirmed: str) -> int:
    """Delete for good every page in the trash and its page_types rows (SPEC 5.10). Returns the count.

    `confirmed` is the digest the person was shown. It is compared again inside the same write
    transaction (BEGIN IMMEDIATE: nobody else can write between the check and the delete). If the
    trash is different now, TrashChanged is raised and nothing is deleted. Any failure rolls the
    whole thing back. The kinds list (`types`) and pages outside the trash are never touched."""
    conn.commit()  # nothing of ours may be open; the explicit BEGIN below starts the one transaction
    conn.execute("BEGIN IMMEDIATE")
    try:
        count, digest = trash_fingerprint(conn)
        if digest != confirmed:
            raise TrashChanged()
        conn.execute("DELETE FROM page_types WHERE page_id IN (SELECT id FROM pages WHERE deleted_at IS NOT NULL)")
        deleted = conn.execute("DELETE FROM pages WHERE deleted_at IS NOT NULL").rowcount
        if deleted != count:
            raise sqlite3.IntegrityError("the number of deleted pages differs from the confirmed number")
        conn.execute("COMMIT")
        return deleted
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
