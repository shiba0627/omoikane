"""Data location and settings."""
from __future__ import annotations

import ipaddress
import json
import os
import random
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PORT = 8765


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    port: int = DEFAULT_PORT
    allowed_hosts: tuple[str, ...] = field(default_factory=tuple)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "notes.db"

    @property
    def config_path(self) -> Path:
        return self.data_dir / "config.json"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"


class ConfigUnavailable(Exception):
    """config.json cannot be read or replaced right now (or its content is not usable)."""


# On Windows another process that has the file open can make a read or os.replace fail with
# PermissionError for a moment. Both are retried briefly; after that the caller gets an error.
_RETRIES = 100
_RETRY_SLEEP = 0.02  # the longest wait between tries; each wait is a random part of it


def _retry(fn):
    last: Exception | None = None
    for _ in range(_RETRIES):
        try:
            return fn()
        except PermissionError as e:
            last = e
            time.sleep(random.uniform(0, _RETRY_SLEEP))  # random: two waiters must not keep colliding
    raise ConfigUnavailable(f"{last}") from last


def read_config(path: Path) -> dict:
    """The whole config.json. Missing file: {}. Unreadable or not a JSON object: ConfigUnavailable."""
    def read():
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    text = _retry(read)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ConfigUnavailable("config.json is not valid JSON") from e
    if not isinstance(data, dict):
        raise ConfigUnavailable("config.json is not a JSON object")
    return data


def write_config(path: Path, updates: dict) -> None:
    """Merge `updates` into config.json (other keys are kept) and replace the file atomically.

    On any failure the old file is left as it was and ConfigUnavailable is raised.
    """
    data = read_config(path)  # an unreadable file is never overwritten
    data.update(updates)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="config.", suffix=".tmp", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        _retry(lambda: os.replace(tmp, path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def default_data_dir() -> Path:
    override = os.environ.get("OMOIKANE_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base) / "Omoikane"
    return Path.home() / ".omoikane"


def load_settings() -> Settings:
    data_dir = default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("OMOIKANE_PORT", DEFAULT_PORT))
    hosts: list[str] = []
    cfg = read_config(data_dir / "config.json")
    hosts = [h for h in cfg.get("allowed_hosts", []) if isinstance(h, str)]
    return Settings(data_dir=data_dir, port=port, allowed_hosts=tuple(hosts))


class HostRejected(ValueError):
    """The text given to set-host cannot be used. str(e) says why, in Japanese, for the user."""


_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_SUFFIX = ".ts.net"


def normalize_host(text: str) -> str:
    """Turn what the user typed into the bare Tailscale host name, or raise HostRejected.

    Accepted extras: surrounding spaces, upper case, a leading `https://`, trailing `/`, a trailing `.`.
    Everything else that is not a plain `<pc>.<tailnet>.ts.net` is refused with the reason.
    """
    s = text.strip()
    if not s:
        raise HostRejected("ホスト名が空です。")
    if any(ord(c) < 33 or ord(c) == 127 for c in s):
        raise HostRejected("空白や制御文字は使えません。")
    if "://" in s:
        scheme, _, s = s.partition("://")
        if scheme.lower() != "https":
            raise HostRejected(f"{scheme}:// は使えません。Tailscaleでは https だけを使います。")
    if "@" in s:
        raise HostRejected("ユーザー名の部分（@）は付けられません。ホスト名だけを入力してください。")
    if "?" in s or "#" in s:
        raise HostRejected("? や # 以降は付けられません。ホスト名だけを入力してください。")
    host, slash, rest = s.partition("/")
    if slash and rest.strip("/"):
        raise HostRejected("パス（/ のあとの部分）は付けられません。ホスト名だけを入力してください。")
    if "*" in host:
        raise HostRejected("ワイルドカード（*）は使えません。このPCのホスト名を1つだけ入力してください。")
    if host.startswith("["):
        raise HostRejected("IPアドレスは使えません。TailscaleのHTTPSは、IPアドレスではなくホスト名で使います。")
    name, colon, port = host.partition(":")
    for candidate in (host, name):  # a bare IPv6 address has colons too
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        raise HostRejected("IPアドレスは使えません。TailscaleのHTTPSは、IPアドレスではなくホスト名で使います。")
    if colon:
        raise HostRejected(
            f"ポート番号（:{port}）は付けられません。tailscale serve は https の標準のポート（443）で公開するため、"
            "ホスト名だけを入力してください。")
    name = name.lower().rstrip(".")
    if not name:
        raise HostRejected("ホスト名が空です。")
    if name == "localhost":
        raise HostRejected("localhost は最初から使えるため、設定は要りません。")
    labels = name.split(".")
    if len(name) > 253 or not all(_LABEL.match(x) for x in labels):
        raise HostRejected("ホスト名に使えるのは、英数字とハイフン（-）をつないだ名前だけです（日本語や記号は使えません）。")
    if not name.endswith(_SUFFIX) or len(labels) < 4:
        raise HostRejected(f"Tailscaleのホスト名は（PC名）.（tailnet名）{_SUFFIX} の形です。"
                           "`tailscale serve status` に出る https:// のあとの部分を入力してください。")
    return name


def set_allowed_host(settings: Settings, host: str | None) -> None:
    """Make `host` the only allowed Tailscale host name; None removes it. Other keys are kept."""
    write_config(settings.config_path, {"allowed_hosts": [] if host is None else [host]})
