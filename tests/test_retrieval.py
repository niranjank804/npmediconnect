from app import retrieval
from app.chunking import chunk_document


def test_chunking_keeps_headings_and_overlaps():
    doc = "# Costs\n" + ("Treatment in India is cheaper. " * 80) + "\n# Visa\nApply early."
    chunks = chunk_document(doc, target=400, overlap=80)
    assert len(chunks) > 2
    assert any(c.heading == "Costs" for c in chunks)
    assert any(c.heading == "Visa" for c in chunks)
    # Every chunk carries its section heading so a retrieved fragment is self-describing.
    assert all(c.heading in c.text or c.heading == "" for c in chunks)


def test_chunking_handles_short_documents():
    chunks = chunk_document("Just one line about airport pickup.")
    assert len(chunks) == 1
    assert "airport pickup" in chunks[0].text


def test_retrieves_cost_passage_with_citation():
    passages = retrieval.retrieve("How much does heart bypass surgery cost in India?")
    assert passages
    joined = " ".join(p.text.lower() for p in passages)
    assert "bypass" in joined
    citation = passages[0].citation()
    assert citation["chunk_id"] and citation["title"] and citation["source_type"]


def test_visa_query_beats_unrelated_content():
    passages = retrieval.retrieve("medical visa invitation letter processing time")
    assert passages
    top = " ".join(p.text.lower() for p in passages[:2])
    assert "visa" in top


def test_multi_query_search_fuses_results():
    passages = retrieval.retrieve(
        ["airport pickup and accommodation", "medical visa for India"], top_k=6
    )
    text = " ".join(p.text.lower() for p in passages)
    assert "airport" in text and "visa" in text


def test_confidence_low_for_unknown_topic():
    query = "Do you offer dental veneers financing in Brazil with crypto payment?"
    passages = retrieval.retrieve(query)
    assert retrieval.confidence(passages, query) < 0.35


def test_confidence_high_for_covered_topic():
    query = "What does NP MediConnect include in the treatment cost estimate?"
    passages = retrieval.retrieve(query)
    assert retrieval.confidence(passages, query) >= 0.35


def test_compress_respects_budget():
    passages = retrieval.retrieve("treatment cost estimate hospital stay")
    packed = retrieval.compress(passages, "treatment cost", budget=600)
    assert len(packed) <= 1200  # budget applies to passage text, headers add a little
    assert "[S1]" in packed
