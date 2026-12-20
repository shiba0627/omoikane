"""Import of Markdown (stage 3-1): decoding, front matter, drafts, saving.

No web code here. The body that is imported is never edited except for the three things
the spec requires: BOM removal, newlines unified to LF, and removal of the front matter block.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
import secrets
import sqlite3
from dataclasses import dataclass
from typing import Sequence
from datetime import datetime, timedelta, timezone
import yaml

from . import pages
from . import kinds
from .render import first_heading

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_FILES = 20
FRONT_MATTER_MAX = 16 * 1024
DRAFT_LIFETIME = timedelta(hours=24)

MARKDOWN_EXT = (".md", ".markdown", ".txt")
HTML_EXT = (".html", ".htm")
FIELDS = ("title", "author", "created", "type")
MAX_TYPE_NAMES = 30   # kind names read from one file
MAX_TYPE_NAME_LEN = 200  # a longer name is cut (it is refused on the screen anyway: 20 at most)


class ImportError_(Exception):
    """A file or paste that cannot be imported; the message is shown to the user."""


class DraftGone(Exception):
    """The draft was already saved or cancelled, or has expired."""


class NeedsChoice(Exception):
    """The title now matches a different page than the one shown on the confirmation screen."""


# --- reading ----------------------------------------------------------------

def normalize_body(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return pages.normalize_text(text)


def decode_bytes(data: bytes) -> str:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportError_("UTF-8として読めません。文字コードをUTF-8にして、もう一度選んでください。")
    return normalize_body(text)


def looks_like_html(text: str) -> bool:
    return re.match(r"\s*(<!doctype\s+html|<html)", text, re.IGNORECASE) is not None


def check_filename(name: str) -> str:
    """Return the file name without folders. Raise for extensions that are not accepted."""
    base = re.split(r"[\\/]", name)[-1]
    low = base.lower()
    if not low.endswith(MARKDOWN_EXT + HTML_EXT):
        raise ImportError_("対応していない拡張子です（.md、.markdown、.txt、.html、.htmを取り込めます）。")
    return base


def format_of_filename(name: str) -> str:
    return "html" if name.lower().endswith(HTML_EXT) else "markdown"


# --- front matter -----------------------------------------------------------

class _StringLoader(yaml.SafeLoader):
    """Every plain value stays the text that was written (no numbers, booleans, dates)."""


_StringLoader.yaml_implicit_resolvers = {}


def _split_front_matter(text: str) -> tuple[str, int] | None:
    """(block, index just after the closing line) if the text starts with a --- ... --- block."""
    if not text.startswith("---\n"):
        return None
    pos = 4
    while True:
        end = text.find("\n", pos)
        line = text[pos:] if end == -1 else text[pos:end]
        if line == "---":
            return text[4:pos], (len(text) if end == -1 else end + 1)
        if end == -1:
            return None
        pos = end + 1


def _load_block(block: str):
    """('ok', dict) | ('plain', None) | ('broken', reason)."""
    if len(block.encode("utf-8")) > FRONT_MATTER_MAX:
        return "broken", "16KBを超えています"
    try:
        # Aliases are detected as YAML syntax (events), so "Q&A" or "R&D" are not affected.
        for event in yaml.parse(block, Loader=_StringLoader):
            if isinstance(event, yaml.AliasEvent):
                return "broken", "エイリアス（*名前）は使えません"
        data = yaml.load(block, Loader=_StringLoader)
    except yaml.YAMLError:
        return "broken", "YAMLとして読めません"
    if isinstance(data, dict):
        return "ok", data
    return "plain", None


def _valid_iso(value: str) -> bool:
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def split_type_names(value, notes: list[str] | None = None) -> list[str]:
    """The kind names written in a file (SPEC2 5.1): a string split at , and ，, or a list of them.

    Each name is trimmed; empty names and repeats (by name_key) are dropped; 未分類 means "no kind"
    and is dropped too. Nothing here looks at the registered kinds: that is decided on the screen.
    """
    notes = notes if notes is not None else []
    parts: list[str] = []
    for item in value if isinstance(value, list) else [value]:
        if not isinstance(item, str):
            notes.append("「type」の中に、文字列ではない値があったため、無視しました。")
            continue
        parts += re.split("[,，]", item)
    out: list[str] = []
    seen = {kinds.name_key(kinds.NO_TYPE)}
    for part in parts:
        name = " ".join(part.split())[:MAX_TYPE_NAME_LEN]
        key = kinds.name_key(name)
        if not name or key in seen:
            continue
        seen.add(key)
        if len(out) >= MAX_TYPE_NAMES:
            notes.append(f"種類の名前が多いため、先頭の{MAX_TYPE_NAMES}個だけ読みました。")
            break
        out.append(name)
    return out


def draft_type_names(draft: dict) -> list[str]:
    """The kind names of a draft. A draft stored before 8-3 has one `type` instead of `types`."""
    if "types" in draft:
        return list(draft["types"])
    old = draft.get("type", kinds.NO_TYPE)
    return [] if old == kinds.NO_TYPE else [old]


def parse_markdown(text: str, *, filename: str | None = None, now: str | None = None) -> dict:
    """Interpret Markdown text (already decoded, LF, no BOM). Returns the draft payload.

    The kinds come back as names only (`types`); which of them are registered is looked at later.
    """
    now = now or pages.now_iso()
    notes: list[str] = []
    body = text
    front = ""
    title_source = text  # where a heading may be taken from
    meta: dict[str, str] = {}
    type_names: list[str] = []

    split = _split_front_matter(text)
    if split:
        block, after = split
        # Whatever sits between the --- lines is never a title candidate (a line before the
        # closing --- would otherwise be read as a Markdown heading).
        title_source = text[after:]
        kind, data = _load_block(block)
        if kind == "broken":
            notes.append(f"先頭の書式（フロントマター）が壊れているため（{data}）、全体を本文として扱いました。")
        elif kind == "ok":
            body = text[after:]
            front = text[:after]
            unsupported = []
            for key, value in data.items():
                if key not in FIELDS:
                    unsupported.append(str(key))
                elif key == "type" and isinstance(value, (str, list)):
                    type_names = split_type_names(value, notes)
                elif isinstance(value, str):
                    if value.strip():
                        meta[key] = value.strip()
                elif value is not None:
                    notes.append(f"「{key}」の値が文字列ではないため、読み取れませんでした。")
            if unsupported:
                notes.append("未対応の項目は保存されず、失われます：" + "、".join(unsupported))

    created = meta.get("created")
    if created is not None and not _valid_iso(created):
        notes.append(f"作成日「{created}」を日付として読めないため、取り込んだ日時にしました。")
        created = None

    title = pages.normalize_line(meta.get("title", ""))
    if not title:
        title = first_heading(title_source) or ""
    if not title and filename:
        title = re.sub(r"\.[^.]*$", "", filename)
    title = pages.normalize_line(title) or "無題"

    return {
        "title": title,
        "author": pages.normalize_line(meta.get("author", "")),
        "types": type_names,
        "created_at": created or now,
        "body": body,
        "format": "markdown",
        "front": front,
        "notes": notes,
        "filename": filename,
    }


# --- HTML information -------------------------------------------------------

class _HtmlInfo(HTMLParser):
    """title, first h1 and the meta tags, read without changing the HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.h1: str | None = None
        self.meta: dict[str, str] = {}
        self._in: str | None = None
        self._buf: list[str] = []
        self._svg = 0

    def handle_starttag(self, tag, attrs):
        if tag == "svg":
            self._svg += 1
        elif tag == "meta":
            d = {k.lower(): v for k, v in attrs if v is not None}
            name = d.get("name", "").strip().lower()
            if name and "content" in d and name not in self.meta:
                self.meta[name] = d["content"]
        elif self._in is None and not self._svg:
            if tag == "title" and self.title is None:
                self._in, self._buf = "title", []
            elif tag == "h1" and self.h1 is None:
                self._in, self._buf = "h1", []

    def handle_endtag(self, tag):
        if tag == "svg":
            self._svg = max(0, self._svg - 1)
        elif self._in == tag:
            value = " ".join("".join(self._buf).split())
            if tag == "title":
                self.title = value
            else:
                self.h1 = value
            self._in = None

    def handle_data(self, data):
        if self._in:
            self._buf.append(data)


