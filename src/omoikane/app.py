"""FastAPI assembly and common security handling (IMPLEMENTATION.md 2.7)."""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth, db, importer
from .render import IFRAME_SANDBOX, RAW_HEADERS
from .config import Settings, load_settings

HERE = Path(__file__).parent

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-src 'self'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "X-DNS-Prefetch-Control": "off",
    "Cache-Control": "no-store",
}


def localtime(value: str | None) -> str:
    """ISO 8601 (UTC) -> the PC's local time. Date-only values stay as dates."""
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return value
    if len(value) <= 10:
        return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%Y-%m-%d %H:%M")


def _is_raw(path: str) -> bool:
    # Isolated HTML delivery gets its own headers (SPEC 7.1), never the app's.
    return path.endswith("/raw")


def apply_headers(request: Request, response: Response) -> Response:
    if _is_raw(request.url.path):
        for k, v in RAW_HEADERS.items():
            response.headers[k] = v
        return response
    for k, v in SECURITY_HEADERS.items():
        response.headers[k] = v
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


LOGIN_REQUIRED_PAGE = (
    '<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>ログインが必要です</title>'
    '<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">'
    '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png"></head>'
    '<body><p>ログインが切れました。送信した内容は保存されていません。</p>'
    '<p><a href="/login" target="_blank" rel="noopener">ログイン画面を新しいタブで開く</a>'
    '（元の画面に戻って、もう一度送信してください）</p></body></html>'
)


def iter_routes(routes, prefix: str = ""):
    """(full path, route) for every route. FastAPI wraps an included router in a route object
    that holds the real routes and the prefix; this looks inside it."""
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            yield from iter_routes(inner.routes, prefix + r.include_context.prefix)
        else:
            yield prefix + getattr(r, "path", ""), r


def _is_public(request: Request) -> bool:
    """The only addresses that work without a session."""
    path, method = request.url.path, request.method
    if path == "/login":
        return method in ("GET", "HEAD", "POST")
    return path.startswith("/static/") and method in ("GET", "HEAD")


def _next_value(request: Request) -> str:
    # The address the person was going to, as sent (still percent-encoded).
    query = request.scope.get("query_string", b"").decode("latin-1")
    return quote(request.url.path, safe="/%") + ("?" + query if query else "")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    auth.require_password(settings)  # raises PasswordNotSet: the app does not start without one
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    try:
        importer.purge_old_drafts(conn)
        auth.purge_expired(conn, time.time())
    finally:
        conn.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.clock = time.time
    app.state.throttle = auth.Throttle()
    app.state.downloads = {}  # tokens of exports that have started (routes/data.py)
    app.state.next_segments = frozenset()  # filled in once the routes exist
    app.state.templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.state.templates.env.filters["localtime"] = localtime
    app.state.templates.env.globals["IFRAME_SANDBOX"] = IFRAME_SANDBOX

    allowed_hosts = {"localhost", "127.0.0.1", *(h.lower() for h in settings.allowed_hosts)}
    allowed_origins = {
        f"http://localhost:{settings.port}",
        f"http://127.0.0.1:{settings.port}",
        *(f"https://{h.lower()}" for h in settings.allowed_hosts),
    }

    def reject(request: Request, status: int, msg: str) -> Response:
        return apply_headers(request, PlainTextResponse(msg, status_code=status))

    def deny(request: Request) -> Response:
        """No (valid) session. Page navigations go to the login screen; everything else (HTMX,
        fetch, iframes) gets a plain 401, never the login screen, so it cannot be put into
        a search list, a preview or a frame."""
        h = request.headers
        dest = h.get("sec-fetch-dest")
        htmx = h.get("hx-request", "").lower() == "true"
        top_level = not htmx and dest in (None, "document")
        if top_level and request.method in ("GET", "HEAD"):
            resp: Response = RedirectResponse("/login?next=" + quote(_next_value(request), safe=""),
                                              status_code=303)
        elif top_level:
            resp = HTMLResponse(LOGIN_REQUIRED_PAGE, status_code=401)
        else:
            resp = PlainTextResponse("ログインが必要です", status_code=401)
        resp.headers["X-Login-Required"] = "1"
        return apply_headers(request, resp)

    def session_state(token: str) -> str:
        """"ok", "no" or "unavailable". Runs in a thread (file and DB access)."""
        try:
            stored = auth.read_hash(settings)
            if stored is None:
                return "no"  # no password: nothing is let in
            conn = db.connect(settings.db_path)
            try:
                ok = auth.session_valid(conn, token, auth.fingerprint(stored), app.state.clock())
            finally:
                conn.close()
            return "ok" if ok else "no"
        except Exception:
            return "unavailable"  # fail closed

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # The order matters: 1 Host, 2 Origin (not GET/HEAD), 3 login, 4 the page itself.
        # Every refusal below goes through apply_headers, so it carries the security headers.
        host = request.headers.get("host", "").lower()
        hostname = host.rsplit(":", 1)[0] if not host.startswith("[") and ":" in host else host
        if hostname not in allowed_hosts:
            return reject(request, 400, "Host not allowed")
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin is None or origin == "null" or origin.rstrip("/").lower() not in allowed_origins:
                return reject(request, 403, "Origin not allowed")
        if not _is_public(request):
            token = request.cookies.get(auth.COOKIE_NAME)
            if not token:
                return deny(request)  # nothing is read or opened for a request without a cookie
            state = await run_in_threadpool(session_state, token)
            if state == "unavailable":
                return reject(request, 503, "Login check unavailable")
            if state != "ok":
                return deny(request)
        response = await call_next(request)
        return apply_headers(request, response)

    # Error responses created inside the router/server also get the headers.
    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        resp = PlainTextResponse(str(exc.detail), status_code=exc.status_code)
        for k, v in (exc.headers or {}).items():
            resp.headers[k] = v
        return apply_headers(request, resp)

    @app.exception_handler(Exception)
    async def server_error(request: Request, exc: Exception):
        return apply_headers(request, PlainTextResponse("Internal Server Error", status_code=500))

    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    from .routes import auth as auth_routes, data as data_routes, imports, index, pages as pages_routes, raw, types as types_routes

    app.include_router(index.router)
    app.include_router(pages_routes.router)
    app.include_router(imports.router)
    app.include_router(types_routes.router)
    app.include_router(raw.router)
    app.include_router(auth_routes.router)
    app.include_router(data_routes.router)
    # Where "next" may point: the first path segment of each real page (not login, logout,
    # session or static).
    app.state.next_segments = frozenset(
        path.split("/")[1] for path, r in iter_routes(app.routes)
        if "GET" in (getattr(r, "methods", None) or ()) and path.count("/") >= 1
        and path.split("/")[1] and not path.split("/")[1].startswith("{")
        and path.split("/")[1] not in ("login", "logout", "session", "static"))
    return app
