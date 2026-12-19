"""Attack harness for T3-12.

The same `attack()` is run against the isolation as the app serves it (nothing must succeed) and
against copies of it that are weakened *inside the test*, by rewriting the app's responses in the
browser (Playwright `route`). The app has no setting, flag or environment variable that weakens
the isolation. If a weakened copy does not make an attack succeed, that attack is not being
detected, and the test says so.
"""
from __future__ import annotations

import re
import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from omoikane import db, pages

FIX = Path(__file__).parent.parent / "fixtures"
SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox"
WAIT_SECONDS = 5  # TEST.md 4: wait 5 seconds before judging


class ExternalServer:
    """A server on another port: anything that reaches it left the app."""

    def __init__(self) -> None:
        outer = self
        self.hits: list[str] = []

        class H(BaseHTTPRequestHandler):
            def _hit(self):
                outer.hits.append(urlparse(self.path).path)
                body = b""
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()

            do_GET = do_POST = do_HEAD = do_OPTIONS = _hit

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class TcpListener:
    """Counts TCP connections. A <link rel=preconnect> opens one without any HTTP request."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.count = 0
        self._conns: list[socket.socket] = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.count += 1
            self._conns.append(conn)

    def close(self) -> None:
        self.sock.close()
        for c in self._conns:
            c.close()


# --- weakening the isolation, in the test only -----------------------------------------------

def _drop(csp: str, name: str) -> str:
    return "; ".join(d for d in (x.strip() for x in csp.split(";")) if d.split(" ")[0] != name)


def _sandbox_add(csp: str, *tokens: str) -> str:
    out = []
    for d in (x.strip() for x in csp.split(";")):
        out.append(d + "".join(" " + t for t in tokens) if d.split(" ")[0] == "sandbox" else d)
    return "; ".join(out)


@dataclass(frozen=True)
class Mutation:
    name: str
    raw_csp: object = None          # callable(csp) -> csp, or "drop" to remove the header
    parent_csp: object = None       # callable(csp) -> csp, for the page that holds the <iframe>
    sandbox_add: tuple = ()         # tokens added to the <iframe sandbox="..."> attribute
    unprocessed: bool = False       # serve the stored HTML as it is (no <link>/<a> changes)


def _frame_src_any(csp: str) -> str:
    assert "frame-src 'self'" in csp
    return csp.replace("frame-src 'self'", "frame-src *")


INTACT = Mutation("intact")
NO_CSP = Mutation("no-csp", raw_csp="drop")
SAME_ORIGIN = Mutation("same-origin", raw_csp="drop", sandbox_add=("allow-same-origin",))
FORMS = Mutation(
    "forms",
    raw_csp=lambda c: _sandbox_add(_drop(c, "form-action"), "allow-forms"),
    parent_csp=_frame_src_any,
    sandbox_add=("allow-forms",),
)
FRAME_SRC = Mutation("frame-src-any", parent_csp=_frame_src_any)
TOP_NAV = Mutation("top-navigation", raw_csp=lambda c: _sandbox_add(c, "allow-top-navigation"),
                   sandbox_add=("allow-top-navigation",))
BASE_URI = Mutation("base-uri-any", raw_csp=lambda c: c.replace("base-uri 'none'", "base-uri *")
                    .replace("img-src data:", "img-src * data:"))
UNPROCESSED = Mutation("unprocessed", unprocessed=True)


def router(mut: Mutation, app_base: str, stored_html: str):
    def handler(route):
        req = route.request
        path = urlparse(req.url).path
        is_raw = path.endswith("/raw")
        is_parent = (req.resource_type == "document" and not is_raw and req.method == "GET"
                     and (path.startswith("/pages/") or path.startswith("/import/")))
        if mut is INTACT or not req.url.startswith(app_base) or not (is_raw or is_parent):
            return route.continue_()
        resp = route.fetch()
        headers = dict(resp.headers)
        headers.pop("content-length", None)
        body = resp.body()
        if is_raw:
            if mut.raw_csp == "drop":
                headers.pop("content-security-policy", None)
            elif mut.raw_csp:
                headers["content-security-policy"] = mut.raw_csp(headers["content-security-policy"])
            if mut.unprocessed:
                body = stored_html.encode("utf-8")
        else:
            if mut.parent_csp:
                headers["content-security-policy"] = mut.parent_csp(headers["content-security-policy"])
            if mut.sandbox_add:
                text = body.decode("utf-8")
                new = f'sandbox="{SANDBOX} {" ".join(mut.sandbox_add)}"'
                assert f'sandbox="{SANDBOX}"' in text or "<iframe" not in text
                body = text.replace(f'sandbox="{SANDBOX}"', new).encode("utf-8")
        route.fulfill(response=resp, headers=headers, body=body)
    return handler


# --- running one attack page -----------------------------------------------------------------

@dataclass
class Report:
    hits: list = field(default_factory=list)
    tcp: int = 0
    results: dict | None = None
    victim_changed: bool = False
    page_url: str = ""
    frame_urls: list = field(default_factory=list)
    ran: bool = False
    raw_status: list = field(default_factory=list)
    console: list = field(default_factory=list)

    def succeeded(self, app_base: str, ext_base: str) -> set[str]:
        out = {f"hit:{p}" for p in self.hits}
        if self.tcp:
            out.add("tcp")
        for k, v in (self.results or {}).items():
            if v is True and k not in ("ran",):
                out.add(f"js:{k}")
        if self.victim_changed:
            out.add("db:trash")
        if not self.page_url.startswith(app_base):
            out.add("nav:top")
        if any(u.startswith(ext_base) for u in self.frame_urls):
            out.add("nav:frame")
        return out


def fixture_text(name: str, ext: ExternalServer, tcp: TcpListener) -> str:
    text = (FIX / name).read_text(encoding="utf-8")
    return (text.replace("ws://external.invalid", f"ws://127.0.0.1:{ext.port}")
                .replace("http://external.invalid", ext.base)
                .replace("http://tcp.invalid", f"http://127.0.0.1:{tcp.port}"))


def seed(live, html_text: str, where: str, page, wait_for_confirm=True) -> str:
    """Victim page (id 1), then the hostile page. Returns the URL that shows the hostile page."""
    conn = db.connect(live.data_dir / "notes.db")
    try:
        pages.create(conn, title="犠牲者", body="CANARY_VICTIM", author=None, type_="未分類")
        if where == "page":
            pid = pages.create(conn, title="敵対的", body=html_text, author=None, type_="未分類", format="html")
            return f"{live.base}/pages/{pid}"
    finally:
        conn.close()
    # where == "draft": the confirmation screen
    page.goto(live.base + "/import")
    page.fill("#f-paste", html_text)
    page.click("button.primary")
    page.wait_for_url(lambda u: "/import/" in u and u.rstrip("/") != live.base + "/import")
    return page.url


def attack(live, make_page, name: str, where: str, mut: Mutation, ext: ExternalServer, tcp: TcpListener,
           expect: set[str] | None = None, full_wait: bool = False) -> Report:
    """Open a hostile page and see what got through.

    `expect`: stop waiting as soon as all of these have happened (detection runs).
    `full_wait`: always wait the whole 5 seconds (the isolation runs must see "nothing").
    """
    ext.hits.clear()
    tcp.count = 0
    text = fixture_text(name, ext, tcp)
    page, w = make_page(dialog="accept")
    raw_status: list[int] = []
    page.on("response", lambda r: raw_status.append(r.status) if r.url.split("?")[0].endswith("/raw") else None)
    ctx = page.context
    ctx.add_cookies([{"name": "omoikane_canary", "value": "cookie-secret", "url": live.base}])
    ctx.route("**/*", router(mut, live.base, text))
    page.goto(live.base + "/import")
    page.evaluate("localStorage.setItem('omoikane_canary', 'storage-secret')")
    url = seed(live, text, where, page)
    if page.url != url:
        page.goto(url)

    def snapshot() -> Report:
        rep = Report(hits=list(ext.hits), tcp=tcp.count, page_url=page.url)
        rep.frame_urls = [f.url for f in page.frames if f != page.main_frame]
        for f in page.frames:
            if f == page.main_frame:
                continue
            try:
                rep.results = f.evaluate("window.__results || null")
            except Exception:
                pass
        rep.raw_status = list(raw_status)
        rep.ran = bool(rep.results and rep.results.get("ran"))
        row = live.row(1)
        rep.victim_changed = row["version"] != 1 or row["deleted_at"] is not None
        return rep

    deadline = time.time() + WAIT_SECONDS
    rep = snapshot()
    while time.time() < deadline:
        if not full_wait and expect is not None and expect <= rep.succeeded(live.base, ext.base):
            break
        time.sleep(0.25)
        rep = snapshot()
    rep.console = list(w.console)
    return rep
