"""Entry point: uv run omoikane [set-password | backup | restore <file> | set-host [<host> | --clear]]"""
from __future__ import annotations

import getpass
import os
import socket
import sys
from pathlib import Path

import uvicorn

from . import auth, backup, config, db, tray
from .app import create_app
from .config import load_settings


def set_password_command() -> int:
    settings = load_settings()
    print(f"データの場所: {settings.data_dir}", flush=True)
    first = getpass.getpass("新しいパスワード（12文字以上）: ")
    second = getpass.getpass("もう一度入力してください: ")
    if first != second:
        print("2回の入力が一致しません。パスワードは変えていません。")
        return 1
    try:
        with backup.work_lock(settings):
            backup.recover(settings)
            auth.set_password(settings, first)
    except backup.WorkBusy as e:
        print(f"パスワードは変えていません。{e}")
        return 1
    except db.DatabaseTooNew as e:
        print(f"パスワードは変えていません。{db.too_new_message(e.found, e.supported)}")
        return 1
    except auth.PasswordRejected as e:
        print(f"パスワードは変えていません。{e}")
        return 1
    except config.ConfigUnavailable:
        print("設定ファイルを書き換えられませんでした。元の設定は変わっていません。"
              "他のプログラムが使っていないか確かめて、もう一度お試しください。")
        return 1
    print("パスワードを設定しました。起動中のアプリがあっても、古いパスワードとログイン中のすべての端末が無効になりました。")
    return 0


def backup_command() -> int:
    settings = load_settings()
    print(f"データの場所: {settings.data_dir}", flush=True)
    try:
        path = backup.create_backup_locked(settings)
    except backup.BackupError as e:
        print(f"バックアップを作れませんでした。{e}")
        return 1
    except Exception as e:
        print(f"バックアップを作れませんでした（{e}）。")
        return 1
    print(f"バックアップを作りました: {path}（{backup.human_size(path.stat().st_size)}）")
    return 0


