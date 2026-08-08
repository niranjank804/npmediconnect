"""FastAPI surface: patient chat, document upload, human handoff, admin console."""
from __future__ import annotations

import json
import logging
import secrets
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from . import db, ingest, leads, memory, orchestrator, retrieval
from .config import BASE_DIR, DISCLAIMER, settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("npmc.api")

STATIC_DIR = BASE_DIR / "static"
ALLOWED_UPLOADS = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".doc", ".docx", ".txt", ".md"}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    ingest.bootstrap(crawl=True)
    ingest.start_auto_sync()
    log.info(
        "ready — %s passages indexed | LLM: %s | embeddings: %s",
        len(retrieval.index.passages),
        "on" if settings.has_llm else "OFF (set ANTHROPIC_API_KEY)",
        "openai" if settings.has_embeddings else "local fallback",
    )
    yield
    ingest.stop_auto_sync()


app = FastAPI(title="NP MediConnect AI", version="1.0.0", lifespan=lifespan)

# The widget is embedded on npmediconnect.com and its language variants, so the
# chat endpoints must be reachable cross-origin.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------- #
# Schemas
# --------------------------------------------------------------------------- #


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    patient_id: str | None = None
    conversation_id: str | None = None
    channel: str = "web"


class HandoffRequest(BaseModel):
    patient_id: str
    conversation_id: str
    reason: str = "patient_requested_human"


# --------------------------------------------------------------------------- #
# Auth (admin only)
# --------------------------------------------------------------------------- #

basic = HTTPBasic(auto_error=True)


def require_admin(credentials: HTTPBasicCredentials = Depends(basic)) -> str:
    ok_user = secrets.compare_digest(credentials.username, settings.admin_user)
    ok_pass = secrets.compare_digest(credentials.password, settings.admin_password)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


# --------------------------------------------------------------------------- #
# Patient-facing
# --------------------------------------------------------------------------- #


@app.get("/api/health")
def health() -> dict[str, Any]:
    retrieval.index.ensure_fresh()
    docs = db.query_one("SELECT COUNT(*) AS n FROM documents WHERE active=1")
    return {
        "status": "ok",
        "documents": docs["n"] if docs else 0,
        "passages": len(retrieval.index.passages),
        "llm_configured": settings.has_llm,
        "embeddings": "openai" if settings.has_embeddings else "local-fallback",
        "disclaimer": DISCLAIMER,
    }


@app.post("/api/chat")
def chat(payload: ChatRequest) -> dict[str, Any]:
    return orchestrator.handle_turn(
        payload.message,
        patient_id=payload.patient_id,
        conversation_id=payload.conversation_id,
        channel=payload.channel,
    )


@app.post("/api/chat/stream")
def chat_stream(payload: ChatRequest) -> StreamingResponse:
    def events():
        try:
            for kind, data in orchestrator.stream_turn(
                payload.message,
                patient_id=payload.patient_id,
                conversation_id=payload.conversation_id,
                channel=payload.channel,
            ):
                body = {"text": data} if kind == "delta" else data
                yield f"event: {kind}\ndata: {json.dumps(body, ensure_ascii=False)}\n\n"
        except Exception as exc:
            log.exception("stream failed")
            yield f"event: error\ndata: {json.dumps({'error': str(exc)[:200]})}\n\n"

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/upload")
async def upload_report(
    file: UploadFile = File(...),
    patient_id: str = Form(...),
    conversation_id: str = Form(""),
) -> dict[str, Any]:
    """Patient medical reports. Stored for the care team — never auto-published
    into the shared knowledge base."""
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_UPLOADS:
        raise HTTPException(400, f"Unsupported file type '{suffix or 'unknown'}'.")

    patient = memory.ensure_patient(patient_id)
    target_dir = settings.upload_dir / patient["id"]
    target_dir.mkdir(parents=True, exist_ok=True)
    upload_id = db.new_id("upl")
    stored = target_dir / f"{upload_id}{suffix}"

    size = 0
    with stored.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                out.close()
                stored.unlink(missing_ok=True)
                raise HTTPException(413, "File exceeds the 25 MB limit.")
            out.write(chunk)

    db.execute(
        "INSERT INTO documents_uploaded (id, patient_id, conversation_id, filename, "
        "stored_path, size_bytes, created_at) VALUES (?,?,?,?,?,?,?)",
        (upload_id, patient["id"], conversation_id, file.filename or stored.name,
         str(stored), size, db.now()),
    )
    db.audit("patient", "report_uploaded", {"patient_id": patient["id"], "bytes": size})

    if conversation_id:
        memory.add_message(
            conversation_id, "system", f"Patient uploaded a medical report: {file.filename}"
        )
    return {
        "upload_id": upload_id,
        "filename": file.filename,
        "size_bytes": size,
        "message": "Report received. Our care team will review it with the specialist.",
    }


