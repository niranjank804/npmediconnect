"""Entry point: python run.py"""
from __future__ import annotations

import uvicorn

from app.config import settings

if __name__ == "__main__":
    print(f"NP MediConnect AI  →  http://{settings.host}:{settings.port}")
    print(f"Admin dashboard    →  http://{settings.host}:{settings.port}/admin")
    if not settings.has_llm:
        print("WARNING: ANTHROPIC_API_KEY is not set — running in degraded, retrieval-only mode.")
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
