"""Sidebar list: the search words and the type filter travel in the query string (?q=&type=)."""
from urllib.parse import urlencode, urlparse

from fastapi import Request

from .. import kinds, pages


def conditions(request: Request, conn) -> tuple[str, str]:
    q = request.query_params.get("q", "")[:pages.MAX_QUERY_LEN]
    t = request.query_params.get("type", "")
    return q, (t if t in kinds.options(conn) else "")


def current_path(request: Request) -> str:
    """The path of the screen the user is looking at. An HTMX fragment (e.g. "load more") is asked for
    from /search, so the screen's own address comes from the HX-Current-URL header."""
    if request.headers.get("hx-request") == "true" and request.headers.get("hx-current-url"):
        return urlparse(request.headers["hx-current-url"]).path or "/"
    return request.url.path


def sidebar_ctx(request: Request, conn, listing: "pages.Listing | None" = None) -> dict:
    q, t = conditions(request, conn)
    listing = listing or pages.search(conn, q, t)
    sq = "?" + urlencode({k: v for k, v in (("q", q), ("type", t)) if v}) if (q or t) else ""
    return {"pages": listing.items, "listing": listing, "q": q, "ftype": t, "sq": sq,
            "types": kinds.options(conn), "cur": current_path(request)}
