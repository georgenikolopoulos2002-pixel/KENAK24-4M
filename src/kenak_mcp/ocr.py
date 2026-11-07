"""(Vendored from adapt-mcp.) Screen text recognition with the Windows built-in OCR engine (Windows.Media.Ocr, Greek + English).

ADAPT draws its menus, ribbon, backstage («Αρχείο» → «Εξαγωγή») and many lists itself (TMS
owner-drawn controls), so neither Win32 nor UI Automation can read their captions. OCR on a
window screenshot gives every text line with its screen rectangle, which is enough to read a
result window or to click a command by its caption.
"""

from __future__ import annotations

import asyncio
import io
import re
import unicodedata
from typing import Any


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def norm(text: str) -> str:
    text = _strip_accents(text).lower().replace("ς", "σ")
    # OCR confuses Greek and Latin look-alikes; fold them together.
    text = text.translate(str.maketrans("abeζhikmnoptyxc", "αβεζηικμνοπτυχσ"))
    return re.sub(r"[^\w]+", " ", text).strip()


async def _recognize(png: bytes, language: str) -> list[dict[str, Any]]:
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bitmap = await decoder.get_software_bitmap_async()
    engine = OcrEngine.try_create_from_language(Language(language)) or OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("Windows OCR is not available (install the Greek OCR language feature).")
    result = await engine.recognize_async(bitmap)
    lines = []
    for line in result.lines:
        words = []
        for word in line.words:
            r = word.bounding_rect
            words.append({"text": word.text, "x": r.x, "y": r.y, "w": r.width, "h": r.height})
        if not words:
            continue
        x0 = min(w["x"] for w in words)
        y0 = min(w["y"] for w in words)
        x1 = max(w["x"] + w["w"] for w in words)
        y1 = max(w["y"] + w["h"] for w in words)
        lines.append({"text": line.text, "rect": [int(x0), int(y0), int(x1), int(y1)], "words": words})
    return lines


def _upscale(png: bytes, factor: int) -> bytes:
    if factor <= 1:
        return png
    from PIL import Image

    image = Image.open(io.BytesIO(png))
    image = image.resize((image.width * factor, image.height * factor), Image.LANCZOS)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def recognize(png: bytes, language: str = "el", scale: int = 2) -> list[dict[str, Any]]:
    """OCR a PNG → [{text, rect:[x0,y0,x1,y1] in the PNG's pixel coordinates, words}]. Upscaling helps small UI fonts."""
    lines = asyncio.run(_recognize(_upscale(png, scale), language))
    if scale > 1:
        for line in lines:
            line["rect"] = [int(v / scale) for v in line["rect"]]
            for word in line["words"]:
                for key in ("x", "y", "w", "h"):
                    word[key] = word[key] / scale
    return lines


def find(lines: list[dict[str, Any]], text: str, fuzzy: float = 0.8) -> list[dict[str, Any]]:
    """Lines (or word runs inside a line) whose normalised text contains the normalised query, best first.
    If nothing contains it, fall back to near matches (difflib ratio ≥ fuzzy) to absorb OCR slips like 'lJpdate'."""
    hits = _find_exact(lines, text)
    if hits or not fuzzy:
        return hits
    import difflib

    wanted = norm(text)
    near = []
    for line in lines:
        words = line["words"]
        for start in range(len(words)):
            acc = ""
            for end in range(start, min(len(words), start + 12)):
                acc = (acc + " " + norm(words[end]["text"])).strip()
                ratio = difflib.SequenceMatcher(None, wanted, acc).ratio()
                if ratio >= fuzzy:
                    chunk = words[start:end + 1]
                    rect = [int(min(w["x"] for w in chunk)), int(min(w["y"] for w in chunk)),
                            int(max(w["x"] + w["w"] for w in chunk)), int(max(w["y"] + w["h"] for w in chunk))]
                    near.append({"text": line["text"], "rect": rect, "score": round(ratio * 0.9, 3),
                                 "window": line.get("window"), "layer": line.get("layer")})
    return sorted(near, key=lambda h: -h["score"])


def _find_exact(lines: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    wanted = norm(text)
    hits = []
    for line in lines:
        line_norm = norm(line["text"])
        if wanted and wanted in line_norm:
            # Narrow the rectangle to the smallest run of words that contains the query.
            words = line["words"]
            rect = line["rect"]
            matched = line_norm
            found = False
            for size in range(1, len(words) + 1):
                for start in range(0, len(words) - size + 1):
                    chunk = words[start:start + size]
                    acc = " ".join(norm(w["text"]) for w in chunk).strip()
                    if wanted in acc:
                        rect = [int(min(w["x"] for w in chunk)), int(min(w["y"] for w in chunk)),
                                int(max(w["x"] + w["w"] for w in chunk)), int(max(w["y"] + w["h"] for w in chunk))]
                        matched, found = acc, True
                        break
                if found:
                    break
            score = len(wanted) / max(len(matched), 1)
            hits.append({"text": line["text"], "rect": rect, "score": round(score, 3),
                         "window": line.get("window"), "layer": line.get("layer")})
    return sorted(hits, key=lambda h: -h["score"])
