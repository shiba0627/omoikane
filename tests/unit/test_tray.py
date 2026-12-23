"""v1.2 5.11: the notification-area icon (T9-40 .. T9-47, T9-60). No test puts an icon in the real
notification area except the slow smoke test, which starts the real program."""
import ast
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import uvicorn

import authhelp
import backuphelp as bh
from omoikane import __main__ as entry
from omoikane import backup, db, tray
from omoikane.config import Settings

SRC = Path(__file__).parents[2] / "src" / "omoikane"


class FakeServer:
    def __init__(self, started=True, should_exit=False):
        self.started, self.should_exit = started, should_exit


class FakeIcon:
    def __init__(self):
        self.title = ""
        self.icon = None
        self.notices = []
        self.menu_updates = 0
        self.running = False

    def notify(self, message, title=None):
        self.notices.append(message)

    def update_menu(self):
        self.menu_updates += 1

    def run_detached(self):
        self.running = True

    def stop(self):
        self.running = False


def controller(tmp_path, *, server=None, checker=lambda s: None, **kw):
    settings = bh.settings_in(tmp_path)
    icon = FakeIcon()
    c = tray.TrayController(settings, server or FakeServer(), icon, images={"normal": "N", "problem": "P"},
                            checker=checker, **kw)
    return c, icon


# --- T9-40 state ---------------------------------------------------------------------------------

def test_t9_40_states_and_tooltip(tmp_path):
    srv = FakeServer(started=False)
    problem = {"v": None}
    c, icon = controller(tmp_path, server=srv, checker=lambda s: problem["v"])
    c.refresh()
    assert c.state == tray.STARTING and icon.title == "Omoikane：起動中" and icon.icon == "N"
    srv.started = True
    c.refresh()
    assert c.state == tray.RUNNING and icon.title == "Omoikane：動作中" and icon.icon == "N"
    problem["v"] = "データベースを開けません"
    c.refresh()
    assert c.state == tray.PROBLEM and icon.title == "Omoikane：問題あり：データベースを開けません" and icon.icon == "P"
    problem["v"] = None
    c.refresh()
    assert c.state == tray.RUNNING and icon.icon == "N"
    srv.should_exit = True
    c.refresh()
    assert c.state == tray.STOPPING and "終了中" in icon.title
    assert icon.menu_updates >= 5


def test_t9_40_tooltip_fits_windows(tmp_path):
    c, icon = controller(tmp_path, checker=lambda s: "あ" * 500)
    c.refresh()
    assert len(icon.title) <= 127


def test_t9_40_probe_reports_a_dead_server_and_a_broken_database(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    settings = bh.settings_in(tmp_path, port=port)
    db.init_db(settings.db_path)
    assert tray.probe(settings, timeout=1) == "画面が応答しません"      # nothing listens
    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse
    app = FastAPI()
    app.get("/static/favicon.svg")(lambda: PlainTextResponse("x"))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        assert tray.probe(settings, timeout=2) is None
        settings.db_path.write_bytes(b"this is not a database" * 50)
        assert tray.probe(settings, timeout=2) == "データベースを開けません"
    finally:
        server.should_exit = True
        th.join(5)


# --- T9-41 menu ----------------------------------------------------------------------------------

def test_t9_41_menu_has_the_four_entries():
    code = (
        "import json\n"
        "from omoikane import tray\n"
        "class C:\n"
        "    def status_text(self): return '動作中'\n"
        "    def __getattr__(self, n): return lambda: None\n"
        "icon = tray.build_icon(lambda: C(), {'normal': tray.make_images()['normal']})\n"
        "print(json.dumps([[i.text, i.enabled] for i in icon.menu.items], ensure_ascii=False))\n")
    env = dict(os.environ, PYSTRAY_BACKEND="dummy", PYTHONIOENCODING="utf-8")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60,
                         encoding="utf-8")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [["Omoikaneを開く", True], ["動作中", False], ["バックアップを作る", True], ["終了", True]]


def test_t9_41_open_uses_the_default_browser_and_the_local_address(tmp_path):
    opened = []
    c, _ = controller(tmp_path, opener=opened.append)
    c.open_app()
    assert opened == [f"http://localhost:{c.settings.port}"] == ["http://localhost:8765"]


# --- T9-42 backup --------------------------------------------------------------------------------

