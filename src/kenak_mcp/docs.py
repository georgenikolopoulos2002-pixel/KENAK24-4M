"""Search the regulation and manuals that ship with KENAK and GCAD (PDF).

KENAK installs the ΚΕΝΑΚ regulation itself — ΤΟΤΕΕ 20701-1…5 (several editions), the approval ΦΕΚ,
circulars (εγκύκλιοι), the energy inspection guide, the «Εξοικονομώ» programme guides — in
<kenak>\\ENKA\\RTF, plus the KENAK manual; GCAD installs its manuals (GCAD-GR.pdf covers the KENAK
building model in CAD). The text of every page is extracted once (pypdf) into <work>\\doccache and
searched from there: Greek accents, case and final sigma are ignored.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from pathlib import Path
from typing import Any

from .config import CONFIG

_CATEGORIES = [
    (re.compile(r"20701|totee", re.I), "Τεχνική Οδηγία ΤΟΤΕΕ"),
    (re.compile(r"εγκ[υύ]κλιος|egkyklios", re.I), "Εγκύκλιος"),
    (re.compile(r"φεκ|εγκριση|έγκριση|1935", re.I), "ΦΕΚ / Κανονισμός"),
    (re.compile(r"εξοικονομ|προκ[ηή]ρυξη|πρ[οό]γραμμα|σχέδιο-οδηγου", re.I), "Πρόγραμμα Εξοικονομώ"),
    (re.compile(r"επιθε[ωώ]ρηση", re.I), "Οδηγός επιθεώρησης"),
    (re.compile(r"εγχειρ[ιί]διο|gcad|4mcad", re.I), "Εγχειρίδιο 4M"),
]


def norm(text: str) -> str:
    """Lower case, no accents, final sigma → σ, collapsed spaces (Greek-aware search key)."""
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text.lower().replace("ς", "σ")).strip()


def sources() -> list[Path]:
    kenak, gcad = Path(CONFIG.kenak_dir), Path(CONFIG.gcad_dir)
    found = sorted((kenak / "ENKA" / "RTF").glob("*.pdf")) + sorted((kenak / "ENKA").glob("*.pdf")) + sorted(gcad.glob("*.pdf"))
    seen, out = set(), []
    for path in found:
        if path.name.lower() not in seen:
            seen.add(path.name.lower())
            out.append(path)
    return out


def _category(name: str) -> str:
    return next((label for pattern, label in _CATEGORIES if pattern.search(name)), "Άλλο")


def _cache_file(pdf: Path) -> Path:
    safe = re.sub(r"[^\w\-]+", "_", pdf.stem)[:80]
    return CONFIG.sub("doccache") / f"{safe}.json"


def _cached(pdf: Path) -> list[str] | None:
    path = _cache_file(pdf)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    stat = pdf.stat()
    if data.get("size") != stat.st_size or data.get("mtime") != int(stat.st_mtime):
        return None
    return [re.sub(r"/g120\b", "•", text) for text in data["pages"]]


def pages(pdf: Path) -> list[str]:
    """Text of every page of *pdf* (extracted once, then read from the cache)."""
    cached = _cached(pdf)
    if cached is not None:
        return cached
    from pypdf import PdfReader

    reader = PdfReader(str(pdf))
    texts = []
    for page in reader.pages:
        try:
            texts.append(re.sub(r"/g120\b", "•", page.extract_text() or ""))  # ΦΕΚ bullets come out as glyph names
        except Exception:  # noqa: BLE001 - a broken page must not stop the document
            texts.append("")
    stat = pdf.stat()
    _cache_file(pdf).write_text(json.dumps({"file": str(pdf), "size": stat.st_size, "mtime": int(stat.st_mtime), "pages": texts},
                                           ensure_ascii=False), encoding="utf-8")
    return texts


def resolve(doc: str) -> Path:
    wanted = norm(doc)
    docs = sources()
    exact = [p for p in docs if norm(p.stem) == wanted or norm(p.name) == wanted]
    partial = [p for p in docs if wanted in norm(p.name)]
    hits = exact or partial
    if not hits:
        raise ValueError(f"No document matches '{doc}'. Use kenak_docs_list to see the names.")
    return hits[0]


def list_docs() -> list[dict[str, Any]]:
    out = []
    for pdf in sources():
        cached = _cached(pdf)
        out.append({"name": pdf.stem, "category": _category(pdf.name), "path": str(pdf), "size_kb": pdf.stat().st_size // 1024,
                    "pages": len(cached) if cached is not None else None, "indexed": cached is not None})
    return out


def index_all(time_budget: float = 600.0) -> dict[str, Any]:
    started, done, pending = time.time(), [], []
    for pdf in sources():
        if time.time() - started > time_budget:
            pending.append(pdf.stem)
            continue
        done.append({"name": pdf.stem, "pages": len(pages(pdf))})
    return {"indexed": done, "pending": pending, "seconds": round(time.time() - started, 1)}


def _terms(query: str) -> tuple[list[str], list[str]]:
    phrases = [norm(p) for p in re.findall(r'"([^"]+)"', query)]
    rest = re.sub(r'"[^"]+"', " ", query)
    words = [norm(w) for w in re.findall(r"[\w\.\-/]+", rest) if len(norm(w)) >= 2]
    return phrases, words


def _snippet(text: str, key: str, width: int = 160) -> str:
    flat = re.sub(r"\s+", " ", text)
    n = norm(flat)
    pos = n.find(key)
    if pos < 0:
        return flat[:width * 2]
    start = max(0, pos - width)
    return ("…" if start else "") + flat[start:pos + len(key) + width] + "…"


def search(query: str, doc: str | None = None, category: str | None = None, max_hits: int = 15, time_budget: float = 90.0) -> dict[str, Any]:
    """Pages that contain every word (and quoted phrase) of *query*, best first, with a snippet around the first hit."""
    phrases, words = _terms(query)
    if not phrases and not words:
        raise ValueError("Empty query.")
    docs = [resolve(doc)] if doc else sources()
    if category:
        docs = [p for p in docs if norm(category) in norm(_category(p.name))]
    started, hits, skipped = time.time(), [], []
    for pdf in docs:
        if _cached(pdf) is None and time.time() - started > time_budget:
            skipped.append(pdf.stem)
            continue
        for number, text in enumerate(pages(pdf), 1):
            n = norm(text)
            if not all(p in n for p in phrases) or not all(w in n for w in words):
                continue
            score = sum(n.count(p) * 3 for p in phrases) + sum(n.count(w) for w in words)
            key = (phrases or words)[0]
            hits.append({"doc": pdf.stem, "category": _category(pdf.name), "page": number, "score": score, "snippet": _snippet(text, key)})
    hits.sort(key=lambda h: h["score"], reverse=True)
    return {"query": query, "hits": hits[:max_hits], "total_pages_matched": len(hits),
            "not_indexed_yet": skipped, "note": "Call again to search the documents not indexed yet." if skipped else None}


def read(doc: str, first_page: int, last_page: int | None = None, max_chars: int = 20000) -> dict[str, Any]:
    pdf = resolve(doc)
    texts = pages(pdf)
    last = min(last_page or first_page, len(texts))
    if first_page < 1 or first_page > len(texts):
        raise ValueError(f"{pdf.stem} has {len(texts)} pages.")
    chunks = [f"--- σελίδα {n} ---\n{texts[n - 1]}" for n in range(first_page, last + 1)]
    text = "\n".join(chunks)
    return {"doc": pdf.stem, "pages": f"{first_page}-{last}", "of": len(texts), "text": text[:max_chars], "truncated": len(text) > max_chars}
