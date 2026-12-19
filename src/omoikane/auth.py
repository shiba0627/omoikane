"""Password, login sessions, login throttle and the safe "next" address (IMPLEMENTATION.md 2.11).

There is no switch in here that turns the login off: no environment variable, no setting and
no argument. The only inputs are the password hash in config.json and the sessions table.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import sqlite3
import threading
import unicodedata
from datetime import datetime, timezone
from urllib.parse import unquote

from . import config, db

COOKIE_NAME = "omoikane_session"
SESSION_SECONDS = 30 * 24 * 3600
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_INPUT = 1024  # longer login input is refused without hashing it

SCRYPT_N, SCRYPT_R, SCRYPT_P, SALT_BYTES = 2**14, 8, 1, 16
_SCRYPT_LIMITS = (2**20, 32, 4)  # n, r, p: a tampered config cannot ask for huge work

FAILURES_BEFORE_LOCK = 5
FIRST_LOCK_SECONDS = 30
MAX_LOCK_SECONDS = 15 * 60

HELP_SET_PASSWORD = "uv run omoikane set-password"


class PasswordNotSet(Exception):
    """config.json has no usable password hash."""


class PasswordRejected(ValueError):
    """The new password is not acceptable. The message is shown to the user (never the password)."""


# --- hashing ------------------------------------------------------------------------------------

def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                          dklen=32, maxmem=128 * n * r * 2 + (1 << 20))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    key = _scrypt(password, salt, SCRYPT_N, SCRYPT_R, SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(key)}"


def _parse(stored: str):
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        raise ValueError("format")
    n, r, p = (int(x) for x in parts[1:4])
    if not (1 < n <= _SCRYPT_LIMITS[0] and 0 < r <= _SCRYPT_LIMITS[1] and 0 < p <= _SCRYPT_LIMITS[2]):
        raise ValueError("params")
    if n & (n - 1):
        raise ValueError("n")
    return n, r, p, base64.b64decode(parts[4], validate=True), base64.b64decode(parts[5], validate=True)


def is_valid_hash(stored: object) -> bool:
    if not isinstance(stored, str):
        return False
    try:
        _parse(stored)
    except (ValueError, TypeError):
        return False
    return True


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or len(password) > MAX_PASSWORD_INPUT:
        return False
    try:
        n, r, p, salt, want = _parse(stored)
    except (ValueError, TypeError):
        return False
    try:
        got = _scrypt(password, salt, n, r, p)
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(got, want)


def fingerprint(stored: str) -> str:
    """Names the password a session was made for. A new password gives a new fingerprint."""
    return hashlib.sha256(stored.encode("utf-8")).hexdigest()[:16]


# --- the stored hash ----------------------------------------------------------------------------

def read_hash(settings) -> str | None:
    """The current hash, read from config.json every time (so set-password works while running).

    None: no usable hash. Raises config.ConfigUnavailable when the file cannot be read right now.
    """
    value = config.read_config(settings.config_path).get("password_hash")
    return value if is_valid_hash(value) else None


def require_password(settings) -> None:
    if read_hash(settings) is None:
        raise PasswordNotSet()


def check_new_password(password: str) -> None:
    for ch in password:
        # Cc: control characters (Ctrl+V that was typed as ^V and so on), Cf: invisible format
        # characters. A password with one of them cannot be typed again on another device.
        if unicodedata.category(ch) in ("Cc", "Cf"):
            raise PasswordRejected(
                f"パスワードに、見えない文字（制御文字、U+{ord(ch):04X}）が含まれています。"
                "端末によっては、Ctrl+Vが貼り付けにならず、見えない文字として入力されます。"
                "貼り付けは、右クリックなど、その端末の別の方法で行うか、手で入力してください。")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordRejected(f"パスワードは{MIN_PASSWORD_LENGTH}文字以上にしてください。")
    if len(password) > MAX_PASSWORD_INPUT:
        raise PasswordRejected(f"パスワードは{MAX_PASSWORD_INPUT}文字以下にしてください。")


def set_password(settings, password: str) -> None:
    """Used by `omoikane set-password`, which is another process than the running app.

    1. config.json is replaced atomically (other keys kept; on failure nothing changes).
    2. every session is deleted. A login that was already in progress with the old password
       writes a session carrying the old fingerprint, which is refused anyway.
    """
    check_new_password(password)
    stored = hash_password(password)
    config.write_config(settings.config_path, {"password_hash": stored})
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    try:
        with conn:
            conn.execute("DELETE FROM sessions")
    finally:
        conn.close()


# --- sessions -----------------------------------------------------------------------------------

def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(conn: sqlite3.Connection, pw_id: str, now: float) -> str:
    token = secrets.token_urlsafe(32)
    with conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_stamp(now),))
        conn.execute("INSERT INTO sessions (token_hash, expires_at, pw_id) VALUES (?, ?, ?)",
                     (_token_hash(token), _stamp(now + SESSION_SECONDS), pw_id))
    return token


def session_valid(conn: sqlite3.Connection, token: str, pw_id: str, now: float) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ? AND pw_id = ?",
        (_token_hash(token), _stamp(now), pw_id)).fetchone()
    return row is not None


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


def purge_expired(conn: sqlite3.Connection, now: float) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (_stamp(now),))


# --- throttle -----------------------------------------------------------------------------------

class Throttle:
    """Failed logins are counted for the whole app (behind `tailscale serve` every device looks
    like the same client). One lock covers check, verification and recording, so parallel
    guesses cannot slip past the count."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.failures = 0
        self.locked_until = 0.0

    def attempt(self, now: float, verify) -> tuple[str, int]:
        """-> ("ok" | "bad" | "locked", seconds to wait). `verify` is not called while locked."""
        with self._lock:
            if now < self.locked_until:
                return "locked", max(1, int(self.locked_until - now + 0.999))
            if verify():
                self.failures = 0
                return "ok", 0
            self.failures += 1
            if self.failures >= FAILURES_BEFORE_LOCK:
                wait = min(FIRST_LOCK_SECONDS * 2 ** (self.failures - FAILURES_BEFORE_LOCK), MAX_LOCK_SECONDS)
                self.locked_until = now + wait
                return "bad", wait
            return "bad", 0