@app.post("/api/handoff")
def request_handoff(payload: HandoffRequest) -> dict[str, Any]:
    return leads.create_handoff(payload.conversation_id, payload.patient_id, payload.reason)


@app.get("/api/conversation/{conversation_id}")
def get_conversation(conversation_id: str) -> dict[str, Any]:
    return {"messages": memory.history(conversation_id, 50)}


# --------------------------------------------------------------------------- #
# Static assets
# --------------------------------------------------------------------------- #


def _static(name: str, media_type: str) -> FileResponse:
    path = STATIC_DIR / name
    if not path.exists():
        raise HTTPException(404, f"{name} not found")
    return FileResponse(path, media_type=media_type)


@app.get("/")
def demo_page() -> FileResponse:
    return _static("demo.html", "text/html")


@app.get("/widget.js")
def widget_js() -> FileResponse:
    return _static("widget.js", "application/javascript")


@app.get("/admin")
def admin_page(_: str = Depends(require_admin)) -> FileResponse:
    return _static("admin.html", "text/html")


# --------------------------------------------------------------------------- #
# Admin API
# --------------------------------------------------------------------------- #


@app.get("/api/admin/stats")
def admin_stats(_: str = Depends(require_admin)) -> dict[str, Any]:
    def scalar(sql: str, params: tuple = ()) -> int:
        row = db.query_one(sql, params)
        return int(row["n"]) if row and row["n"] is not None else 0

    avg = db.query_one("SELECT AVG(confidence) AS c FROM messages WHERE role='assistant'")
    return {
        "documents": scalar("SELECT COUNT(*) AS n FROM documents WHERE active=1"),
        "passages": len(retrieval.index.passages),
        "patients": scalar("SELECT COUNT(*) AS n FROM patients"),
        "conversations": scalar("SELECT COUNT(*) AS n FROM conversations"),
        "messages": scalar("SELECT COUNT(*) AS n FROM messages"),
        "escalations": scalar("SELECT COUNT(*) AS n FROM messages WHERE escalated=1"),
        "leads_hot": scalar("SELECT COUNT(*) AS n FROM leads WHERE priority IN ('high','critical')"),
        "handoffs_pending": scalar("SELECT COUNT(*) AS n FROM handoffs WHERE status='pending'"),
        "knowledge_gaps": scalar("SELECT COUNT(*) AS n FROM knowledge_gaps WHERE resolved=0"),
        "avg_confidence": round(avg["c"], 3) if avg and avg["c"] is not None else None,
        "last_crawl": json.loads(db.get_state("last_crawl", "{}") or "{}"),
        "llm_configured": settings.has_llm,
    }


@app.get("/api/admin/conversations")
def admin_conversations(limit: int = 50, _: str = Depends(require_admin)) -> dict[str, Any]:
    rows = db.query(
        "SELECT c.id, c.patient_id, c.channel, c.status, c.updated_at, "
        "       p.display_name, p.language, "
        "       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS turns, "
        "       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id AND m.escalated=1) "
        "         AS escalations "
        "FROM conversations c JOIN patients p ON p.id=c.patient_id "
        "ORDER BY c.updated_at DESC LIMIT ?",
        (min(limit, 200),),
    )
    return {"conversations": [dict(r) for r in rows]}


