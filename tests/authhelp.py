"""Logging in for tests. The login itself is the real one: the password is set with
auth.set_password() and the cookie comes from POST /login. Nothing in the app is switched off.
"""
from omoikane import auth, config, db

TEST_PASSWORD = "test-password-for-omoikane"  # test data only, never a real password
_HASH_CACHE: dict[str, str] = {}


def ensure_password(settings, password: str = TEST_PASSWORD) -> None:
    """Set the password once per data folder (a second app on the same folder keeps it).

    Caches only the test password's hash in this process to skip repeated scrypt setup work;
    auth.verify_password() and direct auth.set_password() calls are untouched.
    """
    if auth.read_hash(settings) is None:
        auth.check_new_password(password)
        stored = _HASH_CACHE.get(password)
        if stored is None:
            stored = auth.hash_password(password)
            _HASH_CACHE[password] = stored
        config.write_config(settings.config_path, {"password_hash": stored})
        db.init_db(settings.db_path)
        conn = db.connect(settings.db_path)
        try:
            with conn:
                conn.execute("DELETE FROM sessions")
        finally:
            conn.close()


def cookie_from(response) -> str:
    """name=value of the session cookie in a login response."""
    for value in response.headers.get_list("set-cookie"):
        if value.startswith(auth.COOKIE_NAME + "="):
            return value.split(";", 1)[0]
    raise AssertionError("no session cookie in the response")


def login(client, password: str = TEST_PASSWORD, origin: str | None = None, next_: str = "/"):
    """POST /login like a browser. httpx would not send a Secure cookie back over http://, so the
    cookie that was really issued is put into the Cookie header by hand."""
    origin = origin or str(client.base_url).rstrip("/")
    r = client.post("/login", data={"password": password, "next": next_},
                    headers={"Origin": origin}, follow_redirects=False)
    assert r.status_code == 303, (r.status_code, r.text[:200])
    cookie = cookie_from(r)
    client.headers["Cookie"] = cookie
    return cookie
