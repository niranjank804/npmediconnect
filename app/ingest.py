"""Knowledge ingestion: seed content, website crawl, uploaded files, auto re-index.

Documents are content-hashed, so a re-crawl only re-embeds what actually changed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urldefrag, urljoin, urlparse

import httpx

from . import db, llm
from .chunking import chunk_document
from .config import settings
from .retrieval import index
from .seed import SEED_DOCUMENTS

log = logging.getLogger("npmc.ingest")

SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "template", "iframe"}
BLOCK_TAGS = {
    "p", "div", "section", "article", "li", "tr", "br", "header", "footer",
    "h1", "h2", "h3", "h4", "h5", "h6",
}
HEADING_TAGS = {"h1": "#", "h2": "#", "h3": "##", "h4": "###", "h5": "####", "h6": "#####"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self.title = ""
        self._skip = 0
        self._heading: str | None = None
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self._skip += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "a":
            for key, value in attrs:
                if key == "href" and value:
                    self.links.append(value)
        if tag in HEADING_TAGS:
            self._heading = HEADING_TAGS[tag]
            self.parts.append(f"\n\n{self._heading} ")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        if tag == "title":
            self._in_title = False
        if tag in HEADING_TAGS:
            self._heading = None
            self.parts.append("\n")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text:
            return
        # <title> lives inside <head>, which is skipped — check it first or every
        # crawled page falls back to its URL as the title.
        if self._in_title:
            self.title = (self.title + " " + text).strip()
            return
        if self._skip:
            return
        self.parts.append(text + " ")

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t]+", " ", raw)
        raw = re.sub(r"\n\s*\n\s*\n+", "\n\n", raw)
        return "\n".join(line.strip() for line in raw.splitlines()).strip()


def html_to_markdown(html: str) -> tuple[str, str, list[str]]:
    """Returns (title, text, links)."""
    parser = _TextExtractor()
    try:
        parser.feed(html)
    except Exception as exc:  # malformed markup shouldn't kill a crawl
        log.warning("HTML parse issue: %s", exc)
    return parser.title, parser.text(), parser.links


# --------------------------------------------------------------------------- #
# Document store
# --------------------------------------------------------------------------- #


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def upsert_document(
    *,
    source_type: str,
    source_ref: str,
    title: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    """Insert or update a document. Returns (document_id, changed)."""
    content = content.strip()
    if not content:
        return "", False
    digest = _hash(content)
    meta = json.dumps(metadata or {}, ensure_ascii=False)
    existing = db.query_one(
        "SELECT id, content_hash FROM documents WHERE source_type=? AND source_ref=?",
        (source_type, source_ref),
    )
    ts = db.now()

    if existing and existing["content_hash"] == digest:
        db.execute(
            "UPDATE documents SET active=1, title=?, metadata=? WHERE id=?",
            (title, meta, existing["id"]),
        )
        return existing["id"], False

    if existing:
        doc_id = existing["id"]
        with db.tx() as conn:
            conn.execute(
                "UPDATE documents SET title=?, content=?, content_hash=?, metadata=?, "
                "active=1, updated_at=? WHERE id=?",
                (title, content, digest, meta, ts, doc_id),
            )
            conn.execute("DELETE FROM chunks WHERE document_id=?", (doc_id,))
    else:
        doc_id = db.new_id("doc")
        db.execute(
            "INSERT INTO documents (id, source_type, source_ref, title, content, "
            "content_hash, metadata, active, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,1,?,?)",
            (doc_id, source_type, source_ref, title, content, digest, meta, ts, ts),
        )

    _index_chunks(doc_id, content, metadata or {})
    return doc_id, True


def _index_chunks(document_id: str, content: str, metadata: dict[str, Any]) -> None:
    chunks = chunk_document(content)
    if not chunks:
        return
    vectors = llm.embed([c.text for c in chunks])
    ts = db.now()
    with db.tx() as conn:
        for chunk, vector in zip(chunks, vectors):
            conn.execute(
                "INSERT INTO chunks (id, document_id, ordinal, heading, text, metadata, "
                "embedding, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (
                    db.new_id("chk"),
                    document_id,
                    chunk.ordinal,
                    chunk.heading,
                    chunk.text,
                    json.dumps(metadata, ensure_ascii=False),
                    llm.pack_vector(vector),
                    ts,
                ),
            )


def deactivate_document(document_id: str) -> None:
    db.execute("UPDATE documents SET active=0, updated_at=? WHERE id=?", (db.now(), document_id))


def reindex_all() -> int:
    """Re-chunk and re-embed every active document (e.g. after switching providers)."""
    rows = db.query("SELECT id, content, metadata FROM documents WHERE active=1")
    for row in rows:
        db.execute("DELETE FROM chunks WHERE document_id=?", (row["id"],))
        _index_chunks(row["id"], row["content"], json.loads(row["metadata"] or "{}"))
    db.execute("UPDATE documents SET updated_at=? WHERE active=1", (db.now(),))
    index.ensure_fresh()
    return len(rows)


# --------------------------------------------------------------------------- #
# Sources
# --------------------------------------------------------------------------- #


def ingest_seed() -> int:
    changed = 0
    for doc in SEED_DOCUMENTS:
        _, did_change = upsert_document(
            source_type="seed",
            source_ref=doc["ref"],
            title=doc["title"],
            content=doc["content"],
            metadata=doc.get("metadata", {}),
        )
        changed += int(did_change)
    return changed


def _same_site(url: str, root: str) -> bool:
    a, b = urlparse(url), urlparse(root)
    return a.netloc.replace("www.", "") == b.netloc.replace("www.", "")


def crawl_site(root: str | None = None, max_pages: int | None = None) -> dict[str, Any]:
    """Breadth-first crawl of the NP MediConnect site, including /hi, /ar, /af variants."""
    root = root or settings.site_url
    max_pages = max_pages or settings.crawl_max_pages
    seen: set[str] = set()
    queue: list[str] = [root]
    pages, changed, errors = 0, 0, []

    # The site sits behind a bot-protection challenge that 403s on a bot-shaped
    # User-Agent. This is NP MediConnect indexing its own site, so we send a
    # conventional UA and identify ourselves in a dedicated header instead.
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "X-Crawler": "NPMediConnectBot/1.0 (first-party knowledge sync)",
    }
    with httpx.Client(follow_redirects=True, timeout=25, headers=headers) as http:
        while queue and pages < max_pages:
            url = urldefrag(queue.pop(0)).url.rstrip("/") or root
            if url in seen or not _same_site(url, root):
                continue
            seen.add(url)
            try:
                resp = http.get(url)
                if resp.status_code >= 400:
                    errors.append(f"{url} -> HTTP {resp.status_code}")
                    continue
                if "html" not in resp.headers.get("content-type", ""):
                    continue
            except Exception as exc:
                errors.append(f"{url} -> {exc}")
                continue

            title, text, links = html_to_markdown(resp.text)
            pages += 1
            if len(text) > 200:
                _, did_change = upsert_document(
                    source_type="web",
                    source_ref=url,
                    title=title or url,
                    content=text,
                    metadata={"category": "website", "url": url},
                )
                changed += int(did_change)

            for href in links:
                if href.startswith(("mailto:", "tel:", "javascript:", "#")):
                    continue
                nxt = urldefrag(urljoin(url, href)).url.rstrip("/")
                if nxt and nxt not in seen and _same_site(nxt, root):
                    queue.append(nxt)

    db.set_state("last_crawl", json.dumps({"at": db.now(), "pages": pages, "changed": changed}))
    index.ensure_fresh()
    return {"pages": pages, "changed": changed, "errors": errors[:20]}


# --------------------------------------------------------------------------- #
# File loaders
# --------------------------------------------------------------------------- #


def extract_file_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md", ".csv", ".json", ".htm", ".html"}:
        raw = path.read_text(encoding="utf-8", errors="replace")
        if suffix in {".htm", ".html"}:
            return html_to_markdown(raw)[1]
        return raw
    if suffix == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise RuntimeError("PDF support needs `pip install pypdf`.")
        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    if suffix == ".docx":
        try:
            import docx
        except ImportError:
            raise RuntimeError("DOCX support needs `pip install python-docx`.")
        return "\n".join(p.text for p in docx.Document(str(path)).paragraphs)
    if suffix in {".xlsx", ".xlsm"}:
        try:
            from openpyxl import load_workbook
        except ImportError:
            raise RuntimeError("Excel support needs `pip install openpyxl`.")
        book = load_workbook(str(path), read_only=True, data_only=True)
        lines: list[str] = []
        for sheet in book.worksheets:
            lines.append(f"# {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                cells = [str(c) for c in row if c is not None]
                if cells:
                    lines.append(" | ".join(cells))
        return "\n".join(lines)
    raise RuntimeError(f"Unsupported file type: {suffix or path.name}")


def ingest_file(path: Path, *, title: str | None = None, metadata: dict | None = None) -> str:
    text = extract_file_text(path)
    doc_id, _ = upsert_document(
        source_type="file",
        source_ref=path.name,
        title=title or path.stem.replace("_", " ").title(),
        content=text,
        metadata={"category": "upload", **(metadata or {})},
    )
    index.ensure_fresh()
    return doc_id


# --------------------------------------------------------------------------- #
# Continuous synchronisation
# --------------------------------------------------------------------------- #

_sync_thread: threading.Thread | None = None
_stop = threading.Event()


def bootstrap(crawl: bool = True) -> None:
    """First-boot ingestion: seed always, website best-effort."""
    db.init_db()
    ingest_seed()
    if crawl:
        try:
            result = crawl_site()
            log.info("crawl: %s pages, %s changed", result["pages"], result["changed"])
        except Exception as exc:
            log.warning("initial crawl failed (%s) — seed knowledge is still available", exc)
    index.ensure_fresh()


def _sync_loop() -> None:
    interval = max(settings.sync_interval_min, 5) * 60
    while not _stop.wait(interval):
        try:
            ingest_seed()
            result = crawl_site()
            db.audit("system", "knowledge_sync", result)
            log.info("auto-sync: %s pages, %s changed", result["pages"], result["changed"])
        except Exception as exc:
            log.warning("auto-sync failed: %s", exc)


def start_auto_sync() -> None:
    global _sync_thread
    if _sync_thread and _sync_thread.is_alive():
        return
    _stop.clear()
    _sync_thread = threading.Thread(target=_sync_loop, name="npmc-sync", daemon=True)
    _sync_thread.start()


def stop_auto_sync() -> None:
    _stop.set()
