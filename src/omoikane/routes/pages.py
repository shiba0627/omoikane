from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import backup, db, importer, kinds, pages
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


def _page_or_404(conn, page_id: int):
    try:
        return pages.get(conn, page_id)
    except pages.NotFound:
        raise HTTPException(404, "ページが見つかりません")


def _type(conn, value: str) -> str:
    try:
        return pages.clean_type(conn, value)
    except ValueError:
        raise HTTPException(400, "種類が正しくありません")


def _own(title: str, author: str, body: str) -> dict:
    # The kinds are not part of an edit: they are attached on the page itself (POST /pages/{id}/types),
    # so saving a text can never drop kinds that someone attached meanwhile.
    return {"title": pages.normalize_line(title),
            "author": pages.normalize_line(author), "body": pages.normalize_text(body)}


@router.get("/pages/new")
def new_form(request: Request, conn=Depends(get_conn)):
    return _render(request, conn, "page_edit.html", {
        "page": None, "types": kinds.options(conn), "form": {"title": "", "type": "未分類", "author": "", "body": ""},
        "version": None, "preview": "", "own": None})


@router.post("/pages/new")
def new_submit(title: str = Form(""), type: str = Form("未分類"), author: str = Form(""),
               body: str = Form(""), conn=Depends(get_conn)):
    page_id = pages.create(conn, title=title, body=body, author=author, type_=_type(conn, type))
    return RedirectResponse(f"/pages/{page_id}", status_code=303)


@router.get("/pages/{page_id}")
def view(request: Request, page_id: int, conn=Depends(get_conn)):
    page = _page_or_404(conn, page_id)
    html = render_markdown(page["body"], page["title"]) if page["format"] == "markdown" else None
    # Only a fixed word in the address picks a fixed sentence (the template); no free text travels.
    notice = request.query_params.get("notice") if request.query_params.get("notice") in NOTICES else None
    return _render(request, conn, "page_view.html", {
        "page": page, "html": html, "notice": notice,
        "all_types": kinds.with_counts(conn), "page_type_ids": kinds.page_type_ids(conn, page_id)})


def _edit_ctx(conn, page, form, own=None):
    md = page["format"] == "markdown"
    return {"page": page, "form": form, "version": page["version"],
            "preview": (render_markdown(form["body"], pages.derive_title(form["title"], form["body"])) if md else ""), "own": own}


@router.get("/pages/{page_id}/edit")
def edit_form(request: Request, page_id: int, conn=Depends(get_conn)):
    page = _page_or_404(conn, page_id)
    form = {"title": page["title"], "author": page["author"] or "", "body": page["body"]}
    return _render(request, conn, "page_edit.html", _edit_ctx(conn, page, form))


@router.post("/pages/{page_id}/edit")
def edit_submit(request: Request, page_id: int, version: int = Form(...), title: str = Form(""),
                author: str = Form(""), body: str = Form(""), conn=Depends(get_conn)):
    page = _page_or_404(conn, page_id)
    own = _own(title, author, body)
    try:
        if page["format"] == "html":
            pages.update_info(conn, page_id, version, title=own["title"], author=own["author"])
        else:
            pages.update(conn, page_id, version, title=own["title"], body=own["body"],
                         author=own["author"])
    except pages.Conflict:
        latest = pages.get(conn, page_id)
        return _render(request, conn, "conflict.html", {
            "page": latest, "own": own,
            "latest_html": render_markdown(latest["body"], latest["title"]) if latest["format"] == "markdown" else None,
            "kind": "edit"}, status=409)
    return RedirectResponse(f"/pages/{page_id}", status_code=303)


@router.get("/pages/{page_id}/edit/rebase")
def edit_rebase_reload(page_id: int):
    # Reloading the rebase screen sends a GET; the caller's text is gone, so open the plain editor.
    return RedirectResponse(f"/pages/{page_id}/edit", status_code=303)


@router.post("/pages/{page_id}/edit/rebase")
def edit_rebase(request: Request, page_id: int, title: str = Form(""),
                author: str = Form(""), body: str = Form(""), conn=Depends(get_conn)):
    """Reopen the editor on the latest content, keeping the caller's text for reference."""
    page = _page_or_404(conn, page_id)
    own = _own(title, author, body)
    form = {"title": page["title"], "author": page["author"] or "", "body": page["body"]}
    return _render(request, conn, "page_edit.html", _edit_ctx(conn, page, form, own))


