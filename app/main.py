"""FastAPI application: patient chat widget, streaming, uploads, admin dashboard."""
from __future__ import annotations

import json
import logging
import mimetypes
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Iterator

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from itsdangerous import BadSignature, URLSafeSerializer
from pydantic import BaseModel, Field

from . import agents, db, ingest, memory, orchestrator, retrieval, storage
from .config import DISCLAIMER, settings

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s"
)
log = logging.getLogger("npmc.api")

WEB_DIR = Path(__file__).resolve().parent / "web"
serializer = URLSafeSerializer(settings.secret_key, salt="npmc")

PATIENT_COOKIE = "npmc_patient"
ADMIN_COOKIE = "npmc_admin"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    ingest.bootstrap(crawl=True)
    ingest.start_auto_sync()
    log.info(
        "NP MediConnect ready — LLM:%s embeddings:%s chunks:%s",
        "on" if settings.has_llm else "OFF (degraded)",
        "openai" if settings.has_embeddings else "local-fallback",
        len(retrieval.index.passages),
    )
    yield
    ingest.stop_auto_sync()


app = FastAPI(title="NP MediConnect AI", version="1.0.0", lifespan=lifespan)

# The widget is embedded on npmediconnect.com and calls this API cross-origin,
# with credentials, so the allow-list must be explicit — "*" is rejected by
# browsers whenever credentials are involved.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


# --------------------------------------------------------------------------- #
# Abuse limiting
# --------------------------------------------------------------------------- #

# Endpoints that cost money or storage. Everything else is cheap reads.
METERED_PREFIXES = ("/api/chat", "/api/upload", "/api/handoff")

_hits: dict[str, deque[float]] = defaultdict(deque)
_hits_lock = threading.Lock()


def client_ip(request: Request) -> str:
    """The caller's address, trusting X-Forwarded-For only behind a real proxy."""
    if settings.proxy_hops:
        forwarded = request.headers.get("x-forwarded-for", "")
        chain = [p.strip() for p in forwarded.split(",") if p.strip()]
        if chain:
            # Take the hop our own proxy appended, not the client-controlled head.
            return chain[-min(settings.proxy_hops, len(chain))]
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    if not request.url.path.startswith(METERED_PREFIXES):
        return await call_next(request)

    now = time.time()
    key = client_ip(request)
    with _hits_lock:
        seen = _hits[key]
        while seen and now - seen[0] > 3600:
            seen.popleft()
        recent = sum(1 for t in seen if now - t <= 60)
        if recent >= settings.rate_per_min or len(seen) >= settings.rate_per_hour:
            retry = 60 if recent >= settings.rate_per_min else 3600
            log.warning("rate limited %s on %s", key, request.url.path)
            return JSONResponse(
                {"detail": "You're sending messages faster than we can answer them. "
                           "Please wait a moment — or reach our care team any time on "
                           f"WhatsApp at {settings.handoff_whatsapp}."},
                status_code=429,
                headers={"Retry-After": str(retry)},
            )
        seen.append(now)
        # Keep the table from growing without bound on a long-lived process.
        if len(_hits) > 10_000:
            for stale in [k for k, v in _hits.items() if not v or now - v[-1] > 3600][:5_000]:
                _hits.pop(stale, None)

    return await call_next(request)


# --------------------------------------------------------------------------- #
# Sessions
# --------------------------------------------------------------------------- #


def _sign(value: str) -> str:
    return serializer.dumps(value)


