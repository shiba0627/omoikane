"""Stage 5: login (TEST.md T5-01 .. T5-09 and the additions of the stage 5 plan)."""
import html
import re
import sqlite3
import time
from urllib.parse import urlencode

import pytest
from fastapi.routing import APIRoute
from starlette.routing import Mount

import authhelp
from omoikane import auth, db
from omoikane.app import SECURITY_HEADERS, iter_routes
from omoikane.render import RAW_HEADERS

ORIGIN = "http://localhost:8765"
OK_ORIGIN = {"Origin": ORIGIN}
PW = authhelp.TEST_PASSWORD


def next_value_of(login_page_html: str) -> str:
    return html.unescape(re.search(r'name="next" value="([^"]*)"', login_page_html).group(1))


def is_denial(r) -> bool:
    """The login check refused it (the answer to a wrong password is a 401 too, but has no such header)."""
    return r.headers.get("X-Login-Required") == "1"


# --- T5-01 -------------------------------------------------------------------------------------

def route_requests(app):
    """Every (method, path) the app registers, plus methods nobody registered."""
    for full_path, route in iter_routes(app.routes):
        if isinstance(route, Mount):
            yield "GET", full_path + "/app.css"
            continue
        assert isinstance(route, APIRoute), f"a route that is not plain HTTP: {route!r}"
        path = re.sub(r"\{[^}]+\}", "1", full_path)
        for method in sorted(route.methods | {"PUT", "DELETE", "PATCH", "OPTIONS"}):
            yield method, path


def test_the_route_list_is_complete(make_client):
    """If a FastAPI update changes how routers are wrapped, this fails instead of the
    "every route is refused" test quietly looking at nothing."""
    c = make_client(login=False)
    found = {(m, p) for m, p in route_requests(c.app) if m == "GET"}
    for want in ("/", "/search", "/trash", "/login", "/session", "/pages/1/raw", "/pages/1/edit", "/import/1/raw",
                 "/static/app.css"):
        assert ("GET", want) in found, want
    assert {"pages", "import", "search", "trash"} <= c.app.state.next_segments
    assert not {"login", "logout", "session", "static"} & c.app.state.next_segments


def test_t5_01_nothing_but_login_and_static_works_without_login(make_client):
    client = make_client(login=False)
    allowed = {"/login", "/static/app.css"}
    seen_public = set()
    for method, path in route_requests(client.app):
        r = client.request(method, path, headers=OK_ORIGIN, follow_redirects=False)
        if path in allowed and method in ("GET", "HEAD", "POST"):
            seen_public.add(path)
            assert not is_denial(r), (method, path, r.status_code)
        else:
            assert is_denial(r), (method, path, r.status_code, r.text[:80])
    assert seen_public == allowed


def test_t5_01_raw_and_unknown_addresses_are_refused_too(make_client):
    c = make_client(login=False)
    for path in ("/pages/1/raw", "/import/abc/raw", "/nothing-here", "/pages/999999", "/login/", "//login"):
        r = c.get(path, follow_redirects=False)
        assert is_denial(r), (path, r.status_code)
    r = c.get("/pages/1/raw", headers={"Sec-Fetch-Dest": "iframe"})
    assert r.status_code == 401 and "<" not in r.text  # plain text, never a login screen in a frame


def test_t5_01_a_route_added_later_is_refused_by_default(make_client):
    c = make_client(login=False)
    c.app.add_api_route("/added-later", lambda: {"secret": 1}, methods=["GET"])
    assert is_denial(c.get("/added-later", follow_redirects=False))
    authhelp.login(c)
    assert c.get("/added-later").status_code == 200


def test_t5_01_post_without_login_changes_nothing(make_client, data_dir):
    c = make_client(login=False)
    r = c.post("/pages/new", data={"title": "x", "body": "y"}, headers=OK_ORIGIN)
    assert r.status_code == 401
    conn = sqlite3.connect(data_dir / "notes.db")
    assert conn.execute("select count(*) from pages").fetchone()[0] == 0