# --- where to go after login --------------------------------------------------------------------

MAX_NEXT = 2000


def _has_control(text: str) -> bool:
    return any(unicodedata.category(c) == "Cc" for c in text)


def _plain_path_ok(path: str) -> bool:
    """ASCII, no whitespace, no backslash, one leading slash, no "." or ".." segment."""
    if not path.isascii() or any(c.isspace() for c in path) or "\\" in path or _has_control(path):
        return False
    if not path.startswith("/") or path.startswith("//"):
        return False
    return not any(seg in (".", "..") for seg in path.split("/"))


def _decodings(text: str):
    """The text and what remains after decoding %XX once, twice, three times."""
    yield text
    for _ in range(3):
        decoded = unquote(text, errors="replace")
        if decoded == text:
            return
        text = decoded
        yield text


def safe_next(value, allowed_first_segments, default: str = "/") -> str:
    """The address to go to after login. Only a place inside the app is returned.

    `allowed_first_segments`: first path segments of the app's real pages (not login/static).
    Anything else, whatever the reason, gives `default`.
    """
    if not isinstance(value, str) or not value or len(value) > MAX_NEXT:
        return default
    # The whole value as received: ASCII, no control character, no whitespace, no backslash.
    if not value.isascii() or any(c.isspace() for c in value) or "\\" in value or _has_control(value):
        return default
    value = value.split("#", 1)[0]
    path, _, query = value.partition("?")
    has_query = "?" in value
    # The path, in every decoded form: it must stay a plain path ("%2F%2Fevil" is "//evil").
    for form in _decodings(path):
        if not _plain_path_ok(form):
            return default
    # The query is the user's own search words: any text is fine, except control characters
    # (a line break could end the header), in any decoded form.
    for form in _decodings(query):
        if _has_control(form):
            return default
    first = path.split("/")[1]
    if path != "/" and first not in allowed_first_segments:
        return default
    return path + ("?" + query if has_query else "")
