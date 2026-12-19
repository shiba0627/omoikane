"""Stage 4 without a browser: T4-01 .. T4-09, body never read, conditions kept, legacy rows."""
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import pytest

from omoikane import db, pages
from pagehelp import link_kind

ORIGIN = {"origin": "http://localhost:8765"}
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def conn_of(data_dir):
    c = db.connect(data_dir / "notes.db")
    return c


def add(c, title, body, fmt="markdown", type_="未分類", n=0):
    pid = pages.create(c, title=title, body=body, author=None, type_=type_, format=fmt)
    c.execute("UPDATE pages SET updated_at=? WHERE id=?",
              ((T0 + timedelta(minutes=n)).isoformat(timespec="seconds"), pid))
    c.commit()
    return pid


@pytest.fixture
def c(client, data_dir):  # `client` creates the DB
    conn = conn_of(data_dir)
    yield conn
    conn.close()


def titles(listing):
    return [r["title"] for r in listing.items]


def test_t4_01_order_type_and_format(c):
    add(c, "古い", "x", n=1, type_="自炊")
    add(c, "新しい", "x", n=3, fmt="html", type_="リサーチ")
    add(c, "中", "x", n=2, type_="自炊")
    assert titles(pages.search(c)) == ["新しい", "中", "古い"]
    assert titles(pages.search(c, type_="自炊")) == ["中", "古い"]
    assert [r["format"] for r in pages.search(c).items] == ["html", "markdown", "markdown"]
    with pytest.raises(ValueError):
        pages.search(c, type_="でたらめ")


def test_list_shows_both_formats_and_type(client, c):
    add(c, "メモ", "x", type_="自炊")
    add(c, "ウェブ", "<p>x</p>", fmt="html")
    html = client.get("/").text
    assert ">Markdown</span>" in html and ">HTML</span>" in html and "自炊" in html


def test_t4_02_two_character_words(c):
    add(c, "鶏むねの自炊メニュー", "作り置き")
    add(c, "別", "視線入力システム", fmt="html")
    assert titles(pages.search(c, "自炊")) == ["鶏むねの自炊メニュー"]
    assert titles(pages.search(c, "視線")) == ["別"]


def test_t4_03_all_words_must_match_including_fullwidth_space(c):
    add(c, "a", "味噌 玉ねぎ")
    add(c, "b", "味噌だけ")
    add(c, "c", "玉ねぎだけ")
    assert titles(pages.search(c, "味噌 玉ねぎ")) == ["a"]
    assert titles(pages.search(c, "味噌\u3000玉ねぎ")) == ["a"]
    assert titles(pages.search(c, "  味噌   ")) == ["b", "a"]
    assert len(pages.search(c, "   ").items) == 3  # only spaces = no condition


@pytest.mark.parametrize("q", ["%", "_", "\\", "'", "\\%", "'; DROP TABLE pages; --", '"'])
def test_t4_04_special_characters_are_plain(c, q):
    add(c, "ふつう", "abc 日本語")
    add(c, "記号", "100% 本気_だ \\ x\\%y it's \"q\" '; DROP TABLE pages; --")
    got = titles(pages.search(c, q))
    assert got == ["記号"], (q, got)
    assert c.execute("select count(*) from pages").fetchone()[0] == 2


def test_t4_04_percent_does_not_match_everything_and_underscore_is_not_a_wildcard(c):
    add(c, "a", "ab")
    add(c, "b", "a_b")
    assert titles(pages.search(c, "a_b")) == ["b"]
    assert pages.search(c, "%").items == []


def test_t4_05_width_and_case(c):
    add(c, "ＰＣ", "x")
    add(c, "他", "Ｗｉｎｄｏｗｓ ｐｃ")
    assert set(titles(pages.search(c, "pc"))) == {"ＰＣ", "他"}
    assert set(titles(pages.search(c, "ＰＣ"))) == {"ＰＣ", "他"}
    assert titles(pages.search(c, "windows")) == ["他"]


def test_t4_06_html_css_and_script_are_not_searched(c):
    add(c, "H", "<style>.cssonly{color:red}</style><script>var jsonly=1</script><p>本文の語</p>", fmt="html")
    assert titles(pages.search(c, "本文の語")) == ["H"]
    assert pages.search(c, "cssonly").items == []
    assert pages.search(c, "jsonly").items == []
    assert pages.search(c, "color").items == []


def test_t4_07_inline_tags_do_not_split_words(c):
    add(c, "H", "<p>視線<strong>入力</strong>システム</p>", fmt="html")
    assert titles(pages.search(c, "視線入力")) == ["H"]


