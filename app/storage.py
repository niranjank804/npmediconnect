"""Encrypted-at-rest storage for patient medical reports.

Uploaded reports are PHI. They are written to disk encrypted with a key derived
from NPMC_SECRET_KEY, so a stolen data directory is not a stolen medical record.
"""
from __future__ import annotations

import base64
import hashlib
import logging
from pathlib import Path

from .config import settings

log = logging.getLogger("npmc.storage")

ALLOWED_SUFFIXES = {
    ".pdf", ".jpg", ".jpeg", ".png", ".webp", ".txt", ".md",
    ".doc", ".docx", ".xls", ".xlsx", ".csv",
}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024

_fernet = None
_checked = False


def _cipher():
    """Fernet instance, or None if `cryptography` isn't installed."""
    global _fernet, _checked
    if _checked:
        return _fernet
    _checked = True
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        log.warning(
            "cryptography is not installed — patient reports will be stored UNENCRYPTED. "
            "Run `pip install cryptography` before handling real patient data."
        )
        return None
    key = base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest())
    _fernet = Fernet(key)
    return _fernet


def safe_name(filename: str) -> str:
    """Strip any path component — the filename comes from an untrusted upload."""
    name = Path(filename or "upload").name.strip() or "upload"
    return "".join(c for c in name if c.isalnum() or c in "._- ")[:120] or "upload"


def is_allowed(filename: str) -> bool:
    return Path(safe_name(filename)).suffix.lower() in ALLOWED_SUFFIXES


def write(data: bytes, filename: str, document_id: str) -> Path:
    cipher = _cipher()
    suffix = ".enc" if cipher else Path(safe_name(filename)).suffix.lower()
    path = settings.upload_dir / f"{document_id}{suffix}"
    path.write_bytes(cipher.encrypt(data) if cipher else data)
    return path


def read(path: Path) -> bytes:
    data = path.read_bytes()
    if path.suffix != ".enc":
        return data
    cipher = _cipher()
    if cipher is None:
        raise RuntimeError("File is encrypted but `cryptography` is not installed.")
    return cipher.decrypt(data)