def test_request_without_a_cookie_does_not_open_the_database(make_client, monkeypatch):
    c = make_client(login=False)
    calls = []
    real = db.connect
    monkeypatch.setattr(db, "connect", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert is_denial(c.get("/", follow_redirects=False))
    assert is_denial(c.get("/search?q=x", follow_redirects=False))
    assert calls == []


# --- the order of the checks, and the headers on every refusal ----------------------------------

def expected_headers(path):
    return RAW_HEADERS if path.endswith("/raw") else SECURITY_HEADERS


def assert_has_headers(r, path):
    for k, v in expected_headers(path).items():
        assert r.headers.get(k) == v, (path, r.status_code, k, r.headers.get(k))


@pytest.mark.parametrize("host,origin,cookie,status", [
    ("evil.example", "http://evil.example", False, 400),   # Host first, whatever else is wrong
    ("evil.example", ORIGIN, True, 400),
    ("localhost:8765", "http://evil.example", False, 403),  # then Origin, before the login check
    ("localhost:8765", None, False, 403),
    ("localhost:8765", "null", True, 403),
    ("localhost:8765", ORIGIN, False, 401),                 # then the login
    ("localhost:8765", ORIGIN, True, 303),                  # logged in: the page runs (303 = saved)
])
def test_checks_run_in_the_order_host_origin_login(make_client, host, origin, cookie, status):
    c = make_client(login=cookie)
    headers = {"Host": host}
    if origin is not None:
        headers["Origin"] = origin
    r = c.post("/pages/new", data={"title": "t", "body": "b"}, headers=headers, follow_redirects=False)
    assert r.status_code == status
    assert_has_headers(r, "/pages/new")


def test_every_kind_of_refusal_carries_the_security_headers(make_client):
    c = make_client(login=False)
    cases = [
        ("GET", "/", {"Host": "evil.example"}),                       # 400
        ("POST", "/pages/new", {"Origin": "null"}),                   # 403
        ("GET", "/", {}),                                             # 303 to the login screen
        ("GET", "/search?q=a", {"HX-Request": "true"}),               # 401 for HTMX
        ("POST", "/preview", {**OK_ORIGIN}),                          # 401
        ("GET", "/pages/1/raw", {}),                                  # 303, RAW headers
        ("GET", "/pages/1/raw", {"Sec-Fetch-Dest": "iframe"}),        # 401, RAW headers
        ("GET", "/nothing-here", {}),
    ]
    for method, path, headers in cases:
        r = c.request(method, path, headers=headers, follow_redirects=False)
        assert r.status_code in (303, 400, 401, 403), (method, path, r.status_code)
        assert_has_headers(r, path.split("?")[0])


def test_failed_login_check_does_not_let_the_request_through(make_client, monkeypatch):
    c = make_client()
    def boom(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(auth, "session_valid", boom)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 503
    assert_has_headers(r, "/")


def test_htmx_and_fetch_get_401_not_the_login_screen(make_client):
    c = make_client(login=False)
    for headers in ({"HX-Request": "true"}, {"Sec-Fetch-Dest": "empty"}, {"Sec-Fetch-Dest": "iframe"}):
        for path in ("/search?q=a", "/preview", "/pages/1/raw"):
            r = c.request("POST" if path == "/preview" else "GET", path,
                          headers={**headers, **OK_ORIGIN}, follow_redirects=False)
            assert r.status_code == 401 and r.headers["X-Login-Required"] == "1"
            assert "password" not in r.text.lower()
    # an ordinary page navigation goes to the login screen
    r = c.get("/search?q=a", headers={"Sec-Fetch-Dest": "document"}, follow_redirects=False)
    assert r.status_code == 303


def test_the_login_screen_cannot_be_framed_and_shows_no_page_list(make_client):
    c = make_client(login=False)
    r = c.get("/login")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert 'id="sidebar"' not in r.text and "list-area" not in r.text


# --- T5-02, T5-03 ------------------------------------------------------------------------------

def test_t5_02_right_and_wrong_password(make_client):
    c = make_client(login=False)
    r = c.post("/login", data={"password": "wrong-password-xx"}, headers=OK_ORIGIN, follow_redirects=False)
    assert r.status_code == 401 and "set-cookie" not in r.headers
    assert is_denial(c.get("/", follow_redirects=False))
    r = c.post("/login", data={"password": PW}, headers=OK_ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    c.headers["Cookie"] = authhelp.cookie_from(r)
    assert c.get("/").status_code == 200


def test_t5_03_cookie_attributes(make_client):
    c = make_client(login=False)
    r = c.post("/login", data={"password": PW}, headers=OK_ORIGIN, follow_redirects=False)
    raw = r.headers["set-cookie"]
    parts = [p.strip().lower() for p in raw.split(";")]
    assert parts[0].startswith(auth.COOKIE_NAME + "=")
    for attr in ("httponly", "secure", "samesite=lax", "path=/", f"max-age={30 * 24 * 3600}"):
        assert attr in parts, (attr, raw)
    assert_has_headers(r, "/login")


def test_logout_clears_the_cookie_with_the_same_attributes(make_client):
    c = make_client()
    r = c.post("/logout", headers=OK_ORIGIN, follow_redirects=False)
    raw = r.headers["set-cookie"].lower()
    assert r.status_code == 303 and "max-age=0" in raw and "secure" in raw and "httponly" in raw


# --- T5-04 .. T5-06 ----------------------------------------------------------------------------

class FakeClock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def attempt(c, password):
    return c.post("/login", data={"password": password}, headers=OK_ORIGIN, follow_redirects=False)


def test_t5_04_five_failures_lock_for_30_seconds_then_double(make_client, monkeypatch):
    c = make_client(login=False)
    clock = c.app.state.clock = FakeClock()
    for _ in range(4):
        assert attempt(c, "wrong-password-xx").status_code == 401
    r = attempt(c, "wrong-password-xx")  # the 5th
    assert r.status_code == 401 and r.headers["Retry-After"] == "30"
    # locked: even the right password is refused, and nothing is hashed
    hashed = []
    real = auth.verify_password
    monkeypatch.setattr(auth, "verify_password", lambda *a: hashed.append(1) or real(*a))
    r = attempt(c, PW)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) <= 30 and "set-cookie" not in r.headers
    clock.t += 29
    assert attempt(c, PW).status_code == 429
    assert hashed == []
    clock.t += 2  # 31 s: the lock is over; one more failure doubles it
    assert attempt(c, "wrong-password-xx").headers["Retry-After"] == "60"
    clock.t += 61
    assert attempt(c, "wrong-password-xx").headers["Retry-After"] == "120"
    for want in ("240", "480", "900", "900"):  # capped at 15 minutes
        clock.t += 1000
        assert attempt(c, "wrong-password-xx").headers["Retry-After"] == want
    clock.t += 1000
    assert attempt(c, PW).status_code == 303  # success resets the count
    assert attempt(c, "wrong-password-xx").status_code == 401 and "Retry-After" not in attempt(c, "wrong-password-xx").headers


def test_t5_04_parallel_guesses_are_counted(make_client):
    from concurrent.futures import ThreadPoolExecutor
    c = make_client(login=False)
    c.app.state.clock = FakeClock()
    with ThreadPoolExecutor(12) as pool:
        codes = list(pool.map(lambda _: attempt(c, "wrong-password-xx").status_code, range(12)))
    assert codes.count(401) == 5 and codes.count(429) == 7


def test_t5_05_old_cookie_after_logout(make_client):
    c = make_client()
    old = c.headers["Cookie"]
    assert c.post("/logout", headers=OK_ORIGIN, follow_redirects=False).status_code == 303
    c.headers["Cookie"] = old
    assert is_denial(c.get("/", follow_redirects=False))


def test_t5_05_old_cookie_after_expiry(make_client):
    c = make_client()
    clock = c.app.state.clock = FakeClock()
    cookie = authhelp.login(c)  # a session made at the fake time
    assert c.get("/").status_code == 200
    clock.t += auth.SESSION_SECONDS - 5
    assert c.get("/").status_code == 200
    clock.t += 10
    c.headers["Cookie"] = cookie
    assert is_denial(c.get("/", follow_redirects=False))


def test_t5_06_nothing_secret_is_stored_or_logged(make_client, data_dir, caplog, capfd):
    c = make_client(login=False)
    r = attempt(c, PW)
    cookie_value = authhelp.cookie_from(r).split("=", 1)[1]
    c.headers["Cookie"] = authhelp.cookie_from(r)
    c.get("/search?q=" + "秘密の検索語")
    c.get("/nothing")
    for p in data_dir.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            assert PW.encode() not in data, p
            assert cookie_value.encode() not in data, p
    cfg = (data_dir / "config.json").read_text(encoding="utf-8")
    assert "scrypt$" in cfg
    out = capfd.readouterr()
    assert PW not in out.out + out.err + caplog.text
    assert cookie_value not in out.out + out.err + caplog.text


# --- set-password while the app runs ------------------------------------------------------------

def test_set_password_takes_effect_in_a_running_app(make_client):
    a = make_client()   # two devices, both logged in
    b = make_client(login=False)
    authhelp.login(b)
    assert a.get("/").status_code == 200 and b.get("/").status_code == 200
    anon = make_client(login=False)
    auth.set_password(a.settings, "another-password-123")  # what the command does; the app is not restarted
    assert is_denial(a.get("/", follow_redirects=False)) and is_denial(b.get("/", follow_redirects=False))
    assert attempt(anon, PW).status_code == 401                      # the old password is gone
    r = attempt(anon, "another-password-123")
    assert r.status_code == 303
    anon.headers["Cookie"] = authhelp.cookie_from(r)
    assert anon.get("/").status_code == 200


def test_a_session_made_with_the_old_password_is_refused_even_if_it_was_written_late(make_client):
    c = make_client()
    stored_before = auth.read_hash(c.settings)
    auth.set_password(c.settings, "another-password-123")
    conn = db.connect(c.settings.db_path)
    token = auth.create_session(conn, auth.fingerprint(stored_before), 1_800_000_000.0)  # a login that was in flight
    conn.close()
    c.app.state.clock = FakeClock()
    c.headers["Cookie"] = f"{auth.COOKIE_NAME}={token}"
    assert is_denial(c.get("/", follow_redirects=False))


def test_missing_password_in_config_lets_nobody_in(make_client):
    import json
    c = make_client()
    path = c.settings.config_path
    path.write_text(json.dumps({}), encoding="utf-8")
    assert is_denial(c.get("/", follow_redirects=False))
    from fastapi.testclient import TestClient
    anon = TestClient(c.app, base_url=str(c.base_url), raise_server_exceptions=False)
    assert attempt(anon, PW).status_code == 401  # no hash: nothing matches


# --- T5-09 and the command ----------------------------------------------------------------------

def test_t5_09_app_does_not_start_without_a_password(data_dir):
    from omoikane.app import create_app
    from omoikane.config import Settings
    with pytest.raises(auth.PasswordNotSet):
        create_app(Settings(data_dir=data_dir))


def test_t5_09_command_refuses_and_explains(data_dir, monkeypatch, capsys):
    from omoikane import __main__ as entry
    started = []
    monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **k: started.append(1))
    assert entry.main([]) == 1
    assert "set-password" in capsys.readouterr().out
    assert started == []


def run_set_password(monkeypatch, capsys, inputs):
    from omoikane import __main__ as entry
    it = iter(inputs)
    monkeypatch.setattr(entry.getpass, "getpass", lambda prompt="": next(it))
    code = entry.main(["set-password"])
    return code, capsys.readouterr().out


def test_set_password_command_sets_and_changes(data_dir, monkeypatch, capsys):
    code, out = run_set_password(monkeypatch, capsys, ["first-password-123", "first-password-123"])
    assert code == 0 and "first-password-123" not in out
    from omoikane.config import load_settings
    assert auth.verify_password("first-password-123", auth.read_hash(load_settings()))


@pytest.mark.parametrize("inputs,reason", [
    (["short", "short"], "12文字以上"),
    (["first-password-123", "first-password-124"], "一致しません"),
    (["first-password\x16-123", "first-password\x16-123"], "制御文字"),     # Ctrl+V typed as a character
    (["first-password\t-123", "first-password\t-123"], "制御文字"),
    (["first-password\u200b-123", "first-password\u200b-123"], "見えない文字"),
    (["first-password\x7f-123", "first-password\x7f-123"], "制御文字"),
])
def test_set_password_command_refuses_and_says_why(data_dir, monkeypatch, capsys, inputs, reason):
    from omoikane.config import load_settings
    code, out = run_set_password(monkeypatch, capsys, ["old-password-1234", "old-password-1234"])
    assert code == 0
    before = auth.read_hash(load_settings())
    code, out = run_set_password(monkeypatch, capsys, inputs)
    assert code == 1 and reason in out and "変えていません" in out
    assert inputs[0] not in out
    assert auth.read_hash(load_settings()) == before


def test_set_password_command_keeps_the_old_config_when_it_cannot_write(data_dir, monkeypatch, capsys):
    import os
    from omoikane import config
    from omoikane.config import load_settings
    run_set_password(monkeypatch, capsys, ["old-password-1234", "old-password-1234"])
    before = (data_dir / "config.json").read_bytes()
    monkeypatch.setattr(config, "_RETRY_SLEEP", 0)
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(PermissionError("in use")))
    code, out = run_set_password(monkeypatch, capsys, ["new-password-1234", "new-password-1234"])
    assert code == 1 and "元の設定は変わっていません" in out
    assert (data_dir / "config.json").read_bytes() == before
    assert [p.name for p in data_dir.iterdir() if p.name.endswith(".tmp")] == []
    assert auth.verify_password("old-password-1234", auth.read_hash(load_settings()))