@router.post("/pages/{page_id}/replace")
async def replace_file(request: Request, page_id: int, version: int):
    """A new HTML file for an HTML page. Title, author and kinds stay."""
    conn = db.connect(request.app.state.settings.db_path)
    try:
        page = _page_or_404(conn, page_id)
        if page["format"] != "html":
            raise HTTPException(404, "HTMLのページではありません")

        def refuse(message: str, status: int = 400):
            return _render(request, conn, "page_view.html", {"page": page, "html": None,
                                                              "error": message}, status=status)

        if page["deleted_at"]:
            return refuse("ゴミ箱にあるページは置き換えられません。先に元に戻してください。")
        form = await read_import_form(request)
        if form.error:
            return refuse(form.error, form.status)
        if form.paste or len(form.files) != 1:
            return refuse("置き換えるHTMLファイルを1つ選んでください。")
        up = form.files[0]
        try:
            if up.error:
                raise importer.ImportError_(up.error)
            name = importer.check_filename(up.name)
            if importer.format_of_filename(name) != "html":
                raise importer.ImportError_("HTMLファイル（.html、.htm）を選んでください。")
            text = importer.decode_bytes(up.data)
        except importer.ImportError_ as e:
            return refuse(f"置き換えできませんでした：{e}")
        try:
            pages.replace_html_body(conn, page_id, version, text, pages.now_iso())
        except pages.Conflict:
            return _trash_conflict(request, conn, page_id)
        return RedirectResponse(f"/pages/{page_id}", status_code=303)
    finally:
        conn.close()


@router.post("/preview")
def preview(request: Request, body: str = Form(""), title: str = Form(""), seq: str = Form("")):
    body = pages.normalize_text(body)
    html = render_markdown(body, pages.derive_title(title, body))
    return HTMLResponse(html, headers={"X-Preview-Seq": seq[:20]})


def _trash_conflict(request, conn, page_id):
    latest = pages.get(conn, page_id)
    return _render(request, conn, "conflict.html", {"page": latest, "own": None,
                   "latest_html": render_markdown(latest["body"], latest["title"]) if latest["format"] == "markdown" else None,
                   "kind": "trash"}, status=409)


@router.post("/pages/{page_id}/trash")
def trash(request: Request, page_id: int, version: int = Form(...), conn=Depends(get_conn)):
    _page_or_404(conn, page_id)
    try:
        pages.set_trashed(conn, page_id, version, True)
    except pages.Conflict:
        return _trash_conflict(request, conn, page_id)
    return RedirectResponse("/trash", status_code=303)


@router.post("/pages/{page_id}/restore")
def restore(request: Request, page_id: int, version: int = Form(...), conn=Depends(get_conn)):
    _page_or_404(conn, page_id)
    try:
        pages.set_trashed(conn, page_id, version, False)
    except pages.Conflict:
        return _trash_conflict(request, conn, page_id)
    return RedirectResponse(f"/pages/{page_id}", status_code=303)


@router.get("/trash")
def trash_list(request: Request, emptied: str = "", conn=Depends(get_conn)):
    # `emptied` only ever prints as a number (the count just deleted)
    return _render(request, conn, "trash.html", {
        "trashed": pages.list_trashed(conn), "emptied": int(emptied) if emptied.isdigit() and len(emptied) < 9 else None})


def _empty_ctx(request: Request, conn, **extra):
    count, digest = pages.trash_fingerprint(conn)
    now = datetime.fromtimestamp(request.app.state.clock())
    return {"count": count, "digest": digest, "backup": backup.backup_status(request.app.state.settings, now), **extra}


@router.get("/trash/empty")
def empty_confirm(request: Request, conn=Depends(get_conn)):
    """The one confirmation. It changes nothing."""
    ctx = _empty_ctx(request, conn)
    if ctx["count"] == 0:
        return RedirectResponse("/trash", status_code=303)
    return _render(request, conn, "trash_empty.html", ctx)


@router.post("/trash/empty")
def empty_run(request: Request, digest: str = Form(""), conn=Depends(get_conn)):
    try:
        count = pages.empty_trash(conn, digest)
    except pages.TrashChanged:
        # not what was confirmed: delete nothing, ask again with the new number
        ctx = _empty_ctx(request, conn, changed=True)
        if ctx["count"] == 0:
            return RedirectResponse("/trash", status_code=303)
        return _render(request, conn, "trash_empty.html", ctx, status=409)
    except Exception:
        ctx = _empty_ctx(request, conn, failed=True)
        return _render(request, conn, "trash_empty.html", ctx, status=500)
    return RedirectResponse(f"/trash?emptied={count}", status_code=303)
