"""Reads the import form while it arrives, checking sizes on the way.

Starlette's own form parser accepts files of any size before returning, so the multipart
body is parsed here instead. A file over the limit is thrown away as it streams in; the
other files continue.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Request
from python_multipart.multipart import MultipartParser, parse_options_header

from .importer import MAX_FILE_BYTES, MAX_FILES

MAX_TOTAL = MAX_FILES * MAX_FILE_BYTES + 1024 * 1024
MAX_PARTS = MAX_FILES + 10


@dataclass
class Upload:
    name: str
    data: bytes | None = None
    error: str | None = None


@dataclass
class ImportForm:
    paste: str | None = None
    paste_error: str | None = None
    files: list[Upload] = field(default_factory=list)
    error: str | None = None
    status: int = 400


class _Part:
    def __init__(self) -> None:
        self.headers: dict[bytes, bytes] = {}
        self.field = b""
        self.value = b""
        self.name = ""
        self.filename: str | None = None
        self.buf: bytearray | None = bytearray()
        self.size = 0
        self.skip = False


def _too_large() -> ImportForm:
    return ImportForm(error="送られたデータが大きすぎます。", status=413)


async def read_import_form(request: Request) -> ImportForm:
    media, options = parse_options_header(request.headers.get("content-type", ""))
    boundary = options.get(b"boundary")
    if media != b"multipart/form-data" or not boundary:
        return ImportForm(error="送信の形式が正しくありません。")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_TOTAL:
        return _too_large()

    form = ImportForm()
    current: list[_Part] = []
    state = {"files": 0, "parts": 0}

    def begin():
        current.append(_Part())
        state["parts"] += 1

    def header_field(data, start, end):
        current[-1].field += data[start:end]

    def header_value(data, start, end):
        current[-1].value += data[start:end]

    def header_end():
        p = current[-1]
        p.headers[p.field.lower()] = p.value
        p.field = p.value = b""

    def headers_finished():
        p = current[-1]
        _, opts = parse_options_header(p.headers.get(b"content-disposition", b""))
        p.name = opts.get(b"name", b"").decode("utf-8", "replace")
        if b"filename" in opts:
            p.filename = opts[b"filename"].decode("utf-8", "replace")
        if p.filename is not None and p.name == "files":
            state["files"] += 1
            if state["files"] > MAX_FILES:
                p.skip = True
        elif p.name != "paste" or state["parts"] > MAX_PARTS:
            p.skip = True
        if p.skip:
            p.buf = None

    def part_data(data, start, end):
        p = current[-1]
        if p.skip or p.buf is None:
            return
        p.size += end - start
        if p.size > MAX_FILE_BYTES:
            p.buf = None
        else:
            p.buf += data[start:end]

    def part_end():
        p = current.pop()
        if p.name == "paste" and p.filename is None:
            if p.buf is None:
                form.paste_error = "貼り付けた文章が5MBを超えています。"
            else:
                try:
                    form.paste = bytes(p.buf).decode("utf-8")
                except UnicodeDecodeError:
                    form.paste_error = "貼り付けた文章をUTF-8として読めません。"
        elif p.name == "files" and p.filename is not None:
            if p.filename == "" and p.size == 0:
                return  # no file chosen
            if p.skip:
                form.files.append(Upload(p.filename, error=f"1回に取り込めるのは{MAX_FILES}ファイルまでです。"))
            elif p.buf is None:
                form.files.append(Upload(p.filename, error="5MBを超えています。"))
            else:
                form.files.append(Upload(p.filename, data=bytes(p.buf)))

    parser = MultipartParser(boundary, {
        "on_part_begin": begin, "on_header_field": header_field, "on_header_value": header_value,
        "on_header_end": header_end, "on_headers_finished": headers_finished,
        "on_part_data": part_data, "on_part_end": part_end,
    })
    total = 0
    try:
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_TOTAL:
                return _too_large()
            parser.write(chunk)
        parser.finalize()
    except Exception:
        return ImportForm(error="送信の形式が正しくありません。")
    return form
