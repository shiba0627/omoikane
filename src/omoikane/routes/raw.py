"""Isolated delivery of imported HTML (SPEC 7.1, IMPLEMENTATION 2.10).

The page is only ever shown inside an <iframe> with a sandbox and these headers. Nothing here
is configurable: there is no way to weaken the isolation from the app.
"""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import importer, pages
from ..deps import get_conn
from ..render import RAW_HEADERS, prepare_raw

router = APIRouter()


def _serve(request: Request, body: str, fallback: str):
    # Opened directly in the address bar: do not run its scripts in a top-level window.
    # Without the header (older browsers) the page is still sent, with the sandbox CSP.
    if request.headers.get("sec-fetch-dest", "").lower() == "document":
        return RedirectResponse(fallback, status_code=303, headers=dict(RAW_HEADERS))
    return HTMLResponse(prepare_raw(body), headers=dict(RAW_HEADERS))


@router.get("/pages/{page_id}/raw")
def page_raw(request: Request, page_id: int, conn=Depends(get_conn)):
    try:
        page = pages.get(conn, page_id)
    except pages.NotFound:
        raise HTTPException(404, "ページが見つかりません")
    if page["format"] != "html":
        raise HTTPException(404, "ページが見つかりません")
    return _serve(request, page["body"], f"/pages/{page_id}")


@router.get("/import/{draft_id}/raw")
def draft_raw(request: Request, draft_id: str, conn=Depends(get_conn)):
    try:
        draft = importer.get_draft(conn, draft_id)
    except importer.DraftGone:
        raise HTTPException(404, "取り込みが見つかりません")
    if draft.get("format", "markdown") != "html":
        raise HTTPException(404, "取り込みが見つかりません")
    return _serve(request, draft["body"], f"/import/{draft_id}")
