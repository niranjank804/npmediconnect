"""The agentic loop: one patient message in, one grounded answer out.

Per turn: screen -> understand intent -> plan subtasks -> retrieve -> validate ->
compose grounded answer -> guardrail -> qualify the lead -> persist memory ->
escalate to a human when confidence is low or the case needs one.
"""
from __future__ import annotations

import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import agents, guardrails, leads, llm, memory, retrieval
from .config import DISCLAIMER, settings

log = logging.getLogger("npmc.orchestrator")

HUMAN_INTENTS = {"human_request"}

_CITATION_RE = re.compile(r"\[S(\d+)\]")

NO_LLM_REPLY = (
    "Thanks for reaching out to NP MediConnect. Our assistant is not fully configured "
    "yet, so I can't answer in detail right now — but a care manager can help you "
    f"straight away on WhatsApp at {settings.handoff_whatsapp} or "
    f"{settings.handoff_email}.\n\n_{DISCLAIMER}_"
)


@dataclass
class TurnContext:
    patient_id: str
    conversation_id: str
    question: str
    language: str
    screening: guardrails.Screening
    route: agents.Route
    passages: list[retrieval.Passage] = field(default_factory=list)
    context_text: str = ""
    confidence: float = 0.0
    system_prompt: str = ""
    user_prompt: str = ""
    short_circuit: str | None = None


def _prepare(
    *,
    message: str,
    patient_id: str | None,
    conversation_id: str | None,
    channel: str = "web",
) -> TurnContext:
    """Steps 1-5: screen, remember, route, retrieve, validate."""
    screening = guardrails.screen(message)

    patient = memory.ensure_patient(patient_id, language=screening.language)
    pid = patient["id"]
    cid = memory.ensure_conversation(conversation_id, pid, channel)
    memory.add_message(cid, "user", message)
    if screening.language != patient["language"]:
        memory.set_language(pid, screening.language)

    # Emergencies bypass everything else — nothing here is worth a delay.
    if screening.is_emergency:
        ctx = TurnContext(
            patient_id=pid,
            conversation_id=cid,
            question=message,
            language=screening.language,
            screening=screening,
            route=agents.Route(intent="emergency", agents=[agents.AGENT_CARE], queries=[],
                               urgency="urgent", needs_human=True),
            short_circuit=guardrails.EMERGENCY_REPLY,
        )
        return ctx

    if not settings.has_llm:
        return TurnContext(
            patient_id=pid,
            conversation_id=cid,
            question=message,
            language=screening.language,
            screening=screening,
            route=agents.Route(intent="other", agents=[], queries=[], needs_human=True),
            short_circuit=NO_LLM_REPLY,
        )

    recall = memory.recall(pid)
    conversation = memory.as_llm_messages(cid, limit=10)[:-1]  # exclude the message just added

    # Intake extraction and routing are independent reads of the same message, so
    # run them together rather than paying for two sequential round trips.
    with ThreadPoolExecutor(max_workers=2) as pool:
        intake_task = pool.submit(agents.extract_intake, message, patient["profile"])
        route_task = pool.submit(agents.route, message, conversation, recall)
        extracted = intake_task.result()
        plan = route_task.result()

    if extracted:
        memory.update_profile(pid, extracted)
        recall = memory.recall(pid)

    passages = retrieval.retrieve(
        plan.queries, filters=plan.filters, rerank_query=message
    )
    # Score confidence against the router's English search queries, not the raw
    # message — otherwise every question in Hindi or Arabic scores zero against an
    # English knowledge base and gets escalated for no reason.
    context_text = retrieval.compress(passages, " ".join(plan.queries) or message)
    confidence = retrieval.confidence(passages, plan.queries or [message])

    low_confidence = confidence < settings.min_confidence
    user_prompt = agents.build_composer_prompt(
        question=message,
        context=context_text,
        lenses=plan.agents,
        recall=recall,
        missing=memory.missing_fields(pid),
        language=screening.language,
        advice_boundary=screening.seeks_medical_advice,
        low_confidence=low_confidence,
    )

    return TurnContext(
        patient_id=pid,
        conversation_id=cid,
        question=message,
        language=screening.language,
        screening=screening,
        route=plan,
        passages=passages,
        context_text=context_text,
        confidence=confidence,
        system_prompt=agents.COMPOSER_SYSTEM,
        user_prompt=user_prompt,
    )


def _refresh_summary_quietly(patient_id: str, conversation_id: str) -> None:
    try:
        memory.refresh_summary(patient_id, conversation_id)
    except Exception:
        log.warning("background summary refresh failed", exc_info=True)


def _llm_messages(ctx: TurnContext) -> list[dict[str, str]]:
    history = memory.as_llm_messages(ctx.conversation_id, limit=10)
    if history and history[-1]["role"] == "user":
        history = history[:-1]  # the current turn is carried by the composed prompt
    return [*history, {"role": "user", "content": ctx.user_prompt}]


