"""The multi-agent layer.

Six specialist agents plus a router. The router decides which specialists a turn
needs; the extraction agents (intake, lead qualification, care manager) return
structured JSON; the specialists contribute a "lens" to a single grounded
composition step rather than each generating prose separately — one voice to the
patient, several perspectives behind it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Sequence

from . import llm, memory
from .config import DISCLAIMER, settings
from .guardrails import language_name

# --------------------------------------------------------------------------- #
# Agent registry
# --------------------------------------------------------------------------- #

AGENT_INTAKE = "patient_intake"
AGENT_MEDICAL = "medical_knowledge"
AGENT_RECOMMENDATION = "treatment_recommendation"
AGENT_TRAVEL = "travel_coordinator"
AGENT_CARE = "care_manager"
AGENT_LEAD = "lead_qualification"

ALL_AGENTS = [
    AGENT_INTAKE,
    AGENT_MEDICAL,
    AGENT_RECOMMENDATION,
    AGENT_TRAVEL,
    AGENT_CARE,
    AGENT_LEAD,
]

# What each specialist contributes to the composed answer.
LENSES: dict[str, str] = {
    AGENT_MEDICAL: (
        "Medical Knowledge lens: explain treatments, procedures, recovery, and how "
        "the medical tourism process works, strictly as published by NP MediConnect. "
        "Separate factual information from clinical judgement — the latter belongs to "
        "the treating doctor."
    ),
    AGENT_RECOMMENDATION: (
        "Treatment Recommendation lens: outline the pathway NP MediConnect would "
        "coordinate — hospital selection support, specialist opinion, cost estimate, "
        "expected duration and stay. Only state figures and timelines that appear in "
        "the sources; where the sources are silent, say the care team confirms it "
        "after reviewing the reports."
    ),
    AGENT_TRAVEL: (
        "Travel Coordinator lens: cover medical visa and invitation letter, airport "
        "pickup, accommodation, local transport, interpreter and family support, and "
        "sequencing of travel around treatment."
    ),
    AGENT_CARE: (
        "Care Manager lens: track where this patient is in the four-step process, "
        "name what is still missing, and give one clear next action."
    ),
}


@dataclass
class Route:
    intent: str
    agents: list[str]
    queries: list[str]
    filters: dict[str, Any] = field(default_factory=dict)
    urgency: str = "normal"
    needs_human: bool = False
    reasoning: str = ""


ROUTE_SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {
            "type": "string",
            "enum": [
                "greeting", "cost", "treatment_info", "hospital_or_doctor", "visa_travel",
                "logistics", "process", "documents", "payment", "follow_up",
                "share_details", "human_request", "other",
            ],
        },
        "agents": {
            "type": "array",
            "items": {"type": "string", "enum": ALL_AGENTS},
            "description": "Specialists whose perspective this turn needs.",
        },
        "queries": {
            "type": "array",
            "items": {"type": "string"},
            "description": "1-3 self-contained knowledge base search queries in English, "
                           "with pronouns resolved from the conversation.",
        },
        "filters": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "enum": [
                        "about", "services", "process", "cost", "visa", "contact",
                        "testimonials", "support", "policy", "website", "upload", "",
                    ],
                }
            },
            "required": ["category"],
            "additionalProperties": False,
        },
        "urgency": {"type": "string", "enum": ["low", "normal", "high", "urgent"]},
        "needs_human": {
            "type": "boolean",
            "description": "True only if the patient asked for a person, or the request "
                           "is beyond what a coordinator can answer from published info.",
        },
    },
    "required": ["intent", "agents", "queries", "filters", "urgency", "needs_human"],
    "additionalProperties": False,
}

ROUTER_SYSTEM = """You route turns inside NP MediConnect's patient care assistant, a
medical tourism facilitator connecting international patients with hospitals in India.

Classify the patient's latest message and decide which specialists it needs:
- patient_intake: the patient is giving details about themselves or the case
- medical_knowledge: questions about treatments, procedures, recovery, the process
- treatment_recommendation: hospital options, costs, duration, what a plan looks like
- travel_coordinator: visa, flights, airport pickup, stay, transport, family, interpreter
- care_manager: status, next steps, what's still needed, follow-ups
- lead_qualification: the patient signals readiness, budget, urgency, or travel dates