def _unsign(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return serializer.loads(token)
    except BadSignature:
        return None


def patient_from_request(request: Request, token: str | None = None) -> str | None:
    """Resolve the patient from the signed cookie, else the signed token.

    Embedded in an iframe on npmediconnect.com our cookie is third-party, and
    browsers increasingly drop those. The token is the same signed value handed
    back to the widget to keep in its own storage and replay. Both are signed,
    so neither path lets a client claim another patient's id — which is why a
    raw `patient_id` from the request body is never trusted.
    """
    return _unsign(request.cookies.get(PATIENT_COOKIE)) or _unsign(token)


def set_patient_cookie(response: Response, patient_id: str) -> None:
    response.set_cookie(
        PATIENT_COOKIE,
        _sign(patient_id),
        max_age=60 * 60 * 24 * 365,
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
    )


def require_admin(request: Request) -> str:
    user = _unsign(request.cookies.get(ADMIN_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="Admin authentication required.")
    return user


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #


def _page(name: str) -> HTMLResponse:
    path = WEB_DIR / name
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{name} not found")
    return HTMLResponse(path.read_text(encoding="utf-8"))


@app.get("/", response_class=HTMLResponse)
def chat_page() -> HTMLResponse:
    return _page("chat.html")


@app.get("/demo", response_class=HTMLResponse)
def demo_page() -> HTMLResponse:
    """A stand-in for npmediconnect.com, carrying only the embed tag — so you can
    see the widget exactly as visitors will before touching the live site."""
    return _page("demo.html")


@app.get("/widget", response_class=HTMLResponse)
def widget_page() -> HTMLResponse:
    """The chat UI as framed by widget.js on the public website."""
    response = _page("chat.html")
    # Only the sites we allow may frame the widget.
    frame_ancestors = " ".join(settings.allowed_origins) or "'self'"
    response.headers["Content-Security-Policy"] = f"frame-ancestors 'self' {frame_ancestors}"
    return response


@app.get("/widget.js")
def widget_loader() -> Response:
    path = WEB_DIR / "widget.js"
    if not path.exists():
        raise HTTPException(status_code=404, detail="widget.js not found")
    return Response(
        path.read_text(encoding="utf-8"),
        media_type="application/javascript",
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.get("/agent.png")
@app.get("/agent-small.png")
def agent_avatar(request: Request) -> Response:
    """The assistant's face, used on the launcher and in the chat header."""
    path = WEB_DIR / Path(request.url.path).name
    if not path.exists():
        raise HTTPException(status_code=404, detail="avatar not found")
    return Response(
        path.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/embed", response_class=PlainTextResponse)
def embed_snippet(request: Request) -> str:
    """The exact tag to paste into the website builder."""
    base = settings.public_url or str(request.base_url).rstrip("/")
    return f'<script src="{base}/widget.js" defer></script>\n'


@app.get("/admin", response_class=HTMLResponse)
def admin_page() -> HTMLResponse:
    response = _page("admin.html")
    # The dashboard exposes every conversation and uploaded report. Keep it out
    # of search indexes and out of iframes, whatever proxy sits in front.
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "llm": settings.has_llm,
        "embeddings": "openai" if settings.has_embeddings else "local",
        "indexed_chunks": len(retrieval.index.passages),
        "model": settings.model,
    }


# --------------------------------------------------------------------------- #
# Patient chat
# --------------------------------------------------------------------------- #


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    # Signed identity issued by a previous response. Raw patient ids are never
    # accepted from the client.
    patient_token: str | None = None
    conversation_id: str | None = None


@app.post("/api/chat")
def chat(payload: ChatRequest, request: Request) -> JSONResponse:
    started = time.perf_counter()
    patient_id = patient_from_request(request, payload.patient_token)
    turn, patient_id, conversation_id = orchestrator.respond(
        patient_id, payload.conversation_id, payload.message.strip()
    )
    body = turn.to_dict()
    body |= {
        "patient_id": patient_id,
        "patient_token": _sign(patient_id),
        "conversation_id": conversation_id,
        "latency_ms": round((time.perf_counter() - started) * 1000),
    }
    response = JSONResponse(body)
    set_patient_cookie(response, patient_id)
    return response


@app.post("/api/chat/stream")
def chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    """Newline-delimited JSON events: meta → chunk* → done."""
    patient_id = patient_from_request(request, payload.patient_token)
    message = payload.message.strip()

    patient = memory.ensure_patient(patient_id)
    conversation_id = memory.ensure_conversation(payload.conversation_id, patient["id"])

    def events() -> Iterator[str]:
        started = time.perf_counter()
        # Routing and retrieval take a few seconds before the first token can
        # exist. Say so, rather than showing a blank cursor for the whole wait.
        yield json.dumps({"type": "status", "text": "Understanding your question…"}) + "\n"
        try:
            ctx = orchestrator.prepare(patient, conversation_id, message)
        except Exception as exc:
            log.exception("prepare failed")
            yield json.dumps({"type": "error", "detail": str(exc)}) + "\n"
            return

        yield json.dumps({
            "type": "status",
            "text": f"Consulting {len(ctx.passages)} NP MediConnect sources…",
        }) + "\n"
        yield json.dumps({
            "type": "meta",
            "patient_id": patient["id"],
            "patient_token": _sign(patient["id"]),
            "conversation_id": conversation_id,
            "agents": ctx.plan.agents,
            "intent": ctx.plan.intent,
            "language": ctx.plan.language,
            "confidence": ctx.confidence,
        }) + "\n"

        parts: list[str] = []
        try:
            for chunk in orchestrator.stream(ctx):
                parts.append(chunk)
                yield json.dumps({"type": "chunk", "text": chunk}) + "\n"
        except Exception as exc:
            log.exception("streaming failed")
            yield json.dumps({"type": "error", "detail": str(exc)}) + "\n"

        try:
            turn = orchestrator.finalise(ctx, "".join(parts))
        except Exception as exc:
            log.exception("finalise failed")
            yield json.dumps({"type": "error", "detail": str(exc)}) + "\n"
            return

        payload_out = turn.to_dict()
        payload_out |= {
            "type": "done",
            "patient_id": patient["id"],
            "patient_token": _sign(patient["id"]),
            "conversation_id": conversation_id,
            "latency_ms": round((time.perf_counter() - started) * 1000),
        }
        yield json.dumps(payload_out) + "\n"

    response = StreamingResponse(events(), media_type="application/x-ndjson")
    set_patient_cookie(response, patient["id"])
    return response


@app.post("/api/upload")
async def upload_report(
    request: Request,
    file: UploadFile = File(...),
    patient_token: str | None = Form(None),
    conversation_id: str | None = Form(None),
) -> JSONResponse:
    """Patient uploads a medical report. Stored encrypted; never indexed into the
    public knowledge base."""
    if not storage.is_allowed(file.filename or ""):
        raise HTTPException(status_code=400, detail="Unsupported file type.")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The file is empty.")
    if len(data) > storage.MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is larger than 25 MB.")

    resolved = patient_from_request(request, patient_token)
    patient = memory.ensure_patient(resolved)
    conversation_id = memory.ensure_conversation(conversation_id, patient["id"])

    document_id = db.new_id("upl")
    name = storage.safe_name(file.filename or "report")
    path = storage.write(data, name, document_id)
    db.execute(
        "INSERT INTO documents_uploaded (id, patient_id, conversation_id, filename, "
        "stored_path, size_bytes, created_at) VALUES (?,?,?,?,?,?,?)",
        (document_id, patient["id"], conversation_id, name, str(path), len(data), db.now()),
    )
    db.audit("patient", "report_uploaded", {"patient_id": patient["id"], "filename": name})

    response = JSONResponse({
        "document_id": document_id,
        "filename": name,
        "size_bytes": len(data),
        "patient_id": patient["id"],
        "patient_token": _sign(patient["id"]),
        "conversation_id": conversation_id,
        "message": (
            f"Thank you — I've received {name}. Our care team will review it and come back "
            "with a treatment plan and cost estimate within 12–24 hours."
        ),
    })
    set_patient_cookie(response, patient["id"])
    return response


@app.post("/api/handoff")
def request_handoff(payload: ChatRequest, request: Request) -> JSONResponse:
    """Explicit 'talk to a person' button in the widget."""
    patient_id = patient_from_request(request, payload.patient_token)
    patient = memory.ensure_patient(patient_id)
    conversation_id = memory.ensure_conversation(payload.conversation_id, patient["id"])
    profile = patient.get("profile") or {}
    has_reports = bool(memory.uploaded_documents(patient["id"]))
    lead = agents.score_lead(
        profile, urgency="medium", has_reports=has_reports, requests_human=True
    )
    ctx = orchestrator.Context(
        patient=patient,
        conversation_id=conversation_id,
        message=payload.message or "Patient requested a human care manager.",
        plan=agents.Plan(intent="handoff_request", agents=["care_manager"], requests_human=True),
    )
    handoff_id = orchestrator.create_handoff(
        ctx, "", "Patient requested a human care manager", lead
    )
    response = JSONResponse({
        "handoff_id": handoff_id,
        "patient_id": patient["id"],
        "patient_token": _sign(patient["id"]),
        "conversation_id": conversation_id,
        "whatsapp": settings.handoff_whatsapp,
        "email": settings.handoff_email,
        "message": (
            "A care manager has been notified with a full summary of your case. You can also "
            f"reach the team any time on WhatsApp at {settings.handoff_whatsapp} or by email "
            f"at {settings.handoff_email}."
        ),
        "disclaimer": DISCLAIMER,
    })
    set_patient_cookie(response, patient["id"])
    return response


@app.get("/api/session")
def session(request: Request, patient_token: str | None = None) -> dict[str, Any]:
    """Bootstrap: does this browser already belong to a known patient?"""
    patient_id = patient_from_request(request, patient_token)
    patient = memory.get_patient(patient_id) if patient_id else None
    if not patient:
        return {"known": False, "whatsapp": settings.handoff_whatsapp}
    row = db.query_one(
        "SELECT id FROM conversations WHERE patient_id=? ORDER BY updated_at DESC LIMIT 1",
        (patient["id"],),
    )
    return {
        "known": True,
        "patient_id": patient["id"],
        "patient_token": _sign(patient["id"]),
        "conversation_id": row["id"] if row else None,
        "display_name": patient["display_name"],
        "language": patient["language"],
        "profile": patient["profile"],
        "whatsapp": settings.handoff_whatsapp,
    }


# --------------------------------------------------------------------------- #
# Admin
# --------------------------------------------------------------------------- #


class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/admin/login")
def admin_login(payload: LoginRequest) -> JSONResponse:
    ok = secrets.compare_digest(payload.username, settings.admin_user) and secrets.compare_digest(
        payload.password, settings.admin_password
    )
    if not ok:
        db.audit("admin", "login_failed", {"username": payload.username[:40]})
        raise HTTPException(status_code=401, detail="Invalid credentials.")
    db.audit(payload.username, "login_success", {})
    response = JSONResponse({"ok": True, "user": payload.username})
    response.set_cookie(
        ADMIN_COOKIE, _sign(payload.username), max_age=60 * 60 * 8,
        httponly=True,
        # Match the patient cookie: over HTTPS the admin session must be Secure
        # too, or it can be stripped on a downgraded connection.
        samesite=settings.cookie_samesite,
        secure=settings.cookie_secure,
    )
    return response


@app.post("/api/admin/logout")
def admin_logout() -> JSONResponse:
    response = JSONResponse({"ok": True})
    response.delete_cookie(ADMIN_COOKIE)
    return response


@app.get("/api/admin/stats")
def admin_stats(user: str = Depends(require_admin)) -> dict[str, Any]:
    def count(sql: str, params: tuple = ()) -> int:
        row = db.query_one(sql, params)
        return int(row["n"]) if row else 0

    avg = db.query_one(
        "SELECT AVG(confidence) AS c FROM messages WHERE role='assistant' AND confidence IS NOT NULL"
    )
    return {
        "patients": count("SELECT COUNT(*) AS n FROM patients"),
        "conversations": count("SELECT COUNT(*) AS n FROM conversations"),
        "messages": count("SELECT COUNT(*) AS n FROM messages"),
        "documents": count("SELECT COUNT(*) AS n FROM documents WHERE active=1"),
        "chunks": count("SELECT COUNT(*) AS n FROM chunks"),
        "uploads": count("SELECT COUNT(*) AS n FROM documents_uploaded"),
        "leads_high": count("SELECT COUNT(*) AS n FROM leads WHERE priority='high'"),
        "handoffs_pending": count("SELECT COUNT(*) AS n FROM handoffs WHERE status='pending'"),
        "gaps_open": count("SELECT COUNT(*) AS n FROM knowledge_gaps WHERE resolved=0"),
        "escalations": count("SELECT COUNT(*) AS n FROM messages WHERE escalated=1"),
        "avg_confidence": round(avg["c"], 3) if avg and avg["c"] is not None else None,
        "last_crawl": json.loads(db.get_state("last_crawl") or "{}"),
        "model": settings.model,
        "llm_configured": settings.has_llm,
    }


@app.get("/api/admin/conversations")
def admin_conversations(user: str = Depends(require_admin), limit: int = 50) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT c.id, c.status, c.updated_at, p.id AS patient_id, p.display_name, p.language, "
        "  (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS messages, "
        "  (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id AND m.escalated=1) AS escalations "
        "FROM conversations c JOIN patients p ON p.id=c.patient_id "
        "ORDER BY c.updated_at DESC LIMIT ?",
        (min(limit, 200),),
    )
    return [dict(r) for r in rows]


@app.get("/api/admin/conversation/{conversation_id}")
def admin_conversation(conversation_id: str, user: str = Depends(require_admin)) -> dict[str, Any]:
    conv = db.query_one("SELECT * FROM conversations WHERE id=?", (conversation_id,))
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    patient = memory.get_patient(conv["patient_id"]) or {}
    rows = db.query(
        "SELECT id, role, content, agents, citations, confidence, escalated, created_at "
        "FROM messages WHERE conversation_id=? ORDER BY created_at",
        (conversation_id,),
    )
    messages = []
    for row in rows:
        item = dict(row)
        item["agents"] = json.loads(item["agents"] or "[]")
        item["citations"] = json.loads(item["citations"] or "[]")
        messages.append(item)
    return {
        "conversation": dict(conv),
        "patient": {
            "id": patient.get("id"),
            "display_name": patient.get("display_name"),
            "language": patient.get("language"),
            "profile": patient.get("profile", {}),
            "summary": patient.get("summary", ""),
        },
        "documents": memory.uploaded_documents(conv["patient_id"]),
        "messages": messages,
    }


@app.get("/api/admin/leads")
def admin_leads(user: str = Depends(require_admin)) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT l.*, p.display_name, p.language, p.profile FROM leads l "
        "JOIN patients p ON p.id=l.patient_id "
        "ORDER BY CASE l.priority WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END, "
        "l.score DESC, l.updated_at DESC LIMIT 200"
    )
    out = []
    for row in rows:
        item = dict(row)
        item["reasons"] = json.loads(item["reasons"] or "[]")
        item["missing"] = json.loads(item["missing"] or "[]")
        item["profile"] = json.loads(item["profile"] or "{}")
        out.append(item)
    return out


class LeadStatus(BaseModel):
    status: str


@app.post("/api/admin/lead/{lead_id}/status")
def admin_lead_status(
    lead_id: str, payload: LeadStatus, user: str = Depends(require_admin)
) -> dict[str, Any]:
    allowed = {"new", "contacted", "quoted", "converted", "lost"}
    if payload.status not in allowed:
        raise HTTPException(status_code=400, detail=f"Status must be one of {sorted(allowed)}.")
    db.execute(
        "UPDATE leads SET status=?, updated_at=? WHERE id=?", (payload.status, db.now(), lead_id)
    )
    db.audit(user, "lead_status_changed", {"lead_id": lead_id, "status": payload.status})
    return {"ok": True}


@app.get("/api/admin/handoffs")
def admin_handoffs(user: str = Depends(require_admin)) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT h.*, p.display_name FROM handoffs h LEFT JOIN patients p ON p.id=h.patient_id "
        "ORDER BY CASE h.status WHEN 'pending' THEN 0 ELSE 1 END, h.created_at DESC LIMIT 200"
    )
    out = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item["payload"] or "{}")
        out.append(item)
    return out


