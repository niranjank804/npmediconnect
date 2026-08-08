# NP MediConnect — Agentic AI Patient Care Advisor

An enterprise-grade agentic assistant for [npmediconnect.com](https://www.npmediconnect.com/):
it answers international patients in their own language, grounded strictly in NP MediConnect's
own published content, collects intake details, scores the lead, and escalates to a human care
manager the moment it isn't confident.

```powershell
.\run.ps1
```

- **Preview + widget demo** — http://127.0.0.1:8040/
- **Admin console** — http://127.0.0.1:8040/admin (HTTP Basic, credentials from `.env`)

## Embed on the live site

Hostinger builder → *Settings → Custom code → Body*, before `</body>`:

```html
<script src="https://YOUR-HOST/widget.js"
        data-api="https://YOUR-HOST"
        data-whatsapp="+91-9666111097"
        defer></script>
```

That is the whole integration. The widget renders inside a shadow root, so the site's theme
CSS and the widget can never break each other, and it works unchanged on the `/hi`, `/ar` and
`/af` language versions. `window.NPMediConnect.open()` / `.ask("...")` let existing buttons —
"Talk to a Care Manager", "Free Consultation" — drive the chat.

## How a turn works

```
patient message
  ├─ screen            emergency? clinical-advice request? which language?   (deterministic)
  ├─ remember          load patient profile + rolling case note
  ├─ intake ┐          Patient Intake Agent structures new details
  ├─ route  ┘ parallel Router picks specialists + writes English search queries
  ├─ retrieve          BM25 + dense embeddings → RRF fusion → rerank → compress
  ├─ validate          rarity-weighted confidence score
  ├─ compose           one grounded answer through the selected specialist lenses
  ├─ guardrail         disclaimer, ungrounded-specifics check
  ├─ qualify           Lead Qualification Agent scores the enquiry
  └─ escalate          package the case for a care manager when needed
```

### The six agents

| Agent | Role |
|---|---|
| **Patient Intake** | Extracts country, age, symptoms, diagnosis, budget, travel dates, companions |
| **Medical Knowledge** | Treatments, procedures, recovery, how the process works — facts, never advice |
| **Treatment Recommendation** | Pathway, cost expectations, duration, stay — only what the sources support |
| **Travel Coordinator** | Medical visa, invitation letter, airport pickup, stay, transport, family |
| **Care Manager** | Where the patient is in the four steps, what's missing, the single next action |
| **Lead Qualification** | Scores urgency, budget, readiness, complexity; flags hot leads |

## Grounding and safety

- **Every factual claim is cited.** Answers carry `[S1]`-style markers; the API returns the
  matching source list, and the console's *Citation audit* tab shows exactly what retrieval
  would ground any query on.
- **No invention.** A named hospital or doctor that does not appear in the retrieved sources
  is treated as a hallucination: the answer is replaced with a handover rather than shipped.
- **Emergencies bypass the model entirely** — a deterministic pattern check routes to local
  emergency services before any generation happens.
- **The clinical boundary is enforced in code**, not left to the prompt: medication and
  diagnosis questions are marked before composition and always redirect to a treating doctor.
- **The disclaimer is appended by the pipeline**, so it cannot be omitted.
- **Low confidence escalates.** Confidence is rarity-weighted term coverage of the router's
  search queries — it drops when a question is outside what NP MediConnect has published, and
  it works for non-English questions because it scores the English queries, not the raw text.

## Knowledge base

Seeded with NP MediConnect's authoritative content, then continuously synchronised:

- The full website is crawled on boot and every `NPMC_SYNC_INTERVAL_MIN` minutes (default 6h).
- Content is hashed, so a re-crawl only re-embeds pages that actually changed.
- Upload PDF / DOCX / XLSX / CSV / TXT / MD / HTML in the console — treatment pages, hospital
  profiles, doctor bios, price lists, brochures, internal SOPs — indexed immediately.
- Questions the knowledge base can't answer are logged as **knowledge gaps**: a ranked list of
  the pages worth writing next.

Retrieval is hybrid — BM25 plus dense embeddings, fused with Reciprocal Rank Fusion, then
reranked on term coverage, heading match, source authority and metadata fit. With no
`OPENAI_API_KEY` the dense channel falls back to a local hashing embedder: quality drops,
nothing breaks.

## Configuration

Copy `.env.example` to `.env`. Only `ANTHROPIC_API_KEY` is required.

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Required for AI answers; without it every turn hands over to a human |
| `OPENAI_API_KEY` | — | Optional embeddings; falls back to a local embedder |
| `NPMC_MODEL` | `claude-opus-5` | Composes the patient-facing answer |
| `NPMC_ROUTER_MODEL` | `claude-haiku-4-5` | Routing, intake, lead scoring, case notes |
| `NPMC_SITE_URL` | npmediconnect.com | Crawl root |
| `NPMC_SYNC_INTERVAL_MIN` | `360` | Re-crawl cadence |
| `NPMC_MIN_CONFIDENCE` | `0.35` | Below this, escalate to a care manager |
| `NPMC_ADMIN_USER` / `NPMC_ADMIN_PASSWORD` | `admin` / — | Console credentials |
| `NPMC_HANDOFF_WHATSAPP` / `NPMC_HANDOFF_EMAIL` | published details | Where escalations point |

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/chat` | One turn; returns answer, citations, confidence, lead, handoff |
| `POST /api/chat/stream` | Same, streamed as SSE (`delta` events, then `done`) |
| `POST /api/upload` | Patient medical reports (25 MB cap, stored for the care team only) |
| `POST /api/handoff` | Explicit "talk to a human" |
| `GET /api/health` | Index size, model status |
| `GET /api/admin/*` | Stats, conversations, leads, handoffs, gaps, knowledge, citation audit, audit log |

Patient uploads are **never** added to the shared knowledge base — they are stored per patient
and surfaced only in that patient's handoff package.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

30 tests, no network and no API keys required — the suite deliberately runs the degraded paths
(local embeddings, no-LLM handover) so failures are never masked by a live model.

## Operating notes

- Data lives in SQLite under `data/` (WAL mode). Back up `data/` and you have backed up
  every conversation, lead and uploaded report.
- All admin actions and escalations are written to an audit log.
- Answers are logged in full; knowledge-gap questions are PII-redacted before storage.
- The pipeline degrades in layers rather than failing: no embeddings → lexical retrieval;
  no model → human handover; model refusal → human handover; crawl failure → seeded knowledge.

## Not built yet

Deliberate gaps, flagged rather than faked:

- **Hospital and doctor directories.** NP MediConnect has not published them, so the assistant
  refuses to name specific hospitals or surgeons rather than guessing. Add those pages or
  upload the directories and it will answer from them immediately — no code change.
- **Treatment-specific pricing.** Only the published examples (bypass $5,000–$8,000, the
  60–80% comparison) are asserted; everything else defers to the care team's written estimate.
- **CRM / WhatsApp Business delivery.** Escalations are queued in the console and audit log;
  wiring them into WhatsApp Business or a CRM is a webhook away but is not implemented.
- **HIPAA/GDPR posture.** The design is aware — PII redaction in logs, per-patient document
  isolation, audit trail, deletable records — but formal compliance needs a DPA, encryption at
  rest on the host, and a retention policy, which are deployment decisions rather than code.
