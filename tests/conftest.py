import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from omoikane.app import create_app
from omoikane.config import Settings

import authhelp


def _assert_temp(path: Path) -> None:
    tmp = Path(tempfile.gettempdir()).resolve()
    if tmp not in path.resolve().parents:
        pytest.exit(f"テスト用データ場所が一時フォルダーではありません: {path}", returncode=2)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    _assert_temp(tmp_path)
    monkeypatch.setenv("OMOIKANE_DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def make_client(data_dir):
    def _make(login=True, **kw):
        settings = Settings(data_dir=data_dir, **kw)
        authhelp.ensure_password(settings)
        app = create_app(settings)
        c = TestClient(app, base_url=f"http://localhost:{settings.port}", raise_server_exceptions=False)
        c.settings = settings
        if login:
            authhelp.login(c)
        return c
    return _make


@pytest.fixture
def client(make_client):
    return make_client()