def parse_html(text: str, *, filename: str | None = None, now: str | None = None) -> dict:
    """Interpret HTML text (already decoded, LF, no BOM). The HTML itself is kept as it is."""
    now = now or pages.now_iso()
    notes: list[str] = []
    info = _HtmlInfo()
    info.feed(text)
    info.close()

    type_names = split_type_names(" ".join(info.meta.get("note-type", "").split()), notes)
    created = " ".join(info.meta.get("created", "").split()) or None
    if created is not None and not _valid_iso(created):
        notes.append(f"作成日「{created}」を日付として読めないため、取り込んだ日時にしました。")
        created = None

    title = pages.normalize_line(info.title or "") or pages.normalize_line(info.h1 or "")
    if not title and filename:
        title = re.sub(r"\.[^.]*$", "", filename)
    title = pages.normalize_line(title) or "無題"

    return {
        "title": title,
        "author": pages.normalize_line(info.meta.get("author", "")),
        "types": type_names,
        "created_at": created or now,
        "body": text,
        "format": "html",
        "front": "",
        "notes": notes,
        "filename": filename,
    }


def parse_text(text: str, fmt: str, *, filename: str | None = None) -> dict:
    return (parse_html if fmt == "html" else parse_markdown)(text, filename=filename)


def reparse(draft: dict, fmt: str) -> dict:
    """The same text read as the other format. Position in a series and earlier errors are kept."""
    source = draft.get("front", "") + draft["body"]
    new = parse_text(source, fmt, filename=draft.get("filename"))
    for key in ("errors", "next", "position"):
        if key in draft:
            new[key] = draft[key]
    return new


