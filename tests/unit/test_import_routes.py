"""Stage 3-1 routes: T3-01 .. T3-08 and the 'do not lose input' rules."""
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from omoikane import db, importer
from pagehelp import WITH_TYPE

FIX = Path(__file__).parent.parent / "fixtures"
ORIGIN = {"origin": "http://localhost:8765"}


def upload(client, files=None, paste=None, headers=ORIGIN):
    parts = []
    if paste is not None:
        parts.append(("paste", (None, paste.encode("utf-8"))))
    for name, data in files or []:
        parts.append(("files", (name, data if isinstance(data, bytes) else data.encode("utf-8"))))
    if not parts:
        parts.append(("paste", (None, b"")))
    return client.post("/import", files=parts, headers=headers, follow_redirects=False)


def draft_id(r):
    assert r.status_code == 303, r.text
    return r.headers["location"].rsplit("/", 1)[1]


SEED_IDS = {"リサーチ": 1, "Q&A": 2, "自炊": 3, "学習": 4}  # the kinds a new database starts with


def save(client, did, **data):
    """`type="自炊"` stands for the ticked kind (the form sends `type_id`s since 8-3)."""
    data.setdefault("mode", "new")
    if "type" in data:
        name = data.pop("type")
        if name in SEED_IDS:
            data["type_id"] = [SEED_IDS[name]]
    return client.post(f"/import/{did}", data=data, headers=ORIGIN, follow_redirects=False)


def rows(data_dir, where="1=1"):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    try:
        return c.execute(f"{WITH_TYPE} where {where} order by id").fetchall()
    finally:
        c.close()


