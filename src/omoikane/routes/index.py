from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from .. import pages
from ..deps import get_conn
from ..render import render_markdown
from .sidebar import conditions, sidebar_ctx

router = APIRouter()


@router.get("/")
def index(request: Request, conn=Depends(get_conn)):
    # The main area shows the newest page whatever the sidebar is filtered by.
    recent = pages.search(conn, limit=1).items
    latest = html = None
    if recent:
        latest = pages.get(conn, recent[0]["id"])
        html = render_markdown(latest["body"]) if latest["format"] == "markdown" else None
    ctx = sidebar_ctx(request, conn)
    ctx.update(page=latest, html=html)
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
