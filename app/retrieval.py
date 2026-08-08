"""Hybrid retrieval: BM25 + dense vectors, fused with RRF, reranked, compressed.

Every returned passage carries a citation so any factual claim in an answer is
traceable back to a specific NP MediConnect source.
"""
from __future__ import annotations

import json
import math
import re
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from . import db, llm
from .config import settings

_WORD_RE = re.compile(r"[\wऀ-ॿఀ-౿؀-ۿ]+", re.UNICODE)

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for",
    "from", "how", "i", "in", "is", "it", "me", "my", "of", "on", "or", "our",
    "that", "the", "to", "we", "what", "when", "where", "which", "who", "will",
    "with", "you", "your",
}

# Seeded knowledge is authoritative NP MediConnect copy; crawled pages come next.
SOURCE_WEIGHT = {"seed": 1.15, "web": 1.05, "file": 1.0}

# Metadata match is a preference, not a gate. A hard filter on a mis-guessed
# category starves the context window, which is far worse than ranking a
# slightly off-category passage third instead of fifth.
METADATA_BOOST = 1.3


def tokenize(text: str) -> list[str]:
    return [t for t in (w.lower() for w in _WORD_RE.findall(text)) if t not in STOPWORDS]


@dataclass
class Passage:
    chunk_id: str
    document_id: str
    title: str
    source_type: str
    source_ref: str
    heading: str
    text: str
    score: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def citation(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "title": self.title,
            "heading": self.heading,
            "source_type": self.source_type,
            "source_ref": self.source_ref,
            "snippet": self.text[:240],
        }


class Index:
    """In-memory BM25 + dense index, rebuilt when the knowledge base changes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._version = ""
        self.passages: list[Passage] = []
        self._doc_tokens: list[Counter[str]] = []
        self._doc_len: np.ndarray = np.zeros(0)
        self._avg_len = 1.0
        self._idf: dict[str, float] = {}
        self._postings: dict[str, list[int]] = defaultdict(list)
        self._max_idf = 1.0
        self._vectors: np.ndarray | None = None

    def term_weight(self, term: str) -> float:
        """How much a query term should count towards confidence.

        Rare terms matter more than common ones, and a term the corpus has never
        seen counts as a maximally informative miss — that is exactly the signal
        that a question is outside what NP MediConnect has published.
        """
        return self._idf.get(term, self._max_idf)

    # -- lifecycle ---------------------------------------------------------- #

    def current_version(self) -> str:
        row = db.query_one(
            "SELECT COUNT(*) AS n, COALESCE(MAX(updated_at),0) AS ts "
            "FROM documents WHERE active=1"
        )
        return f"{row['n']}:{row['ts']:.3f}" if row else "0:0"

    def ensure_fresh(self) -> None:
        version = self.current_version()
        if version == self._version and self.passages:
            return
        with self._lock:
            if version == self._version and self.passages:
                return
            self._rebuild(version)

    def _rebuild(self, version: str) -> None:
        rows = db.query(
            "SELECT c.id, c.document_id, c.heading, c.text, c.metadata, c.embedding, "
            "       d.title, d.source_type, d.source_ref "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE d.active = 1 ORDER BY d.source_type, c.document_id, c.ordinal"
        )
        passages: list[Passage] = []
        vectors: list[np.ndarray] = []
        for row in rows:
            passages.append(
                Passage(
                    chunk_id=row["id"],
                    document_id=row["document_id"],
                    title=row["title"],
                    source_type=row["source_type"],
                    source_ref=row["source_ref"],
                    heading=row["heading"],
                    text=row["text"],
                    metadata=json.loads(row["metadata"] or "{}"),
                )
            )
            vectors.append(
                llm.unpack_vector(row["embedding"])
                if row["embedding"]
                else np.zeros(llm.EMBED_DIM_FALLBACK, dtype=np.float32)
            )

        self.passages = passages
        self._doc_tokens = [Counter(tokenize(p.text)) for p in passages]
        self._doc_len = np.array([sum(c.values()) or 1 for c in self._doc_tokens], dtype=np.float32)
        self._avg_len = float(self._doc_len.mean()) if len(self._doc_len) else 1.0

        postings: dict[str, list[int]] = defaultdict(list)
        for i, counts in enumerate(self._doc_tokens):
            for term in counts:
                postings[term].append(i)
        self._postings = postings
        n = max(len(passages), 1)
        self._idf = {
            term: math.log(1 + (n - len(docs) + 0.5) / (len(docs) + 0.5))
            for term, docs in postings.items()
        }
        self._max_idf = max(self._idf.values(), default=1.0)

        if vectors and len({v.shape[0] for v in vectors}) == 1:
            self._vectors = np.vstack(vectors)
        else:
            self._vectors = None  # mixed dims (provider changed) — dense channel off
        self._version = version

    # -- channels ----------------------------------------------------------- #

    def _bm25(self, query: str, top_k: int) -> list[tuple[int, float]]:
        terms = tokenize(query)
        if not terms or not self.passages:
            return []
        k1, b = 1.5, 0.75
        scores: dict[int, float] = defaultdict(float)
        for term in terms:
            idf = self._idf.get(term)
            if idf is None:
                continue
            for i in self._postings[term]:
                tf = self._doc_tokens[i][term]
                denom = tf + k1 * (1 - b + b * self._doc_len[i] / self._avg_len)
                scores[i] += idf * (tf * (k1 + 1)) / denom
        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        return ranked[:top_k]

    def _dense(self, vector: np.ndarray, top_k: int) -> list[tuple[int, float]]:
        if self._vectors is None or not len(self._vectors):
            return []
        if vector.shape[0] != self._vectors.shape[1]:
            return []
        sims = self._vectors @ vector
        top = np.argsort(-sims)[:top_k]
        return [(int(i), float(sims[i])) for i in top if sims[i] > 0]

    # -- fusion + rerank ---------------------------------------------------- #

    def search(
        self,
        queries: str | Sequence[str],
        *,
        top_k: int | None = None,
        filters: dict[str, Any] | None = None,
        rerank_query: str | None = None,
    ) -> list[Passage]:
        """Search one or several queries at once.

        Multiple queries are fused together rather than searched one at a time,
        so the dense channel costs a single embedding round trip no matter how
        many queries the router produced.
        """
        self.ensure_fresh()
        if not self.passages:
            return []
        top_k = top_k or settings.top_k_final
        query_list = [queries] if isinstance(queries, str) else [q for q in queries if q.strip()]
        if not query_list:
            return []

        vectors = llm.embed(query_list) if self._vectors is not None else None

        # Reciprocal Rank Fusion — rank-based, so the two channels' incompatible
        # score scales never need normalising, and neither do several queries.
        rrf: dict[int, float] = defaultdict(float)
        for i, query in enumerate(query_list):
            for rank, (idx, _) in enumerate(self._bm25(query, settings.top_k_lexical)):
                rrf[idx] += 1.0 / (60 + rank + 1)
            if vectors is not None:
                for rank, (idx, _) in enumerate(self._dense(vectors[i], settings.top_k_dense)):
                    rrf[idx] += 1.0 / (60 + rank + 1)
        if not rrf:
            return []

        query = rerank_query or " ".join(query_list)
        query_terms = set(tokenize(query))
        scored: list[Passage] = []
        for idx, base in rrf.items():
            passage = self.passages[idx]
            # Rerank: fuse RRF with lexical coverage, heading match, source
            # authority, and how well the passage's metadata fits the request.
            terms = set(self._doc_tokens[idx])
            coverage = len(query_terms & terms) / max(len(query_terms), 1)
            heading_hit = 0.08 if query_terms & set(tokenize(passage.heading)) else 0.0
            weight = SOURCE_WEIGHT.get(passage.source_type, 1.0)
            if filters and _matches_filters(passage, filters):
                weight *= METADATA_BOOST
            passage.score = (base * 100 + coverage * 0.6 + heading_hit) * weight
            scored.append(passage)

        scored.sort(key=lambda p: p.score, reverse=True)
        return scored[:top_k]


def _matches_filters(passage: Passage, filters: dict[str, Any] | None) -> bool:
    """Whether a passage's metadata matches the requested facets."""
    if not filters:
        return True
    for key, expected in filters.items():
        if expected in (None, "", []):
            continue
        actual = passage.metadata.get(key)
        if isinstance(expected, (list, tuple, set)):
            if actual not in expected:
                return False
        elif actual != expected:
            return False
    return True


