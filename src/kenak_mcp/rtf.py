"""(Vendored from adapt-mcp.) Minimal RTF → paragraphs + tables reader, tuned for ADAPT reports.

ADAPT writes its reports (YDRE.RTF, APOX.RTF, ...) as RTF with Greek text either as
\\uN unicode escapes (with a 1-char \\'xx fallback) or as \\'xx bytes in the font's
charset (\\fcharset161 = Greek = cp1253). Tables use the standard
\\trowd ... \\cell ... \\row structure. striprtf flattens tables, so this small
tokenizer keeps the cell structure, which is what the calculation results live in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_TOKEN_RE = re.compile(
    rb"\\([a-zA-Z]+)(-?\d+)? ?"      # control word with optional numeric parameter
    rb"|\\'([0-9a-fA-F]{2})"          # hex escaped byte
    rb"|\\([^a-zA-Z'])"               # control symbol (\\{, \\}, \\\\, \\~, \\-, \\*, ...)
    rb"|([{}])"                       # group delimiters
    rb"|([\r\n]+)"                    # raw newlines are ignored by RTF
    rb"|([^\\{}\r\n]+)"               # plain text run
)

# Destinations whose content is not document text.
_SKIP_DESTINATIONS = {
    b"fonttbl", b"colortbl", b"stylesheet", b"info", b"pict", b"object", b"themedata", b"datastore",
    b"latentstyles", b"listtable", b"listoverridetable", b"revtbl", b"rsidtbl", b"generator",
    b"xmlnstbl", b"filetbl", b"header", b"footer", b"headerl", b"headerr", b"headerf",
    b"footerl", b"footerr", b"footerf", b"fldinst", b"bkmkstart", b"bkmkend", b"shppict", b"nonshppict",
    b"blipuid", b"userprops", b"pgdsctbl", b"mmathPr", b"wgrffmtfilter",
}
_CHARSET_CODEPAGE = {0: "cp1252", 161: "cp1253", 162: "cp1254", 238: "cp1250", 204: "cp1251", 2: "symbol"}

# Adobe Symbol font → Unicode for the characters ADAPT uses in formulas (Greek letters, rules, operators).
_SYMBOL = dict(zip(
    "ABGDEZHQIKLMNXOPRSTUFCYWabgdezhqiklmnxoprstufcywjV",
    "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩαβγδεζηθικλμνξοπρστυφχψωϕς",
))
_SYMBOL_HIGH = {0xB0: "°", 0xB1: "±", 0xB2: "″", 0xB3: "≥", 0xA3: "≤", 0xB4: "×", 0xB8: "÷", 0xB9: "≠", 0xBB: "≈",
                0xBE: "—", 0xBC: "…", 0xD6: "√", 0xE5: "∑", 0xF2: "∫", 0xA5: "∞", 0xB6: "∂", 0xD7: "·", 0xAE: "→"}


def _decode(raw: bytes, codepage: str) -> str:
    if codepage != "symbol":
        return raw.decode(codepage, errors="replace")
    out = []
    for byte in raw:
        ch = chr(byte)
        out.append(_SYMBOL.get(ch) or _SYMBOL_HIGH.get(byte) or (ch if byte < 0x80 else "?"))
    return "".join(out)


@dataclass
class _State:
    skip: bool = False
    uc: int = 1
    font: int | None = None


@dataclass
class RtfDocument:
    blocks: list[dict[str, Any]] = field(default_factory=list)

    @property
    def tables(self) -> list[list[list[str]]]:
        return [b["rows"] for b in self.blocks if b["type"] == "table"]

    @property
    def paragraphs(self) -> list[str]:
        return [b["text"] for b in self.blocks if b["type"] == "paragraph"]


def _font_codepages(data: bytes) -> dict[int, str]:
    pages: dict[int, str] = {}
    match = re.search(rb"\{\\fonttbl(.*?)\}\s*(?:\{\\colortbl|\{\\stylesheet|\{\\\*)", data, re.S)
    if not match:
        return pages
    for fnum, body in re.findall(rb"\{\\f(\d+)([^{}]*)\}", match.group(1)):
        cs = re.search(rb"\\fcharset(\d+)", body)
        if cs and int(cs.group(1)) in _CHARSET_CODEPAGE:
            pages[int(fnum)] = _CHARSET_CODEPAGE[int(cs.group(1))]
        elif re.search(rb"symbol|wingdings", body, re.I):
            pages[int(fnum)] = "symbol"
    return pages


def parse_rtf(data: bytes) -> RtfDocument:
    """Parse RTF bytes into paragraphs and tables (rows of cell strings)."""
    default_cp = "cp1253"
    if m := re.search(rb"\\ansicpg(\d+)", data[:4096]):
        default_cp = f"cp{int(m.group(1))}"
    font_cp = _font_codepages(data)

    doc = RtfDocument()
    stack: list[_State] = []
    state = _State()
    text: list[str] = []          # current paragraph / cell text
    pending_bytes = bytearray()   # \'xx bytes waiting to be decoded together
    row: list[str] = []
    table: list[list[str]] = []
    in_table = False
    skip_chars = 0                # fallback chars to drop after \uN
    expect_dest = False           # just saw \* or '{' → next control word may be a destination

    def codepage() -> str:
        return font_cp.get(state.font, default_cp) if state.font is not None else default_cp

    def flush_bytes() -> None:
        if pending_bytes:
            text.append(_decode(bytes(pending_bytes), codepage()))
            pending_bytes.clear()

    def take_text() -> str:
        flush_bytes()
        value = "".join(text)
        text.clear()
        return re.sub(r"[ \t\u00a0]+", " ", value).strip()

    def end_paragraph() -> None:
        nonlocal in_table, table
        value = take_text()
        if in_table:
            # \par inside a table cell: keep as line break within the cell
            if value:
                text.append(value + "\n")
            return
        if table:
            doc.blocks.append({"type": "table", "rows": table})
            table = []
        if value:
            doc.blocks.append({"type": "paragraph", "text": value})

    for m in _TOKEN_RE.finditer(data):
        word, param, hexbyte, symbol, brace, _newline, plain = m.groups()
        if brace == b"{":
            flush_bytes()
            stack.append(_State(state.skip, state.uc, state.font))
            expect_dest = True
            continue
        if brace == b"}":
            flush_bytes()
            state = stack.pop() if stack else _State()
            expect_dest = False
            continue
        if state.skip:
            if word is not None:
                expect_dest = False
            continue
        if word is not None:
            name = word
            flush_bytes()  # pending \'xx bytes belong before whatever this control word emits
            if expect_dest and (name in _SKIP_DESTINATIONS):
                state.skip = True
                expect_dest = False
                continue
            expect_dest = False
            if name == b"u" and param is not None:
                flush_bytes()
                code = int(param)
                if code < 0:
                    code += 65536
                text.append(chr(code))
                skip_chars = state.uc
            elif name == b"uc" and param is not None:
                state.uc = int(param)
            elif name == b"f" and param is not None:
                flush_bytes()
                state.font = int(param)
            elif name in (b"par", b"sect", b"page"):
                end_paragraph()
            elif name in (b"line",):
                text.append("\n")
            elif name == b"tab":
                text.append("\t")
            elif name == b"intbl":
                in_table = True
            elif name == b"cell" or name == b"nestcell":
                row.append(take_text())
            elif name == b"row" or name == b"nestrow":
                flush_bytes()
                if any(c for c in row):
                    table.append(row)
                row = []
                text.clear()
                in_table = False
            elif name == b"trowd":
                in_table = True
            elif name == b"pard":
                # paragraph reset; a new \intbl will follow for table paragraphs
                if not table or row:
                    pass
            elif name in (b"emdash",):
                text.append("—")
            elif name in (b"endash",):
                text.append("–")
            elif name in (b"bullet",):
                text.append("•")
            elif name in (b"lquote", b"rquote"):
                text.append("'")
            elif name in (b"ldblquote", b"rdblquote"):
                text.append('"')
            continue
        if hexbyte is not None:
            if skip_chars:
                skip_chars -= 1
                continue
            pending_bytes.append(int(hexbyte, 16))
            continue
        if symbol is not None:
            expect_dest = False
            if symbol == b"*":
                expect_dest = True
                # \* marks an ignorable destination: skip unless it is one we understand (none)
                state.skip = True
            elif symbol in (b"\\", b"{", b"}"):
                flush_bytes()
                text.append(symbol.decode())
            elif symbol == b"~":
                text.append(" ")
            elif symbol == b"_":
                text.append("-")
            continue
        if plain is not None:
            expect_dest = False
            chunk = plain
            if skip_chars:
                drop = min(skip_chars, len(chunk))
                chunk = chunk[drop:]
                skip_chars -= drop
            if chunk:
                flush_bytes()
                text.append(_decode(chunk, codepage()))
    end_paragraph()
    if table:
        doc.blocks.append({"type": "table", "rows": table})
    return doc
