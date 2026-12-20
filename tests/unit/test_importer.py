"""Stage 3-1: reading, front matter, and the body staying unchanged (T3-01 .. T3-04)."""
import pytest

from omoikane import importer
from omoikane.importer import ImportError_, decode_bytes, normalize_body, parse_markdown

from pathlib import Path

FIX = Path(__file__).parent.parent / "fixtures"


def fm(block: str, body: str = "\n本文\n") -> str:
    return f"---\n{block}\n---\n{body}"


@pytest.mark.parametrize("value", ["2026", "007", "1.10", "Yes", "true", "null", "~", "0x1F", "1e3", "2026-12-19"])
def test_values_stay_as_written(value):
    d = parse_markdown(fm(f"title: {value}\nauthor: {value}"))
    assert d["title"] == value and d["author"] == value and d["notes"] == []


def test_empty_values_are_absent():
    d = parse_markdown(fm("title:\nauthor:\ntype:\ncreated:", "# 見出し\n"))
    assert d["title"] == "見出し" and d["author"] == "" and d["types"] == [] and d["notes"] == []


@pytest.mark.parametrize("src,key,want", [
    ("type: Q&A", "types", ["Q&A"]),
    ("title: R&Dの調査", "title", "R&Dの調査"),
    ("title: A * B", "title", "A * B"),
    ("title: 'x &a y'", "title", "x &a y"),
])
def test_ampersand_and_star_are_not_aliases(src, key, want):
    d = parse_markdown(fm(src))
    assert d[key] == want and d["notes"] == []


def test_real_alias_is_broken():
    text = fm("a: &x [1]\ntitle: *x")
    d = parse_markdown(text)
    assert d["body"] == text and any("壊れている" in n for n in d["notes"])


def test_billion_laughs_is_refused():
    block = "a: &a [x,x,x,x,x,x,x,x,x]\nb: &b [*a,*a,*a,*a,*a,*a,*a,*a,*a]\nc: &c [*b,*b,*b,*b,*b,*b,*b,*b,*b]\ntitle: *c"
    d = parse_markdown(fm(block))
    assert any("壊れている" in n for n in d["notes"])


def test_basic_fixture():
    text = importer.normalize_body((FIX / "basic.md").read_text(encoding="utf-8"))
    d = parse_markdown(text, filename="basic.md")
    assert (d["title"], d["author"], d["types"], d["created_at"]) == ("鶏むね肉の作り置き3種", "Muse", ["自炊"], "2026-12-19")
    assert d["body"].startswith("\n# 鶏むね肉") and "title:" not in d["body"] and d["notes"] == []


def test_no_front_matter_title_order():
    assert parse_markdown("本文\n\n## 二番目\n")["title"] == "二番目"
    assert parse_markdown("本文だけ", filename="メモ.md")["title"] == "メモ"
    assert parse_markdown("本文だけ")["title"] == "無題"
    assert parse_markdown("```\n# コード内\n```\n\n# **本物** です")["title"] == "本物 です"


def test_unknown_type_created_unsupported():
    d = parse_markdown(fm("type: ゲーム\ncreated: 昨日\ntags: [a]\nmood: ok"))
    joined = "".join(d["notes"])
    # an unknown kind is kept by name for the confirmation screen; nothing says it became 未分類
    assert d["types"] == ["ゲーム"] and "ゲーム" not in joined and "未分類" not in joined and "昨日" in joined
    assert "tags" in joined and "mood" in joined and d["created_at"] != "昨日"


def test_non_string_value_is_noted():
    d = parse_markdown(fm("title: [a, b]"), filename="f.md")
    assert d["title"] == "f" and any("title" in n for n in d["notes"])


@pytest.mark.parametrize("created", ["2026-12-19", "2026-12-19T10:00:00+09:00", "2026-12-19 10:00:00"])
def test_valid_created_kept_as_written(created):
    assert parse_markdown(fm(f"created: {created}"))["created_at"] == created


def test_broken_front_matter_is_body_and_not_a_title():
    # The line before the closing --- would be read as a setext heading.
    text = "---\ntitle: 視線入力: 比較\n---\n\n本文\n"
    d = parse_markdown(text, filename="memo.md")
    assert d["body"] == text and d["title"] == "memo"
    assert any("壊れている" in n for n in d["notes"])
    d2 = parse_markdown("---\ntitle: 視線入力: 比較\n---\n\n# 本当の見出し\n")
    assert d2["title"] == "本当の見出し"


