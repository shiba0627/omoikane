"""Stage 6: the ZIP export (T6-06 .. T6-09, T6-15, T6-18) and the /data screen (T6-16)."""
import io
import json
import os
import re
import subprocess
import sys
import zipfile

import pytest

import backuphelp as bh
from omoikane import backup, db, importer, pages

OK_ORIGIN = {"Origin": "http://localhost:8765"}


@pytest.fixture
def s(tmp_path):
    settings = bh.settings_in(tmp_path / "e")
    db.init_db(settings.db_path)
    return settings


def add(settings, title, body="本文\n", fmt="markdown", **kw):
    conn = db.connect(settings.db_path)
    try:
        return pages.create(conn, title=title, body=body, format=fmt, author=kw.pop("author", None),
                            type_=kw.pop("type_", "未分類"), **kw)
    finally:
        conn.close()


def export(settings) -> zipfile.ZipFile:
    f, size, name = backup.export_zip(settings)
    try:
        data = f.read()
    finally:
        f.close()
    assert len(data) == size and name.startswith("omoikane-export-") and name.endswith(".zip")
    return zipfile.ZipFile(io.BytesIO(data))


# --- T6-18 ---------------------------------------------------------------------------------------

def test_t6_18_structure_trash_and_manifest(s):
    md = add(s, "メモ", "# 見出し\n本文", author="Muse", type_="自炊", created_at="2026-12-19")
    ht = add(s, "ページ", "<html><body>x</body></html>", fmt="html")
    gone = add(s, "消したもの")
    conn = db.connect(s.db_path)
    pages.set_trashed(conn, gone, 1, True)
    conn.close()
    z = export(s)
    names = z.namelist()
    assert sorted(names) == ["html/ページ.html", "manifest.json", "markdown/メモ.md"]
    m = json.loads(z.read("manifest.json"))
    assert m["page_count"] == 2 and {p["id"] for p in m["pages"]} == {md, ht}
    entry = next(p for p in m["pages"] if p["id"] == md)
    assert entry == {"id": md, "path": "markdown/メモ.md", "title": "メモ", "format": "markdown",
                     "author": "Muse", "types": ["自炊"], "version": 1, "created_at": "2026-12-19",
                     "updated_at": entry["updated_at"], "imported_at": None}
    assert "body" not in entry and "search_text" not in entry


# --- T6-06 / T6-07 / T6-09 -----------------------------------------------------------------------

TITLES = ['x: y', 'He said "hi"', '#tag', '2026-01-01', 'null', '- dash', '日本語のタイトル', "it's", 'a: "b" # c',
          '---', '[list]', '*star*', '{brace}', 'yes', '123']
BODIES = ["本文\n", "\n先頭が空行\n", "---\n罫線で始まる\n---\n", "末尾の改行なし", "# 見出し\n\n- a\n- b\n", ""]


@pytest.mark.parametrize("title", TITLES)
@pytest.mark.parametrize("body", BODIES)
def test_t6_06_an_exported_md_comes_back_the_same(s, title, body):
    pid = add(s, title, body, author="Q & A <Muse>", type_="リサーチ", created_at="2026-12-19T01:02:03+00:00")
    z = export(s)
    (name,) = [n for n in z.namelist() if n.startswith("markdown/")]
    text = importer.decode_bytes(z.read(name))
    d = importer.parse_markdown(text, filename=name.split("/")[-1])
    row = pages.get(db.connect(s.db_path), pid)
    assert (d["title"], d["author"], d["types"], d["created_at"], d["body"]) == (
        row["title"], row["author"], [row["type"]], row["created_at"], row["body"])
    assert d["notes"] == []  # nothing is reported as lost


def test_t6_07_an_exported_html_comes_back_the_same(s):
    body = "<!doctype html>\n<html><head><title>T</title><script>var a = '<b>';</script></head>\n<body>日本語\r\n</body></html>\n"
    pid = add(s, "T", body, fmt="html")
    z = export(s)
    raw = z.read("html/T.html")
    assert raw == pages.get(db.connect(s.db_path), pid)["body"].encode("utf-8")
    d = importer.parse_html(importer.decode_bytes(raw))
    assert d["body"] == pages.get(db.connect(s.db_path), pid)["body"]


# --- T6-08 ---------------------------------------------------------------------------------------

RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def assert_windows_safe(names):
    seen = set()
    for n in names:
        folder, _, base = n.partition("/")
        assert base and "/" not in base
        stem = base.rsplit(".", 1)[0]
        assert not re.search(r'[\\/:*?"<>|\x00-\x1f]', base), n
        assert not stem.endswith((" ", ".")) and not base.endswith((" ", ".")), n
        assert base.split(".")[0].strip().lower() not in RESERVED, n
        assert len(stem) <= 80, n
        assert n.casefold() not in seen, f"duplicate: {n}"
        seen.add(n.casefold())