def test_t9_42_backup_success_and_failure_are_told(tmp_path):
    made = []

    def ok(settings):
        p = settings.backups_dir / "notes-20261221-120000.db"
        made.append(p)
        return p

    c, icon = controller(tmp_path, backup_fn=ok)
    c.make_backup()
    c._backup_thread.join(5)
    assert icon.notices == ["バックアップを作りました：notes-20261221-120000.db"]

    def bad(settings):
        raise backup.BackupError("データベースがまだありません。")

    c, icon = controller(tmp_path, backup_fn=bad)
    c.make_backup()
    c._backup_thread.join(5)
    assert icon.notices == ["バックアップを作れませんでした。データベースがまだありません。"]

    def boom(settings):
        raise RuntimeError("secret detail")

    c, icon = controller(tmp_path, backup_fn=boom)
    c.make_backup()
    c._backup_thread.join(5)
    assert len(icon.notices) == 1 and "作れませんでした" in icon.notices[0] and "secret detail" not in icon.notices[0]


def test_t9_42_repeated_clicks_do_not_overlap(tmp_path):
    gate, calls = threading.Event(), []

    def slow(settings):
        calls.append(1)
        gate.wait(5)
        return settings.backups_dir / "notes-20261221-120000.db"

    c, icon = controller(tmp_path, backup_fn=slow)
    c.make_backup()
    c.make_backup()
    c.make_backup()
    assert icon.notices == ["バックアップを作成中です。終わるまでお待ちください。"] * 2
    gate.set()
    c._backup_thread.join(5)
    assert calls == [1]


def test_t9_42_a_backup_made_by_the_icon_is_the_real_backup(tmp_path):
    settings = bh.settings_in(tmp_path)
    bh.fill(settings, n=2)
    c = tray.TrayController(settings, FakeServer(), FakeIcon())
    c.make_backup()
    c._backup_thread.join(10)
    made = backup.last_manual_backup(settings)
    assert made is not None and len(bh.rows(settings.backups_dir / made["name"])) == 2


# --- T9-43 quit ----------------------------------------------------------------------------------

def test_t9_43_quit_waits_for_a_request_in_progress_and_removes_the_icon(tmp_path):
    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse
    app = FastAPI()

    @app.get("/slow")
    def slow():
        time.sleep(1.5)
        return PlainTextResponse("saved")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    icon = FakeIcon()
    c = tray.TrayController(Settings(data_dir=tmp_path, port=port), server, icon)
    icon.run_detached()
    result = {}

    def request():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/slow")
        r = conn.getresponse()
        result["status"], result["body"] = r.status, r.read()

    t = threading.Thread(target=request)
    t.start()
    time.sleep(0.4)            # the request is being handled
    c.quit()                   # no question asked
    assert th.is_alive()       # still waiting for the request
    t.join(10)
    th.join(10)
    assert result == {"status": 200, "body": b"saved"} and not th.is_alive()
    c.shutdown()
    assert icon.running is False and "終了中" in icon.title


def test_t9_43_shutdown_waits_for_a_backup_in_progress(tmp_path):
    gate = threading.Event()
    done = []

    def slow(settings):
        gate.wait(5)
        done.append(1)
        return settings.backups_dir / "notes-20261221-120000.db"

    c, icon = controller(tmp_path, backup_fn=slow)
    c.make_backup()
    threading.Timer(0.3, gate.set).start()
    c.shutdown()               # must not return before the backup finished
    assert done == [1] and icon.running is False


# --- T9-44 / T9-45 / T9-46 start-up failures -----------------------------------------------------

@pytest.fixture
def windowless(monkeypatch):
    boxes = []
    monkeypatch.setattr(tray, "show_error", boxes.append)
    started = []
    monkeypatch.setattr(tray, "start_tray", lambda *a: started.append(1))
    # pytest swaps sys.stdout back in before each test, so "no console" is set at the call itself
    real_main = entry.main

    def main_without_console(argv=None):
        monkeypatch.setattr(sys, "stdout", None)
        monkeypatch.setattr(sys, "stderr", None)
        return real_main(argv if argv is not None else [])

    monkeypatch.setattr(entry, "main", main_without_console)
    return boxes, started


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_t9_44_no_password(windowless, data_dir):
    boxes, started = windowless
    assert entry.main([]) == 1
    assert len(boxes) == 1 and "set-password" in boxes[0] and started == []


def test_t9_44_already_running_and_no_second_icon(windowless, data_dir, monkeypatch):
    boxes, started = windowless
    monkeypatch.setenv("OMOIKANE_PORT", str(free_port()))
    settings = entry.load_settings()
    authhelp.ensure_password(settings)
    first = backup.acquire_instance(settings)
    first.release_work()          # as the running app does once it has started
    try:
        assert entry.main([]) == 1
    finally:
        first.release()
    assert len(boxes) == 1 and "すでに起動しています" in boxes[0]
    assert started == []          # T9-45: the second start makes no icon


