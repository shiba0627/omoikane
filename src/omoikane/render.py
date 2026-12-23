"""Markdown -> sanitized HTML (IMPLEMENTATION.md 2.8).

Math is emitted with its delimiters included, as the text of
``<span class="math-inline">`` / ``<div class="math-block">``; app.js strips them
before calling katex.render and restores the original text on failure.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

import nh3
from markdown_it import MarkdownIt
from mdit_py_plugins.dollarmath import dollarmath_plugin

LANGUAGES = frozenset(
    """python py javascript js typescript ts jsx tsx bash sh shell zsh powershell ps1 bat
    json yaml yml toml ini sql html xml css scss markdown md text txt diff c cpp csharp cs java
    kotlin swift go rust ruby php perl r lua haskell dockerfile makefile latex tex csv""".split()
)

TAGS = {
    "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote",
    "pre", "code", "em", "strong", "del", "s", "a", "table", "thead", "tbody", "tfoot", "tr",
    "th", "td", "caption", "details", "summary", "span", "div", "sup", "sub", "kbd", "mark",
    "abbr", "dl", "dt", "dd", "b", "i", "u",
}
ATTRIBUTES = {
    "a": {"href", "title", "target"},
    "th": {"align", "colspan", "rowspan"},
    "td": {"align", "colspan", "rowspan"},
    "ol": {"start"},
    "details": {"open"},
    "abbr": {"title"},
}
ALLOWED_CLASSES = {
    "span": {"math-inline"},
    "div": {"math-block"},
    "code": {f"language-{lang}" for lang in LANGUAGES},
}
URL_OK = re.compile(r"^(https?://|mailto:|#)", re.IGNORECASE)
EXTERNAL = re.compile(r"^https?://", re.IGNORECASE)


def _attr_filter(tag: str, attr: str, value: str) -> str | None:
    if tag == "a" and attr == "href":
        return value if URL_OK.match(value.strip()) else None
    if tag == "a" and attr == "target":
        return "_blank" if value == "_blank" else None
    return value


# --- math -----------------------------------------------------------------

def _inline_html(content: str, markup: str) -> str:
    close = {"$": "$", "\\(": "\\)"}[markup]
    return f'<span class="math-inline">{html.escape(markup + content + close, quote=False)}</span>'


def _block_html(content: str, markup: str) -> str:
    close = {"$$": "$$", "\\[": "\\]"}[markup]
    return f'<div class="math-block">{html.escape(markup + content + close, quote=False)}</div>\n'


def _bracket_inline(state, silent: bool) -> bool:
    src, pos = state.src, state.pos
    if not src.startswith("\\(", pos):
        return False
    end = src.find("\\)", pos + 2)
    if end == -1 or end == pos + 2:
        return False
    if not silent:
        tok = state.push("math_inline_br", "", 0)
        tok.content = src[pos + 2 : end]
        tok.markup = "\\("
    state.pos = end + 2
    return True


def _bracket_block(state, start: int, end: int, silent: bool) -> bool:
    if state.sCount[start] - state.blkIndent >= 4:
        return False
    first = state.src[state.bMarks[start] + state.tShift[start] : state.eMarks[start]]
    if not first.startswith("\\["):
        return False
    rest = first[2:]
    lines = [rest]
    nxt = start
    found = False
    if "\\]" in rest:
        before, after = rest.split("\\]", 1)
        if after.strip():
            return False
        lines, found = [before], True
    else:
        while not found:
            nxt += 1
            if nxt >= end:
                return False
            line = state.src[state.bMarks[nxt] : state.eMarks[nxt]]
            if "\\]" in line:
                before, after = line.split("\\]", 1)
                if after.strip():
                    return False
                lines.append(before)
                found = True
            else:
                lines.append(line)
    if silent:
        return True
    tok = state.push("math_block_br", "div", 0)
    tok.content = "\n".join(lines)
    tok.markup = "\\["
    tok.map = [start, nxt + 1]
    state.line = nxt + 1
    return True


# --- external images become links -------------------------------------------

def _image(self, tokens, idx, options, env):
    tok = tokens[idx]
    src = tok.attrGet("src") or ""
    alt = tok.content or src
    target = ' target="_blank"' if EXTERNAL.match(src.strip()) else ""
    return f'<a href="{html.escape(src)}"{target}>画像：{html.escape(alt, quote=False)}</a>'


def _link_open(self, tokens, idx, options, env):
    tok = tokens[idx]
    href = tok.attrGet("href") or ""
    if EXTERNAL.match(href.strip()):
        tok.attrSet("target", "_blank")
    return self.renderToken(tokens, idx, options, env)


# --- <a> written as raw HTML in the body (IMPLEMENTATION.md 2.8 item 6) -------
# Done on the tokens BEFORE sanitizing; nothing is added to the HTML afterwards.
# Only the start tags of <a> are rewritten, found with html.parser.

class _StartTags(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.found: list[tuple[tuple[int, int], str, list]] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.found.append((self.getpos(), self.get_starttag_text(), attrs))


def _a_tag(attrs: list, external: bool) -> str:
    parts = ["a"]
    for name, value in attrs:
        if name == "target":
            continue
        parts.append(name if value is None else f'{name}="{html.escape(value, quote=True)}"')
    if external:
        parts.append('target="_blank"')
    return "<" + " ".join(parts) + ">"


def _fix_anchors(content: str) -> str:
    parser = _StartTags()
    parser.feed(content)
    parser.close()
    if not parser.found:
        return content
    starts = [0]
    for line in content.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    out, last = [], 0
    for (row, col), text, attrs in parser.found:
        begin = starts[row - 1] + col
        if content[begin : begin + len(text)] != text:
            continue
        href = next((v for k, v in attrs if k == "href" and v), "")
        external = bool(EXTERNAL.match(href.strip()))
        if not external and not any(k == "target" for k, _ in attrs):
            continue
        out.append(content[last:begin])
        out.append(_a_tag(attrs, external))
        last = begin + len(text)
    out.append(content[last:])
    return "".join(out)


def _raw_html_links(state) -> None:
    for tok in state.tokens:
        if tok.type == "html_block":
            tok.content = _fix_anchors(tok.content)
        elif tok.type == "inline" and tok.children:
            for child in tok.children:
                if child.type == "html_inline":
                    child.content = _fix_anchors(child.content)


def first_heading(text: str) -> str | None:
    """Plain text of the first heading, found from the Markdown structure (not inside code)."""
    tokens = _MD.parse(text)
    for i, tok in enumerate(tokens):
        if tok.type == "heading_open" and i + 1 < len(tokens):
            parts = [c.content for c in (tokens[i + 1].children or [])
                     if c.type in ("text", "code_inline")]
            heading = " ".join("".join(parts).split())
            if heading:
                return heading
    return None


def _build() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    md.use(dollarmath_plugin, allow_space=False, allow_digits=False, allow_labels=False)
    md.add_render_rule("math_inline", lambda s, t, i, o, e: _inline_html(t[i].content, "$"))
    md.add_render_rule("math_block", lambda s, t, i, o, e: _block_html(t[i].content, "$$"))
    md.inline.ruler.before("escape", "math_bracket_inline", _bracket_inline)
    md.block.ruler.before("fence", "math_bracket_block", _bracket_block,
                          {"alt": ["paragraph", "reference", "blockquote", "list"]})
    md.add_render_rule("math_inline_br", lambda s, t, i, o, e: _inline_html(t[i].content, "\\("))
    md.add_render_rule("math_block_br", lambda s, t, i, o, e: _block_html(t[i].content, "\\["))
    md.add_render_rule("image", _image)
    md.add_render_rule("link_open", _link_open)
    md.core.ruler.push("raw_html_links", _raw_html_links)
    return md


_MD = _build()


def _heading_text(inline_token) -> str:
    """Characters of a heading without the Markdown marks (bold, links...)."""
    parts = [c.content for c in (inline_token.children or []) if c.type in ("text", "code_inline")]
    return "".join(parts).strip()


def _drop_title_heading(tokens: list, title: str) -> list:
    """SPEC 5.8.1: when the first block is an h1 whose text equals the title, leave it out of the
    display only. Blank lines make no token, so tokens[0] is the first element of the body."""
    if (len(tokens) >= 3 and tokens[0].type == "heading_open" and tokens[0].tag == "h1"
            and tokens[1].type == "inline" and tokens[2].type == "heading_close"
            and _heading_text(tokens[1]) == title.strip()):
        return tokens[3:]
    return tokens


def render_markdown(text: str, title: str | None = None) -> str:
    """HTML of Markdown text. With `title` (Markdown pages' display only), a first h1 equal to it is left out."""
    if title is None:
        raw = _MD.render(text)
    else:
        env: dict = {}
        tokens = _drop_title_heading(_MD.parse(text, env), title)
        raw = _MD.renderer.render(tokens, _MD.options, env)
    return nh3.clean(
        raw,
        tags=TAGS,
        attributes=ATTRIBUTES,
        allowed_classes=ALLOWED_CLASSES,
        url_schemes={"http", "https", "mailto"},
        link_rel="noopener noreferrer",
        attribute_filter=_attr_filter,
        strip_comments=True,
    )


# --- isolated HTML delivery (SPEC 7.1, IMPLEMENTATION 2.10) ---------------------------------

# Exactly the header of SPEC.md 7.1 item 3. Tests compare it with their own copy of the text.
RAW_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; "
    "font-src data:; form-action 'none'; base-uri 'none'; "
    "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox"
)
RAW_HEADERS = {
    "Content-Security-Policy": RAW_CSP,
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-DNS-Prefetch-Control": "off",
    "Cache-Control": "no-store",
}
# The same value for the <iframe> that shows an isolated page. No allow-same-origin.
IFRAME_SANDBOX = "allow-scripts allow-popups allow-popups-to-escape-sandbox"