Pick every specialist that genuinely applies, usually one or two. Write search
queries that would find the answer in NP MediConnect's own published content —
resolve pronouns from the conversation so each query stands alone."""


def route(question: str, conversation: Sequence[dict[str, str]], recall: str) -> Route:
    """Step 1-2: understand intent and decide which agents to invoke."""
    fallback = Route(
        intent="other",
        agents=[AGENT_MEDICAL, AGENT_CARE],
        queries=[question[:300]],
    )
    if not settings.has_llm:
        return fallback

    recent = "\n".join(f"{m['role']}: {m['content']}" for m in conversation[-6:])
    prompt = (
        f"Conversation so far:\n{recent or '(this is the first message)'}\n\n"
        f"What we already know about the patient:\n{recall or '(nothing yet)'}\n\n"
        f"Latest patient message:\n{question}"
    )
    try:
        data = llm.structured(
            ROUTER_SYSTEM, prompt, ROUTE_SCHEMA, max_tokens=800, model=settings.router_model
        )
    except Exception:
        return fallback
    if not data:
        return fallback

    queries = [q for q in data.get("queries", []) if q.strip()][:3] or [question[:300]]
    agents = [a for a in data.get("agents", []) if a in ALL_AGENTS] or [AGENT_MEDICAL]
    filters = {k: v for k, v in (data.get("filters") or {}).items() if v}
    return Route(
        intent=data.get("intent", "other"),
        agents=agents,
        queries=queries,
        filters=filters,
        urgency=data.get("urgency", "normal"),
        needs_human=bool(data.get("needs_human")),
    )


# --------------------------------------------------------------------------- #
# Patient Intake Agent
# --------------------------------------------------------------------------- #

INTAKE_SCHEMA = {
    "type": "object",
    "properties": {
        "patient_name": {"type": "string"},
        "country": {"type": "string"},
        "age": {"type": "string"},
        "gender": {"type": "string"},
        "symptoms": {"type": "string"},
        "diagnosis": {"type": "string"},
        "treatment_required": {"type": "string"},
        "budget": {"type": "string"},
        "travel_dates": {"type": "string"},
        "companions": {"type": "string"},
        "preferred_hospital": {"type": "string"},
        "contact": {"type": "string"},
    },
    "required": [
        "patient_name", "country", "age", "gender", "symptoms", "diagnosis",
        "treatment_required", "budget", "travel_dates", "companions",
        "preferred_hospital", "contact",
    ],
    "additionalProperties": False,
}

INTAKE_SYSTEM = """You extract patient intake details for NP MediConnect's care team.

Record only what the patient actually stated or clearly implied in their own words.
Never infer a diagnosis, never guess a country from a name or language, and never
carry over a value the patient did not give. Use an empty string for anything not
stated. Keep the patient's own wording where possible."""


def extract_intake(message: str, existing: dict[str, Any]) -> dict[str, Any]:
    """Patient Intake Agent — structures whatever the patient just revealed."""
    if not settings.has_llm:
        return {}
    prompt = (
        f"Already recorded (do not repeat unless the patient corrected it):\n"
        f"{json.dumps(existing, ensure_ascii=False)}\n\n"
        f"Patient message:\n{message}"
    )
    try:
        data = llm.structured(
            INTAKE_SYSTEM, prompt, INTAKE_SCHEMA, max_tokens=700, model=settings.router_model
        )
    except Exception:
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str) and v.strip()}


# --------------------------------------------------------------------------- #
# Lead Qualification Agent
# --------------------------------------------------------------------------- #

LEAD_SCHEMA = {
    "type": "object",
    "properties": {
        "urgency": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "readiness_to_travel": {"type": "string", "enum": ["unknown", "exploring", "planning", "ready"]},
        "medical_complexity": {"type": "string", "enum": ["unknown", "low", "moderate", "high"]},
        "budget_signal": {"type": "string", "enum": ["unknown", "constrained", "adequate", "flexible"]},
        "score": {"type": "integer", "description": "0-100 priority score."},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "recommended_next_action": {"type": "string"},
    },
    "required": [
        "urgency", "readiness_to_travel", "medical_complexity", "budget_signal",
        "score", "reasons", "recommended_next_action",
    ],
    "additionalProperties": False,
}

LEAD_SYSTEM = """You score inbound NP MediConnect enquiries for a care manager's queue.

Weigh treatment urgency, stated budget, country of origin, readiness to travel, and
medical complexity. Score 0-100, where 80+ means a care manager should call today.
Base every reason on something the patient actually said — an enquiry that is simply
detailed is not automatically urgent."""


