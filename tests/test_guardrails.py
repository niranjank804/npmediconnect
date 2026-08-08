from app import guardrails
from app.config import DISCLAIMER


def test_detects_emergency():
    assert guardrails.screen("My father has severe chest pain right now").is_emergency
    assert guardrails.screen("patient is unconscious, please help").is_emergency
    assert not guardrails.screen("How much does a knee replacement cost?").is_emergency


def test_detects_medical_advice_requests():
    assert guardrails.screen("What medicine should I take for the pain?").seeks_medical_advice
    assert guardrails.screen("Should I stop my blood thinners before flying?").seeks_medical_advice
    assert not guardrails.screen("What documents do you need from me?").seeks_medical_advice


def test_language_detection():
    assert guardrails.detect_language("How much does bypass surgery cost?") == "en"
    assert guardrails.detect_language("मुझे इलाज के लिए क्या दस्तावेज़ चाहिए?") == "hi"
    assert guardrails.detect_language("كم تكلفة عملية القلب في الهند؟") == "ar"
    assert guardrails.detect_language("Bonjour, combien coûte une opération pour moi ?") == "fr"


def test_disclaimer_added_once():
    answer = guardrails.ensure_disclaimer("Treatment costs are 60-80% lower in India.")
    assert DISCLAIMER in answer
    assert guardrails.ensure_disclaimer(answer).count(DISCLAIMER) == 1


def test_pii_redaction():
    redacted = guardrails.redact("Reach me at ravi@example.com or +91 98765 43210")
    assert "ravi@example.com" not in redacted
    assert "98765" not in redacted
    assert "[email]" in redacted and "[phone]" in redacted


def test_flags_hospital_names_absent_from_sources():
    answer = "We recommend Apollo Hospitals and Dr. Sharma for your transplant."
    flags = guardrails.flags_unsupported_specifics(answer, context="Treatment costs in India...")
    assert flags  # both the hospital and the doctor name are ungrounded


def test_does_not_flag_names_present_in_sources():
    context = "NP MediConnect partners with Apollo Hospitals for cardiac care."
    answer = "Apollo Hospitals is one of the partner hospitals."
    assert guardrails.flags_unsupported_specifics(answer, context) == []
