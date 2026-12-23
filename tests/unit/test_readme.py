"""v1.2 9-5: README.md (T9-61)."""
import re
from pathlib import Path

ROOT = Path(__file__).parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")


def section(title: str) -> str:
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", README, re.S | re.M)
    assert m, title
    return m.group(1)


def test_t9_61_what_it_is_and_the_origin_of_the_name():
    what, name = section("どんなアプリか"), section("名前の由来")
    assert "自分のPCに" in what and "種類" in what and "Markdown" in what
    assert "戸隠神社中社" in name and "天八意思兼命" in name
    # placed after the opening paragraph and before "使う前に"
    assert README.index("## どんなアプリか") < README.index("## 名前の由来") < README.index("## 使う前に")


def test_t9_61_no_personal_names():
    assert "@" not in README                                        # no e-mail address
    assert not re.search(r"C:\\Users\\(?!（)", README)               # only the placeholder form of the path
    for host in re.findall(r"[\w-]+\.[\w-]+\.ts\.net", README):      # only placeholder host names
        assert host.startswith("（"), host
    for word in (Path.home().name.lower(), "shiba", "gmail"):    # this PC's user name is read at run time, not written here
        assert word not in README.lower()
    assert not re.search(r"https?://[\w-]+\.ts\.net", README)


def test_t9_61_license_section_lists_the_icon_parts():
    lic = section("ライセンス")
    for name in ("HTMX", "KaTeX", "pystray", "LGPL-3.0", "Pillow", "MIT-CMU"):
        assert name in lic, name
    assert "改変せず" in lic and "依存" in lic


def test_v12_usage_is_written():
    for heading in ("常駐アイコン", "ホーム画面", "ゴミ箱を空にする"):
        section(heading)
    assert "元に戻せません" in section("ゴミ箱を空にする") and "バックアップ" in section("ゴミ箱を空にする")
    assert "pythonw.exe" in README and "EdgeかChrome以外" in README
    assert README.startswith("# Omoikane（思兼）\n\n- 版：v1.2\n")
