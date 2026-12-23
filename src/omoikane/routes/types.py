"""Kinds: the management screen, and attaching kinds to a page (SPEC2 5.7, IMPLEMENTATION 2.6)."""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import kinds, pages
from ..deps import get_conn
from ..render import render_markdown
from .sidebar import sidebar_ctx

router = APIRouter()


def _render(request: Request, conn, name: str, ctx: dict, status: int = 200):
    for k, v in sidebar_ctx(request, conn).items():
        ctx.setdefault(k, v)
    return request.app.state.templates.TemplateResponse(request, name, ctx, status_code=status)


def _manage(request, conn, *, error=None, error_id=None, value="", status=200):
    return _render(request, conn, "types.html", {
        "kinds": kinds.with_counts(conn), "error": error, "error_id": error_id, "value": value,
        "max_name": kinds.MAX_NAME}, status)


def _kind_or_404(conn, type_id: int):
    try:
        return kinds.get(conn, type_id)
    except kinds.NotFound:
        raise HTTPException(404, "種類が見つかりません")


@router.get("/types")
def manage(request: Request, conn=Depends(get_conn)):
    return _manage(request, conn)


@router.post("/types")
def add(request: Request, name: str = Form(""), conn=Depends(get_conn)):
    try:
        kinds.add(conn, name)
    except kinds.NameError_ as e:
        return _manage(request, conn, error=str(e), value=name, status=400)
    return RedirectResponse("/types", status_code=303)


@router.post("/types/{type_id}/rename")
def rename(request: Request, type_id: int, name: str = Form(""), conn=Depends(get_conn)):
    _kind_or_404(conn, type_id)
    try:
        kinds.rename(conn, type_id, name)
    except kinds.NotFound:
        raise HTTPException(404, "種類が見つかりません")
    except kinds.NameError_ as e:
        return _manage(request, conn, error=str(e), error_id=type_id, value=name, status=400)
    return RedirectResponse("/types", status_code=303)


@router.get("/types/{type_id}/delete")
def delete_confirm(request: Request, type_id: int, conn=Depends(get_conn)):
    kind = _kind_or_404(conn, type_id)
    return _render(request, conn, "type_delete.html", {"kind": kind, "count": kinds.count_pages(conn, type_id)})


@router.post("/types/{type_id}/delete")
def delete(type_id: int, conn=Depends(get_conn)):
    _kind_or_404(conn, type_id)
    kinds.delete(conn, type_id)
    return RedirectResponse("/types", status_code=303)


@router.post("/pages/{page_id}/types")
def set_page_types(request: Request, page_id: int, version: int = Form(...),
                   type_id: Annotated[list[int], Form()] = [], conn=Depends(get_conn)):
    try:
        pages.get(conn, page_id)
    except pages.NotFound:
        raise HTTPException(404, "ページが見つかりません")
    try:
        skipped = pages.set_types(conn, page_id, version, type_id)
    except pages.InTrash:
        page = pages.get(conn, page_id)
        return _render(request, conn, "page_view.html", {
            "page": page, "html": render_markdown(page["body"], page["title"]) if page["format"] == "markdown" else None,
            "all_types": kinds.with_counts(conn), "page_type_ids": kinds.page_type_ids(conn, page_id),
            "error": "ゴミ箱にあるページの種類は変えられません。先に元に戻してください。"}, status=409)
    except pages.Conflict:
        latest = pages.get(conn, page_id)
        return _render(request, conn, "conflict.html", {
            "page": latest, "own": None, "kind": "types",
            "latest_html": render_markdown(latest["body"], latest["title"]) if latest["format"] == "markdown" else None},
            status=409)
    url = f"/pages/{page_id}" + ("?notice=skipped_types" if skipped else "")
    return RedirectResponse(url, status_code=303)
