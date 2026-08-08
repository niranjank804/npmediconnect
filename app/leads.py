"""Lead scoring and human handoff."""
from __future__ import annotations

import json
from typing import Any

from . import db, memory
from .config import settings
from .guardrails import redact

HIGH_VALUE_TREATMENTS = (
    "transplant", "bypass", "cardiac", "heart", "cancer", "oncology", "neuro",
    "spine", "joint replacement", "knee", "hip", "liver", "kidney", "bone marrow",
    "ivf", "bariatric",
)


def _deterministic_score(profile: dict[str, Any], urgency: str) -> tuple[int, list[str]]:
    """Baseline score used when the LLM agent is unavailable or silent."""
    score = 0
    reasons: list[str] = []
    if profile.get("treatment_required"):
        score += 20
        reasons.append("Treatment need stated")
        if any(t in profile["treatment_required"].lower() for t in HIGH_VALUE_TREATMENTS):
            score += 15
            reasons.append("Major procedure")
    if profile.get("country"):
        score += 10
        reasons.append("Country known")
    if profile.get("contact"):
        score += 15
        reasons.append("Reachable contact shared")
    if profile.get("travel_dates"):
        score += 15
        reasons.append("Travel dates given")
    if profile.get("budget"):
        score += 10
        reasons.append("Budget discussed")
    if profile.get("diagnosis") or profile.get("symptoms"):
        score += 10
        reasons.append("Clinical details shared")
    score += {"urgent": 20, "critical": 20, "high": 12, "normal": 0, "medium": 5, "low": 0}.get(
        urgency, 0
    )
    if urgency in ("urgent", "critical", "high"):
        reasons.append(f"Urgency: {urgency}")
    return min(score, 100), reasons


def priority_of(score: int) -> str:
    if score >= 80:
        return "critical"
    if score >= 60:
        return "high"
    if score >= 35:
        return "medium"
    return "low"


def upsert_lead(
    patient_id: str,
    conversation_id: str,
    *,
    profile: dict[str, Any],
    qualification: dict[str, Any] | None,
    urgency: str = "normal",
) -> dict[str, Any]:
    qualification = qualification or {}
    base_score, base_reasons = _deterministic_score(profile, urgency)

    agent_score = qualification.get("score")
    if isinstance(agent_score, int):
        # Trust the agent, floored by the deterministic signals it may have missed.
        score = max(min(agent_score, 100), base_score // 2)
        reasons = qualification.get("reasons") or base_reasons
    else:
        score, reasons = base_score, base_reasons

    missing = memory.missing_fields(patient_id)
    next_action = qualification.get("recommended_next_action") or (
        f"Collect: {', '.join(missing)}" if missing else "Prepare cost estimate and hospital options"
    )
    priority = priority_of(score)
    ts = db.now()

    existing = db.query_one(
        "SELECT id FROM leads WHERE patient_id=? ORDER BY created_at DESC LIMIT 1",
        (patient_id,),
    )
    payload = (
        score,
        priority,
        json.dumps(reasons, ensure_ascii=False),
        json.dumps(missing, ensure_ascii=False),
        next_action,
        ts,
    )
    if existing:
        db.execute(
            "UPDATE leads SET score=?, priority=?, reasons=?, missing=?, next_action=?, "
            "updated_at=?, conversation_id=? WHERE id=?",
            (*payload, conversation_id, existing["id"]),
        )
        lead_id = existing["id"]
    else:
        lead_id = db.new_id("lea")
        db.execute(
            "INSERT INTO leads (id, patient_id, conversation_id, score, priority, status, "
            "reasons, missing, next_action, created_at, updated_at) "
            "VALUES (?,?,?,?,?, 'new', ?,?,?,?,?)",
            (lead_id, patient_id, conversation_id, score, priority,
             json.dumps(reasons, ensure_ascii=False),
             json.dumps(missing, ensure_ascii=False), next_action, ts, ts),
        )

    return {
        "id": lead_id,
        "score": score,
        "priority": priority,
        "reasons": reasons,
        "missing": missing,
        "next_action": next_action,
        "qualification": qualification,
    }


# --------------------------------------------------------------------------- #
# Human handoff
# --------------------------------------------------------------------------- #


def create_handoff(
    conversation_id: str, patient_id: str, reason: str, *, intent: str = "", extra: dict | None = None
) -> dict[str, Any]:
    """Package the case for a care manager: summary, details, documents, next actions."""
    patient = memory.get_patient(patient_id) or {}
    turns = memory.history(conversation_id, 30)
    transcript = "\n".join(f"{t['role']}: {t['content']}" for t in turns)
    uploads = db.query(
        "SELECT filename, size_bytes, created_at FROM documents_uploaded WHERE patient_id=?",
        (patient_id,),
    )
    lead = db.query_one(
        "SELECT score, priority, missing, next_action FROM leads WHERE patient_id=? "
        "ORDER BY updated_at DESC LIMIT 1",
        (patient_id,),
    )

    payload = {
        "patient": {
            "id": patient_id,
            "name": patient.get("display_name", ""),
            "contact": patient.get("contact", ""),
            "language": patient.get("language", "en"),
            "profile": patient.get("profile", {}),
        },
        "case_note": patient.get("summary", ""),
        "identified_intent": intent,
        "documents": [dict(u) for u in uploads],
        "lead": dict(lead) if lead else {},
        "missing_information": memory.missing_fields(patient_id),
        "transcript": transcript,
        **(extra or {}),
    }

    handoff_id = db.new_id("hnd")
    db.execute(
        "INSERT INTO handoffs (id, conversation_id, patient_id, reason, summary, payload, "
        "status, created_at) VALUES (?,?,?,?,?,?, 'pending', ?)",
        (
            handoff_id,
            conversation_id,
            patient_id,
            reason,
            patient.get("summary", "") or transcript[-800:],
            json.dumps(payload, ensure_ascii=False),
            db.now(),
        ),
    )
    db.audit("assistant", "handoff_created", {"handoff_id": handoff_id, "reason": reason})
    return {
        "handoff_id": handoff_id,
        "reason": reason,
        "whatsapp": settings.handoff_whatsapp,
        "email": settings.handoff_email,
    }


def record_gap(question: str, confidence: float, language: str = "en") -> None:
    """Track questions the knowledge base could not answer, for the admin dashboard."""
    safe = redact(question.strip())[:500]
    existing = db.query_one("SELECT id, hits FROM knowledge_gaps WHERE question=?", (safe,))
    ts = db.now()
    if existing:
        db.execute(
            "UPDATE knowledge_gaps SET hits=?, confidence=?, updated_at=? WHERE id=?",
            (existing["hits"] + 1, confidence, ts, existing["id"]),
        )
    else:
        db.execute(
            "INSERT INTO knowledge_gaps (id, question, language, confidence, hits, resolved, "
            "created_at, updated_at) VALUES (?,?,?,?,1,0,?,?)",
            (db.new_id("gap"), safe, language, confidence, ts, ts),
        )