# --- config.json under Windows file locking -------------------------------------------------------

def test_config_write_and_read_retry_a_permission_error(data_dir, monkeypatch):
    import os
    from pathlib import Path
    from omoikane import config
    monkeypatch.setattr(config, "_RETRY_SLEEP", 0)
    path = data_dir / "config.json"
    config.write_config(path, {"allowed_hosts": ["pc.example.ts.net"]})
    real_replace, fails = os.replace, [3]

    def flaky_replace(a, b):
        if fails[0]:
            fails[0] -= 1
            raise PermissionError("in use")
        return real_replace(a, b)

    monkeypatch.setattr(os, "replace", flaky_replace)
    config.write_config(path, {"password_hash": "x"})
    assert config.read_config(path) == {"allowed_hosts": ["pc.example.ts.net"], "password_hash": "x"}  # other keys kept
    real_read, reads = Path.read_text, [3]

    def flaky_read(self, *a, **k):
        if reads[0]:
            reads[0] -= 1
            raise PermissionError("in use")
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", flaky_read)
    assert config.read_config(path)["password_hash"] == "x"


def test_config_read_that_keeps_failing_gives_503_and_login_503(make_client, monkeypatch):
    from pathlib import Path
    from omoikane import config
    c = make_client()
    monkeypatch.setattr(config, "_RETRY_SLEEP", 0)
    real = Path.read_text

    def locked(self, *a, **k):
        if self.name == "config.json":
            raise PermissionError("in use")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "read_text", locked)
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 503
    assert_has_headers(r, "/")
    r = c.post("/login", data={"password": PW}, headers=OK_ORIGIN, follow_redirects=False)
    assert r.status_code == 503


