import pytest
from fastapi.testclient import TestClient

from omoikane import __main__ as entry
from omoikane import config
from omoikane.app import create_app

import authhelp

HOST = "pc-1.tail1234.ts.net"


def run(capsys, *args):
    code = entry.main(["set-host", *args])
    return code, capsys.readouterr().out


@pytest.mark.parametrize("text", [
    HOST, f"https://{HOST}", f"https://{HOST}/", f"{HOST}/", f"  {HOST}  ", HOST.upper(),
    f"HTTPS://{HOST.upper()}//", f"{HOST}.",
])
def test_t7_02_accepted_forms_are_reduced_to_the_bare_name(text):
    assert config.normalize_host(text) == HOST


@pytest.mark.parametrize("text, word", [
    ("", "空"),
    ("http://" + HOST, "https"),
    (f"{HOST}:8765", "ポート"),
    (f"https://{HOST}:443/", "ポート"),
    (f"https://{HOST}/notes", "パス"),
    (f"{HOST}?x=1", "?"),
    (f"user@{HOST}", "@"),
    (f"*.tail1234.ts.net", "ワイルドカード"),
    ("*", "ワイルドカード"),
    ("100.101.102.103", "IPアドレス"),
    ("100.101.102.103:8765", "IPアドレス"),
    ("[fd7a:115c:a1e0::1]", "IPアドレス"),
    ("fd7a:115c:a1e0::1", "IPアドレス"),
    ("localhost", "localhost"),
    ("example.com", "ts.net"),
    (f"{HOST}.evil.com", "ts.net"),
    ("tail1234.ts.net", "ts.net"),
    (".ts.net", "英数字"),
    ("pc..tail1234.ts.net", "英数字"),
    ("-pc.tail1234.ts.net", "英数字"),
    ("日本語.tail1234.ts.net", "英数字"),
    ("pc name.tail1234.ts.net", "空白"),
])
def test_t7_02_refused_with_a_reason(text, word):
    with pytest.raises(config.HostRejected) as e:
        config.normalize_host(text)
    assert word in str(e.value)


def test_set_show_and_clear(data_dir, capsys):
    code, out = run(capsys)
    assert code == 0 and "設定されていません" in out
    code, out = run(capsys, f"https://{HOST}/")
    assert code == 0 and HOST in out and "扱いました" in out
    assert config.read_config(data_dir / "config.json")["allowed_hosts"] == [HOST]
    code, out = run(capsys)
    assert code == 0 and f"https://{HOST}" in out
    code, out = run(capsys, "--clear")
    assert code == 0 and "解除" in out
    assert config.read_config(data_dir / "config.json")["allowed_hosts"] == []
    assert config.load_settings().allowed_hosts == ()
    assert "設定されていません" in run(capsys)[1]


def test_a_new_host_replaces_the_old_one(data_dir, capsys):
    run(capsys, HOST)
    run(capsys, "other.tail1234.ts.net")
    assert config.load_settings().allowed_hosts == ("other.tail1234.ts.net",)


def test_refusal_changes_nothing_and_keeps_other_settings(data_dir, capsys):
    config.write_config(data_dir / "config.json", {"password_hash": "h", "allowed_hosts": [HOST]})
    before = (data_dir / "config.json").read_bytes()
    code, out = run(capsys, "100.1.2.3")
    assert code == 1 and "設定しませんでした" in out
    assert (data_dir / "config.json").read_bytes() == before
    run(capsys, "other.tail1234.ts.net")
    cfg = config.read_config(data_dir / "config.json")
    assert cfg["password_hash"] == "h"
    run(capsys, "--clear")
    assert config.read_config(data_dir / "config.json")["password_hash"] == "h"


def test_unreadable_config_is_not_overwritten(data_dir, capsys):
    (data_dir / "config.json").write_text("{broken", encoding="utf-8")
    for args in ([], [HOST], ["--clear"]):
        code, out = run(capsys, *args)
        assert code == 1 and "元の設定は変わっていません" in out
    assert (data_dir / "config.json").read_text(encoding="utf-8") == "{broken"


@pytest.mark.parametrize("args", [["--bogus"], ["a", "b"], ["-x"]])
def test_bad_arguments_show_usage(args, capsys):
    assert entry.main(["set-host", *args]) == 2
    assert "set-host" in capsys.readouterr().out


def test_t7_01_the_host_and_https_origin_work_and_lookalikes_do_not(data_dir, capsys):
    run(capsys, f"https://{HOST}/")
    settings = config.load_settings()
    authhelp.ensure_password(settings)
    c = TestClient(create_app(settings), base_url=f"https://{HOST}", raise_server_exceptions=False)
    authhelp.login(c, origin=f"https://{HOST}")
    assert c.get("/", headers={"host": HOST}).status_code == 200
    ok = c.post("/logout", headers={"host": HOST, "origin": f"https://{HOST}"})
    assert ok.status_code != 403
    for bad_host in (f"{HOST}.evil.com", f"x{HOST}", "tail1234.ts.net", "other.tail1234.ts.net"):
        assert c.get("/", headers={"host": bad_host}).status_code == 400
    for bad_origin in (f"https://{HOST}.evil.com", f"http://{HOST}", "https://other.tail1234.ts.net", "null"):
        r = c.post("/logout", headers={"host": HOST, "origin": bad_origin})
        assert r.status_code == 403
