"""Sidebar list: the search words and the kind filter travel in the query string (?q=&type=3&type=none)."""
from urllib.parse import urlencode, urlparse

from fastapi import Request

from .. import kinds, pages


def conditions(request: Request, conn) -> tuple[str, tuple[str, ...]]:
    q = request.query_params.get("q", "")[:pages.MAX_QUERY_LEN]
    return q, kinds.parse_filter(conn, request.query_params.getlist("type"))


def current_path(request: Request) -> str:
    """The path of the screen the user is looking at. An HTMX fragment (e.g. "load more") is asked for
    from /search, so the screen's own address comes from the HX-Current-URL header."""
    if request.headers.get("hx-request") == "true" and request.headers.get("hx-current-url"):
        return urlparse(request.headers["hx-current-url"]).path or "/"
    return request.url.path


def sidebar_ctx(request: Request, conn, listing: "pages.Listing | None" = None) -> dict:
    q, types = conditions(request, conn)
    listing = listing or pages.search(conn, q, types)
    pairs = ([("q", q)] if q else []) + [("type", t) for t in types]
    sq = "?" + urlencode(pairs) if pairs else ""
    rows, none_count = kinds.filter_options(conn)
    names = [r["name"] for r in rows if str(r["id"]) in types]
    if kinds.NONE in types:
        names.append(kinds.NO_TYPE)
    more_url = ("/search?" + urlencode([("q", q), *[("type", t) for t in types],
                                        ("after_updated", listing.last["updated_at"]), ("after_id", listing.last["id"])])
                if listing.has_more else "")
    return {"more_url": more_url, "pages": listing.items, "listing": listing, "q": q, "ftypes": types, "fnames": names, "sq": sq,
            "kind_filter": rows, "none_count": none_count, "cur": current_path(request)}
