"""Heading-aware chunking with overlap."""
from __future__ import annotations

import re
from dataclasses import dataclass

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")


@dataclass
class Chunk:
    ordinal: int
    heading: str
    text: str


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9ऀ-෿؀-ۿ])", text)
    return [p.strip() for p in parts if p.strip()]


def _pack(
    heading: str, body: str, target: int, overlap: int, start_ordinal: int
) -> list[Chunk]:
    body = body.strip()
    if not body:
        return []
    if len(body) <= target:
        return [Chunk(start_ordinal, heading, body)]

    sentences = _split_sentences(body) or [body]
    chunks: list[Chunk] = []
    buf: list[str] = []
    size = 0
    for sentence in sentences:
        # A single oversized sentence (tables, long lists) gets hard-split.
        if len(sentence) > target:
            if buf:
                chunks.append(Chunk(start_ordinal + len(chunks), heading, " ".join(buf)))
                buf, size = [], 0
            for i in range(0, len(sentence), target):
                chunks.append(
                    Chunk(start_ordinal + len(chunks), heading, sentence[i : i + target])
                )
            continue
        if size + len(sentence) + 1 > target and buf:
            chunks.append(Chunk(start_ordinal + len(chunks), heading, " ".join(buf)))
            # Carry the tail of the previous chunk forward as overlap.
            carry: list[str] = []
            carried = 0
            for prev in reversed(buf):
                if carried + len(prev) > overlap:
                    break
                carry.insert(0, prev)
                carried += len(prev) + 1
            buf, size = list(carry), carried
        buf.append(sentence)
        size += len(sentence) + 1
    if buf:
        chunks.append(Chunk(start_ordinal + len(chunks), heading, " ".join(buf)))
    return chunks


def chunk_document(content: str, *, target: int = 1100, overlap: int = 180) -> list[Chunk]:
    """Split on markdown headings first, then pack each section to ~`target` chars.

    Keeping the heading on every chunk means a retrieved fragment still says what
    it is about ("Medical Visa", "Treatment Costs") even out of context.
    """
    sections: list[tuple[str, list[str]]] = [("", [])]
    for line in content.splitlines():
        match = HEADING_RE.match(line)
        if match:
            sections.append((match.group(2).strip(), []))
        else:
            sections[-1][1].append(line)

    chunks: list[Chunk] = []
    for heading, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        for chunk in _pack(heading, body, target, overlap, len(chunks)):
            # Every chunk repeats its heading, not just the section's first one —
            # a fragment retrieved on its own still says what it is about.
            if heading and not chunk.text.startswith(heading):
                chunk.text = f"{heading}\n{chunk.text}"
            chunks.append(chunk)
    if not chunks and content.strip():
        chunks = _pack("", content, target, overlap, 0)
    return chunks