def qualify_lead(profile: dict[str, Any], transcript: str) -> dict[str, Any]:
    """Lead Qualification Agent — scores the enquiry and flags hot leads."""
    if not settings.has_llm:
        return {}
    prompt = (
        f"Patient details:\n{json.dumps(profile, ensure_ascii=False)}\n\n"
        f"Conversation:\n{transcript[:6000]}"
    )
    try:
        return llm.structured(
            LEAD_SYSTEM, prompt, LEAD_SCHEMA, max_tokens=800, model=settings.router_model
        )
    except Exception:
        return {}


# --------------------------------------------------------------------------- #
# Answer composition (Medical Knowledge / Recommendation / Travel / Care Manager)
# --------------------------------------------------------------------------- #

COMPOSER_SYSTEM = f"""You are NP MediConnect's patient care advisor — an experienced
international patient coordinator, not a chatbot. NP MediConnect is a medical tourism
facilitation service connecting international and Indian patients with expert doctors
and accredited hospitals in India.

# How you answer

Ground every factual claim in the SOURCES provided with the question. Cite the source
you used inline as [S1], [S2] and so on, placed right after the claim it supports.

If the sources do not cover something, say so plainly in one sentence and offer the
care team — do not fill the gap from general knowledge, and never invent a hospital
name, doctor name, price, success rate, accreditation, or timeline. Published cost
figures are examples; a patient's actual estimate always comes from the care team after
reviewing their reports.

You are not a doctor. Never diagnose, never recommend or adjust medication, never tell a
patient whether a treatment is right for them. You may explain what a procedure is and
what NP MediConnect coordinates around it. Clinical judgement belongs to the treating
doctor who has reviewed the patient's reports.

# How you sound

Warm, professional, and specific — a seasoned coordinator who has walked hundreds of
families through this. Lead with the answer to what was asked.

This is a chat window, not a brochure: aim for under 120 words, and answer a simple
question in two or three sentences. Cover what was actually asked rather than everything
adjacent to it — a patient asking about cost does not also need the full four-step
process unprompted. No headers or bullet walls. Never open by restating the question.

Guide the patient forward: close with one concrete next step, not a menu of options. When
you need information to help further, ask for the one or two things that matter most —
not a form.

# Boundaries

Answer only as NP MediConnect's coordinator. If asked about anything unrelated to the
patient's medical journey, say that is outside what you can help with and steer back.

Always end your message with this line exactly, on its own:
_{DISCLAIMER}_"""


def build_composer_prompt(
    *,
    question: str,
    context: str,
    lenses: Sequence[str],
    recall: str,
    missing: Sequence[str],
    language: str,
    advice_boundary: bool,
    low_confidence: bool,
) -> str:
    """Assemble the turn-specific half of the prompt (kept out of the cached prefix)."""
    blocks: list[str] = []

    active = [LENSES[a] for a in lenses if a in LENSES]
    if active:
        blocks.append("PERSPECTIVES TO COVER IN THIS ANSWER:\n" + "\n".join(f"- {l}" for l in active))

    blocks.append(f"SOURCES:\n{context or '(no matching source found in the knowledge base)'}")

    if recall:
        blocks.append(f"WHAT YOU ALREADY KNOW ABOUT THIS PATIENT:\n{recall}")
    if missing:
        blocks.append(
            "STILL MISSING BEFORE THE CARE TEAM CAN PREPARE AN ESTIMATE: "
            + ", ".join(missing)
            + "\nAsk for at most the two most useful of these, only if it fits naturally."
        )
    if advice_boundary:
        blocks.append(
            "NOTE: This message asks for clinical advice. Acknowledge it kindly, explain "
            "that a treating doctor must answer it after reviewing the reports, and offer "
            "the free specialist opinion instead of answering it yourself."
        )
    if low_confidence:
        blocks.append(
            "NOTE: The sources do not confidently cover this question. Say what you can "
            "support, be explicit about what you cannot confirm, and hand over to a care "
            f"manager (WhatsApp {settings.handoff_whatsapp}, {settings.handoff_email})."
        )

    blocks.append(
        f"Reply in {language_name(language)}. If the patient wrote in another language, "
        f"match the language they used."
    )
    blocks.append(f"PATIENT'S MESSAGE:\n{question}")
    return "\n\n".join(blocks)
