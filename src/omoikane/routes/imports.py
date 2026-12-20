"""Import screens (Markdown and HTML)."""
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from .. import db, importer, kinds, pages
from ..deps import get_conn
from ..render import render_markdown
from .sidebar import sidebar_ctx
from ..uploads import read_import_form

router = APIRouter()

NOTICES = frozenset({"skipped_types"})


def _render(request: Request, conn, name: str, ctx: dict, status: int = 200):
    for k, v in sidebar_ctx(request, conn).items():
        ctx.setdefault(k, v)
    return request.app.state.templates.TemplateResponse(request, name, ctx, status_code=status)


def _gone(request: Request, conn):
    return _render(request, conn, "import_gone.html", {}, status=404)


def _confirm(request: Request, conn, draft_id: str, draft: dict, *, form: dict | None = None,
             message: str | None = None, status: int = 200):
    fmt = draft.get("format", "markdown")
    matches = kinds.match_names(conn, importer.draft_type_names(draft))
    form = form or {"title": draft["title"], "author": draft["author"],
                    "type_ids": {m.type_id for m in matches if m.type_id is not None}, "register": set()}
    existing = pages.find_by_title(conn, form["title"])
    notice = request.query_params.get("notice")
    return _render(request, conn, "import_confirm.html", {
        "draft_id": draft_id, "draft": draft, "form": form, "all_types": kinds.with_counts(conn),
        "matches": matches, "unregistered": [m for m in matches if m.type_id is None],
        "notice": notice if notice in NOTICES else None,
        "existing": existing, "message": message,
        "fmt": fmt,
        "preview": render_markdown(draft["body"]) if fmt == "markdown" else None,
    }, status=status)


@router.get("/import")
def import_form(request: Request, conn=Depends(get_conn)):
    return _render(request, conn, "import.html", {"paste": "", "errors": []})


@router.post("/import")
async def import_submit(request: Request):
    conn = db.connect(request.app.state.settings.db_path)
    try:
        form = await read_import_form(request)

        def back(errors: list[str], status: int = 400):
            return _render(request, conn, "import.html",
                           {"paste": form.paste or "", "errors": errors}, status=status)

        if form.error:
            return back([form.error], form.status)
        if form.paste_error:
            return back([form.paste_error])
        has_paste = bool(form.paste and form.paste.strip())
        if has_paste and form.files:
            return back(["貼り付けとファイルの両方が入力されています。どちらか一方だけにしてください。"])

        items: list[tuple[str, dict]] = []  # (label, payload)
        errors: list[str] = []
        if has_paste:
            text = importer.normalize_body(form.paste)
            fmt = "html" if importer.looks_like_html(text) else "markdown"
            items.append(("貼り付け", importer.parse_text(text, fmt)))
        for up in form.files:
            label = up.name or "（名前なし）"
            try:
                if up.error:
                    raise importer.ImportError_(up.error)
                name = importer.check_filename(up.name)
                text = importer.decode_bytes(up.data)
                items.append((label, importer.parse_text(text, importer.format_of_filename(name),
                                                         filename=name)))
            except importer.ImportError_ as e:
                errors.append(f"{label}：{e}")
        if not items and not errors:
            return back(["貼り付けるか、ファイルを選んでください。"])
        if not items:
            return back(errors)

        ids = [importer.new_draft_id() for _ in items]
        for i, (_, payload) in enumerate(items):
            payload["errors"] = errors
            payload["next"] = ids[i + 1] if i + 1 < len(ids) else None
            payload["position"] = [i + 1, len(items)]
            importer.store_draft(conn, ids[i], payload)
        return RedirectResponse(f"/import/{ids[0]}", status_code=303)
    finally:
        conn.close()


@router.get("/import/{draft_id}")
def confirm(request: Request, draft_id: str, conn=Depends(get_conn)):
    try:
        draft = importer.get_draft(conn, draft_id)
    except importer.DraftGone:
        return _gone(request, conn)
    return _confirm(request, conn, draft_id, draft)


@router.post("/import/{draft_id}")
def save(request: Request, draft_id: str, mode: str = Form("new"), title: str = Form(""),
         author: str = Form(""), type_id: Annotated[list[int], Form()] = [],
         register: Annotated[list[int], Form()] = [], existing_id: str = Form(""),
         existing_version: str = Form(""), conn=Depends(get_conn)):
    try:
        draft = importer.get_draft(conn, draft_id)
    except importer.DraftGone:
        return _gone(request, conn)
    form = {"title": pages.normalize_line(title), "author": pages.normalize_line(author),
            "type_ids": set(type_id), "register": set(register)}
    if mode not in ("new", "append", "replace"):
        return PlainTextResponse("入力が正しくありません", status_code=400)
    eid = int(existing_id) if existing_id.isdigit() else None
    ever = int(existing_version) if existing_version.isdigit() else None
    try:
        saved = importer.save_draft(conn, draft_id, mode=mode, title=title, author=author,
                                    type_ids=type_id, register=register,
                                    existing_id=eid, existing_version=ever)
    except importer.DraftGone:
        return _gone(request, conn)
    except importer.NeedsChoice:
        return _confirm(request, conn, draft_id, draft, form=form,
                        message="タイトルが、ほかのページと同じになりました。どうするか選んでください。")
    except pages.Conflict:
        return _confirm(request, conn, draft_id, draft, form=form, status=409,
                        message="エラー：既存のページが別の場所で変更されたため、保存しませんでした。"
                                "最新の内容を確認して、もう一度選んでください。")
    except ValueError:
        return PlainTextResponse("入力が正しくありません", status_code=400)
    target = f"/import/{saved.next_draft}" if saved.next_draft else f"/pages/{saved.page_id}"
    if saved.skipped:
        target += "?notice=skipped_types"  # a fixed word only; the sentence is in the templates
    return RedirectResponse(target, status_code=303)


@router.post("/import/{draft_id}/format")
def change_format(request: Request, draft_id: str, format: str = Form(""), conn=Depends(get_conn)):
    """Read the same text as the other format (SPEC 5.1: the type can be changed on the screen)."""
    if format not in ("markdown", "html"):
        return PlainTextResponse("入力が正しくありません", status_code=400)
    try:
        draft = importer.get_draft(conn, draft_id)
        if draft.get("format", "markdown") != format:
            importer.update_draft(conn, draft_id, importer.reparse(draft, format))
    except importer.DraftGone:
        return _gone(request, conn)
    return RedirectResponse(f"/import/{draft_id}", status_code=303)


@router.post("/import/{draft_id}/cancel")
def cancel(request: Request, draft_id: str, conn=Depends(get_conn)):
    try:
        draft = importer.cancel_draft(conn, draft_id)
    except importer.DraftGone:
        return _gone(request, conn)
    return RedirectResponse(f"/import/{draft['next']}" if draft.get("next") else "/", status_code=303)
