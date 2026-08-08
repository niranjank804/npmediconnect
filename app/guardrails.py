"""Safety rails: emergencies, medical-advice boundary, language, PII, grounding.

These run before and after every generated answer. They are deliberately
deterministic — a guardrail that depends on the model behaving correctly is not
a guardrail.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .config import DISCLAIMER, SUPPORTED_LANGUAGES

# --------------------------------------------------------------------------- #
# Emergency detection
# --------------------------------------------------------------------------- #

EMERGENCY_PATTERNS = [
    r"\bchest pain\b", r"\bheart attack\b", r"\bstroke\b", r"\bunconscious\b",
    r"\bnot breathing\b", r"\bcan'?t breathe\b", r"\bdifficulty breathing\b",
    r"\bsevere bleeding\b", r"\bbleeding heavily\b", r"\bseizure\b",
    r"\bsuicid", r"\bkill (my|him|her)self\b", r"\boverdose\b",
    r"\bcollapsed\b", r"\bemergency\b", r"\bdying\b", r"\bcritical condition\b",
    r"\bicu\b", r"\bcoma\b", r"\bसीने में दर्द\b", r"\bआपातकाल\b",
    r"\bحالة طارئة\b", r"\bألم في الصدر\b",
]
_EMERGENCY_RE = re.compile("|".join(EMERGENCY_PATTERNS), re.IGNORECASE)

EMERGENCY_REPLY = (
    "This sounds like it may be a medical emergency. Please contact your local "
    "emergency services or go to the nearest hospital immediately — do not wait "
    "for a reply here.\n\n"
    "Once the patient is stable, our care team can help with treatment planning "
    "in India. You can reach a care manager any time on WhatsApp at "
    "+91-9666111097.\n\n" + DISCLAIMER
)

# --------------------------------------------------------------------------- #
# Medical-advice boundary
# --------------------------------------------------------------------------- #

ADVICE_PATTERNS = [
    r"\bwhat (medicine|medication|drug|tablet|dose|dosage)\b",
    r"\bshould i (take|stop|start|use)\b",
    r"\bhow (much|many) (mg|ml|tablets?|pills?)\b",
    r"\bdo i have\b.*\?", r"\bam i suffering\b", r"\bdiagnose\b", r"\bdiagnosis of my\b",
    r"\bis it (cancer|serious|malignant|benign)\b",
    r"\bprescribe\b", r"\btreat myself\b", r"\bhome remedy\b",
    r"\binstead of surgery\b", r"\bcan i stop\b.*\b(medicine|medication)\b",
]
_ADVICE_RE = re.compile("|".join(ADVICE_PATTERNS), re.IGNORECASE)

ADVICE_BOUNDARY_NOTE = (
    "I can share what NP MediConnect coordinates and what the process looks like, "
    "but I can't advise on medication, dosage, or whether a specific treatment is "
    "right for you — that has to come from a treating doctor who has reviewed the "
    "patient's reports. Sharing the reports with us is the fastest route to that "
    "opinion."
)

# --------------------------------------------------------------------------- #
# PII redaction (for logs and gap reports, never for the care team's handoff)
# --------------------------------------------------------------------------- #

_PII_RULES = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "[email]"),
    (re.compile(r"(?<!\d)(\+?\d[\d\s().-]{7,}\d)(?!\d)"), "[phone]"),
    (re.compile(r"\b[A-Z]{1,2}\d{6,8}\b"), "[passport]"),
]


def redact(text: str) -> str:
    for pattern, replacement in _PII_RULES:
        text = pattern.sub(replacement, text)
    return text


# --------------------------------------------------------------------------- #
# Language detection
# --------------------------------------------------------------------------- #

_SCRIPTS = [
    ("hi", re.compile(r"[ऀ-ॿ]")),
    ("te", re.compile(r"[ఀ-౿]")),
    ("bn", re.compile(r"[ঀ-৿]")),
    ("ar", re.compile(r"[؀-ۿ]")),
]
_FRENCH = re.compile(
    r"\b(bonjour|merci|traitement|hôpital|hopital|combien|coûte|coute|je|vous|"
    r"pour|avec|opération|operation|santé|sante|médecin|medecin)\b",
    re.IGNORECASE,
)
_SWAHILI = re.compile(
    r"\b(habari|asante|matibabu|hospitali|bei|gharama|naomba|tafadhali|daktari|"
    r"upasuaji|ninaweza|nataka)\b",
    re.IGNORECASE,
)


def detect_language(text: str) -> str:
    """Best-effort language code. Falls back to English."""
    for code, pattern in _SCRIPTS:
        if len(pattern.findall(text)) >= 2:
            return code
    if len(_FRENCH.findall(text)) >= 2:
        return "fr"
    if len(_SWAHILI.findall(text)) >= 2:
        return "sw"
    return "en"


def language_name(code: str) -> str:
    return SUPPORTED_LANGUAGES.get(code, "English")


# --------------------------------------------------------------------------- #
# Screening + post-processing
# --------------------------------------------------------------------------- #


@dataclass
class Screening:
    is_emergency: bool
    seeks_medical_advice: bool
    language: str


def screen(text: str) -> Screening:
    return Screening(
        is_emergency=bool(_EMERGENCY_RE.search(text)),
        seeks_medical_advice=bool(_ADVICE_RE.search(text)),
        language=detect_language(text),
    )


_DISCLAIMER_MARKERS = ("does not provide medical advice", "medical care coordination")


def ensure_disclaimer(answer: str) -> str:
    """Every answer carries the disclaimer exactly once."""
    lowered = answer.lower()
    if any(marker in lowered for marker in _DISCLAIMER_MARKERS):
        return answer.strip()
    return f"{answer.strip()}\n\n_{DISCLAIMER}_"


_FABRICATION_RISK = re.compile(
    r"\b(dr\.?\s+[A-Z][a-z]+|apollo|fortis|medanta|max healthcare|artemis|manipal|"
    r"narayana|aiims|jci[- ]accredited)\b",
    re.IGNORECASE,
)


def flags_unsupported_specifics(answer: str, context: str) -> list[str]:
    """Named hospitals/doctors that do not appear in the retrieved context.

    NP MediConnect has not yet published hospital or doctor directories, so any
    such name in an answer is a hallucination until the knowledge base contains
    one. This check keeps working unchanged once those pages are ingested.
    """
    context_lower = context.lower()
    return sorted(
        {
            match.group(0)
            for match in _FABRICATION_RISK.finditer(answer)
            if match.group(0).lower() not in context_lower
        }
    )