def _finalize(ctx: TurnContext, answer: str) -> dict[str, Any]:
    """Steps 6-10: guardrail the answer, score the lead, persist, escalate."""
    answer = guardrails.ensure_disclaimer(answer)

    unsupported = guardrails.flags_unsupported_specifics(answer, ctx.context_text)
    if unsupported:
        # A specific we cannot trace to a source is a hallucination — hand over
        # rather than let it reach the patient.
        log.warning("unsupported specifics in answer: %s", unsupported)
        answer = guardrails.ensure_disclaimer(
            "I want to make sure you get accurate information here rather than "
            "something I can't verify. Let me connect you with one of our care "
            f"managers — you can reach them directly on WhatsApp at "
            f"{settings.handoff_whatsapp} or at {settings.handoff_email}, and they'll "
            "come back with hospital and doctor options for your case."
        )
        ctx.confidence = min(ctx.confidence, 0.2)

    # Retrieval confidence measures the *question*; the citation count measures the
    # *answer*. A grounded reply that cites several sources is not a knowledge gap
    # just because the patient's phrasing shared few rare terms with the corpus —
    # requiring both signals to be weak stops well-answered turns escalating.
    cited_sources = len(set(_CITATION_RE.findall(answer)))
    low_confidence = ctx.confidence < settings.min_confidence and cited_sources < 2
    no_support = ctx.confidence < settings.min_confidence / 2

    needs_human = (
        ctx.route.needs_human
        or ctx.route.intent in HUMAN_INTENTS
        or ctx.route.urgency in ("urgent", "critical")
        or low_confidence
        or no_support
        or bool(unsupported)
        or ctx.screening.is_emergency
    )

    citations = [p.citation() for p in ctx.passages[:5]]
    memory.add_message(
        ctx.conversation_id,
        "assistant",
        answer,
        agents=ctx.route.agents,
        citations=citations,
        confidence=ctx.confidence,
        escalated=needs_human,
    )

    patient = memory.get_patient(ctx.patient_id) or {}
    profile = patient.get("profile", {})
    transcript = "\n".join(
        f"{t['role']}: {t['content']}" for t in memory.history(ctx.conversation_id, 20)
    )

    qualification: dict[str, Any] = {}
    if settings.has_llm and (
        agents.AGENT_LEAD in ctx.route.agents or ctx.route.intent == "share_details" or profile
    ):
        qualification = agents.qualify_lead(profile, transcript)

    lead = leads.upsert_lead(
        ctx.patient_id,
        ctx.conversation_id,
        profile=profile,
        qualification=qualification,
        urgency=ctx.route.urgency,
    )

    handoff = None
    if needs_human:
        reason = (
            "emergency" if ctx.screening.is_emergency
            else "unverifiable_specifics" if unsupported
            else "patient_requested_human" if ctx.route.intent in HUMAN_INTENTS
            else "urgent_case" if ctx.route.urgency in ("urgent", "critical")
            else "low_confidence"
        )
        handoff = leads.create_handoff(
            ctx.conversation_id, ctx.patient_id, reason, intent=ctx.route.intent
        )

    if low_confidence and not ctx.screening.is_emergency:
        leads.record_gap(ctx.question, ctx.confidence, ctx.language)

    # The rolling case note is for the *next* contact, so it never needs to hold
    # up this reply. Refresh it off the request path.
    threading.Thread(
        target=_refresh_summary_quietly,
        args=(ctx.patient_id, ctx.conversation_id),
        daemon=True,
    ).start()

    return {
        "answer": answer,
        "patient_id": ctx.patient_id,
        "conversation_id": ctx.conversation_id,
        "language": ctx.language,
        "intent": ctx.route.intent,
        "agents": ctx.route.agents,
        "citations": citations,
        "confidence": ctx.confidence,
        "escalated": needs_human,
        "handoff": handoff,
        "lead": {k: lead[k] for k in ("score", "priority", "missing", "next_action")},
    }


def handle_turn(
    message: str,
    *,
    patient_id: str | None = None,
    conversation_id: str | None = None,
    channel: str = "web",
) -> dict[str, Any]:
    """Full non-streaming turn."""
    ctx = _prepare(
        message=message, patient_id=patient_id, conversation_id=conversation_id, channel=channel
    )
    if ctx.short_circuit is not None:
        return _finalize(ctx, ctx.short_circuit)

    try:
        answer = llm.complete(
            ctx.system_prompt,
            _llm_messages(ctx),
            max_tokens=1200,
            effort="low",
        )
    except llm.LLMRefusal:
        answer = (
            "I'd rather not answer that one myself — let me put you in touch with a "
            f"care manager who can help properly, on WhatsApp at {settings.handoff_whatsapp}."
        )
        ctx.confidence = 0.0
    except Exception as exc:
        log.exception("composition failed")
        ctx.confidence = 0.0
        answer = (
            "I'm having trouble reaching our system right now. Our care team can help "
            f"you directly on WhatsApp at {settings.handoff_whatsapp} or at "
            f"{settings.handoff_email}."
        )
        db_detail = {"error": str(exc)[:200]}
        log.debug("failure detail: %s", db_detail)

    return _finalize(ctx, answer)


def stream_turn(
    message: str,
    *,
    patient_id: str | None = None,
    conversation_id: str | None = None,
    channel: str = "web",
) -> Iterator[tuple[str, Any]]:
    """Streaming turn. Yields ('delta', text) chunks then ('done', result)."""
    ctx = _prepare(
        message=message, patient_id=patient_id, conversation_id=conversation_id, channel=channel
    )
    if ctx.short_circuit is not None:
        yield "delta", ctx.short_circuit
        yield "done", _finalize(ctx, ctx.short_circuit)
        return

    parts: list[str] = []
    try:
        for delta in llm.stream_complete(
            ctx.system_prompt, _llm_messages(ctx), max_tokens=1200, effort="low"
        ):
            parts.append(delta)
            yield "delta", delta
    except Exception:
        log.exception("streaming composition failed")
        if not parts:
            fallback = (
                "I'm having trouble reaching our system right now. Our care team can "
                f"help you directly on WhatsApp at {settings.handoff_whatsapp}."
            )
            parts.append(fallback)
            ctx.confidence = 0.0
            yield "delta", fallback

    answer = "".join(parts)
    result = _finalize(ctx, answer)
    # The guardrail may have replaced the streamed text; tell the client either way.
    result["replaced"] = result["answer"] != guardrails.ensure_disclaimer(answer)
    yield "done", result
