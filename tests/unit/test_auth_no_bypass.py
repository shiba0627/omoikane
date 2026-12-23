"""There is no way to switch the login (or the Secure cookie) off, and the tests prove it.

Also: set-password while the app runs, in other processes (the real situation).
"""
import ast
import inspect
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

import authhelp
from omoikane import auth
from omoikane.app import create_app
from omoikane.config import Settings

SRC = Path(__file__).parents[2] / "src" / "omoikane"
OK_ORIGIN = {"Origin": "http://localhost:8765"}


def environment_names_in_src() -> set[str]:
    names = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            # os.environ[...], os.environ.get(...), os.getenv(...), "from os import environ"
            if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv", "putenv"):
                names.add(f"<{node.attr} in {path.name}>")
            if isinstance(node, ast.ImportFrom) and node.module == "os":
                names.update(f"<import {a.name} in {path.name}>" for a in node.names if a.name in ("environ", "getenv"))
    return names


def test_the_only_environment_reads_are_the_known_ones():
    # config.py reads OMOIKANE_DATA_DIR, OMOIKANE_PORT and LOCALAPPDATA. Nothing else may read
    # the environment, so no variable can change how the login behaves.
    assert environment_names_in_src() == {"<environ in config.py>"}
    text = (SRC / "config.py").read_text(encoding="utf-8")
    import re
    assert set(re.findall(r'environ\.get\("([A-Z_]+)"', text)) == {"OMOIKANE_DATA_DIR", "LOCALAPPDATA", "OMOIKANE_PORT"}
    assert "getenv" not in text


def test_create_app_and_settings_have_no_login_options():
    assert list(inspect.signature(create_app).parameters) == ["settings"]
    assert {f for f in Settings.__dataclass_fields__} == {"data_dir", "port", "allowed_hosts"}


def test_the_command_line_has_no_options(monkeypatch, capsys):
    from omoikane import __main__ as entry
    for argv in (["--no-auth"], ["--insecure"], ["serve", "--no-login"], ["set-password", "--stdin"]):
        assert entry.main(argv) == 2


def test_every_place_that_sets_the_cookie_sets_secure():
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("set_cookie", "delete_cookie"):
                kw = {k.arg: k.value for k in node.keywords}
                assert isinstance(kw.get("secure"), ast.Constant) and kw["secure"].value is True, (path.name, node.lineno)
                assert isinstance(kw.get("httponly"), ast.Constant) and kw["httponly"].value is True
    assert "StripSecure" not in "".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))


@pytest.mark.parametrize("env", [
    {"OMOIKANE_NO_AUTH": "1"}, {"OMOIKANE_AUTH": "off"}, {"OMOIKANE_INSECURE_COOKIE": "1"},
    {"OMOIKANE_DEBUG": "1"}, {"DEBUG": "1"}, {"OMOIKANE_SKIP_LOGIN": "true"},
])
def test_environment_variables_do_not_change_the_login(make_client, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    c = make_client(login=False)
    r = c.get("/", follow_redirects=False)
    assert r.headers.get("X-Login-Required") == "1"
    r = c.post("/login", data={"password": authhelp.TEST_PASSWORD}, headers=OK_ORIGIN, follow_redirects=False)
    assert "secure" in r.headers["set-cookie"].lower()


@pytest.mark.parametrize("extra", [
    {"auth": False}, {"disable_auth": True}, {"require_login": False}, {"login": False},
    {"insecure_cookie": True}, {"secure_cookie": False}, {"password_hash": None},
])
def test_config_json_keys_do_not_change_the_login(make_client, extra):
    c = make_client(login=False)
    path = c.settings.config_path
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if extra == {"password_hash": None}:
        del cfg["password_hash"]
    else:
        cfg.update(extra)
    path.write_text(json.dumps(cfg), encoding="utf-8")
    assert c.get("/", follow_redirects=False).headers.get("X-Login-Required") == "1"
    assert c.get("/pages/1/raw", headers={"Sec-Fetch-Dest": "iframe"}).status_code == 401


# --- real processes ------------------------------------------------------------------------------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def env_for(data_dir, port) -> dict:
    assert Path(data_dir).resolve().is_relative_to(Path(os.environ.get("TEMP", "")).resolve()) or "pytest" in str(data_dir)
    env = dict(os.environ)
    env.update(OMOIKANE_DATA_DIR=str(data_dir), OMOIKANE_PORT=str(port))
    return env


def wait_listening(port, proc, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            raise AssertionError(f"the server exited: {proc.returncode}")
        with socket.socket() as s:
            s.settimeout(0.2)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise AssertionError("the server did not start")


def test_t5_09_the_real_command_does_not_start_and_opens_no_port(data_dir):
    port = free_port()
    p = subprocess.run([sys.executable, "-m", "omoikane"], env=env_for(data_dir, port), capture_output=True,
                       text=True, timeout=60)
    assert p.returncode == 1
    assert "set-password" in p.stdout
    with socket.socket() as s:
        s.settimeout(0.5)
        assert s.connect_ex(("127.0.0.1", port)) != 0


def test_set_password_in_another_process_works_on_the_running_server_without_a_restart(data_dir):
    port = free_port()
    env = env_for(data_dir, port)
    settings = Settings(data_dir=data_dir, port=port)
    auth.set_password(settings, "first-password-123")
    server = subprocess.Popen([sys.executable, "-m", "omoikane", "--no-tray"], env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    try:
        wait_listening(port, server)
        base = f"http://127.0.0.1:{port}"
        origin = {"Origin": base}
        cookies = []
        with httpx.Client(base_url=base, follow_redirects=False) as c:
            for _ in range(2):  # two devices
                r = c.post("/login", data={"password": "first-password-123"}, headers=origin)
                assert r.status_code == 303
                cookies.append({"Cookie": authhelp.cookie_from(r)})

            def status(h):
                return c.get("/", headers=h).status_code

            assert [status(h) for h in cookies] == [200, 200]
            code = ("from omoikane import auth; from omoikane.config import load_settings; "
                    "auth.set_password(load_settings(), 'second-password-456')")
            done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done.stderr
            assert server.poll() is None  # still the same running process
            assert [status(h) for h in cookies] == [303, 303]
            assert c.post("/login", data={"password": "first-password-123"}, headers=origin).status_code == 401
            r = c.post("/login", data={"password": "second-password-456"}, headers=origin)
            assert r.status_code == 303
            assert status({"Cookie": authhelp.cookie_from(r)}) == 200
    finally:
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