def test_replacing_config_while_it_is_being_read_never_breaks_a_reader(data_dir):
    import threading
    from omoikane import config
    path = data_dir / "config.json"
    config.write_config(path, {"password_hash": "h0", "allowed_hosts": ["a.example"]})
    stop, errors, reads = threading.Event(), [], [0]

    def reader():
        while not stop.is_set():
            try:
                data = config.read_config(path)
                assert data["allowed_hosts"] == ["a.example"] and data["password_hash"].startswith("h")
                reads[0] += 1
            except Exception as e:  # any failure, including ConfigUnavailable, is a failure here
                errors.append(repr(e))
                return
            # Requests arrive one after another, not in a loop that never lets go (measured: with 4
            # threads that reopen the file with no pause at all, a replace can starve; with a 0.2 ms
            # pause it never fails). 4 readers x 5000 reads per second is far more than this app sees.
            time.sleep(0.0002)

    threads = [threading.Thread(target=reader) for _ in range(4)]
    for t in threads:
        t.start()
    try:
        for i in range(300):
            config.write_config(path, {"password_hash": f"h{i}"})
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert errors == []
    assert reads[0] > 100
    assert [p.name for p in data_dir.iterdir() if p.name.endswith(".tmp")] == []


# --- where to go after login (T5-08) -------------------------------------------------------------

