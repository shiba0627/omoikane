"""Test helper: give a page (inserted with raw SQL) a kind, the way the v1.1 tables hold it."""


def link_kind(conn, page_id: int, type_: str) -> None:
    """`type_` is a registered kind name, or 未分類 (nothing to link). Works with any connection."""
    if type_ == "未分類":
        return
    type_id = conn.execute("SELECT id FROM types WHERE name = ?", (type_,)).fetchone()[0]
    conn.execute("INSERT INTO page_types (page_id, type_id) VALUES (?, ?)", (page_id, type_id))


# `SELECT *` plus the page's kind as a `type` column (what v1.0 stored in pages.type). Written out
# here on purpose: the tests must not use the app's own SQL to check the app.
WITH_TYPE = ("SELECT *, COALESCE((SELECT group_concat(n, '、') FROM (SELECT t.name AS n FROM page_types pt "
             "JOIN types t ON t.id = pt.type_id WHERE pt.page_id = pages.id ORDER BY t.position, t.id)), "
             "'未分類') AS type FROM pages")
