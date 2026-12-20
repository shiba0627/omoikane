"""Stage 8-4: filtering the list by several kinds, and the sidebar's counts (T8-40 to T8-45, T8-29)."""
import re
import sqlite3

import pytest

from omoikane import pages
from test_search import add, titles

ORIGIN = {"origin": "http://localhost:8765"}
HX = {"hx-request": "true"}


@pytest.fixture
def world(client, data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    ids = {}
    ids["a"] = add(c, "自炊だけ", "鍋", type_="自炊", n=1)
    ids["b"] = add(c, "学習だけ", "鍋", type_="学習", n=2)
    ids["both"] = add(c, "両方", "鍋", type_="自炊", n=3)
    c.execute("INSERT INTO page_types VALUES (?, 4)", (ids["both"],))
    ids["none"] = add(c, "未分類のページ", "鍋", n=4)
    ids["r"] = add(c, "リサーチだけ", "x", type_="リサーチ", n=5)
    ids["trash"] = add(c, "ごみの自炊", "鍋", type_="自炊", n=6)
    c.commit()
    pages.set_trashed(c, ids["trash"], 1, True)
    c.close()
    return client


def listed(client, url):
    html = client.get(url, headers=HX).text
    return re.findall(r'<a href="/pages/\d+[^"]*"[^>]*>([^<]+)</a>', html)


def test_t8_40_one_kind(world):
    assert sorted(listed(world, "/search?type=3")) == ["両方", "自炊だけ"]


def test_t8_41_two_kinds_are_or_without_repeats(world):
    got = listed(world, "/search?type=3&type=4")
    assert sorted(got) == ["両方", "学習だけ", "自炊だけ"] and len(got) == len(set(got))
    assert sorted(listed(world, "/search?type=3&type=3&type=4")) == sorted(got)


def test_t8_42_none_alone_and_with_others(world):
    assert listed(world, "/search?type=none") == ["未分類のページ"]
    assert sorted(listed(world, "/search?type=none&type=4")) == ["両方", "学習だけ", "未分類のページ"]


def test_t8_43_search_and_filter_together_and_trash_never(world):
    assert sorted(listed(world, "/search?q=鍋&type=3")) == ["両方", "自炊だけ"]
    assert listed(world, "/search?q=リサーチ&type=3") == []
    assert "ごみの自炊" not in "".join(listed(world, "/search?type=3&type=none"))


@pytest.mark.parametrize("url", ["/search?type=999", "/search?type=abc", "/search?type=-1", "/search?type=",
                                 "/search?type=3.5", "/search?type=%00", "/search?type=" + "9" * 400,
                                 "/search?type=999&type=abc", "/?type=zzz", "/pages/1?type=zzz"])
def test_t8_45_bad_values_do_not_break_the_screen(world, data_dir, url):
    before = sqlite3.connect(data_dir / "notes.db").execute("SELECT count(*) FROM page_types").fetchone()[0]
    for h in ({}, HX):
        assert world.get(url, headers=h).status_code == 200
    assert sqlite3.connect(data_dir / "notes.db").execute("SELECT count(*) FROM page_types").fetchone()[0] == before


def test_t8_45_an_id_that_is_no_kind_is_ignored_next_to_a_real_one(world):
    assert sorted(listed(world, "/search?type=999&type=4")) == ["両方", "学習だけ"]
    assert len(listed(world, "/search?type=999")) == 5  # no valid kind: unfiltered


def test_t8_44_t8_29_sidebar_counts_exclude_the_trash_and_say_so(world):
    html = world.get("/").text
    assert "ゴミ箱のページを除いた数です" in html
    def count(label):
        m = re.search(label + r'<span class="count">（(\d+)）</span>', html)
        return int(m.group(1))
    assert count("自炊") == 2 and count("学習") == 2 and count("リサーチ") == 1 and count("Q&amp;A") == 0
    assert count("未分類") == 1
    # the kinds screen counts the trash, and says so
    assert "3ページ（ゴミ箱を含む）" in world.get("/types").text


def test_t8_44_counts_follow_a_change_of_kinds(world, data_dir):
    pid = sqlite3.connect(data_dir / "notes.db").execute("SELECT id FROM pages WHERE title='未分類のページ'").fetchone()[0]
    r = world.post(f"/pages/{pid}/types", data={"version": 1, "type_id": [3]}, headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303
    html = world.get("/").text
    assert re.search(r'自炊<span class="count">（3）', html) and re.search(r'未分類<span class="count">（0）', html)


def test_checked_state_and_links_keep_every_kind(world):
    html = world.get("/search?type=3&type=none").text
    assert re.search(r'name="type" value="3" checked', html) and re.search(r'name="type" value="none" checked', html)
    assert not re.search(r'name="type" value="4" checked', html)
    links = re.findall(r'href="(/pages/\d+\?[^"]*)"', html)
    assert links and all("type=3" in l and "type=none" in l for l in links)


def test_load_more_keeps_several_kinds(client, data_dir):
    c = sqlite3.connect(data_dir / "notes.db")
    c.row_factory = sqlite3.Row
    for i in range(120):
        add(c, f"自炊{i:03d}", "x", type_="自炊", n=i)
    for i in range(120):
        add(c, f"学習{i:03d}", "x", type_="学習", n=1000 + i)
    add(c, "他", "x", type_="リサーチ", n=3000)
    c.commit(); c.close()
    seen, url = [], "/search?type=3&type=4"
    for _ in range(5):
        r = client.get(url, headers=HX)
        seen += re.findall(r"(?:自炊|学習)\d{3}", r.text)
        m = re.search(r'hx-get="([^"]+)"', r.text)
        if not m:
            break
        url = m.group(1).replace("&amp;", "&")
        assert "type=3" in url and "type=4" in url
    assert len(seen) == 240 == len(set(seen))


def test_hostile_kind_names_are_text_in_the_sidebar_and_the_empty_notice(client, data_dir):
    client.post("/types", data={"name": "<i>x</i>&"}, headers=ORIGIN)
    kid = sqlite3.connect(data_dir / "notes.db").execute("SELECT id FROM types WHERE name='<i>x</i>&'").fetchone()[0]
    for url in ("/", f"/search?type={kid}", "/pages/1"):
        html = client.get(url, headers=HX if url.startswith("/search") else {}).text
        assert "<i>x</i>" not in html
    assert "&lt;i&gt;x&lt;/i&gt;&amp;" in client.get("/").text
    assert "種類：&lt;i&gt;x&lt;/i&gt;&amp;" in client.get(f"/search?type={kid}", headers=HX).text