def test_t6_08_awkward_titles_give_names_windows_can_extract(s):
    titles = ["a/b:c?", "CON", "con", "con.txt", "NUL", "COM1", "LPT9", "end.", "end..", "end ", " lead", "x" * 200,
              "x" * 200, "同じ", "同じ", "Same", "same", "", '"quoted"', "a|b<c>d", "\t tab", "AUX."]
    for t in titles:
        add(s, t)
    z = export(s)
    names = [n for n in z.namelist() if n != "manifest.json"]
    assert len(names) == len(titles)
    assert_windows_safe(names)
    m = json.loads(z.read("manifest.json"))
    assert len({p["path"].casefold() for p in m["pages"]}) == len(titles)


def test_t6_08_a_name_made_with_the_id_cannot_collide_with_another_title(s):
    # two pages "a" and a page "a-2": the second "a" must not be given the name "a-2" twice
    ids = [add(s, "a"), add(s, "a"), add(s, "a-2")]
    names = [n for n in export(s).namelist() if n != "manifest.json"]
    assert len(set(n.casefold() for n in names)) == 3
    assert_windows_safe(names)
    ids2 = [add(s, "a-2"), add(s, "a-2-3"), add(s, "A"), add(s, f"a-{ids[1]}")]  # more traps, any order
    names = [n for n in export(s).namelist() if n != "manifest.json"]
    assert len(names) == 7 and len(set(n.casefold() for n in names)) == 7
    assert_windows_safe(names)


def test_t6_08_many_equal_titles(s):
    for _ in range(30):
        add(s, "同じ題名")
    names = [n for n in export(s).namelist() if n != "manifest.json"]
    assert len(names) == 30
    assert_windows_safe(names)


# --- T6-15: no temporary file stays --------------------------------------------------------------

def tmp_files(settings):
    d = settings.data_dir / backup.TMP_DIR
    return [p.name for p in d.iterdir()] if d.exists() else []


def test_t6_15_success(s):
    add(s, "a")
    f, size, _ = backup.export_zip(s)
    assert len(tmp_files(s)) == 1  # the file exists while it is being sent
    for _ in backup.iter_file(f):
        pass
    assert f.closed and tmp_files(s) == []


def test_t6_15_failure_while_building(s, monkeypatch):
    add(s, "a")
    add(s, "b")
    calls = []

    def boom(row):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return b"x"
    monkeypatch.setattr(backup, "_page_bytes", boom)
    with pytest.raises(OSError):
        backup.export_zip(s)
    assert tmp_files(s) == []


def test_t6_15_the_client_goes_away(s):
    add(s, "a", "x" * 300000)
    f, size, _ = backup.export_zip(s)
    gen = backup.iter_file(f)
    next(gen)
    gen.close()  # what the server does when the connection is cut
    assert f.closed and tmp_files(s) == []
    f2, _, _ = backup.export_zip(s)
    f2.close()  # the background task's close, when the generator never started
    assert tmp_files(s) == []


