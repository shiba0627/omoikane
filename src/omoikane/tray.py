"""The icon in the notification area (SPEC 5.11).

`TrayController` holds everything that can be tested without Windows: the state, the menu actions,
the notices. The pieces that touch the real icon (`make_icon`, `build_pystray_icon`) are small and
are passed in, so the tests use a stand-in. Nothing here talks to the outside: the only network
access is the health check against 127.0.0.1 (this very app).
"""
from __future__ import annotations

import ctypes
import http.client
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Callable

from . import backup, db

HERE = Path(__file__).parent
CHECK_EVERY = 10.0  # seconds between two self-checks
FIRST_CHECK_EVERY = 0.5  # while the server is still starting

STARTING, RUNNING, PROBLEM, STOPPING = "starting", "running", "problem", "stopping"
LABEL = {STARTING: "起動中", RUNNING: "動作中", PROBLEM: "問題あり", STOPPING: "終了中"}
MAX_TITLE = 100  # Windows cuts a tooltip at 127 characters


# --- messages for a start that cannot be done (no window, so print() reaches nobody) ---------------

def show_error(message: str) -> None:
    """A Windows message box. Used only when the program has no console (started with pythonw)."""
    try:
        ctypes.windll.user32.MessageBoxW(None, message, "Omoikane", 0x10 | 0x10000)  # error icon, foreground
    except Exception:
        pass


# --- the health check ---------------------------------------------------------------------------

def probe(settings, timeout: float = 2.0) -> str | None:
    """None if the app answers on 127.0.0.1 and the database opens; otherwise a short reason."""
    try:
        conn = http.client.HTTPConnection("127.0.0.1", settings.port, timeout=timeout)
        try:
            conn.request("GET", "/static/favicon.svg")
            if conn.getresponse().status != 200:
                return "画面が正しく応答しません"
        finally:
            conn.close()
    except OSError:
        return "画面が応答しません"
    try:
        c = db.connect(settings.db_path)
        try:
            c.execute("SELECT 1").fetchone()
        finally:
            c.close()
    except Exception:
        return "データベースを開けません"
    return None


# --- the controller -----------------------------------------------------------------------------