def drafts(data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    try:
        return c.execute("select count(*) from import_drafts").fetchone()[0]
    finally:
        c.close()


def import_md(client, text, **form):
    did = draft_id(upload(client, paste=text))
    r = save(client, did, **form)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


# --- T3-01 --------------------------------------------------------------

def test_t3_01_paste_and_file_give_the_same_result(client, data_dir):
    raw = (FIX / "basic.md").read_bytes()
    a = import_md(client, raw.decode("utf-8"), title="鶏むね肉の作り置き3種", type="自炊", author="Muse")
    did = draft_id(upload(client, files=[("basic.md", raw)]))
    page = client.get(f"/import/{did}")
    assert "鶏むね肉の作り置き3種" in page.text and 'value="Muse"' in page.text
    assert "title:" not in page.text.split("本文のプレビュー")[1]
    b = int(save(client, did, mode="new", title="鶏むね肉の作り置き3種 2", type="自炊", author="Muse").headers["location"].rsplit("/", 1)[1])
    ra, rb = rows(data_dir, f"id={a}")[0], rows(data_dir, f"id={b}")[0]
    for col in ("body", "author", "type", "created_at", "format", "search_text"):
        if col != "search_text":
            assert ra[col] == rb[col], col
    assert ra["created_at"] == "2026-12-19" and ra["imported_at"] and ra["format"] == "markdown"
    assert ra["body"].startswith("\n# 鶏むね肉") and "---" not in ra["body"].split("\n")[0]
    assert drafts(data_dir) == 0


def test_saved_body_is_exactly_the_input(client, data_dir):
    text = "\n\n  先頭空白\r\n行末   \r\n\r\n```\r\n---\r\n```\r\n\r\n"
    pid = import_md(client, text, title="x")
    assert rows(data_dir, f"id={pid}")[0]["body"] == text.replace("\r\n", "\n")


def test_confirm_screen_does_not_change_the_body(client, data_dir):
    text = "\n\n先頭の空行\n末尾の空行\n\n"
    did = draft_id(upload(client, paste=text))
    for _ in range(3):
        client.get(f"/import/{did}")
    pid = int(save(client, did).headers["location"].rsplit("/", 1)[1])
    assert rows(data_dir, f"id={pid}")[0]["body"] == text


def test_confirm_screen_edits_apply(client, data_dir):
    pid = import_md(client, "---\ntitle: 元\ntype: 自炊\n---\n本文", title=" 直した題 ", type="学習", author="A")
    r = rows(data_dir, f"id={pid}")[0]
    assert (r["title"], r["type"], r["author"]) == ("直した題", "学習", "A")


def test_notes_are_shown(client):
    did = draft_id(upload(client, paste="---\ntitle: t\ntype: 謎\nfoo: 1\n---\n本文"))
    html = client.get(f"/import/{did}").text
    assert "謎" in html and "foo" in html and "失われます" in html


def test_broken_front_matter_message(client):
    did = draft_id(upload(client, paste="---\ntitle: 視線入力: 比較\n---\n\n本文\n"))
    html = client.get(f"/import/{did}").text
    assert "壊れている" in html and 'value="無題"' in html


# --- T3-04, T3-05, T3-06 -----------------------------------------------------

def test_t3_04_bom_ok_sjis_error(client):
    did = draft_id(upload(client, files=[("bom_crlf.md", (FIX / "bom_crlf.md").read_bytes())]))
    assert "BOM付き" in client.get(f"/import/{did}").text
    r = upload(client, files=[("sjis.md", (FIX / "sjis.md").read_bytes())])
    assert r.status_code == 400 and "sjis.md" in r.text and "UTF-8" in r.text


def test_t3_05_sizes_and_extensions(client, data_dir):
    limit = importer.MAX_FILE_BYTES
    ok = upload(client, files=[("ok.md", b"a" * limit)])
    assert ok.status_code == 303
    big = upload(client, files=[("big.md", b"a" * (limit + 1))])
    assert big.status_code == 400 and "5MBを超えています" in big.text
    bad = upload(client, files=[("x.pdf", b"x")])
    assert bad.status_code == 400 and "拡張子" in bad.text
    assert len(rows(data_dir)) == 0


def test_too_many_files(client):
    files = [(f"f{i}.md", f"# n{i}") for i in range(importer.MAX_FILES + 2)]
    r = upload(client, files=files)
    did = draft_id(r)
    html = client.get(f"/import/{did}").text
    assert "f20.md" in html and "f21.md" in html and "20ファイルまで" in html and "1 / 20" in html


def test_oversized_request_is_refused_early(client):
    r = client.post("/import", content=b"x", headers={**ORIGIN, "content-type": "multipart/form-data; boundary=b",
                                                      "content-length": str(10**9)})
    assert r.status_code == 413


def test_empty_submissions(client):
    assert "貼り付けるか" in upload(client, paste="  \n").text
    r = client.post("/import", files=[("files", ("", b"", "application/octet-stream"))], headers=ORIGIN)
    assert r.status_code == 400 and "貼り付けるか" in r.text


def test_t3_06_one_bad_file_does_not_stop_others(client, data_dir):
    r = upload(client, files=[("a.md", "# A\n本文"), ("bad.md", b"\xff\xfe\x00bad"), ("c.md", "# C\n本文")])
    first = draft_id(r)
    page1 = client.get(f"/import/{first}")
    assert "1 / 2" in page1.text and "bad.md" in page1.text and "UTF-8" in page1.text
    r2 = save(client, first)
    assert r2.status_code == 303 and r2.headers["location"].startswith("/import/")
    page2 = client.get(r2.headers["location"])
    assert "2 / 2" in page2.text and "bad.md" in page2.text
    r3 = save(client, r2.headers["location"].rsplit("/", 1)[1])
    assert r3.headers["location"].startswith("/pages/")
    assert [r["title"] for r in rows(data_dir)] == ["A", "C"]


def test_cancel_goes_to_next(client, data_dir):
    first = draft_id(upload(client, files=[("a.md", "# A"), ("b.md", "# B")]))
    r = client.post(f"/import/{first}/cancel", headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/import/")
    last = r.headers["location"].rsplit("/", 1)[1]
    r = client.post(f"/import/{last}/cancel", headers=ORIGIN, follow_redirects=False)
    assert r.headers["location"] == "/" and drafts(data_dir) == 0 and rows(data_dir) == []


def test_paste_and_files_together_is_an_error(client, data_dir):
    r = upload(client, paste="# 貼り付け", files=[("a.md", "# A")])
    assert r.status_code == 400 and "どちらか一方" in r.text and "# 貼り付け" in r.text
    assert drafts(data_dir) == 0


# --- HTML is accepted from 3-2 -------------------------------------------------

@pytest.mark.parametrize("name", ["a.html", "a.HTM"])
def test_html_files_become_html_drafts(client, data_dir, name):
    did = draft_id(upload(client, files=[(name, "<!doctype html><title>題</title><p>x</p>")]))
    save(client, did)
    (row,) = rows(data_dir)
    assert row["format"] == "html" and row["title"] == "題" and row["body"].startswith("<!doctype html>")


@pytest.mark.parametrize("text", ["<!DOCTYPE html>\n<html><body>x</body></html>", "  <html lang='ja'>x"])
def test_html_paste_becomes_html_draft(client, data_dir, text):
    did = draft_id(upload(client, paste=text))
    assert 'src="/import/%s/raw"' % did in client.get(f"/import/{did}").text
    save(client, did)
    assert [r["format"] for r in rows(data_dir)] == ["html"]


def test_html_among_markdown_files_both_are_imported(client, data_dir):
    did = draft_id(upload(client, files=[("a.md", "# A"), ("b.html", "<html><title>B</title>")]))
    nxt = save(client, did).headers["location"]
    save(client, nxt.rsplit("/", 1)[1])
    assert sorted((r["title"], r["format"]) for r in rows(data_dir)) == [("A", "markdown"), ("B", "html")]


def test_input_page_keeps_pasted_text_on_error(client):
    text = "\n\n先頭に空行のある貼り付け\n" + "<html"  # starts as Markdown, not HTML
    r = upload(client, paste="<!doctype html>\n\n本文 & <b>x</b>\n", files=[("a.md", "# A")])
    assert r.status_code == 400
    m = re.search(r'<textarea name="paste"[^>]*>\n(.*?)</textarea>', r.text, re.S)
    assert m and m.group(1).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").startswith("<!doctype html>")
    ok = upload(client, paste=text)
    assert ok.status_code == 303


# --- T3-07 same title -----------------------------------------------------------

def make_existing(client, title="同じ題", body="既存の本文", **kw):
    data = {"title": title, "type": "自炊", "author": "元の人", "body": body}
    data.update(kw)
    r = client.post("/pages/new", data=data, headers=ORIGIN, follow_redirects=False)
    return int(r.headers["location"].rsplit("/", 1)[1])


def dup_form(html):
    return (int(re.search(r'name="existing_id" value="(\d+)"', html).group(1)),
            int(re.search(r'name="existing_version" value="(\d+)"', html).group(1)))


def test_t3_07_default_is_new(client, data_dir):
    make_existing(client)
    did = draft_id(upload(client, paste="# 同じ題\n新しい本文"))
    html = client.get(f"/import/{did}").text
    assert "同じタイトルのページがあります" in html
    assert re.search(r'value="new" checked', html) and 'value="append"' in html and 'value="replace"' in html
    assert 'value="replace" checked' not in html


def test_t3_07_new(client, data_dir):
    make_existing(client)
    did = draft_id(upload(client, paste="# 同じ題\n新しい本文"))
    eid, ever = dup_form(client.get(f"/import/{did}").text)
    assert save(client, did, mode="new", title="同じ題", existing_id=eid, existing_version=ever).status_code == 303
    assert len(rows(data_dir)) == 2 and rows(data_dir)[0]["body"] == "既存の本文"


def test_t3_07_append(client, data_dir):
    pid = make_existing(client, body="既存の本文\n")
    did = draft_id(upload(client, paste="---\ntitle: 同じ題\nauthor: 別の人\ntype: 学習\n---\n追記する本文\n"))
    html = client.get(f"/import/{did}").text
    eid, ever = dup_form(html)
    r = save(client, did, mode="append", title="同じ題", author="別の人", type="学習", existing_id=eid, existing_version=ever)
    assert r.headers["location"] == f"/pages/{pid}"
    row = rows(data_dir)[0]
    assert len(rows(data_dir)) == 1
    assert row["body"] == "既存の本文\n\n追記する本文\n"  # exactly one blank line between
    assert (row["title"], row["author"], row["type"], row["imported_at"]) == ("同じ題", "元の人", "自炊", None)
    assert row["version"] == ever + 1 and "追記する本文" in row["search_text"]


def test_t3_07_replace(client, data_dir):
    pid = make_existing(client)
    before = rows(data_dir)[0]
    did = draft_id(upload(client, paste="---\ntitle: 同じ題\nauthor: 別の人\ntype: 学習\ncreated: 2020-01-01\n---\n置き換え後"))
    eid, ever = dup_form(client.get(f"/import/{did}").text)
    save(client, did, mode="replace", title="同じ題", author="別の人", type="学習", existing_id=eid, existing_version=ever)
    row = rows(data_dir)[0]
    assert len(rows(data_dir)) == 1 and row["body"] == "置き換え後"
    assert (row["author"], row["type"], row["format"]) == ("別の人", "学習", "markdown")
    assert row["title"] == "同じ題" and row["created_at"] == before["created_at"] and row["imported_at"]
    assert row["version"] == ever + 1 and "置き換え後" in row["search_text"] and "既存の本文" not in row["search_text"]


def test_t3_07_trashed_pages_are_ignored(client, data_dir):
    pid = make_existing(client)
    client.post(f"/pages/{pid}/trash", data={"version": 1}, headers=ORIGIN)
    did = draft_id(upload(client, paste="# 同じ題\nx"))
    assert "同じタイトルのページがあります" not in client.get(f"/import/{did}").text


def test_title_is_compared_after_trimming(client):
    make_existing(client, title="  同じ題  ")
    did = draft_id(upload(client, paste="---\ntitle: 同じ題\n---\nx"))
    assert "同じタイトルのページがあります" in client.get(f"/import/{did}").text


def test_html_page_offers_no_append(client, data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    with c:
        c.execute("insert into pages (title,format,body,search_text,created_at,updated_at) "
                  "values ('同じ題','html','<p>x</p>','x','2026-01-01','2026-01-01')")
    c.close()
    did = draft_id(upload(client, paste="# 同じ題\nx"))
    html = client.get(f"/import/{did}").text
    assert 'value="append"' not in html and 'value="replace"' in html
    eid, ever = dup_form(html)
    assert save(client, did, mode="append", title="同じ題", existing_id=eid, existing_version=ever).status_code == 400
    assert drafts(data_dir) == 1
    save(client, did, mode="replace", title="同じ題", existing_id=eid, existing_version=ever)
    assert rows(data_dir)[0]["format"] == "markdown"


# --- T3-08 ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["append", "replace"])
@pytest.mark.parametrize("change", ["edit", "trash"])
def test_t3_08_changed_page_gives_409(client, data_dir, mode, change):
    pid = make_existing(client)
    did = draft_id(upload(client, paste="# 同じ題\n取り込む本文"))
    eid, ever = dup_form(client.get(f"/import/{did}").text)
    if change == "edit":
        client.post(f"/pages/{pid}/edit", data={"version": 1, "title": "同じ題", "type": "自炊", "author": "", "body": "別の場所で編集"}, headers=ORIGIN)
    else:
        client.post(f"/pages/{pid}/trash", data={"version": 1}, headers=ORIGIN)
    before = rows(data_dir)
    r = save(client, did, mode=mode, title="同じ題", type="学習", author="直した人", existing_id=eid, existing_version=ever)
    assert r.status_code == 409 and "別の場所で変更された" in r.text
    after = rows(data_dir)
    assert [tuple(x) for x in before] == [tuple(x) for x in after]
    assert drafts(data_dir) == 1  # still there: the user can choose again
    # the entered title / author / type survive the re-rendered screen
    assert 'value="直した人"' in r.text and re.search(r'name="type_id" value="4" checked', r.text)


def test_409_screen_can_be_used_again(client, data_dir):
    pid = make_existing(client)
    did = draft_id(upload(client, paste="# 同じ題\n取り込む"))
    eid, ever = dup_form(client.get(f"/import/{did}").text)
    client.post(f"/pages/{pid}/edit", data={"version": 1, "title": "同じ題", "type": "自炊", "author": "", "body": "変更"}, headers=ORIGIN)
    r = save(client, did, mode="append", title="同じ題", existing_id=eid, existing_version=ever)
    eid2, ever2 = dup_form(r.text)
    assert ever2 == 2
    assert save(client, did, mode="append", title="同じ題", existing_id=eid2, existing_version=ever2).status_code == 303
    assert rows(data_dir)[0]["body"] == "変更\n\n# 同じ題\n取り込む"


# --- other rules ---------------------------------------------------------------

def test_double_submit_makes_one_page(client, data_dir):
    did = draft_id(upload(client, paste="# 一回だけ"))
    assert save(client, did).status_code == 303
    r = save(client, did)
    assert r.status_code == 404 and "終わっています" in r.text
    assert len(rows(data_dir)) == 1


def test_changed_title_that_now_matches_asks_again(client, data_dir):
    make_existing(client, title="既にある題")
    did = draft_id(upload(client, paste="# 別の題\n本文"))
    assert "同じタイトルのページがあります" not in client.get(f"/import/{did}").text
    for mode in ("new", "replace"):
        r = save(client, did, mode=mode, title="既にある題", type="学習", author="私")
        assert r.status_code == 200 and "同じになりました" in r.text
        assert 'value="既にある題"' in r.text and 'value="私"' in r.text
        assert re.search(r'name="type_id" value="4" checked', r.text)
    assert len(rows(data_dir)) == 1 and drafts(data_dir) == 1


def test_missing_existing_for_append_is_conflict(client, data_dir):
    did = draft_id(upload(client, paste="# 題\n本文"))
    r = save(client, did, mode="append", title="題", existing_id=999, existing_version=1)
    assert r.status_code == 409 and drafts(data_dir) == 1


def test_bad_inputs(client, data_dir):
    did = draft_id(upload(client, paste="# 題"))
    assert save(client, did, register=[5]).status_code == 400  # no such kind name in the draft
    assert drafts(data_dir) == 1
    assert save(client, did, type_id=["x"]).status_code == 422
    assert save(client, did, mode="evil").status_code == 400
    assert client.get("/import/nonexistent").status_code == 404
    assert client.post("/import/nonexistent/cancel", headers=ORIGIN).status_code == 404
    assert drafts(data_dir) == 1


def test_blank_title_falls_back_to_the_draft_title(client, data_dir):
    pid = import_md(client, "# 見出し題\n本文", title="  ")
    assert rows(data_dir, f"id={pid}")[0]["title"] == "見出し題"


def test_post_import_needs_origin(client, data_dir):
    for hdr in ({}, {"origin": "null"}, {"origin": "http://evil.example"}):
        assert upload(client, paste="# x", headers=hdr).status_code == 403
    assert drafts(data_dir) == 0


def test_old_drafts_are_purged_at_start(make_client, data_dir):
    client = make_client()
    did = draft_id(upload(client, paste="# 古い"))
    fresh = draft_id(upload(client, paste="# 新しい"))
    old = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(timespec="seconds")
    c = sqlite3.connect(data_dir / "notes.db")
    with c:
        c.execute("update import_drafts set created_at=? where id=?", (old, did))
    c.close()
    client2 = make_client()
    assert client2.get(f"/import/{did}").status_code == 404
    assert client2.get(f"/import/{fresh}").status_code == 200


def test_draft_ids_are_random_and_long(client):
    ids = {draft_id(upload(client, paste=f"# {i}")) for i in range(5)}
    assert len(ids) == 5 and all(len(i) >= 20 for i in ids)


def test_pages_appear_in_list_and_search_text(client, data_dir):
    pid = import_md(client, "---\ntitle: 検索ＡＢＣ\n---\n本文")
    assert rows(data_dir, f"id={pid}")[0]["search_text"] == importer.pages.make_search_text("検索ＡＢＣ", "本文")
    assert "検索ＡＢＣ" in client.get("/").text


def test_import_screens_have_headers(client):
    did = draft_id(upload(client, paste="# x"))
    for url in ("/import", f"/import/{did}"):
        r = client.get(url)
        assert r.status_code == 200 and "script-src 'self'" in r.headers["content-security-policy"]
    assert 'accept=' not in client.get("/import").text and "multiple" in client.get("/import").text
