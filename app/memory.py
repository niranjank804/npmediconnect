"""Persistent patient memory: profile, conversation history, rolling summary.

A returning patient is recognised by their patient id (stored in the widget's
localStorage) or by a matching phone/email, so they never re-tell their story.
"""
from __future__ import annotations

import json
from typing import Any

from . import db, llm
from .config import settings

PROFILE_FIELDS = [
    "patient_name", "country", "age", "gender", "symptoms", "diagnosis",
    "treatment_required", "budget", "travel_dates", "companions",
    "preferred_hospital", "language", "contact",
]


def _row_to_patient(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "display_name": row["display_name"],
        "contact": row["contact"],
        "language": row["language"],
        "profile": json.loads(row["profile"] or "{}"),
        "summary": row["summary"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_patient(patient_id: str) -> dict[str, Any] | None:
    row = db.query_one("SELECT * FROM patients WHERE id=?", (patient_id,))
    return _row_to_patient(row) if row else None


def find_by_contact(contact: str) -> dict[str, Any] | None:
    contact = (contact or "").strip().lower()
    if not contact:
        return None
    row = db.query_one("SELECT * FROM patients WHERE LOWER(contact)=?", (contact,))
    return _row_to_patient(row) if row else None


def ensure_patient(patient_id: str | None, *, language: str = "en") -> dict[str, Any]:
    if patient_id:
        existing = get_patient(patient_id)
        if existing:
            return existing
    pid = patient_id or db.new_id("pat")
    ts = db.now()
    db.execute(
        "INSERT INTO patients (id, display_name, contact, language, profile, summary, "
        "created_at, updated_at) VALUES (?,'','',?,'{}','',?,?)",
        (pid, language, ts, ts),
    )
    return get_patient(pid)  # type: ignore[return-value]


def update_profile(patient_id: str, updates: dict[str, Any]) -> dict[str, Any]:
    """Merge newly-extracted fields. Existing values are never overwritten with blanks."""
    patient = get_patient(patient_id)
    if not patient:
        patient = ensure_patient(patient_id)
    profile = dict(patient["profile"])
    for key, value in (updates or {}).items():
        if key not in PROFILE_FIELDS:
            continue
        if value in (None, "", [], {}, "unknown"):
            continue
        profile[key] = value

    display_name = profile.get("patient_name") or patient["display_name"]
    contact = profile.get("contact") or patient["contact"]
    language = profile.get("language") or patient["language"]
    db.execute(
        "UPDATE patients SET profile=?, display_name=?, contact=?, language=?, updated_at=? "
        "WHERE id=?",
        (
            json.dumps(profile, ensure_ascii=False),
            display_name,
            contact,
            language,
            db.now(),
            patient_id,
        ),
    )
    return get_patient(patient_id)  # type: ignore[return-value]


def set_language(patient_id: str, language: str) -> None:
    db.execute(
        "UPDATE patients SET language=?, updated_at=? WHERE id=?",
        (language, db.now(), patient_id),
    )


# --------------------------------------------------------------------------- #
# Conversations
# --------------------------------------------------------------------------- #


def ensure_conversation(
    conversation_id: str | None, patient_id: str, channel: str = "web"
) -> str:
    if conversation_id:
        row = db.query_one("SELECT id FROM conversations WHERE id=?", (conversation_id,))
        if row:
            return row["id"]
    cid = conversation_id or db.new_id("con")
    ts = db.now()
    db.execute(
        "INSERT INTO conversations (id, patient_id, channel, status, created_at, updated_at) "
        "VALUES (?,?,?,'open',?,?)",
        (cid, patient_id, channel, ts, ts),
    )
    return cid


def add_message(
    conversation_id: str,
    role: str,
    content: str,
    *,
    agents: list[str] | None = None,
    citations: list[dict[str, Any]] | None = None,
    confidence: float | None = None,
    escalated: bool = False,
) -> str:
    mid = db.new_id("msg")
    ts = db.now()
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO messages (id, conversation_id, role, content, agents, citations, "
            "confidence, escalated, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                mid,
                conversation_id,
                role,
                content,
                json.dumps(agents or [], ensure_ascii=False),
                json.dumps(citations or [], ensure_ascii=False),
                confidence,
                int(escalated),
                ts,
            ),
        )
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (ts, conversation_id))
    return mid


def history(conversation_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT role, content, citations, confidence, created_at FROM messages "
        "WHERE conversation_id=? ORDER BY created_at DESC LIMIT ?",
        (conversation_id, limit),
    )
    return [
        {
            "role": r["role"],
            "content": r["content"],
            "citations": json.loads(r["citations"] or "[]"),
            "confidence": r["confidence"],
            "created_at": r["created_at"],
        }
        for r in reversed(rows)
    ]


def as_llm_messages(conversation_id: str, limit: int = 12) -> list[dict[str, str]]:
    """Conversation history in Messages API shape (user/assistant only)."""
    turns = [m for m in history(conversation_id, limit) if m["role"] in ("user", "assistant")]
    messages: list[dict[str, str]] = []
    for turn in turns:
        # The API rejects a leading assistant turn.
        if not messages and turn["role"] != "user":
            continue
        messages.append({"role": turn["role"], "content": turn["content"]})
    return messages


# --------------------------------------------------------------------------- #
# Long-term memory
# --------------------------------------------------------------------------- #

SUMMARY_SYSTEM = """You maintain the running case note for an international patient
coordinating treatment in India with NP MediConnect.

Rewrite the case note so it captures everything a care manager would need on the
patient's next contact: who the patient is, what they need, where they are in the
process, what has already been answered, and what is still outstanding.

Keep it under 150 words, factual, and free of speculation. Record only what the
patient actually said. Return the note text only."""


def refresh_summary(patient_id: str, conversation_id: str) -> str:
    """Fold the recent conversation into the patient's long-term summary."""
    patient = get_patient(patient_id)
    if not patient or not settings.has_llm:
        return patient["summary"] if patient else ""
    turns = history(conversation_id, 12)
    if not turns:
        return patient["summary"]

    transcript = "\n".join(f"{t['role']}: {t['content']}" for t in turns)
    prompt = (
        f"Existing case note:\n{patient['summary'] or '(none yet)'}\n\n"
        f"Known details:\n{json.dumps(patient['profile'], ensure_ascii=False)}\n\n"
        f"Recent conversation:\n{transcript}"
    )
    try:
        summary = llm.complete(
            SUMMARY_SYSTEM,
            [{"role": "user", "content": prompt}],
            max_tokens=600,
            effort="low",
            model=settings.router_model,
        )
    except Exception:
        return patient["summary"]
    db.execute(
        "UPDATE patients SET summary=?, updated_at=? WHERE id=?",
        (summary.strip(), db.now(), patient_id),
    )
    return summary.strip()


def recall(patient_id: str) -> str:
    """Compact memory block injected into the answering prompt."""
    patient = get_patient(patient_id)
    if not patient:
        return ""
    known = {k: v for k, v in patient["profile"].items() if v}
    lines: list[str] = []
    if known:
        lines.append("Known patient details: " + json.dumps(known, ensure_ascii=False))
    if patient["summary"]:
        lines.append(f"Case note so far: {patient['summary']}")
    return "\n".join(lines)


def missing_fields(patient_id: str) -> list[str]:
    """Intake fields still needed before the care team can produce an estimate."""
    required = ["patient_name", "country", "treatment_required", "contact"]
    patient = get_patient(patient_id)
    profile = patient["profile"] if patient else {}
    return [field for field in required if not profile.get(field)]