def test_t9_44_database_too_new(windowless, data_dir, monkeypatch):
    boxes, started = windowless
    monkeypatch.setenv("OMOIKANE_PORT", str(free_port()))
    settings = entry.load_settings()
    authhelp.ensure_password(settings)
    import sqlite3
    c = sqlite3.connect(settings.db_path)
    c.execute("PRAGMA user_version = 99")
    c.commit()
    c.close()
    assert entry.main([]) == 1
    assert len(boxes) == 1 and "新しい" in boxes[0]
    assert started == []


def test_t9_44_migration_failure(windowless, data_dir, monkeypatch):
    boxes, started = windowless
    monkeypatch.setenv("OMOIKANE_PORT", str(free_port()))
    authhelp.ensure_password(entry.load_settings())

    def broken(*a, **k):
        raise RuntimeError("disk problem")

    monkeypatch.setattr(entry.db, "init_db", broken)
    assert entry.main([]) == 1
    assert len(boxes) == 1 and "起動の準備に失敗しました" in boxes[0] and "データは変更していません" in boxes[0]


def test_t9_44_port_in_use(windowless, data_dir, monkeypatch):
    boxes, started = windowless
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        monkeypatch.setenv("OMOIKANE_PORT", str(busy.getsockname()[1]))
        authhelp.ensure_password(entry.load_settings())
        assert entry.main([]) == 1
    assert len(boxes) == 1 and "ポート" in boxes[0] and "使われている" in boxes[0] and started == []


def test_t9_44_uvicorn_giving_up_is_also_told(windowless, data_dir, monkeypatch):
    boxes, started = windowless
    monkeypatch.setenv("OMOIKANE_PORT", str(free_port()))
    authhelp.ensure_password(entry.load_settings())

    class GivesUp:
        started = False

        def __init__(self, config):
            pass

        def run(self):
            raise SystemExit(1)

    monkeypatch.setattr(entry.uvicorn, "Server", GivesUp)
    assert entry.main([]) == 1
    assert len(boxes) == 1 and "待ち受けを始められませんでした" in boxes[0]


def test_t9_44_with_a_console_nothing_pops_up(data_dir, monkeypatch, capsys):
    boxes = []
    monkeypatch.setattr(tray, "show_error", boxes.append)
    assert entry.main([]) == 1
    assert boxes == [] and "set-password" in capsys.readouterr().out


def test_t9_46_windowless_start_does_not_fall_over(windowless, data_dir, monkeypatch):
    boxes, started = windowless
    monkeypatch.setenv("OMOIKANE_PORT", str(free_port()))
    authhelp.ensure_password(entry.load_settings())
    seen = {}

    class Fake:
        started = True

        def __init__(self, config):
            seen["log_config"] = config.log_config

        def run(self):
            print("this would fail without a console")

    monkeypatch.setattr(entry.uvicorn, "Server", Fake)
    assert entry.main([]) == 0
    assert boxes == [] and seen["log_config"] is None and started == [1]


# --- T9-47 the real program (slow) --------------------------------------------------------------

@pytest.mark.slow
def test_t9_47_real_program_starts_and_stops_gracefully(data_dir):
    port = free_port()
    settings = Settings(data_dir=data_dir, port=port)
    authhelp.ensure_password(settings)
    env = dict(os.environ, OMOIKANE_DATA_DIR=str(data_dir), OMOIKANE_PORT=str(port))
    proc = subprocess.Popen([sys.executable, "-m", "omoikane"], env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        for _ in range(200):
            try:
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                c.request("GET", "/static/favicon.svg")
                if c.getresponse().status == 200:
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("the program did not start")
        proc.send_signal(signal.CTRL_BREAK_EVENT)   # the same road as the icon's 終了: a graceful stop
        err = proc.communicate(timeout=30)[1]
        # uvicorn finishes its shutdown, then re-raises the signal it was given, which ends a
        # Windows process with code 3 (Ctrl+C in a console behaves the same way)
        assert "Finished server process" in err, err
        assert proc.returncode in (0, 3)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# --- T9-60 no outside traffic ---------------------------------------------------------------------

BANNED = {"socket", "urllib", "urllib3", "requests", "ssl", "ftplib", "smtplib", "xmlrpc", "telnetlib", "aiohttp", "httpx"}


def imported_names(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_t9_60_the_icon_code_talks_to_nobody_but_this_app():
    names = imported_names(SRC / "tray.py")
    assert not (names & BANNED), names & BANNED
    text = (SRC / "tray.py").read_text(encoding="utf-8")
    assert text.count("HTTPConnection(") == 1 and 'HTTPConnection("127.0.0.1"' in text
    assert "webbrowser" in names   # only to open the local address in the person's own browser


def test_t9_60_the_icon_libraries_open_no_connections():
    import PIL
    import pystray
    for pkg in (Path(pystray.__file__).parent, Path(PIL.__file__).parent):
        for path in pkg.rglob("*.py"):
            names = imported_names(path)
            assert not (names & BANNED), (path, names & BANNED)
