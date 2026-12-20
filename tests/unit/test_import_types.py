"""Stage 8-3: kinds in imports (TEST.md T8-30 to T8-38)."""
import re
import sqlite3

import pytest

from omoikane import backup, importer
from pagehelp import WITH_TYPE
from test_import_routes import ORIGIN, draft_id, upload

SEED = {"リサーチ": 1, "Q&A": 2, "自炊": 3, "学習": 4}


def fm(type_line, body="本文\n"):
    return f"---\ntitle: T\n{type_line}\n---\n{body}"


def db(data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def kind_names(data_dir):
    c = db(data_dir)
    try:
        return [r[0] for r in c.execute("SELECT name FROM types ORDER BY position, id")]
    finally:
        c.close()


def pages_rows(data_dir):
    c = db(data_dir)
    try:
        return c.execute(WITH_TYPE + " ORDER BY id").fetchall()
    finally:
        c.close()


def post(client, url, data=None):
    return client.post(url, data=data or {}, headers=ORIGIN, follow_redirects=False)


def checked_ids(html):
    return sorted(int(m) for m in re.findall(r'name="type_id" value="(\d+)" checked', html))


def start(client, text, name=None):
    r = upload(client, files=[(name, text)]) if name else upload(client, paste=text)
    return draft_id(r)


# --- T8-30 to T8-33: reading ----------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "type: 自炊, 学習", "type: [自炊, 学習]", "type:\n  - 自炊\n  - 学習", "type: 自炊，学習",
    "type:  自炊 ,, 学習 , 自炊",
])
def test_t8_30_32_notations_are_selected_on_the_screen(client, line):
    did = start(client, fm(line))
    assert importer.draft_type_names(importer.get_draft(_conn(client), did)) in (["自炊", "学習"], ["学習", "自炊"])
    html = client.get(f"/import/{did}").text
    assert checked_ids(html) == [3, 4] and "まだ登録されていない種類" not in html


def _conn(client):
    from omoikane import db as dbm
    return dbm.connect(client.app.state.settings.db_path)


def test_t8_30_single_and_full_width_match(client):
    did = start(client, fm("type: ｑ＆ａ"))
    assert checked_ids(client.get(f"/import/{did}").text) == [2]


def test_t8_31_html_note_type(client):
    did = start(client, '<!doctype html><meta name="note-type" content="自炊, 学習"><title>H</title><p>x', "a.html")
    assert checked_ids(client.get(f"/import/{did}").text) == [3, 4]


def test_t8_33_no_kind_is_dropped(client):
    assert importer.split_type_names("未分類") == []
    assert importer.split_type_names("未分類, 自炊, ｍｉｘ") == ["自炊", "ｍｉｘ"]
    did = start(client, fm("type: 未分類"))
    html = client.get(f"/import/{did}").text
    assert checked_ids(html) == [] and "まだ登録されていない種類" not in html


# --- T8-34 / T8-35: unregistered names ---------------------------------------------------------

def test_t8_34_unregistered_is_not_registered_by_default(client, data_dir):
    did = start(client, fm("type: 自炊, ゲーム"), None)
    html = client.get(f"/import/{did}").text
    assert re.search(r'name="register" value="1"(?! checked)', html) and "「ゲーム」を種類として登録して付ける" in html
    assert "この名前は保存されません" in html and "HTMLの原本" not in html
    r = post(client, f"/import/{did}", {"mode": "new", "type_id": [3]})
    assert r.status_code == 303
    assert kind_names(data_dir) == list(SEED) and pages_rows(data_dir)[0]["type"] == "自炊"


def test_t8_34_html_sentence(client):
    did = start(client, '<meta name="note-type" content="ゲーム"><title>H</title>', "a.html")
    html = client.get(f"/import/{did}").text
    assert "HTMLの原本の&lt;meta" in html and "この名前は保存されません" not in html


def test_t8_35_register_and_attach(client, data_dir):
    did = start(client, fm("type: 自炊, ゲーム, " + "あ" * 21 + ", 未分類相当"))
    html = client.get(f"/import/{did}").text
    assert "20文字までです" in html and "登録できません" in html
    assert 'name="register" value="1"' in html and 'name="register" value="2"' not in html
    r = post(client, f"/import/{did}", {"mode": "new", "type_id": [3], "register": [1]})
    assert r.status_code == 303
    assert kind_names(data_dir)[-1] == "ゲーム" and len(kind_names(data_dir)) == 5
    assert pages_rows(data_dir)[0]["type"] == "自炊、ゲーム"


