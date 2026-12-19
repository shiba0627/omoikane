"""Many screens opened at once must not fail (the check_same_thread bug of stage 3-1).

FastAPI runs a dependency, the endpoint and the dependency's clean-up on worker threads that
may differ. A SQLite connection that insists on one thread then raises
"SQLite objects created in a thread can only be used in that same thread".
"""
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
import uvicorn

from omoikane import db
from omoikane.app import create_app
from omoikane.config import Settings

import authhelp


WORKERS = 48
ROUNDS = 3


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, data_dir):
        self.port = _free_port()
        authhelp.ensure_password(Settings(data_dir=data_dir, port=self.port))
        self.base = f"http://127.0.0.1:{self.port}"
        cfg = uvicorn.Config(create_app(Settings(data_dir=data_dir, port=self.port)), host="127.0.0.1",
                             port=self.port, log_level="warning", access_log=False)
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        for _ in range(200):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("server did not start")

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(5)


def hammer(base: str) -> list[str]:
    """Send a mix of reads and writes at the same time. Returns a description of every failure."""
    origin = {"origin": base}
    with httpx.Client(base_url=base, timeout=30, follow_redirects=False) as c:
        r = c.post("/login", data={"password": authhelp.TEST_PASSWORD}, headers=origin)
        assert r.status_code == 303
        cookie = {"cookie": authhelp.cookie_from(r)}  # the real login; Secure cookies are not resent over http
    origin = {**origin, **cookie}
    html = "<!doctype html><title>H{n}</title><p>本文{n}</p>"
    with httpx.Client(base_url=base, timeout=30, follow_redirects=False, headers=cookie) as c:
        r = c.post("/pages/new", data={"title": "最初", "body": "本文"}, headers=origin)
        first = r.headers["location"]
        r = c.post("/import", files=[("files", ("h.html", html.format(n=0).encode()))], headers=origin)
        html_draft = r.headers["location"]

    def job(i: int):
        kind = i % 8
        with httpx.Client(base_url=base, timeout=30, follow_redirects=False, headers=cookie) as c:
            if kind == 0:
                return "GET /", c.get("/"), (200,)
            if kind == 1:
                return "GET page", c.get(first), (200,)
            if kind == 2:
                return "GET /import", c.get("/import"), (200,)
            if kind == 3:
                return "GET /trash", c.get("/trash"), (200,)
            if kind == 4:
                return "POST new page", c.post("/pages/new", data={"title": f"P{i}", "body": f"b{i}"},
                                               headers=origin), (303,)
            if kind == 5:
                return "POST import", c.post("/import", files=[("files", (f"f{i}.md", f"# F{i}".encode()))],
                                             headers=origin), (303,)
            if kind == 6:
                return "GET draft", c.get(html_draft), (200,)
            return "GET draft raw", c.get(html_draft + "/raw"), (200,)

    failures = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for what, resp, ok in pool.map(lambda i: job(i), range(WORKERS * ROUNDS)):
            if resp.status_code not in ok:
                failures.append(f"{what}: {resp.status_code} {resp.text[:80]!r}")
    return failures


def test_connection_can_be_used_from_another_thread(data_dir):
    db.init_db(data_dir / "notes.db")
    conn = db.connect(data_dir / "notes.db")
    seen = []
    t = threading.Thread(target=lambda: seen.append(conn.execute("select count(*) from pages").fetchone()[0]))
    t.start()
    t.join()
    conn.close()
    assert seen == [0]


@pytest.mark.slow
def test_many_screens_at_once_do_not_fail(data_dir):
    with Server(data_dir) as srv:
        failures = hammer(srv.base)
    assert failures == []
    c = sqlite3.connect(data_dir / "notes.db")
    try:
        n = c.execute("select count(*) from pages").fetchone()[0]
    finally:
        c.close()
    assert n == 1 + (WORKERS * ROUNDS) // 8  # the first page plus one per "POST new page"


@pytest.mark.slow
def test_the_load_test_does_detect_the_thread_bug(data_dir, monkeypatch):
    """With the old, strict connection the same load fails. This shows the test above can fail."""
    def strict(path, **_):
        conn = sqlite3.connect(path, timeout=5)  # check_same_thread=True is the default
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    monkeypatch.setattr(db, "connect", strict)
    with Server(data_dir) as srv:
        failures = hammer(srv.base)
    assert failures, "the strict connection did not fail under load: the load is too light"