def test_front_matter_too_big_is_body():
    text = "---\ntitle: x\nnote: " + "a" * 17000 + "\n---\n本文"
    d = parse_markdown(text)
    assert d["body"] == text and any("16KB" in n for n in d["notes"])


@pytest.mark.parametrize("text", [
    "---\n\n本文\n\n---\n続き\n",           # horizontal rules, not front matter
    "---\n# 見出し\n---\n本文\n",
    "---\n---\n本文\n",
    "---\nただの本文\n",                      # no closing line
    "本文\n\n---\ntitle: x\n---\n",           # not at the top
    "----\ntitle: x\n----\n",
])
def test_t3_03_rules_keep_the_text(text):
    d = parse_markdown(text)
    assert d["body"] == text and d["notes"] == []


def test_title_not_taken_from_inside_a_rule_block():
    # the text between the rules is not a heading candidate; "続き" is plain text, so no title
    assert parse_markdown("---\n\n見出しではない\n\n---\n続き\n")["title"] == "無題"
    assert parse_markdown("---\n\n見出しではない\n\n---\n# 続き\n")["title"] == "続き"


def test_t3_04_bom_crlf():
    text = decode_bytes((FIX / "bom_crlf.md").read_bytes())
    assert "\ufeff" not in text and "\r" not in text
    d = parse_markdown(text)
    assert d["title"] == "BOM付き" and d["types"] == ["学習"]
    assert d["body"] == "\n# 見出し\n本文です。\n"


def test_t3_04_sjis_is_an_error():
    with pytest.raises(ImportError_, match="UTF-8"):
        decode_bytes((FIX / "sjis.md").read_bytes())


def test_filename_checks():
    assert importer.check_filename("C:\\x\\a.MD") == "a.MD"
    for ok in ("a.md", "a.markdown", "a.txt", "a.html", "a.HTM"):
        importer.check_filename(ok)
    assert importer.format_of_filename("a.HTM") == "html" and importer.format_of_filename("a.md") == "markdown"
    for bad in ("a.pdf", "a", "a.md.exe"):
        with pytest.raises(ImportError_, match="拡張子"):
            importer.check_filename(bad)


@pytest.mark.parametrize("text,want", [
    ("<!DOCTYPE html>\n<p>", True), ("  \n<html lang=ja>", True), ("<HTML>", True),
    ("# md\n<html>", False), ("<htmlish>", True), ("text <html>", False),
])
def test_paste_html_detection(text, want):
    assert importer.looks_like_html(text) is want


# --- the body must not change except LF, BOM, and the front matter block ----------

NASTY = [
    "",
    "\n\n先頭に空行\n\n\n",
    "行末に空白   \n全角空白　\n\t\tタブ\n",
    "# 見出し\r\n本文\rCR単独\nLF\r\n\r\n末尾なし",
    "表\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n---\n\n罫線の後\n",
    "```\n---\ntitle: x\n---\n```\n",
    "<script>alert(1)</script>\n<a href=\"https://e.com\">x</a>\n$a_1$ と $399 と \\(x\\) \\\\ \\[y\\]\n",
    "* 箇条\n  * 入れ子\n\n> 引用\n\n[参照]: https://example.com\n",
]
FRONT = "---\ntitle: T\nauthor: A\ntype: 自炊\nextra: 1\n---\n"


@pytest.mark.parametrize("body", NASTY)
def test_body_is_unchanged_without_front_matter(body):
    expected = body.replace("\r\n", "\n").replace("\r", "\n")
    d = parse_markdown(normalize_body(body))
    assert d["body"] == expected


@pytest.mark.parametrize("body", NASTY)
def test_body_is_unchanged_after_front_matter(body):
    expected = body.replace("\r\n", "\n").replace("\r", "\n")
    d = parse_markdown(normalize_body((FRONT + body).replace("\n", "\r\n", 3)))
    assert d["body"] == expected and d["title"] == "T"


@pytest.mark.parametrize("body", NASTY)
def test_body_is_unchanged_from_file_bytes(body):
    expected = body.replace("\r\n", "\n").replace("\r", "\n")
    assert parse_markdown(decode_bytes(body.encode("utf-8")))["body"] == expected
    assert parse_markdown(decode_bytes(b"\xef\xbb\xbf" + body.encode("utf-8")))["body"] == expected


def test_join_for_append():
    j = importer.pages.join_for_append
    assert j("a", "b") == "a\n\nb" and j("a\n", "b") == "a\n\nb"
    assert j("a\n\n", "b") == "a\n\nb" and j("a\n\n\n", "b") == "a\n\n\nb" and j("", "b") == "\n\nb"
