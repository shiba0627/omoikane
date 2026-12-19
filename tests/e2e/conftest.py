import socket
import sqlite3
import threading
import time
from dataclasses import dataclass, field

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from omoikane.app import create_app
from pagehelp import WITH_TYPE
from omoikane.config import Settings

import authhelp


def listening_socket() -> socket.socket:
    """A socket the OS has already bound to a free port. The server uses this very socket, so
    nobody else (another xdist worker) can take the port between choosing it and using it."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(100)
    return s


@dataclass
class Live:
    base: str
    data_dir: object
    server: object
    settings: object = None

    def db(self):
        c = sqlite3.connect(self.data_dir / "notes.db")
        c.row_factory = sqlite3.Row
        return c

    def row(self, pid):
        c = self.db()
        try:
            return c.execute(WITH_TYPE + " where id=?", (pid,)).fetchone()
        finally:
            c.close()


class StripSecureForWebKit:
    """TEST CODE ONLY. WebKit stores a Secure cookie from http://127.0.0.1 but does not send it
    back (measured in stage 5), so for WebKit runs the `; Secure` of Set-Cookie is removed on its
    way out of the server. The app has no setting for this: it always sets Secure, and Chromium
    runs use the app as it is. This class is not part of src/ and nothing in src/ can reach it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send2(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    (k, v.replace(b"; Secure", b"")) if k.lower() == b"set-cookie" else (k, v)
                    for k, v in message["headers"]]
            await send(message)

        await self.app(scope, receive, send2)


@pytest.fixture
def live(data_dir, request):
    sock = listening_socket()
    port = sock.getsockname()[1]
    settings = Settings(data_dir=data_dir, port=port)
    authhelp.ensure_password(settings)
    app = create_app(settings)
    callspec = getattr(request.node, "callspec", None)
    if callspec is not None and "webkit" in callspec.params.values():
        app = StripSecureForWebKit(app)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning", access_log=False))
    th = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    yield Live(f"http://127.0.0.1:{port}", data_dir, server, settings)
    server.should_exit = True
    th.join(5)
    sock.close()


@pytest.fixture(scope="session")
def pw():
    """One Playwright for the whole run (two sync_playwright() cannot be active at once)."""
    p = sync_playwright().start()
    yield p
    p.stop()


@pytest.fixture(scope="session")
def browser(pw):
    b = pw.chromium.launch()
    yield b
    b.close()


@dataclass
class Watch:
    base: str
    console: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    external: list = field(default_factory=list)
    bad_subresources: list = field(default_factory=list)
    dialogs: list = field(default_factory=list)

    def csp(self, page):
        return page.evaluate("window.__csp || []")

    def assert_clean(self, page):
        csp = self.csp(page)
        assert not csp, f"CSP violations: {csp}"
        assert not self.console, f"console: {self.console}"
        assert not self.errors, f"page errors: {self.errors}"
        assert not self.external, f"external requests: {self.external}"
        assert not self.bad_subresources, f"failed subresources: {self.bad_subresources}"


def ui_login(page, live, password=authhelp.TEST_PASSWORD, next_=None):
    """Log in through the real login screen."""
    page.goto(live.base + "/login" + (f"?next={next_}" if next_ else ""))
    page.fill("#f-password", password)
    with page.expect_navigation():
        page.click("button.primary")
    page.wait_for_load_state("load")


@pytest.fixture
def make_page(browser, live):
    contexts = []

    def _make(width=1100, height=900, dialog="dismiss", login=True):
        ctx = browser.new_context(viewport={"width": width, "height": height})
        contexts.append(ctx)
        ctx.add_init_script(
            "window.__csp = [];"
            "document.addEventListener('securitypolicyviolation', e => window.__csp.push("
            "e.violatedDirective + ' ' + e.blockedURI));"
        )
        page = ctx.new_page()
        w = Watch(live.base)
        page.on("console", lambda m: w.console.append(m.text) if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: w.errors.append(str(e)))

        def on_request(req):
            if not (req.url.startswith(live.base) or req.url.startswith("data:") or req.url.startswith("blob:")):
                w.external.append(req.url)

        page.on("request", on_request)

        def on_response(resp):
            if resp.request.resource_type != "document" and resp.status >= 400:
                w.bad_subresources.append((resp.url, resp.status))

        page.on("response", on_response)

        def on_dialog(d):
            w.dialogs.append((d.type, d.message))
            d.accept() if dialog == "accept" else d.dismiss()

        page.on("dialog", on_dialog)
        if login:
            ui_login(page, live)
            assert page.url == live.base + "/", page.url
        return page, w

    yield _make
    for c in contexts:
        c.close()
