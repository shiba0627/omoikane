"""Stage 6 in Chromium: the export is a download, so the page does not move (T6-17).

The double-click guard must not stay on after the file has started, other controls keep working
while the ZIP is built, the unsaved-changes warning is not switched off, and a lost login is
reported without leaving the button stuck.
"""
import threading
import zipfile

import pytest
from playwright.sync_api import expect

import backuphelp as bh
from omoikane import backup, db


@pytest.fixture
def data_page(live, make_page):
    bh.fill(live.settings, 3, "dl")
    page, watch = make_page()
    page.goto(live.base + "/data")
    return page, watch


def export_once(page):
    with page.expect_download() as d:
        page.click("#export-button")
    return d.value


def test_t6_17_a_download_leaves_the_button_usable_and_a_second_export_works(live, data_page):
    page, watch = data_page
    first = export_once(page)
    assert zipfile.ZipFile(first.path()).testzip() is None
    assert first.suggested_filename.startswith("omoikane-export-") and first.suggested_filename.endswith(".zip")
    expect(page.locator("#export-button")).to_be_enabled(timeout=3000)  # well before the 15 s hold of other forms
    expect(page.locator("#export-status")).to_contain_text("ダウンロードを始めました")
    second = export_once(page)
    assert zipfile.ZipFile(second.path()).testzip() is None
    assert page.url == live.base + "/data"  # the screen did not move
    assert not (live.data_dir / "tmp").exists() or list((live.data_dir / "tmp").iterdir()) == []
    watch.assert_clean(page)


def test_t6_17_a_double_click_makes_one_export(live, data_page, monkeypatch):
    page, _ = data_page
    calls = []
    real = backup.export_zip
    monkeypatch.setattr(backup, "export_zip", lambda s: (calls.append(1), real(s))[1])
    with page.expect_download():
        page.dblclick("#export-button")
    expect(page.locator("#export-button")).to_be_enabled(timeout=3000)
    assert len(calls) == 1


def hold_the_start_signal(page):
    """The file answer is immediate (a stub), but /data/export-state says "waiting" until the
    test lets it say "started". (While a real response is held back, Playwright itself stops
    answering page calls, so the "ZIP is being built" state is reproduced this way.)"""
    state = {"v": "waiting"}
    page.route("**/data/export", lambda route: route.fulfill(
        status=200, body=b"PK", headers={"Content-Type": "application/zip",
                                         "Content-Disposition": 'attachment; filename="x.zip"'}))
    page.route("**/data/export-state*", lambda route: route.fulfill(status=200, body=state["v"],
                                                                     headers={"Content-Type": "text/plain"}))
    return state


def test_t6_17_while_the_zip_is_built_the_rest_of_the_screen_works(live, data_page):
    page, _ = data_page
    state = hold_the_start_signal(page)
    page.click("#export-button")
    expect(page.locator("#export-button")).to_be_disabled()
    expect(page.locator("#export-button")).to_have_text("書き出し中…")
    page.fill("#search-q", "dl1")  # the sidebar search is not held up
    expect(page.locator("#list-area")).to_contain_text("dl1")
    expect(page.locator("#list-area")).not_to_contain_text("dl0")
    state["v"] = "started"
    expect(page.locator("#export-button")).to_be_enabled(timeout=3000)
    expect(page.locator("#export-button")).to_have_text("全ページを書き出す（ZIP）")
    expect(page.locator("#export-status")).to_contain_text("ダウンロードを始めました")


def test_t6_17_if_nothing_ever_answers_the_button_comes_back(live, make_page):
    bh.fill(live.settings, 2, "t")
    page, _ = make_page()
    page.clock.install()
    page.goto(live.base + "/data")
    hold_the_start_signal(page)
    page.click("#export-button")
    expect(page.locator("#export-button")).to_be_disabled()
    page.clock.run_for(125000)
    expect(page.locator("#export-button")).to_be_enabled()
    expect(page.locator("#export-status")).to_contain_text("応答がありませんでした")


def test_t6_17_the_unsaved_changes_warning_still_works_after_a_download(live, data_page):
    page, watch = data_page
    export_once(page)
    expect(page.locator("#export-button")).to_be_enabled(timeout=3000)
    page.evaluate("document.body.setAttribute('data-unsaved', '1')")
    # the page's beforeunload handler asks to stop the leaving (it does not, if `skip` was set)
    assert page.evaluate("(() => { const e = new Event('beforeunload', {cancelable: true});"
                         " window.dispatchEvent(e); return e.defaultPrevented; })()") is True


def test_t6_17_a_lost_login_is_reported_and_nothing_stays_held(live, data_page):
    page, _ = data_page
    conn = db.connect(live.data_dir / "notes.db")
    with conn:
        conn.execute("DELETE FROM sessions")
    conn.close()
    page.click("#export-button")
    expect(page.locator("#session-banner")).to_be_visible()
    expect(page.locator("#export-button")).to_be_enabled()
    assert page.url == live.base + "/data"


def test_t6_17_the_backup_button_makes_a_file_and_lists_it(live, data_page):
    page, _ = data_page
    page.click("button:has-text('バックアップを作る')")
    expect(page.locator("#made-notice")).to_contain_text("バックアップを作りました")
    expect(page.locator(".data-table tbody tr")).to_have_count(1)
    assert len(list(live.settings.backups_dir.glob("notes-*.db"))) == 1


def test_t6_17_an_export_interrupted_by_the_client_leaves_no_file(live, make_page):
    import httpx
    import authhelp
    conn = db.connect(live.data_dir / "notes.db")
    import os
    from omoikane import pages
    for i in range(12):  # about 12 MB that does not compress: the response is far bigger than the socket buffers
        pages.create(conn, title=f"big{i}", body=os.urandom(500_000).hex(), author=None, type_="未分類")
    conn.close()
    with httpx.Client(base_url=live.base, follow_redirects=False) as c:
        r = c.post("/login", data={"password": authhelp.TEST_PASSWORD}, headers={"Origin": live.base})
        c.headers["Cookie"] = authhelp.cookie_from(r)
        with c.stream("POST", "/data/export", data={"dl_token": "abcdef0123456789"}, headers={"Origin": live.base}) as resp:
            assert resp.status_code == 200
            next(resp.iter_bytes(1024))
        # the connection is closed here, in the middle of the file
    import time
    tmp = live.data_dir / "tmp"
    for _ in range(100):
        if not tmp.exists() or not list(tmp.iterdir()):
            break
        time.sleep(0.1)
    assert not tmp.exists() or list(tmp.iterdir()) == []
