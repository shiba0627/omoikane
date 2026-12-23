from datetime import datetime

from fastapi import APIRouter, Depends, Request

from .. import backup, pages
from ..deps import get_conn
from .sidebar import conditions, sidebar_ctx

router = APIRouter()


@router.get("/")
def index(request: Request, conn=Depends(get_conn)):
    """The home screen (SPEC 5.9): made from the database at every visit, nothing is written."""
    ctx = sidebar_ctx(request, conn)
    now = datetime.fromtimestamp(request.app.state.clock())
    ctx.update(home=pages.home_summary(conn), backup=backup.backup_status(request.app.state.settings, now))
    return request.app.state.templates.TemplateResponse(request, "index.html", ctx)


@router.get("/search")
def search(request: Request, after_updated: str = "", after_id: int = 0, conn=Depends(get_conn)):
    q, types = conditions(request, conn)
    after = (after_updated, after_id) if after_updated and after_id else None
    listing = pages.search(conn, q, types, after=after)
    ctx = sidebar_ctx(request, conn, listing)
    templates = request.app.state.templates
    if request.headers.get("hx-request") == "true":
        # Only the list; a follow-up request (after set) adds just the next rows.
        name = "_items.html" if after else "_list.html"
        resp = templates.TemplateResponse(request, name, ctx)
        resp.headers["X-Search-Seq"] = request.headers.get("x-search-seq", "")[:20]
        return resp
    ctx.update(page=None, html=None, sidebar_open=True)
    return templates.TemplateResponse(request, "search.html", ctx)