def test_t6_15_the_process_is_killed_while_building(s):
    for i in range(5):
        add(s, f"p{i}", "x" * 1000)
    code = (
        "import os, sys\nfrom pathlib import Path\nfrom omoikane import backup\nfrom omoikane.config import Settings\n"
        "settings = Settings(data_dir=Path(sys.argv[1]))\n"
        "n = []\n"
        "real = backup._page_bytes\n"
        "def hook(row):\n"
        "    n.append(1)\n"
        "    if len(n) == 3:\n"
        "        assert len(list((settings.data_dir / 'tmp').iterdir())) <= 1\n"
        "        os._exit(7)\n"
        "    return real(row)\n"
        "backup._page_bytes = hook\n"
        "backup.export_zip(settings)\n")
    done = subprocess.run([sys.executable, "-c", code, str(s.data_dir)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 7, done.stderr
    assert tmp_files(s) == []  # the OS removed the delete-on-close file when the process died


def test_t6_15_the_start_up_sweep_removes_what_a_power_cut_left(s):
    d = s.data_dir / backup.TMP_DIR
    d.mkdir()
    (d / "left.tmp").write_bytes(b"x")
    (d / "sub").mkdir()
    (d / "sub" / "x").write_bytes(b"x")
    backup.sweep_tmp(s)
    assert tmp_files(s) == []


# --- T6-16: the screen ---------------------------------------------------------------------------

def test_t6_16_the_screen_shows_the_place_the_list_and_the_notes(client):
    bh.fill(client.settings, 2, "z")  # (adds a few pages)
    r = client.get("/data")
    assert r.status_code == 200
    html = r.text
    assert str(client.settings.backups_dir) in html
    assert "まだバックアップはありません" in html
    for words in ("ログイン状態とパスワードは含まれません", "復元しても、パスワードは今のままです", "ゴミ箱にあるページは含まれません",
                  "アプリを止めてから", "restore"):
        assert words in html
    r = client.post("/data/backup", headers=OK_ORIGIN, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"])
    name = re.search(r"notes-\d{8}-\d{6}\.db", page.text).group(0)
    assert "バックアップを作りました" in page.text
    assert (client.settings.backups_dir / name).exists()
    row = re.search(r"<tr><td>(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)</td><td>手動</td><td>" + name + r"</td><td>([\d.]+ (?:KB|MB|B))</td></tr>",
                    page.text)
    assert row, page.text
    assert row.group(2).split()[0] and f"{(client.settings.backups_dir / name).stat().st_size / 1024:.1f} KB" == row.group(2)


def test_t6_16_only_backup_files_are_listed_newest_first(client):
    d = client.settings.backups_dir
    d.mkdir(parents=True, exist_ok=True)
    for n in ("notes-20260101-000000.db", "notes-20261231-235959.db", "before-restore-20260601-120000.db",
              "before-migrate-v1-to-v2-20260301-000000.db", "notes-20260101-000000.db-wal", "x.tmp",
              "notes-bad.db", "secret.txt", "notes-20260202-000000.db.ab12.tmp"):
        (d / n).write_bytes(b"x" * 2048)
    page = client.get("/data").text
    found = re.findall(r"<td>(\d{4}-\d\d-\d\d) [\d:]+</td><td>([^<]+)</td><td>([^<]+)</td>", page)
    assert [f[2] for f in found] == ["notes-20261231-235959.db", "before-restore-20260601-120000.db",
                                     "before-migrate-v1-to-v2-20260301-000000.db", "notes-20260101-000000.db"]
    assert [f[1] for f in found] == ["手動", "復元の前", "DBの更新の前", "手動"]
    assert "2.0 KB" in page and "secret" not in page and "-wal" not in page


def test_t6_16_a_made_parameter_cannot_put_text_on_the_screen(client):
    page = client.get("/data?made=<script>alert(1)</script>").text
    assert "alert(1)" not in page and "バックアップを作りました" not in page


def test_t6_16_a_failed_backup_says_so_and_changes_nothing(client, monkeypatch):
    monkeypatch.setattr(backup, "create_backup", lambda settings: (_ for _ in ()).throw(OSError("disk full")))
    r = client.post("/data/backup", headers=OK_ORIGIN)
    assert r.status_code == 500 and "バックアップを作れませんでした" in r.text


def test_the_export_response_and_its_started_signal(client):
    bh.fill(client.settings, 3, "q")
    token = "abcdef0123456789"
    assert client.get("/data/export-state", params={"token": token}).text == "waiting"
    r = client.post("/data/export", data={"dl_token": token}, headers=OK_ORIGIN)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert re.fullmatch(r'attachment; filename="omoikane-export-\d{8}-\d{6}\.zip"', r.headers["content-disposition"])
    assert int(r.headers["content-length"]) == len(r.content)
    assert "set-cookie" not in r.headers
    assert zipfile.ZipFile(io.BytesIO(r.content)).testzip() is None
    assert client.get("/data/export-state", params={"token": token}).text == "started"
    assert client.get("/data/export-state", params={"token": "zzzzzzzz"}).text == "waiting"
    r = client.post("/data/export", data={"dl_token": "bad token!"}, headers=OK_ORIGIN)  # not stored, still works
    assert r.status_code == 200
    assert tmp_files(client.settings) == []


def test_a_failed_export_shows_the_screen_with_a_message(client, monkeypatch):
    bh.fill(client.settings, 2, "q")
    monkeypatch.setattr(backup, "_page_bytes", lambda row: (_ for _ in ()).throw(OSError("x")))
    r = client.post("/data/export", data={"dl_token": "abcdef0123456789"}, headers=OK_ORIGIN)
    assert r.status_code == 500 and "書き出せませんでした" in r.text and "text/html" in r.headers["content-type"]
    assert tmp_files(client.settings) == []


def test_the_data_page_is_a_place_to_go_back_to_after_login(client):
    assert "data" in client.app.state.next_segments
