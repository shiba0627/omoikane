"""Backup and export screen (IMPLEMENTATION.md 2.6, 2.12)."""
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask

from .. import backup
from ..deps import get_conn
from .sidebar import sidebar_ctx

router = APIRouter()

SHOWN = 50
TOKEN = re.compile(r"^[A-Za-z0-9]{8,64}$")
MAX_TOKENS = 200


def _page(request: Request, conn, *, made: str = "", error: str = "", status: int = 200):
    settings = request.app.state.settings
    try:
        items = backup.list_backups(settings)
    except OSError:
        items = []
    ctx = sidebar_ctx(request, conn)
    ctx.update(
        backups_dir=str(settings.backups_dir), items=items[:SHOWN], more=max(0, len(items) - SHOWN),
        made=made if made in {i["name"] for i in items} else "", error=error)
    return request.app.state.templates.TemplateResponse(request, "data.html", ctx, status_code=status)


@router.get("/data")
def data_screen(request: Request, made: str = "", conn=Depends(get_conn)):
    return _page(request, conn, made=made)


@router.post("/data/backup")
def make_backup(request: Request, conn=Depends(get_conn)):
    try:
        path = backup.create_backup(request.app.state.settings)
    except Exception as e:
        msg = e.args[0] if isinstance(e, backup.BackupError) else "バックアップを作れませんでした。"
        return _page(request, conn, error=f"{msg} 何も変更していません。", status=500)
    return RedirectResponse("/data?made=" + quote(path.name), status_code=303)


@router.post("/data/export")
def export(request: Request, dl_token: str = Form(""), conn=Depends(get_conn)):
    try:
        f, size, name = backup.export_zip(request.app.state.settings)
    except Exception:
        return _page(request, conn, error="書き出せませんでした。何も変更していません。もう一度お試しください。",
                     status=500)
    resp = StreamingResponse(
        backup.iter_file(f), media_type="application/zip", background=BackgroundTask(f.close),
        headers={"Content-Length": str(size), "Content-Disposition": f'attachment; filename="{name}"'})
    if TOKEN.match(dl_token):
        # the page asks /data/export-state with this token to learn that the file is on its way
        started = request.app.state.downloads
        started[dl_token] = True
        while len(started) > MAX_TOKENS:
            started.pop(next(iter(started)), None)
    return resp


@router.get("/data/export-state")
def export_state(request: Request, token: str = ""):
    """"started" once the server has built the ZIP and begun to send it. Changes nothing."""
    seen = bool(TOKEN.match(token)) and token in request.app.state.downloads
    return PlainTextResponse("started" if seen else "waiting")