@app.post("/api/admin/handoff/{handoff_id}/resolve")
def admin_resolve_handoff(handoff_id: str, user: str = Depends(require_admin)) -> dict[str, Any]:
    db.execute("UPDATE handoffs SET status='resolved' WHERE id=?", (handoff_id,))
    db.audit(user, "handoff_resolved", {"handoff_id": handoff_id})
    return {"ok": True}


@app.get("/api/admin/gaps")
def admin_gaps(user: str = Depends(require_admin)) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM knowledge_gaps WHERE resolved=0 ORDER BY hits DESC, updated_at DESC LIMIT 200"
    )
    return [dict(r) for r in rows]


@app.post("/api/admin/gap/{gap_id}/resolve")
def admin_resolve_gap(gap_id: str, user: str = Depends(require_admin)) -> dict[str, Any]:
    db.execute("UPDATE knowledge_gaps SET resolved=1, updated_at=? WHERE id=?", (db.now(), gap_id))
    db.audit(user, "gap_resolved", {"gap_id": gap_id})
    return {"ok": True}


@app.get("/api/admin/knowledge")
def admin_knowledge(user: str = Depends(require_admin)) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT d.id, d.source_type, d.source_ref, d.title, d.active, d.updated_at, "
        "  LENGTH(d.content) AS chars, "
        "  (SELECT COUNT(*) FROM chunks c WHERE c.document_id=d.id) AS chunks "
        "FROM documents d ORDER BY d.source_type, d.title LIMIT 500"
    )
    return [dict(r) for r in rows]