def test_t4_08_edit_replace_info_and_trash_are_reflected(client, c):
    pid = add(c, "題", "最初の語")
    assert titles(pages.search(c, "最初の語")) == ["題"]
    ver = lambda: c.execute("select version from pages where id=?", (pid,)).fetchone()[0]
    pages.update(c, pid, ver(), title="題", body="次の語", author=None, type_="未分類")
    assert pages.search(c, "最初の語").items == [] and titles(pages.search(c, "次の語")) == ["題"]
    hid = add(c, "H", "<p>旧本文</p>", fmt="html")
    hv = lambda: c.execute("select version from pages where id=?", (hid,)).fetchone()[0]
    pages.replace_html_body(c, hid, hv(), "<p>新本文</p>", pages.now_iso())
    assert pages.search(c, "旧本文").items == [] and titles(pages.search(c, "新本文")) == ["H"]
    pages.update_info(c, hid, hv(), title="改題", author=None, type_="未分類")
    assert titles(pages.search(c, "改題")) == ["改題"]
    pages.set_trashed(c, hid, hv(), True)
    assert pages.search(c, "改題").items == [] and "改題" not in titles(pages.search(c))
    pages.set_trashed(c, hid, hv(), False)
    assert titles(pages.search(c, "新本文")) == ["改題"]


def test_t4_09_5000_pages_search_within_one_second(c):
    filler = "あいうえお かきくけこ 0123456789 abcdef " * 125  # ~5,000 chars
    rows = [(f"ページ{i}", "markdown", filler, pages.make_search_text(f"ページ{i}", filler + (" 珍しい語" if i == 4321 else "")),
             "2026-01-01T00:00:00+00:00", f"2026-01-01T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}+00:00")
            for i in range(5000)]
    with c:
        c.executemany("INSERT INTO pages (title, format, body, search_text, created_at, updated_at) "
                      "VALUES (?,?,?,?,?,?)", rows)
    for q, n in (("珍しい語", 1), ("かきくけこ 珍しい", 1), ("あいうえお", 100), ("存在しない", 0)):
        t = time.perf_counter()
        r = pages.search(c, q)
        took = time.perf_counter() - t
        assert len(r.items) == n and took < 1.0, (q, took)


def test_body_is_never_read_by_list_or_search(client, data_dir, monkeypatch):
    c = conn_of(data_dir)
    add(c, "題", "本文の語")
    add(c, "H", "<p>本文の語</p>", fmt="html")
    c.close()
    reads = []
    real = db.connect

    def spying(path):
        conn = real(path)

        def auth(action, a, b, *_):
            if action == sqlite3.SQLITE_READ and a == "pages":
                reads.append(b)
            return sqlite3.SQLITE_OK
        conn.set_authorizer(auth)
        return conn

    monkeypatch.setattr(db, "connect", spying)
    for url in ("/search", "/search?q=本文の語", "/search?q=本文の語&type=未分類",
                "/search?after_updated=2999-01-01T00:00:00%2B00:00&after_id=99"):
        for h in ({}, {"hx-request": "true"}):
            assert client.get(url, headers=h).status_code == 200
    assert reads and "body" not in reads
    assert "search_text" in reads  # the check really sees column reads


def test_search_route_variants(client, data_dir):
    c = conn_of(data_dir)
    add(c, "味噌汁", "x", type_="自炊", n=1)
    add(c, "味噌の歴史", "x", type_="学習", n=2)
    c.close()
    full = client.get("/search?q=味噌&type=自炊")
    assert full.status_code == 200 and "<html" in full.text and "味噌汁" in full.text
    assert "味噌の歴史" not in full.text
    assert 'value="味噌"' in full.text and '<option value="自炊" selected>' in full.text
    assert 'class="sidebar open"' in full.text
    part = client.get("/search?q=味噌", headers={"hx-request": "true", "x-search-seq": "7"})
    assert "<html" not in part.text and part.headers["x-search-seq"] == "7"
    assert part.text.index("味噌の歴史") < part.text.index("味噌汁")
    assert client.get("/search?type=でたらめ").status_code == 200  # unknown type = no filter
    assert client.get("/search?q=" + "あ" * 5000).status_code == 200
    assert client.get("/search?after_id=abc").status_code == 422


def test_zero_results_say_so_and_offer_to_clear(client, data_dir):
    c = conn_of(data_dir)
    add(c, "ある", "x")
    c.close()
    r = client.get("/search?q=ない語", headers={"hx-request": "true"})
    assert "条件に合うページはありません" in r.text and "ない語" in r.text
    assert 'id="clear-search" href="/"' in r.text and "条件を消す" in r.text
    r = client.get("/search?type=学習", headers={"hx-request": "true"})
    assert "条件に合うページはありません" in r.text and "学習" in r.text
    empty = client.get("/search?q=a", headers={"hx-request": "true"})
    assert "条件を消す" in empty.text


def test_empty_db_keeps_the_old_message(client):
    assert "ページはまだありません" in client.get("/search", headers={"hx-request": "true"}).text