@app.get("/api/admin/conversations/{conversation_id}")
def admin_conversation(conversation_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    row = db.query_one("SELECT patient_id FROM conversations WHERE id=?", (conversation_id,))
    if not row:
        raise HTTPException(404, "Conversation not found")
    return {
        "patient": memory.get_patient(row["patient_id"]),
        "messages": memory.history(conversation_id, 200),
    }


@app.get("/api/admin/leads")
def admin_leads(_: str = Depends(require_admin)) -> dict[str, Any]:
    rows = db.query(
        "SELECT l.*, p.display_name, p.contact, p.language, p.profile "
        "FROM leads l JOIN patients p ON p.id=l.patient_id "
        "ORDER BY l.score DESC, l.updated_at DESC LIMIT 100"
    )
    out = []
    for r in rows:
        item = dict(r)
        for key in ("reasons", "missing", "profile"):
            item[key] = json.loads(item.get(key) or ("[]" if key != "profile" else "{}"))
        out.append(item)
    return {"leads": out}


@app.get("/api/admin/handoffs")
def admin_handoffs(_: str = Depends(require_admin)) -> dict[str, Any]:
    rows = db.query("SELECT * FROM handoffs ORDER BY created_at DESC LIMIT 100")
    out = []
    for r in rows:
        item = dict(r)
        item["payload"] = json.loads(item["payload"] or "{}")
        out.append(item)
    return {"handoffs": out}


@app.get("/api/admin/gaps")
def admin_gaps(_: str = Depends(require_admin)) -> dict[str, Any]:
    rows = db.query(
        "SELECT * FROM knowledge_gaps WHERE resolved=0 ORDER BY hits DESC, updated_at DESC LIMIT 100"
    )
    return {"gaps": [dict(r) for r in rows]}


@app.get("/api/admin/documents")
def admin_documents(_: str = Depends(require_admin)) -> dict[str, Any]:
    rows = db.query(
        "SELECT d.id, d.source_type, d.source_ref, d.title, d.active, d.updated_at, "
        "       LENGTH(d.content) AS chars, "
        "       (SELECT COUNT(*) FROM chunks c WHERE c.document_id=d.id) AS chunks "
        "FROM documents d ORDER BY d.source_type, d.updated_at DESC"
    )
    return {"documents": [dict(r) for r in rows]}


@app.post("/api/admin/documents/upload")
async def admin_upload_knowledge(
    file: UploadFile = File(...),
    title: str = Form(""),
    category: str = Form("upload"),
    _: str = Depends(require_admin),
) -> dict[str, Any]:
    """Add a knowledge source: brochure, SOP, price list, treatment page export."""
    filename = Path(file.filename or "upload.txt").name
    staging = settings.data_dir / "knowledge_uploads"
    staging.mkdir(parents=True, exist_ok=True)
    target = staging / filename
    with target.open("wb") as out:
        shutil.copyfileobj(file.file, out)
    try:
        doc_id = ingest.ingest_file(target, title=title or None, metadata={"category": category})
    except Exception as exc:
        raise HTTPException(400, str(exc))
    db.audit("admin", "knowledge_uploaded", {"file": filename, "document_id": doc_id})
    return {"document_id": doc_id, "filename": filename, "indexed": True}


@app.delete("/api/admin/documents/{document_id}")
def admin_delete_document(document_id: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    ingest.deactivate_document(document_id)
    retrieval.index.ensure_fresh()
    db.audit("admin", "document_deactivated", {"document_id": document_id})
    return {"ok": True}


@app.post("/api/admin/crawl")
def admin_crawl(_: str = Depends(require_admin)) -> dict[str, Any]:
    ingest.ingest_seed()
    result = ingest.crawl_site()
    db.audit("admin", "manual_crawl", result)
    return result


@app.post("/api/admin/reindex")
def admin_reindex(_: str = Depends(require_admin)) -> dict[str, Any]:
    count = ingest.reindex_all()
    db.audit("admin", "reindex", {"documents": count})
    return {"reindexed_documents": count, "passages": len(retrieval.index.passages)}


@app.get("/api/admin/search")
def admin_search(q: str, _: str = Depends(require_admin)) -> dict[str, Any]:
    """Inspect exactly what retrieval returns for a query — the citation audit tool."""
    passages = retrieval.retrieve(q, top_k=10)
    return {
        "query": q,
        "confidence": retrieval.confidence(passages, q),
        "results": [{**p.citation(), "score": round(p.score, 4)} for p in passages],
    }


@app.get("/api/admin/audit")
def admin_audit(limit: int = 100, _: str = Depends(require_admin)) -> dict[str, Any]:
    rows = db.query("SELECT * FROM audit_log ORDER BY created_at DESC LIMIT ?", (min(limit, 500),))
    out = []
    for r in rows:
        item = dict(r)
        item["detail"] = json.loads(item["detail"] or "{}")
        out.append(item)
    return {"entries": out}


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception) -> JSONResponse:
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal error"})