@app.post("/api/admin/knowledge/upload")
async def admin_upload_knowledge(
    file: UploadFile = File(...),
    title: str | None = Form(None),
    user: str = Depends(require_admin),
) -> dict[str, Any]:
    """Add a brochure, SOP, price sheet or FAQ to the knowledge base."""
    name = storage.safe_name(file.filename or "document")
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="The file is empty.")

    scratch = settings.data_dir / "knowledge_src"
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / name
    path.write_bytes(data)
    try:
        document_id = ingest.ingest_file(path, title=title or None)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.audit(user, "knowledge_uploaded", {"filename": name, "document_id": document_id})
    return {"ok": True, "document_id": document_id, "filename": name}


@app.post("/api/admin/knowledge/crawl")
def admin_crawl(user: str = Depends(require_admin)) -> dict[str, Any]:
    result = ingest.crawl_site()
    db.audit(user, "manual_crawl", result)
    return result


@app.post("/api/admin/knowledge/reindex")
def admin_reindex(user: str = Depends(require_admin)) -> dict[str, Any]:
    count = ingest.reindex_all()
    db.audit(user, "manual_reindex", {"documents": count})
    return {"ok": True, "documents": count}


@app.post("/api/admin/knowledge/{document_id}/deactivate")
def admin_deactivate(document_id: str, user: str = Depends(require_admin)) -> dict[str, Any]:
    ingest.deactivate_document(document_id)
    retrieval.index.ensure_fresh()
    db.audit(user, "knowledge_deactivated", {"document_id": document_id})
    return {"ok": True}