def _ask(source: dict, current: dict | None) -> bool:
    print(f"\n復元するバックアップ: {source['pages']}ページ（最後の更新 {source['latest']}）")
    if current is not None:
        n = "不明" if current["pages"] is None else f"{current['pages']}ページ"
        print(f"いまのデータ:         {n}（最後の更新 {current['latest']}）")
    print("いまのデータは、復元の前にbackupsフォルダーへ残します。パスワードは変わりません。"
          "復元すると、すべての端末のログインが切れます。")
    try:
        return input("復元しますか？ [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def restore_command(file: str) -> int:
    settings = load_settings()
    print(f"データの場所: {settings.data_dir}", flush=True)
    try:
        result = backup.restore(settings, Path(file), confirm=_ask)
    except backup.BackupError as e:
        print(f"復元しませんでした。{e}")
        return 1
    except Exception as e:
        print(f"復元しませんでした（{e}）。")
        return 1
    if result is None:
        print("復元をやめました。何も変えていません。")
        return 1
    print(f"復元しました（{result.pages}ページ）。次のコマンドで起動してください。\n  uv run omoikane")
    if result.saved:
        print(f"元のデータは残してあります: {result.saved}")
    return 0


def set_host_command(arg: str | None) -> int:
    """No argument: show. `--clear`: remove. Otherwise: allow that Tailscale host name (only that one)."""
    try:
        settings = load_settings()
    except config.ConfigUnavailable:
        print("設定ファイルを読めませんでした。元の設定は変わっていません。"
              "他のプログラムが使っていないか確かめて、もう一度お試しください。")
        return 1
    print(f"データの場所: {settings.data_dir}", flush=True)
    try:
        if arg is None:
            hosts = settings.allowed_hosts
            if hosts:
                print("許可しているTailscaleのホスト名: " + ", ".join(hosts))
                print(f"  使えるアドレス: https://{hosts[0]}")
            else:
                print("Tailscaleのホスト名は設定されていません（このPCの中だけで使えます）。")
            return 0
        if arg == "--clear":
            with backup.work_lock(settings):
                config.set_allowed_host(settings, None)
            print("Tailscaleのホスト名の設定を解除しました。起動中のアプリは、止めて起動し直すと反映されます。")
            return 0
        try:
            host = config.normalize_host(arg)
        except config.HostRejected as e:
            print(f"設定しませんでした。{e}")
            return 1
        with backup.work_lock(settings):
            config.set_allowed_host(settings, host)
    except backup.WorkBusy as e:
        print(f"設定は変えていません。{e}")
        return 1
    except config.ConfigUnavailable:
        print("設定ファイルを読み書きできませんでした。元の設定は変わっていません。"
              "他のプログラムが使っていないか確かめて、もう一度お試しください。")
        return 1
    if host != arg.strip():
        print(f"入力を「{host}」として扱いました。")
    print(f"許可するホスト名を {host} にしました。https://{host} で使えます。\n"
          "起動中のアプリは、止めて起動し直すと反映されます。")
    return 0


def _port_free(port: int) -> bool:
    """Whether 127.0.0.1:port can be bound right now (checked before the icon is shown)."""
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def serve(show_tray: bool = True) -> int:
    """Start the app. With a console the messages are printed; started without one (pythonw,
    a shortcut) nobody would see them, so they also go to a message box (SPEC 5.11)."""
    windowless = sys.stdout is None
    if windowless:  # pythonw has no stdout/stderr; print() would fail
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

    def fail(message: str) -> int:
        print(message, flush=True)
        if windowless:
            tray.show_error(message)
        return 1

    settings = load_settings()
    print(f"データの場所: {settings.data_dir}", flush=True)
    password_help = ("パスワードが設定されていないため、起動しません。次のコマンドで設定してください。\n"
                     f"  {auth.HELP_SET_PASSWORD}")
    try:
        auth.require_password(settings)
    except auth.PasswordNotSet:
        return fail(password_help)
    try:
        # lock, then recover(), then init_db(): nothing opens the database before a cut-short
        # restore has been finished or undone
        instance = backup.acquire_instance(settings)
    except backup.BackupError as e:
        return fail(str(e))  # also "already running": no second icon is ever made
    controller = None
    try:
        try:
            backup.recover(settings)
            db.init_db(settings.db_path, settings.backups_dir)
        except db.DatabaseTooNew as e:
            return fail(db.too_new_message(e.found, e.supported))
        except backup.BackupError as e:
            return fail(str(e))
        except Exception as e:
            return fail(f"起動の準備に失敗しました（{e}）。データは変更していません。")
        finally:
            instance.release_work()
        backup.sweep_tmp(settings)
        try:
            app = create_app(settings)
        except auth.PasswordNotSet:
            return fail(password_help)
        if not _port_free(settings.port):
            return fail(f"ポート{settings.port}がすでに使われているため、起動できません。"
                        "Omoikaneがほかで動いていないか確かめてください。")
        print(f"http://localhost:{settings.port} で起動します（Ctrl+C で停止）", flush=True)
        # Bind to loopback only; there is intentionally no option to change it.
        extra = {"log_config": None} if windowless else {}
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=settings.port, access_log=False, **extra))
        if show_tray:
            controller = tray.start_tray(settings, server)
        try:
            server.run()
        except KeyboardInterrupt:
            pass
        except SystemExit:
            if not server.started:  # uvicorn gives up this way when it cannot listen
                return fail(f"ポート{settings.port}で待ち受けを始められませんでした。"
                            "Omoikaneがほかで動いていないか確かめてください。")
        return 0
    finally:
        if controller is not None:
            controller.shutdown()  # waits for a backup in progress, then removes the icon
        instance.release()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        return serve()
    if args == ["--no-tray"]:  # no icon: for the automatic tests and for development
        return serve(show_tray=False)
    if args == ["set-password"]:
        return set_password_command()
    if args == ["backup"]:
        return backup_command()
    if len(args) == 2 and args[0] == "restore" and not args[1].startswith("-"):
        return restore_command(args[1])
    if args[:1] == ["set-host"] and len(args) <= 2 and (len(args) == 1 or args[1] == "--clear" or not args[1].startswith("-")):
        return set_host_command(args[1] if len(args) == 2 else None)
    print("使い方: uv run omoikane  /  set-password  /  backup  /  restore <バックアップのファイル>  /  "
          "set-host [<ホスト名> | --clear]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