def test_trashed_pages_are_not_listed(client, data_dir):
    c = conn_of(data_dir)
    pid = add(c, "消す", "x")
    pages.set_trashed(c, pid, 1, True)
    c.close()
    r = client.get("/search?q=消す", headers={"hx-request": "true"})
    assert "条件に合うページはありません" in r.text and "/pages/" not in r.text


def test_load_more_keeps_conditions_without_gaps_or_duplicates(client, data_dir):
    c = conn_of(data_dir)
    for i in range(250):
        add(c, f"鍋{i:03d}", "x", type_="自炊", n=i)
    for i in range(30):
        add(c, f"他{i}", "鍋", type_="学習", n=1000 + i)
    c.close()
    seen = []
    url = "/search?q=鍋&type=自炊"
    for _ in range(5):
        r = client.get(url, headers={"hx-request": "true"})
        seen += re.findall(r"鍋\d{3}", r.text.split("続きを読み込む")[0] if "続きを読み込む" in r.text else r.text)
        m = re.search(r'<button type="button" hx-get="([^"]+)"', r.text)
        if not m:
            break
        url = m.group(1).replace("&amp;", "&")
        assert "q=%E9%8D%8B" in url and "type=%E8%87%AA%E7%82%8A" in url  # conditions kept
    assert len(seen) == 250 == len(set(seen))
    assert seen == sorted(seen, reverse=True)
    assert "他" not in "".join(seen)


def test_conditions_follow_to_other_pages(client, data_dir):
    c = conn_of(data_dir)
    a = add(c, "味噌A", "x", type_="自炊", n=1)
    add(c, "味噌B", "x", type_="自炊", n=2)
    add(c, "別物", "x", type_="学習", n=3)
    c.close()
    html = client.get("/search?q=味噌&type=自炊").text
    links = re.findall(r'href="(/pages/\d+[^"]*)"', html)
    assert links and all("q=%E5%91%B3%E5%99%8C" in l.replace("&amp;", "&") and "type=" in l for l in links)
    page = client.get(links[0].replace("&amp;", "&"))
    assert page.status_code == 200
    assert 'value="味噌"' in page.text and "味噌B" in page.text and "別物" not in page.text
    opened = int(re.match(r"/pages/(\d+)", links[0]).group(1))
    assert f"/pages/{opened}/edit?q=" in page.text.replace("&amp;", "&")
    # also from the edit screen and the import screen
    assert "味噌B" in client.get(f"/pages/{a}/edit?q=味噌&type=自炊").text
    assert "別物" not in client.get("/import?q=味噌&type=自炊").text


def test_iframes_send_no_referrer(client, data_dir):
    c = conn_of(data_dir)
    pid = add(c, "H", "<p>x</p>", fmt="html")
    c.close()
    html = client.get(f"/pages/{pid}?q={quote('秘密の検索語')}").text
    (tag,) = re.findall(r"<iframe[^>]*>", html)
    assert 'referrerpolicy="no-referrer"' in tag


def test_old_saved_pages_are_found(data_dir):
    """Rows as stages 2 and 3 saved them (search_text = NFKC + casefold of title and body)."""
    path = data_dir / "notes.db"
    db.init_db(path)
    raw = sqlite3.connect(path)
    assert raw.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
    import unicodedata

    def legacy(t):
        return unicodedata.normalize("NFKC", t).casefold()
    cur = raw.execute("INSERT INTO pages (title,format,body,search_text,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                      ("鶏むね", "markdown", "自炊メモ", legacy("鶏むね\n自炊メモ"), "2026-12-19", "2026-12-19T00:00:00+00:00"))
    link_kind(raw, cur.lastrowid, "自炊")
    html = "<style>.a{}</style><h1>視線入力</h1><p>技の心</p>"
    from omoikane.render import html_to_text
    cur = raw.execute("INSERT INTO pages (title,format,body,search_text,created_at,updated_at,imported_at) VALUES (?,?,?,?,?,?,?)",
                      ("視線", "html", html, legacy("視線\n" + html_to_text(html)), "2026-12-19",
                       "2026-12-19T01:00:00+00:00", "2026-12-19T01:00:00+00:00"))
    link_kind(raw, cur.lastrowid, "リサーチ")
    raw.commit()
    raw.close()
    c = db.connect(path)
    assert titles(pages.search(c, "自炊")) == ["鶏むね"]
    assert titles(pages.search(c, "技の心")) == ["視線"]
    assert pages.search(c, ".a").items == []
    c.close()


def test_pages_made_by_import_in_stage_3_are_found(client):
    md = "---\ntitle: 取り込みの鍋\ntype: 自炊\n---\n\n本文に味噌\n"
    r = client.post("/import", files=[("files", ("a.md", md.encode()))], headers=ORIGIN, follow_redirects=False)
    d = r.headers["location"].rsplit("/", 1)[1]
    client.post(f"/import/{d}", data={"mode": "new"}, headers=ORIGIN)
    assert "取り込みの鍋" in client.get("/search?q=味噌").text
