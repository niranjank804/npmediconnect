"""LLM + embedding access.

Generation runs on the Anthropic Messages API (Claude). Embeddings are optional:
if no OpenAI key is configured we fall back to a deterministic local hashing
embedder so the retrieval pipeline keeps working (at reduced semantic quality).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from typing import Any, Iterator, Sequence

import httpx
import numpy as np

from .config import settings

log = logging.getLogger("npmc.llm")

EMBED_DIM_FALLBACK = 512

# Claude Opus 5's safety classifiers can decline a request (HTTP 200 with
# stop_reason="refusal"). Medical-tourism traffic sits close enough to the
# life-sciences category that benign patient questions occasionally trip them,
# so we opt into server-side fallbacks: a declined request is re-run on
# Anthropic's recommended fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_client_lock = threading.Lock()
_client: Any = None
_fallbacks_enabled = True


class LLMUnavailable(RuntimeError):
    """Raised when no Anthropic credentials are configured."""


class LLMRefusal(RuntimeError):
    """Claude's safety classifiers declined the request."""

    def __init__(self, category: str | None, explanation: str | None):
        super().__init__(explanation or "Request declined by safety classifiers.")
        self.category = category
        self.explanation = explanation


def client() -> Any:
    global _client
    if not settings.has_llm:
        raise LLMUnavailable(
            "ANTHROPIC_API_KEY is not set. Add it to .env to enable AI responses."
        )
    with _client_lock:
        if _client is None:
            import anthropic

            _client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    return _client


def _system_blocks(system: str, cache: bool) -> list[dict[str, Any]]:
    block: dict[str, Any] = {"type": "text", "text": system}
    # The prompt-cache minimum on Claude Opus 5 is 512 tokens; marking a short
    # prompt costs nothing but also caches nothing, so only mark large prefixes.
    if cache and len(system) > 2500:
        block["cache_control"] = {"type": "ephemeral"}
    return [block]


def _raise_on_refusal(response: Any) -> None:
    if getattr(response, "stop_reason", None) == "refusal":
        details = getattr(response, "stop_details", None)
        raise LLMRefusal(
            getattr(details, "category", None), getattr(details, "explanation", None)
        )


def _text_of(response: Any) -> str:
    _raise_on_refusal(response)
    parts = [b.text for b in response.content if getattr(b, "type", "") == "text"]
    return "".join(parts).strip()


# --------------------------------------------------------------------------- #
# Per-model request shaping
# --------------------------------------------------------------------------- #


def _is_haiku(model: str) -> bool:
    return model.startswith("claude-haiku")


def _supports_fallbacks(model: str) -> bool:
    """Only the frontier models accept `fallbacks` — Haiku rejects the parameter
    outright, and it is only those models whose classifiers we need to route
    around anyway."""
    return model.startswith(("claude-opus-5", "claude-fable-5", "claude-mythos-5"))


def _tuning(model: str, effort: str, schema: dict[str, Any] | None = None) -> dict[str, Any]:
    """Thinking / effort / format params, filtered to what the model accepts.

    Haiku 4.5 predates both adaptive thinking and the effort parameter — sending
    either returns a 400. It does support structured outputs, which is all the
    router and extraction agents ask of it.
    """
    output_config: dict[str, Any] = {}
    params: dict[str, Any] = {}
    if not _is_haiku(model):
        params["thinking"] = {"type": "adaptive"}
        output_config["effort"] = effort
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    if output_config:
        params["output_config"] = output_config
    return params


def _is_beta_rejection(exc: Exception) -> bool:
    """True when the failure is the fallback beta itself, not the request body."""
    if getattr(exc, "status_code", None) != 400:
        return False
    return "fallback" in str(exc).lower() or "beta" in str(exc).lower()


def _create(**kwargs: Any) -> Any:
    """Non-streaming create, with refusal fallbacks and a one-time downgrade."""
    global _fallbacks_enabled
    if _fallbacks_enabled and _supports_fallbacks(kwargs["model"]):
        try:
            return client().beta.messages.create(
                betas=[FALLBACK_BETA], extra_body={"fallbacks": "default"}, **kwargs
            )
        except Exception as exc:
            if not _is_beta_rejection(exc):
                raise
            log.warning("refusal fallbacks unavailable (%s); continuing without", exc)
            _fallbacks_enabled = False
    return client().messages.create(**kwargs)