def test_t8_35_forged_register_is_refused(client, data_dir):
    did = start(client, fm("type: " + "あ" * 21 + ", ゲーム"))
    for bad in ([7], [0]):  # outside the names, and a name the rules do not allow
        assert post(client, f"/import/{did}", {"mode": "new", "register": bad}).status_code == 400
    assert kind_names(data_dir) == list(SEED) and pages_rows(data_dir) == []
    assert importer.get_draft(_conn(client), did)  # still there


# --- T8-36: several files --------------------------------------------------------------------------

def test_t8_36_registered_by_the_first_file_counts_for_the_second(client, data_dir):
    r = upload(client, files=[("a.md", fm("type: ゲーム")), ("b.md", fm("type: ゲーム").replace("title: T", "title: U"))])
    first = draft_id(r)
    html = client.get(f"/import/{first}").text
    assert "を種類として登録して付ける" in html
    r = post(client, f"/import/{first}", {"mode": "new", "register": [0]})
    nxt = r.headers["location"]
    html = client.get(nxt).text
    assert "を種類として登録して付ける" not in html and len(checked_ids(html)) == 1
    assert kind_names(data_dir)[-1] == "ゲーム"


# --- T8-37: replace and append --------------------------------------------------------------------

def _existing(client, data_dir):
    did = start(client, "# 同じ題\n元の本文")
    post(client, f"/import/{did}", {"mode": "new", "type_id": [3, 4]})
    row = pages_rows(data_dir)[0]
    return row["id"], row["version"]


def test_t8_37_replace_sets_the_chosen_kinds_and_append_changes_none(client, data_dir):
    pid, ver = _existing(client, data_dir)
    did = start(client, fm("type: ゲーム").replace("title: T", "title: 同じ題"))
    r = post(client, f"/import/{did}", {"mode": "append", "title": "同じ題", "type_id": [1], "register": [0],
                                        "existing_id": pid, "existing_version": ver})
    assert r.status_code == 303
    assert pages_rows(data_dir)[0]["type"] == "自炊、学習" and kind_names(data_dir) == list(SEED)
    ver = pages_rows(data_dir)[0]["version"]
    did = start(client, fm("type: ゲーム").replace("title: T", "title: 同じ題"))
    r = post(client, f"/import/{did}", {"mode": "replace", "title": "同じ題", "type_id": [1], "register": [0],
                                        "existing_id": pid, "existing_version": ver})
    assert r.status_code == 303 and pages_rows(data_dir)[0]["type"] == "リサーチ、ゲーム"
    ver = pages_rows(data_dir)[0]["version"]
    did = start(client, "# 同じ題\n三つ目")
    post(client, f"/import/{did}", {"mode": "replace", "title": "同じ題", "existing_id": pid, "existing_version": ver})
    assert pages_rows(data_dir)[0]["type"] == "未分類"  # none chosen: none


# --- T8-38: the screen is old -------------------------------------------------------------------------

def test_t8_38_deleted_kind_is_skipped_and_told(client, data_dir):
    did = start(client, fm("type: 自炊, 学習"))
    assert checked_ids(client.get(f"/import/{did}").text) == [3, 4]
    post(client, "/types/3/delete")
    r = post(client, f"/import/{did}", {"mode": "new", "type_id": [3, 4]})
    assert r.status_code == 303 and r.headers["location"].endswith("?notice=skipped_types")
    assert "自炊" not in r.headers["location"]
    assert pages_rows(data_dir)[0]["type"] == "学習"
    assert "削除された種類は付けませんでした" in client.get(r.headers["location"]).text


def test_t8_38_notice_between_files_and_unknown_notice(client, data_dir):
    r = upload(client, files=[("a.md", fm("type: 自炊")), ("b.md", fm("type: 学習").replace("title: T", "title: U"))])
    first = draft_id(r)
    post(client, "/types/3/delete")
    r = post(client, f"/import/{first}", {"mode": "new", "type_id": [3]})
    assert "/import/" in r.headers["location"] and r.headers["location"].endswith("?notice=skipped_types")
    assert "削除された種類は付けませんでした" in client.get(r.headers["location"]).text
    did = start(client, "# x")
    assert "削除された種類" not in client.get(f"/import/{did}?notice=<b>x</b>").text


