"""Test isolation: a throwaway data dir, and no live API keys.

Clearing the keys is deliberate — the suite must exercise the degraded paths
(local embeddings, no-LLM short circuit) deterministically and without network.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="npmc-tests-")
os.environ["NPMC_DATA_DIR"] = _TMP
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ["OPENAI_API_KEY"] = ""
os.environ["NPMC_ADMIN_USER"] = "admin"
os.environ["NPMC_ADMIN_PASSWORD"] = "test-pass"

import pytest  # noqa: E402

from app import db, ingest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded_db():
    db.init_db()
    ingest.bootstrap(crawl=False)  # seed only — no network in tests
    yield
