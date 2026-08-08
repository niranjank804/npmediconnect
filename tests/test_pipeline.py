"""End-to-end behaviour with no LLM configured.

Everything that must work without the model — screening, memory, lead scoring,
handoff packaging, the API surface — is exercised here.
"""
from base64 import b64encode

from fastapi.testclient import TestClient

from app import db, ingest, leads, memory, orchestrator
from app.api import app
from app.config import DISCLAIMER, settings

AUTH = {"Authorization": "Basic " + b64encode(b"admin:test-pass").decode()}


def test_emergency_short_circuits_and_escalates():
    result = orchestrator.handle_turn("My father is having a heart attack, what do I do?")
    assert "emergency services" in result["answer"].lower()
    assert result["escalated"] is True
    assert result["handoff"]["reason"] == "emergency"
    assert DISCLAIMER in result["answer"]


def test_normal_turn_without_llm_offers_care_manager():
    result = orchestrator.handle_turn("How much does a kidney transplant cost?")
    assert result["escalated"] is True
    # Read the configured number rather than a literal — a deployment may format it
    # differently in .env, and the contract is "hands over", not "prints this string".
    assert settings.handoff_whatsapp in result["answer"]
    assert result["patient_id"] and result["conversation_id"]


def test_conversation_and_memory_persist_across_turns():
    first = orchestrator.handle_turn("Hello, I need treatment in India")
    second = orchestrator.handle_turn(
        "It is for my mother",
        patient_id=first["patient_id"],
        conversation_id=first["conversation_id"],
    )
    assert second["conversation_id"] == first["conversation_id"]
    turns = memory.history(first["conversation_id"], 20)
    assert len([t for t in turns if t["role"] == "user"]) == 2


def test_profile_merge_never_clears_known_values():
    patient = memory.ensure_patient(None)
    memory.update_profile(patient["id"], {"country": "Kenya", "treatment_required": "bypass"})
    memory.update_profile(patient["id"], {"country": "", "budget": "8000 USD"})
    profile = memory.get_patient(patient["id"])["profile"]
    assert profile["country"] == "Kenya"
    assert profile["budget"] == "8000 USD"
    assert "contact" in memory.missing_fields(patient["id"])


def test_lead_scoring_rises_with_completeness():
    patient = memory.ensure_patient(None)
    thin = leads.upsert_lead(patient["id"], "", profile={"country": "Kenya"}, qualification=None)
    memory.update_profile(
        patient["id"],
        {
            "patient_name": "A. Otieno",
            "country": "Kenya",
            "treatment_required": "kidney transplant",
            "contact": "+254700000000",
            "travel_dates": "next month",
            "budget": "15000 USD",
        },
    )
    rich = leads.upsert_lead(
        patient["id"],
        "",
        profile=memory.get_patient(patient["id"])["profile"],
        qualification=None,
        urgency="high",
    )
    assert rich["score"] > thin["score"]
    assert rich["priority"] in ("high", "critical")
    assert rich["missing"] == []


def test_handoff_packages_the_whole_case():
    result = orchestrator.handle_turn("I want to speak to a care manager")
    memory.update_profile(result["patient_id"], {"patient_name": "Test Patient", "country": "UAE"})
    handoff = leads.create_handoff(
        result["conversation_id"], result["patient_id"], "patient_requested_human"
    )
    row = db.query_one("SELECT payload FROM handoffs WHERE id=?", (handoff["handoff_id"],))
    assert row is not None
    import json

    payload = json.loads(row["payload"])
    assert payload["patient"]["profile"]["country"] == "UAE"
    assert payload["transcript"]
    assert "missing_information" in payload


def test_knowledge_gaps_are_recorded():
    orchestrator.handle_turn("Do you arrange cosmetic dentistry in Goa with crypto payment?")
    rows = db.query("SELECT question FROM knowledge_gaps")
    assert rows  # low-confidence questions become content to write


# --------------------------------------------------------------------------- #
# HTTP surface
# --------------------------------------------------------------------------- #

client = TestClient(app)


def test_health_reports_index_state():
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert body["documents"] >= 8
    assert body["passages"] > 0
    assert body["disclaimer"] == DISCLAIMER


def test_chat_endpoint_returns_session_ids():
    body = client.post("/api/chat", json={"message": "What services do you offer?"}).json()
    assert body["patient_id"] and body["conversation_id"]
    assert DISCLAIMER in body["answer"]


def test_widget_and_demo_are_served():
    assert client.get("/widget.js").status_code == 200
    assert "NPMediConnect" in client.get("/widget.js").text
    assert client.get("/").status_code == 200


def test_admin_requires_credentials():
    assert client.get("/api/admin/stats").status_code == 401
    assert client.get("/api/admin/stats", headers=AUTH).status_code == 200


def test_admin_citation_audit():
    body = client.get(
        "/api/admin/search", params={"q": "medical visa"}, headers=AUTH
    ).json()
    assert body["results"]
    assert body["confidence"] > 0


def test_admin_can_add_knowledge(tmp_path):
    source = tmp_path / "payment_policy.md"
    source.write_text(
        "# Payment methods\nNP MediConnect accepts bank transfer and card payment "
        "at the hospital billing desk.",
        encoding="utf-8",
    )
    with source.open("rb") as fh:
        response = client.post(
            "/api/admin/documents/upload",
            files={"file": ("payment_policy.md", fh, "text/markdown")},
            data={"title": "Payment Methods", "category": "policy"},
            headers=AUTH,
        )
    assert response.status_code == 200

    from app import retrieval

    passages = retrieval.retrieve("what payment methods are accepted")
    assert any("bank transfer" in p.text.lower() for p in passages)


def test_ingest_is_idempotent_on_unchanged_content():
    changed_first = ingest.ingest_seed()
    changed_second = ingest.ingest_seed()
    assert changed_second == 0, "re-ingesting identical content must not re-embed"
    assert changed_first >= 0


def test_html_extraction_pulls_title_and_text():
    title, text, links = ingest.html_to_markdown(
        "<html><head><title>Treatments</title><style>b{}</style></head>"
        "<body><h1>Cardiac Care</h1><p>Bypass surgery in India.</p>"
        "<a href='/about'>About</a><script>x()</script></body></html>"
    )
    assert title == "Treatments"
    assert "Cardiac Care" in text and "Bypass surgery" in text
    assert "x()" not in text and "b{}" not in text
    assert "/about" in links