def update_draft(conn: sqlite3.Connection, draft_id: str, payload: dict) -> None:
    with conn:
        cur = conn.execute("UPDATE import_drafts SET payload = ? WHERE id = ?",
                           (json.dumps(payload, ensure_ascii=False), draft_id))
    if cur.rowcount == 0:
        raise DraftGone(draft_id)


# --- drafts -----------------------------------------------------------------

def new_draft_id() -> str:
    return secrets.token_urlsafe(16)


def store_draft(conn: sqlite3.Connection, draft_id: str, payload: dict) -> None:
    with conn:
        conn.execute(
            "INSERT INTO import_drafts (id, payload, created_at) VALUES (?, ?, ?)",
            (draft_id, json.dumps(payload, ensure_ascii=False), pages.now_iso()),
        )


def get_draft(conn: sqlite3.Connection, draft_id: str) -> dict:
    row = conn.execute("SELECT payload FROM import_drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        raise DraftGone(draft_id)
    return json.loads(row["payload"])


def cancel_draft(conn: sqlite3.Connection, draft_id: str) -> dict:
    with conn:
        row = conn.execute("DELETE FROM import_drafts WHERE id = ? RETURNING payload",
                           (draft_id,)).fetchone()
    if row is None:
        raise DraftGone(draft_id)
    return json.loads(row["payload"])


def purge_old_drafts(conn: sqlite3.Connection) -> None:
    limit = (datetime.now(timezone.utc) - DRAFT_LIFETIME).isoformat(timespec="seconds")
    with conn:
        conn.execute("DELETE FROM import_drafts WHERE created_at < ?", (limit,))


# --- saving -----------------------------------------------------------------

@dataclass
class Saved:
    page_id: int
    next_draft: str | None
    skipped: bool = False  # a kind that was chosen no longer exists, so it was not attached


def save_draft(conn: sqlite3.Connection, draft_id: str, *, mode: str, title: str, author: str,
               type_ids: Sequence[int] = (), register: Sequence[int] = (),
               existing_id: int | None, existing_version: int | None) -> Saved:
    """Save the draft as a new page, append to, or replace the page with the same title.

    `type_ids`: the registered kinds ticked on the screen. `register`: positions in the draft's
    kind names that the person chose to register and attach. Appending changes no kind and
    registers nothing. A kind deleted since the screen was drawn is not attached (`skipped`).
    Raises DraftGone, NeedsChoice, pages.Conflict (version differs), ValueError (bad input).
    The draft, the new kinds and the page are written in one transaction.
    """
    if mode not in ("new", "append", "replace"):
        raise ValueError("mode")
    try:
        # The first statement is the write that claims the draft, so a double submit cannot
        # create two pages. Any exception below rolls the claim back.
        row = conn.execute("DELETE FROM import_drafts WHERE id = ? RETURNING payload",
                           (draft_id,)).fetchone()
        if row is None:
            raise DraftGone(draft_id)
        draft = json.loads(row["payload"])
        fmt = draft.get("format", "markdown")
        names = draft_type_names(draft)
        register = list(dict.fromkeys(register))
        if any(not 0 <= i < len(names) for i in register):
            raise ValueError("register")
        title = pages.normalize_line(title) or draft["title"]
        author = pages.normalize_line(author)
        match = pages.find_by_title(conn, title)
        if match is not None and match["id"] != existing_id:
            raise NeedsChoice(match["id"])
        if mode != "new":
            if match is None or existing_version is None:
                raise pages.Conflict(existing_id)
            if mode == "append" and (match["format"] != "markdown" or fmt != "markdown"):
                raise ValueError("append needs Markdown on both sides")
        now = pages.now_iso()
        skipped = False
        ids: list[int] = []
        if mode != "append":
            existing = {r[0] for r in conn.execute("SELECT id FROM types")}
            ids = [t for t in dict.fromkeys(type_ids) if t in existing]
            skipped = len(ids) < len(set(type_ids))
            for i in register:
                try:
                    ids.append(kinds.register(conn, names[i]))
                except kinds.NameError_:
                    raise ValueError("register") from None
            ids = list(dict.fromkeys(ids))
        if mode == "new":
            page_id = pages.create(conn, title=title, body=draft["body"], author=author,
                                   type_ids=ids, created_at=draft["created_at"], imported_at=now,
                                   format=fmt)
        elif mode == "append":
            page_id = match["id"]
            pages.append_body(conn, page_id, existing_version, draft["body"])
        else:
            page_id = match["id"]
            pages.replace_imported(conn, page_id, existing_version, body=draft["body"],
                                   author=author, type_ids=ids, imported_at=now, format=fmt)
    except BaseException:
        conn.rollback()
        raise
    return Saved(page_id, draft.get("next"), skipped)
