"""v1.2 5.9: the home screen (T9-10 .. T9-17)."""
import re
from datetime import datetime, timedelta

from omoikane import backup, db, pages

ORIGIN = {"origin": "http://localhost:8765"}


def post(client, url, data=None):
    return client.post(url, data=data or {}, headers=ORIGIN, follow_redirects=False)


def new_page(client, title="題", body="本文", type_="未分類"):
    r = post(client, "/pages/new", {"title": title, "type": type_, "author": "", "body": body})
    return int(r.headers["location"].rsplit("/", 1)[1])


def add_html(client, title="HTMLの題"):
    conn = db.connect(client.settings.db_path)
    with conn:
        cur = conn.execute("INSERT INTO pages(title,format,body,search_text,created_at,updated_at,imported_at) "
                           "VALUES(?,?,?,?,?,?,?)", (title, "html", "<p>x", title, "2026-01-01",
                                                      "2026-01-01T00:00:00+00:00", "2026-02-01T00:00:00+00:00"))
    conn.close()
    return cur.lastrowid


def section(html, ident):
    m = re.search(rf'<section[^>]*id="{ident}".*?</section>', html, re.S)
    assert m, ident
    return m.group(0)


def test_t9_10_eight_items(client):
    new_page(client, "A")
    add_html(client)
    html = client.get("/").text
    for part in ("取り込み", "新規", 'type="search"', "ページの総数", "種類ごとの数", "最近更新したページ",
                 "最近取り込んだページ", "未分類", "バックアップの状況", "ゴミ箱に"):
        assert part in html, part
    total = section(html, "home-total")
    assert re.search(r'class="big">2<', total) and "Markdown 1" in total and "HTML 1" in total


def test_t9_10_recent_counts(client):
    for i in range(12):
        new_page(client, f"P{i:02d}")
    html = client.get("/").text
    assert len(re.findall(r'<li><a href="/pages/\d+">', section(html, "home-updated"))) == 10
    # only pages made by an import are listed as "imported"; five at most
    conn = db.connect(client.settings.db_path)
    with conn:
        conn.execute("UPDATE pages SET imported_at = '2026-03-0' || (id % 9 + 1) || 'T00:00:00+00:00' WHERE id <= 8")
    conn.close()
    imported = section(client.get("/").text, "home-imported")
    assert len(re.findall(r'<li><a href="/pages/\d+">', imported)) == 5


def test_t9_11_trash_is_left_out_and_matches_sidebar(client):
    a = new_page(client, "A", type_="自炊")
    b = new_page(client, "B", type_="自炊")
    new_page(client, "C")
    conn = db.connect(client.settings.db_path)
    version = conn.execute("SELECT version FROM pages WHERE id=?", (b,)).fetchone()[0]
    conn.close()
    assert post(client, f"/pages/{b}/trash", {"version": version}).status_code == 303
    html = client.get("/").text
    assert re.search(r'class="big">2<', section(html, "home-total"))
    assert "ゴミ箱に1件" in html
    home_kinds = section(html, "home-kinds")
    assert re.search(r"自炊</a><span class=\"count\">（1）", home_kinds)
    assert re.search(r"未分類</a><span class=\"count\">（1）", home_kinds)
    # the same numbers as the sidebar
    side = dict(re.findall(r"\s([^\s<>]+)<span class=\"count\">（(\d+)）", html.split('id="home-kinds"')[0]))
    assert side["自炊"] == "1" and side["未分類"] == "1"
    assert f'href="/pages/{b}"' not in html.split('id="home-updated"')[1]
    assert f'href="/pages/{a}"' in section(html, "home-updated")


def test_t9_12_links(client):
    new_page(client, "A", type_="自炊")
    html = client.get("/").text
    kinds_html = section(html, "home-kinds")
    ids = re.findall(r'href="/search\?type=(\d+|none)"', kinds_html)
    assert "none" in ids and len(ids) == 5          # 4 registered kinds + 未分類
    assert 'href="/trash"' in section(html, "home-trash")
    assert 'class="brand" href="/"' in client.get("/trash").text  # the sidebar title goes back home
    assert client.get("/search?type=none").status_code == 200


def snapshot(settings):
    conn = db.connect(settings.db_path)
    try:
        return [conn.execute(f"SELECT * FROM {t} ORDER BY 1,2").fetchall() and
                [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY 1,2")]
                for t in ("pages", "types", "page_types", "import_drafts")]
    finally:
        conn.close()


def test_t9_13_read_only(client):
    new_page(client, "A")
    before = snapshot(client.settings)
    for _ in range(3):
        assert client.get("/").status_code == 200
    assert snapshot(client.settings) == before


def set_clock(client, dt):
    client.app.state.clock = lambda: dt.timestamp()


def make_backup_file(settings, name, when):
    settings.backups_dir.mkdir(exist_ok=True)
    (settings.backups_dir / f"{name}-{when.strftime('%Y%m%d-%H%M%S')}.db").write_bytes(b"x")


def test_t9_14_backup_status(client):
    now = datetime(2026, 12, 21, 12, 0, 0)
    set_clock(client, now)
    html = section(client.get("/").text, "home-backup")
    assert "まだバックアップを作っていません" in html and 'href="/data"' in html
    # automatic ones are not counted
    make_backup_file(client.settings, "before-restore", now - timedelta(hours=1))
    make_backup_file(client.settings, "before-migrate-v2-to-v3", now - timedelta(hours=1))
    assert "まだバックアップを作っていません" in section(client.get("/").text, "home-backup")
    # 7 days old: warns
    make_backup_file(client.settings, "notes", now - timedelta(days=7))
    html = section(client.get("/").text, "home-backup")
    assert "7日以上" in html and "2026-12-14 12:00" in html
    # 6 days old: fine
    make_backup_file(client.settings, "notes", now - timedelta(days=6, hours=23))
    html = section(client.get("/").text, "home-backup")
    assert "7日以上" not in html and "2026-12-14 13:00" in html and 'role="alert"' not in html


def test_t9_14_a_made_backup_counts(client):
    new_page(client, "A")
    assert post(client, "/data/backup").status_code == 303
    set_clock(client, datetime.now())
    html = section(client.get("/").text, "home-backup")
    assert "最後に作った日時" in html and 'role="alert"' not in html


def test_t9_15_empty(client):
    html = client.get("/").text
    assert "ページはまだありません" in html and 'href="/import"' in html


def test_t9_16_names_are_escaped(client):
    post(client, "/types", {"name": "<script>x</script>"})
    new_page(client, "<b>題</b>")
    html = client.get("/").text
    assert "<script>x" not in html and "&lt;script&gt;x" in html
    assert "<b>題</b>" not in html and "&lt;b&gt;題&lt;/b&gt;" in html


def test_t9_17_follows_changes(client):
    pid = new_page(client, "最初")
    assert "最初" in client.get("/").text
    conn = db.connect(client.settings.db_path)
    version = conn.execute("SELECT version FROM pages WHERE id=?", (pid,)).fetchone()[0]
    conn.close()
    post(client, f"/pages/{pid}/edit", {"title": "変えた", "author": "", "body": "x", "version": version})
    html = client.get("/").text
    assert "変えた" in html and "最初" not in html
    version += 1
    post(client, f"/pages/{pid}/trash", {"version": version})
    html = client.get("/").text
    assert "変えた" not in html and "ゴミ箱に1件" in html
