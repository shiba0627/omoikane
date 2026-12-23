import sqlite3

import pytest

from omoikane import __main__ as entry
from omoikane.app import SECURITY_HEADERS

import authhelp

GOOD_ORIGIN = "http://localhost:8765"


def test_t1_01_empty_start(client, data_dir):
    r = client.get("/")
    assert r.status_code == 200
    assert (data_dir / "notes.db").exists()
    conn = sqlite3.connect(data_dir / "notes.db")
    names = {x[0] for x in conn.execute("select name from sqlite_master where type='table'")}
    assert {"pages", "import_drafts", "sessions"} <= names
    assert conn.execute("pragma user_version").fetchone()[0] == 3  # stage 5 added sessions.pw_id; v1.1 (stage 8) moved the kinds to their own tables


def test_t1_02_restart_keeps_data(make_client, data_dir):
    make_client()
    conn = sqlite3.connect(data_dir / "notes.db")
    conn.execute(
        "insert into pages(title,format,body,search_text,created_at,updated_at) "
        "values('t','markdown','b','t\nb','2026-01-01','2026-01-01')"
    )
    conn.commit()
    conn.close()
    c2 = make_client()
    assert c2.get("/").status_code == 200
    conn = sqlite3.connect(data_dir / "notes.db")
    assert conn.execute("select count(*) from pages").fetchone()[0] == 1


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_t1_03_no_api_docs(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("host", ["evil.example", "localhost.evil.com", "192.168.0.1:8765"])
def test_t1_04_bad_host(client, host):
    r = client.get("/", headers={"host": host})
    assert r.status_code == 400


def test_t1_04_allowed_hosts(make_client):
    c = make_client(allowed_hosts=("pc.tail1234.ts.net",))
    assert c.get("/", headers={"host": "pc.tail1234.ts.net"}).status_code == 200
    assert c.get("/", headers={"host": "127.0.0.1:8765"}).status_code == 200
    assert c.get("/", headers={"host": "pc.tail1234.ts.net.evil.com"}).status_code == 400


@pytest.mark.parametrize(
    "headers",
    [{}, {"origin": "null"}, {"origin": "https://evil.example"}, {"origin": "http://localhost:9999"}],
)
def test_t1_05_bad_origin_post(client, data_dir, headers):
    r = client.post("/pages/1/trash", headers=headers)
    assert r.status_code == 403
    conn = sqlite3.connect(data_dir / "notes.db")
    assert conn.execute("select count(*) from pages").fetchone()[0] == 0


def test_t1_05_good_origin_passes_guard(client):
    r = client.post("/nonexistent", headers={"origin": GOOD_ORIGIN})
    assert r.status_code in (404, 405)


def _check_headers(r):
    for k, v in SECURITY_HEADERS.items():
        assert r.headers.get(k) == v, k


def test_t1_06_headers_ok_page(client):
    r = client.get("/")
    assert r.status_code == 200
    _check_headers(r)
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "same-origin"


def test_t1_06_headers_on_errors(client):
    _check_headers(client.get("/no-such-page"))  # 404
    _check_headers(client.post("/", headers={"origin": GOOD_ORIGIN}))  # 405
    _check_headers(client.get("/", headers={"host": "evil.example"}))  # 400
    _check_headers(client.post("/", headers={"origin": "null"}))  # 403
    _check_headers(client.post("/"))  # 403, no Origin
    _check_headers(client.get("/docs"))  # 404


def test_t1_06_headers_on_500(make_client):
    c = make_client()

    @c.app.get("/boom")
    def boom():
        raise RuntimeError("x")

    r = c.get("/boom")
    assert r.status_code == 500
    _check_headers(r)


def test_t1_06_static_headers(client):
    r = client.get("/static/app.css")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    assert r.headers["content-security-policy"] == SECURITY_HEADERS["Content-Security-Policy"]
    assert client.get("/static/missing.css").headers["x-content-type-options"] == "nosniff"


def test_no_inline_script_or_style(client):
    html = client.get("/").text
    import re
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert "<style" not in html and ' style="' not in html and " onclick" not in html


def test_t1_07_loopback_only(monkeypatch, data_dir):
    captured = {}

    class FakeServer:  # the real one would listen; only the configuration it was given is looked at
        started = True

        def __init__(self, config):
            captured["host"], captured["access_log"], captured["port"] = config.host, config.access_log, config.port

        def run(self):
            pass

    import socket
    with socket.socket() as sock:  # a free port: the real 8765 may be in use by the app itself
        sock.bind(("127.0.0.1", 0))
        monkeypatch.setenv("OMOIKANE_PORT", str(sock.getsockname()[1]))
    monkeypatch.setattr(entry.uvicorn, "Server", FakeServer)
    monkeypatch.setattr(entry.tray, "start_tray", lambda settings, server: None)  # no icon in a test
    authhelp.ensure_password(entry.load_settings())  # OMOIKANE_DATA_DIR is a temporary folder here
    assert entry.main([]) == 0
    assert captured["host"] == "127.0.0.1"
    assert captured["access_log"] is False