SEGMENTS = frozenset({"pages", "import", "search", "trash"})

REFUSED = [
    "//evil.example", "///evil.example", "https://evil.example", "http:/evil.example", "javascript:alert(1)",
    "data:text/html,x", "/\\evil.example", "\\\\evil.example", "\\/evil.example",
    "/%2Fevil.example", "%2F%2Fevil.example", "/%5Cevil.example", "/%252F%252Fevil.example",
    "/%255Cevil.example", "/%0d%0aSet-Cookie:x=1", "/%0a/evil.example", "/%09/evil.example",
    "/pages/1\r\nSet-Cookie: x=1", "/pages/1\n", "/pages/\t/1", "/pages/1?q=a\r\nX: y", "/pages/1?q=a%0d%0aX:y",
    "/pages/1?q=a%250d%250aX:y", "/pages/1?q=a%00b", "/pages/1 ", " /pages/1",
    "/login", "/logout", "/static/app.js", "/session", "/unknown", "/..//evil.example", "/pages/../login",
    "/pages/./1", "/pages/%2e%2e/login", "/pages/%2E/1", "/pages/%252e%252e/login", "/pages/1/../../x",
    "", "x", "pages/1", "/" + "a" * 2001, "/pages/\u00e9", "/pages/１", "/%70ages/1", None, 5,
    "/pages/1\u0000", "/pages%2F..%2Flogin",
]
ACCEPTED = [
    "/", "/pages/1", "/pages/1/edit", "/trash", "/import/abc", "/search?q=a",
    "/search?q=%E5%91%B3%E5%99%8C&type=%E8%87%AA%E7%82%8A",
]