def test_t8_38_rename_keeps_the_choice_and_a_parallel_registration_is_reused(client, data_dir):
    did = start(client, fm("type: 自炊, ゲーム"))
    post(client, "/types/3/rename", {"name": "料理"})
    post(client, "/types", {"name": "ゲーム"})  # someone registers it meanwhile
    r = post(client, f"/import/{did}", {"mode": "new", "type_id": [3], "register": [1]})
    assert r.status_code == 303
    assert pages_rows(data_dir)[0]["type"] == "料理、ゲーム" and kind_names(data_dir).count("ゲーム") == 1


def test_a_failed_save_registers_nothing(client, data_dir):
    pid, ver = _existing(client, data_dir)
    did = start(client, fm("type: ゲーム").replace("title: T", "title: 同じ題"))
    r = post(client, f"/import/{did}", {"mode": "replace", "title": "同じ題", "register": [0],
                                        "existing_id": pid, "existing_version": ver + 5})
    assert r.status_code == 409 and kind_names(data_dir) == list(SEED)
    assert importer.get_draft(_conn(client), did)
    assert 'name="register" value="0"' in r.text  # the screen is drawn again, choice kept


# --- hostile names, originals, notices match what is stored -----------------------------------------

def test_t8_27_confirm_screen_shows_names_as_text(client):
    did = start(client, fm('type: "<script>alert(1)</script>&quot;"'))
    html = client.get(f"/import/{did}").text
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)" in html


def test_html_original_is_stored_unchanged_and_the_markdown_sentence_is_true(client, data_dir):
    original = '<!doctype html>\n<meta name="note-type" content="ゲーム, 自炊">\n<title>H</title>\n<p>本文\n'
    did = start(client, original, "a.html")
    post(client, f"/import/{did}", {"mode": "new", "type_id": [3]})
    row = pages_rows(data_dir)[0]
    assert row["body"] == original and row["type"] == "自炊"
    assert "ゲーム" not in kind_names(data_dir)
    # Markdown: the name is nowhere afterwards, and an export builds the front matter from what is stored
    did = start(client, fm("type: 自炊, ゲーム", "本文だけ\n").replace("title: T", "title: M"))
    html = client.get(f"/import/{did}").text
    assert "この名前は保存されません" in html
    post(client, f"/import/{did}", {"mode": "new", "type_id": [3]})
    row = pages_rows(data_dir)[1]
    assert row["body"] == "本文だけ\n" and "ゲーム" not in row["body"] and row["type"] == "自炊"
    c = db(data_dir)
    try:
        assert "ゲーム" not in "".join(str(tuple(r)) for r in c.execute("SELECT * FROM types"))
        exported = backup.markdown_bytes(c.execute(WITH_TYPE + " WHERE id=?", (row["id"],)).fetchone(), ["自炊"]).decode()
    finally:
        c.close()
    assert "ゲーム" not in exported and "type: 自炊" in exported


def test_old_draft_with_a_single_type_is_read(client, data_dir):
    did = start(client, "# 古い")
    c = db(data_dir)
    with c:
        c.execute("UPDATE import_drafts SET payload = json_set(json_remove(payload, '$.types'), '$.type', '自炊')")
    c.close()
    assert checked_ids(client.get(f"/import/{did}").text) == [3]
    assert importer.draft_type_names({"type": "未分類"}) == []


@pytest.mark.parametrize("headers", [{}, {"origin": "null"}, {"origin": "http://evil.example"}])
def test_origin_is_required(client, data_dir, headers):
    did = start(client, fm("type: 自炊"))
    for url in (f"/import/{did}", f"/import/{did}/format"):
        r = client.post(url, data={"mode": "new", "format": "html"}, headers=headers, follow_redirects=False)
        assert r.status_code == 403
    assert pages_rows(data_dir) == []


def test_format_switch_rereads_the_names(client):
    did = start(client, fm("type: 自炊"))
    post(client, f"/import/{did}/format", {"format": "html"})
    assert importer.get_draft(_conn(client), did)["types"] == []  # read as HTML: no meta tag
    post(client, f"/import/{did}/format", {"format": "markdown"})
    assert importer.get_draft(_conn(client), did)["types"] == ["自炊"]