def complete(
    system: str,
    messages: Sequence[dict[str, Any]],
    *,
    max_tokens: int = 8000,
    effort: str = "medium",
    model: str | None = None,
    cache_system: bool = True,
) -> str:
    """One non-streaming completion. Returns the assistant's text."""
    model = model or settings.model
    resp = _create(
        model=model,
        max_tokens=max_tokens,
        system=_system_blocks(system, cache_system),
        messages=list(messages),
        **_tuning(model, effort),
    )
    return _text_of(resp)


def stream_complete(
    system: str,
    messages: Sequence[dict[str, Any]],
    *,
    max_tokens: int = 16000,
    effort: str = "medium",
    model: str | None = None,
) -> Iterator[str]:
    """Token-by-token generation, for the chat widget's streaming endpoint."""
    global _fallbacks_enabled
    model = model or settings.model
    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "system": _system_blocks(system, True),
        "messages": list(messages),
        **_tuning(model, effort),
    }

    emitted = False
    for use_beta in (_fallbacks_enabled and _supports_fallbacks(model), False):
        try:
            if use_beta:
                manager = client().beta.messages.stream(
                    betas=[FALLBACK_BETA], extra_body={"fallbacks": "default"}, **kwargs
                )
            else:
                manager = client().messages.stream(**kwargs)
            with manager as stream:
                for text in stream.text_stream:
                    emitted = True
                    yield text
                _raise_on_refusal(stream.get_final_message())
            return
        except Exception as exc:
            # Only retry when nothing reached the user yet, or we'd duplicate output.
            if use_beta and not emitted and _is_beta_rejection(exc):
                log.warning("refusal fallbacks unavailable (%s); continuing without", exc)
                _fallbacks_enabled = False
                continue
            raise


def structured(
    system: str,
    prompt: str,
    schema: dict[str, Any],
    *,
    max_tokens: int = 2000,
    effort: str = "low",
    model: str | None = None,
) -> dict[str, Any]:
    """Schema-constrained JSON output (used by every internal agent)."""
    model = model or settings.model
    resp = _create(
        model=model,
        max_tokens=max_tokens,
        system=_system_blocks(system, True),
        messages=[{"role": "user", "content": prompt}],
        **_tuning(model, effort, schema),
    )
    raw = _text_of(resp)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        log.warning("structured() returned non-JSON; falling back to empty object")
        return {}


# --------------------------------------------------------------------------- #
# Embeddings
# --------------------------------------------------------------------------- #

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)


def _fallback_embedding(text: str, dim: int = EMBED_DIM_FALLBACK) -> np.ndarray:
    """Hashed word + character-trigram bag of features.

    Deterministic, dependency-free, and good enough to give the dense channel a
    signal when no embedding provider is configured.
    """
    vec = np.zeros(dim, dtype=np.float32)
    lowered = text.lower()
    features: list[str] = _TOKEN_RE.findall(lowered)
    compact = re.sub(r"\s+", " ", lowered)
    features += [compact[i : i + 3] for i in range(0, max(len(compact) - 2, 0))]
    for feature in features:
        h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=4).digest(), "big")
        vec[h % dim] += 1.0
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm else vec


def embed(texts: Sequence[str]) -> np.ndarray:
    """Embed a batch. Shape: (len(texts), dim). Rows are L2-normalised."""
    if not texts:
        return np.zeros((0, EMBED_DIM_FALLBACK), dtype=np.float32)
    if not settings.has_embeddings:
        return np.vstack([_fallback_embedding(t) for t in texts])
    try:
        out: list[list[float]] = []
        for start in range(0, len(texts), 64):
            batch = [t[:8000] for t in texts[start : start + 64]]
            resp = httpx.post(
                "https://api.openai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {settings.openai_api_key}"},
                json={"model": settings.embed_model, "input": batch},
                timeout=60,
            )
            resp.raise_for_status()
            out.extend(item["embedding"] for item in resp.json()["data"])
        arr = np.asarray(out, dtype=np.float32)
        norms = np.linalg.norm(arr, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return arr / norms
    except Exception as exc:  # network down, bad key, quota — degrade, don't crash
        log.warning("embedding provider failed (%s); using local fallback", exc)
        return np.vstack([_fallback_embedding(t) for t in texts])


def embed_one(text: str) -> np.ndarray:
    return embed([text])[0]


def pack_vector(vec: np.ndarray) -> bytes:
    return np.asarray(vec, dtype=np.float32).tobytes()


def unpack_vector(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype=np.float32)