@pytest.mark.parametrize("value", REFUSED, ids=[repr(v)[:40] for v in REFUSED])
def test_t5_08_safe_next_refuses(value):
    assert auth.safe_next(value, SEGMENTS) == "/"


@pytest.mark.parametrize("value", ACCEPTED)
def test_t5_08_safe_next_accepts_places_in_the_app(value):
    assert auth.safe_next(value, SEGMENTS) == value


@pytest.mark.parametrize("query", [
    "味噌 汁", "a\\b", "a//b", "100%", "50%OFF", "x?y#z", "https://a.example/b", "../..", "%2F%2F", "a&b=c",
    "日本語　全角空白", "'; drop table pages; --", "a\\\\b//c%%d",
])
def test_search_conditions_survive_the_trip_through_the_login(make_client, query):
    """Open a search while logged out, log in, and arrive at the same search."""
    c = make_client(login=False)
    qs = urlencode({"q": query, "type": "自炊"})
    first = c.get("/search?" + qs, follow_redirects=False)
    assert first.status_code == 303
    login_url = first.headers["location"]
    shown = next_value_of(c.get(login_url).text)
    assert shown == "/search?" + qs
    r = c.post("/login", data={"password": PW, "next": shown}, headers=OK_ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/search?" + qs
    c.headers["Cookie"] = authhelp.cookie_from(r)
    page = c.get(r.headers["location"])
    assert page.status_code == 200 and query in html.unescape(page.text)


@pytest.mark.parametrize("value", [v for v in REFUSED if isinstance(v, str) and "\x00" not in v])
def test_t5_08_login_never_redirects_outside_the_app(make_client, value):
    c = make_client(login=False)
    shown = next_value_of(c.get("/login", params={"next": value}).text)
    assert shown == "/"
    r = c.post("/login", data={"password": PW, "next": value}, headers=OK_ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert "\r" not in r.headers["location"] and "\n" not in r.headers["location"]
