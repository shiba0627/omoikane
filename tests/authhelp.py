"""Logging in for tests. The login itself is the real one: the password is set with
auth.set_password() and the cookie comes from POST /login. Nothing in the app is switched off.
"""
from omoikane import auth

TEST_PASSWORD = "test-password-for-omoikane"  # test data only, never a real password


def ensure_password(settings, password: str = TEST_PASSWORD) -> None:
    """Set the password once per data folder (a second app on the same folder keeps it)."""
    if auth.read_hash(settings) is None:
        auth.set_password(settings, password)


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