class TrayController:
    """`server` is a uvicorn.Server (needs `.started` and `.should_exit`). `icon` is a pystray-like
    object (`icon`, `title`, `menu`, `notify`, `update_menu`, `run_detached`, `stop`)."""

    def __init__(self, settings, server, icon, *, images: dict | None = None,
                 checker: Callable[[object], str | None] = probe,
                 opener: Callable[[str], object] = webbrowser.open,
                 backup_fn: Callable[[object], Path] | None = None) -> None:
        self.settings = settings
        self.server = server
        self.icon = icon
        self.images = images or {}
        self.checker = checker
        self.opener = opener
        self.backup_fn = backup_fn or backup.create_backup_locked
        self.state = STARTING
        self.reason = ""
        self._stop = threading.Event()
        self._monitor: threading.Thread | None = None
        self._backup_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # state
    def compute(self) -> tuple[str, str]:
        if self.server.should_exit:
            return STOPPING, ""
        if not self.server.started:
            return STARTING, ""
        reason = self.checker(self.settings)
        return (PROBLEM, reason) if reason else (RUNNING, "")

    def status_text(self) -> str:
        return LABEL[self.state] + (f"：{self.reason}" if self.reason else "")

    def tooltip(self) -> str:
        return f"Omoikane：{self.status_text()}"[:MAX_TITLE]

    def refresh(self) -> None:
        """Compute the state and show it (picture and tooltip)."""
        self.state, self.reason = self.compute()
        self._show_state()

    def _show_state(self) -> None:
        self.icon.title = self.tooltip()
        image = self.images.get(PROBLEM if self.state == PROBLEM else "normal")
        if image is not None:
            self.icon.icon = image
        try:
            self.icon.update_menu()
        except Exception:
            pass

    # menu actions
    def open_app(self, *_) -> None:
        self.opener(f"http://localhost:{self.settings.port}")

    def make_backup(self, *_) -> None:
        with self._lock:
            if self._backup_thread is not None and self._backup_thread.is_alive():
                self._tell("バックアップを作成中です。終わるまでお待ちください。")
                return
            self._backup_thread = threading.Thread(target=self._backup_job, name="tray-backup")
            self._backup_thread.start()

    def _backup_job(self) -> None:
        try:
            path = self.backup_fn(self.settings)
        except backup.BackupError as e:
            self._tell(f"バックアップを作れませんでした。{e}")
        except Exception as e:
            self._tell(f"バックアップを作れませんでした（{type(e).__name__}）。")
        else:
            self._tell(f"バックアップを作りました：{path.name}")

    def quit(self, *_) -> None:
        """No question asked. The server stops accepting, lets the requests in progress finish, then
        returns; `shutdown` removes the icon after that."""
        self.server.should_exit = True
        self.state, self.reason = STOPPING, ""
        self._show_state()

    def _tell(self, message: str) -> None:
        try:
            self.icon.notify(message, "Omoikane")
        except Exception:
            pass

    # life of the icon
    def start(self) -> None:
        self.icon.run_detached()
        self._monitor = threading.Thread(target=self._watch, name="tray-monitor", daemon=True)
        self._monitor.start()

    def _watch(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:
                pass
            self._stop.wait(CHECK_EVERY if self.server.started else FIRST_CHECK_EVERY)

    def shutdown(self) -> None:
        """After the server has returned: wait for a backup that is still being made, then remove the icon."""
        self._stop.set()
        t = self._backup_thread
        if t is not None:
            t.join()
        try:
            self.icon.stop()
        except Exception:
            pass


# --- the real icon (Windows) ---------------------------------------------------------------------

def make_images() -> dict:
    """The owl as a small picture with a clear background, and the same with a red mark (a problem)."""
    from PIL import Image, ImageDraw

    owl = Image.open(HERE / "static" / "apple-touch-icon.png").convert("RGBA")
    ImageDraw.floodfill(owl, (0, 0), (255, 255, 255, 0), thresh=24)  # the white around the owl
    normal = owl.resize((64, 64), Image.LANCZOS)
    problem = normal.copy()
    d = ImageDraw.Draw(problem)
    d.ellipse((34, 34, 62, 62), fill=(214, 40, 40, 255), outline=(255, 255, 255, 255), width=3)
    d.rectangle((46, 40, 50, 52), fill=(255, 255, 255, 255))
    d.rectangle((46, 55, 50, 58), fill=(255, 255, 255, 255))
    return {"normal": normal, "problem": problem}


def build_icon(controller_ref: Callable[[], TrayController], images: dict):
    """A pystray icon whose menu calls the controller. A click opens the menu, like a right click."""
    import pystray

    def action(name: str):
        return lambda icon, item: getattr(controller_ref(), name)()

    menu = pystray.Menu(
        pystray.MenuItem("Omoikaneを開く", action("open_app")),
        pystray.MenuItem(lambda item: controller_ref().status_text(), None, enabled=False),
        pystray.MenuItem("バックアップを作る", action("make_backup")),
        pystray.MenuItem("終了", action("quit")),
    )
    icon = pystray.Icon("Omoikane", images["normal"], "Omoikane：起動中", menu)
    if type(icon).__module__ == "pystray._win32":
        # A left click shows the menu as well (SPEC 5.11: "right click, or click"). pystray would
        # only run a default item on a left click, so the click is passed on as a right click.
        import pystray._util.win32 as win32

        original = icon._message_handlers[win32.WM_NOTIFY]

        def on_notify(wparam, lparam):
            return original(wparam, win32.WM_RBUTTONUP if lparam == win32.WM_LBUTTONUP else lparam)

        icon._message_handlers[win32.WM_NOTIFY] = on_notify
    return icon


def start_tray(settings, server) -> TrayController | None:
    """Show the icon. Returns None (and the app goes on without it) if the icon cannot be made."""
    try:
        images = make_images()
        holder: list[TrayController] = []
        icon = build_icon(lambda: holder[0], images)
        controller = TrayController(settings, server, icon, images=images)
        holder.append(controller)
        controller.start()
        return controller
    except Exception as e:
        print(f"常駐アイコンを出せませんでした（{type(e).__name__}）。アプリは、アイコンなしで続けます。",
              file=sys.stderr, flush=True)
        return None