class SearchRequest(BaseModel):
    query: str


@app.post("/api/admin/search")
def admin_search(payload: SearchRequest, user: str = Depends(require_admin)) -> dict[str, Any]:
    """Inspect what retrieval returns for a query — the fastest way to diagnose
    a bad answer."""
    passages = retrieval.retrieve(payload.query)
    return {
        "confidence": retrieval.confidence(passages, payload.query),
        "results": [
            {**p.citation(), "score": round(p.score, 4), "text": p.text[:800]} for p in passages
        ],
    }


@app.get("/api/admin/document/{document_id}/download")
def admin_download_report(document_id: str, user: str = Depends(require_admin)) -> Response:
    """Decrypt and serve a patient report to an authenticated care manager."""
    row = db.query_one("SELECT * FROM documents_uploaded WHERE id=?", (document_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Document not found.")
    path = Path(row["stored_path"])
    if not path.exists():
        raise HTTPException(status_code=410, detail="Stored file is missing.")
    db.audit(user, "report_downloaded", {"document_id": document_id})
    media = mimetypes.guess_type(row["filename"])[0] or "application/octet-stream"
    return Response(
        storage.read(path),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{row["filename"]}"'},
    )


@app.delete("/api/admin/patient/{patient_id}")
def admin_forget_patient(patient_id: str, user: str = Depends(require_admin)) -> dict[str, Any]:
    """GDPR erasure: purge the patient, their conversations, and their reports."""
    if not db.query_one("SELECT id FROM patients WHERE id=?", (patient_id,)):
        raise HTTPException(status_code=404, detail="Patient not found.")
    for row in db.query(
        "SELECT stored_path FROM documents_uploaded WHERE patient_id=?", (patient_id,)
    ):
        Path(row["stored_path"]).unlink(missing_ok=True)
    with db.tx() as conn:
        conn.execute("DELETE FROM documents_uploaded WHERE patient_id=?", (patient_id,))
        conn.execute("DELETE FROM handoffs WHERE patient_id=?", (patient_id,))
        # Conversations, messages and leads cascade from patients.
        conn.execute("DELETE FROM patients WHERE id=?", (patient_id,))
    db.audit(user, "patient_erased", {"patient_id": patient_id})
    return {"ok": True, "patient_id": patient_id}


@app.get("/api/admin/audit")
def admin_audit(user: str = Depends(require_admin), limit: int = 200) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM audit_log ORDER BY created_at DESC LIMIT ?", (min(limit, 1000),)
    )
    out = []
    for row in rows:
        item = dict(row)
        item["detail"] = json.loads(item["detail"] or "{}")
        out.append(item)
    return out