index = Index()


def retrieve(
    queries: str | Sequence[str],
    *,
    top_k: int | None = None,
    filters: dict[str, Any] | None = None,
    rerank_query: str | None = None,
) -> list[Passage]:
    return index.search(queries, top_k=top_k, filters=filters, rerank_query=rerank_query)


def compress(passages: Sequence[Passage], query: str, budget: int | None = None) -> str:
    """Fit passages into the context budget, trimming the least relevant tail."""
    budget = budget or settings.max_context_chars
    query_terms = set(tokenize(query))
    blocks: list[str] = []
    used = 0
    for i, p in enumerate(passages, start=1):
        text = p.text
        if used + len(text) > budget:
            remaining = budget - used
            if remaining < 200:
                break
            # Keep the sentences that actually mention the query terms.
            sentences = re.split(r"(?<=[.!?])\s+", text)
            kept: list[str] = []
            size = 0
            for sentence in sentences:
                if size + len(sentence) > remaining:
                    break
                if not query_terms or query_terms & set(tokenize(sentence)) or not kept:
                    kept.append(sentence)
                    size += len(sentence) + 1
            text = " ".join(kept) if kept else text[:remaining]
        header = f"[S{i}] {p.title}" + (f" — {p.heading}" if p.heading else "")
        blocks.append(f"{header}\n{text}")
        used += len(text)
        if used >= budget:
            break
    return "\n\n".join(blocks)


def confidence(passages: Sequence[Passage], queries: str | Sequence[str]) -> float:
    """Retrieval confidence in [0, 1] — drives the escalation decision.

    Measured as how much of a query's *information* the best passages actually
    cover, weighting each term by rarity. Deliberately not derived from the RRF
    score: RRF is rank-based, so the top hit scores about the same whether the
    match was excellent or merely the least-bad of a bad set.

    With several queries we score each separately and keep the best. Scoring
    their concatenation would punish a passage that fully answers one query for
    saying nothing about the other two.
    """
    if not passages:
        return 0.0
    query_list = [queries] if isinstance(queries, str) else list(queries)
    index.ensure_fresh()
    passage_terms = [set(tokenize(p.text)) for p in passages[:3]]

    best = 0.0
    for query in query_list:
        query_terms = set(tokenize(query))
        if not query_terms:
            continue
        weights = {term: index.term_weight(term) for term in query_terms}
        total = sum(weights.values()) or 1.0
        for terms in passage_terms:
            covered = sum(w for term, w in weights.items() if term in terms) / total
            best = max(best, covered)
    return round(min(best, 1.0), 3) if query_list else 0.5