_URL_STRIP = re.compile(r"[\t\n\r]")
_EXTERNAL_URL = re.compile(r"(?:https?:|//)", re.IGNORECASE)


def is_external_url(url: str) -> bool:
    """http:, https: and protocol-relative URLs, as a browser would read them.

    Browsers drop tabs and newlines anywhere in a URL, ignore leading control characters and
    spaces, and treat a backslash as a slash, so the same is done here before looking.
    """
    s = _URL_STRIP.sub("", url).lstrip("".join(chr(c) for c in range(0x21))).replace("\\", "/")
    return _EXTERNAL_URL.match(s) is not None


class _RawTags(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.found: list[tuple[tuple[int, int], str, str, list]] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("a", "link"):
            self.found.append((self.getpos(), tag, self.get_starttag_text(), attrs))


def _external_anchor(attrs: list) -> str:
    parts = ["a"]
    for name, value in attrs:
        if name in ("target", "rel"):
            continue
        parts.append(name if value is None else f'{name}="{html.escape(value, quote=True)}"')
    parts.append('target="_blank"')
    parts.append('rel="noopener noreferrer"')
    return "<" + " ".join(parts) + ">"


def prepare_raw(source: str) -> str:
    """The stored HTML as it is sent: external <link> removed, external <a> opens in a new tab.

    Only the start tags that are changed are touched; the rest of the text is kept as it is.
    """
    parser = _RawTags()
    parser.feed(source)
    parser.close()
    if not parser.found:
        return source
    starts = [0]
    for line in source.split("\n")[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    out, last = [], 0
    for (row, col), tag, text, attrs in parser.found:
        href = next((v for k, v in attrs if k == "href" and v is not None), "")
        if not is_external_url(href):
            continue
        begin = starts[row - 1] + col
        if source[begin : begin + len(text)] != text:
            continue
        out.append(source[last:begin])
        if tag == "a":
            out.append(_external_anchor(attrs))
        last = begin + len(text)
    out.append(source[last:])
    return "".join(out)


_SKIP_TEXT = {"script", "style", "template", "noscript", "title"}
_BREAK = {
    "p", "div", "section", "article", "header", "footer", "nav", "main", "aside", "h1", "h2",
    "h3", "h4", "h5", "h6", "li", "ul", "ol", "dl", "dt", "dd", "table", "thead", "tbody",
    "tfoot", "tr", "td", "th", "caption", "pre", "blockquote", "br", "hr", "details", "summary",
    "figure", "figcaption", "form", "fieldset", "address", "option", "body", "html",
}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.depth = {t: 0 for t in _SKIP_TEXT}

    def _skipping(self) -> bool:
        return any(self.depth.values())

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TEXT:
            self.depth[tag] += 1
        elif tag in _BREAK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if tag in _BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TEXT:
            self.depth[tag] = max(0, self.depth[tag] - 1)
        elif tag in _BREAK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skipping():
            self.parts.append(data)


def html_to_text(source: str) -> str:
    """The sentences of an HTML page, for search: no tags, CSS, scripts or titles."""
    parser = _Text()
    parser.feed(source)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)
