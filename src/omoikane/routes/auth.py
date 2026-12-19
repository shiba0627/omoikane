"""Login, logout and the session probe (IMPLEMENTATION.md 2.11).

/login is reachable without a session (the middleware lets it through). /logout and /session
are not: the middleware needs a session for them like for every other address.
"""
from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from .. import auth, config, db

router = APIRouter()


def _login_page(request: Request, next_value: str, status: int = 200, message: str = "",
                headers: dict | None = None):
    resp = request.app.state.templates.TemplateResponse(
        request, "login.html", {"next": next_value, "message": message}, status_code=status)
    for k, v in (headers or {}).items():
        resp.headers[k] = v
    return resp


def _next(request: Request, value) -> str:
    return auth.safe_next(value, request.app.state.next_segments)


@router.get("/login")
def login_form(request: Request, next: str = ""):
    return _login_page(request, _next(request, next))


@router.post("/login")
def login_submit(request: Request, password: str = Form(""), next: str = Form("")):
    state = request.app.state
    settings = state.settings
    target = _next(request, next)
    now = state.clock()
    try:
        stored = auth.read_hash(settings)
    except config.ConfigUnavailable:
        return _login_page(request, target, 503, "いま設定を読めません。少し待ってから、もう一度お試しください。")
    outcome, wait = state.throttle.attempt(now, lambda: auth.verify_password(password, stored))
    if outcome == "locked":
        return _login_page(request, target, 429, f"失敗が続いたため、あと約{wait}秒、ログインできません。",
                           {"Retry-After": str(wait)})
    if outcome == "bad":
        message = "パスワードが違います。"
        if wait:
            message += f"失敗が続いたため、あと約{wait}秒、ログインできません。"
        return _login_page(request, target, 401, message, {"Retry-After": str(wait)} if wait else None)
    conn = db.connect(settings.db_path)
    try:
        token = auth.create_session(conn, auth.fingerprint(stored), now)
    finally:
        conn.close()
    resp = RedirectResponse(target, status_code=303)
    # Secure is always on. There is no setting that turns it off.
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=auth.SESSION_SECONDS, path="/",
                    httponly=True, secure=True, samesite="lax")
    return resp


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(auth.COOKIE_NAME)
    if token:
        conn = db.connect(request.app.state.settings.db_path)
        try:
            auth.delete_session(conn, token)
        finally:
            conn.close()
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE_NAME, path="/", httponly=True, secure=True, samesite="lax")
    return resp


@router.get("/session")
def session_probe():
    """204 when logged in. (Without a session the middleware answers 401 before this runs.)"""
    return Response(status_code=204)
