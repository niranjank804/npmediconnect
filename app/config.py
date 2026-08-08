"""Configuration. Reads a .env file if present, then the process environment."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        # Process environment always wins over the file.
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


class Settings:
    # Credentials
    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "").strip()
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "").strip()

    # Models
    model: str = os.getenv("NPMC_MODEL", "claude-opus-5")
    router_model: str = os.getenv("NPMC_ROUTER_MODEL", "claude-haiku-4-5")
    embed_model: str = os.getenv("NPMC_EMBED_MODEL", "text-embedding-3-small")

    # Knowledge
    site_url: str = os.getenv("NPMC_SITE_URL", "https://www.npmediconnect.com/")
    crawl_max_pages: int = _int("NPMC_CRAWL_MAX_PAGES", 80)
    sync_interval_min: int = _int("NPMC_SYNC_INTERVAL_MIN", 360)

    # Retrieval
    top_k_dense: int = _int("NPMC_TOP_K_DENSE", 12)
    top_k_lexical: int = _int("NPMC_TOP_K_LEXICAL", 12)
    top_k_final: int = _int("NPMC_TOP_K_FINAL", 6)
    max_context_chars: int = _int("NPMC_MAX_CONTEXT_CHARS", 9000)
    min_confidence: float = float(os.getenv("NPMC_MIN_CONFIDENCE", "0.35"))

    # App. Cloud platforms (Render, Railway, Fly, Heroku) inject PORT and require
    # binding 0.0.0.0; on a VPS behind Caddy we stay on loopback.
    host: str = os.getenv("NPMC_HOST", "127.0.0.1")
    port: int = _int("PORT", 0) or _int("NPMC_PORT", 8040)
    # Public HTTPS origin this API is served from, e.g. https://ai.npmediconnect.com.
    # Used to build the embed snippet shown in the admin dashboard.
    public_url: str = os.getenv("NPMC_PUBLIC_URL", "").rstrip("/")
    # Cookies must be Secure + SameSite=None to survive being framed on another
    # origin. Only valid over HTTPS, so it stays off for local development.
    cookie_secure: bool = os.getenv("NPMC_COOKIE_SECURE", "false").strip().lower() == "true"
    admin_user: str = os.getenv("NPMC_ADMIN_USER", "admin")
    admin_password: str = os.getenv("NPMC_ADMIN_PASSWORD", "change-me-now")
    secret_key: str = os.getenv("NPMC_SECRET_KEY", "dev-secret-change-me")

    # Abuse limits. /api/chat is unauthenticated by design and every turn costs
    # real Anthropic credits, so a bot hammering it is a billing incident.
    rate_per_min: int = _int("NPMC_RATE_PER_MIN", 12)
    rate_per_hour: int = _int("NPMC_RATE_PER_HOUR", 120)
    # Number of proxies in front of the app. 1 behind Caddy/nginx. Only trust
    # X-Forwarded-For when a proxy is actually there, or clients can spoof their IP.
    proxy_hops: int = _int("NPMC_PROXY_HOPS", 0)

    # Handoff
    handoff_whatsapp: str = os.getenv("NPMC_HANDOFF_WHATSAPP", "+91-9666111097")
    handoff_email: str = os.getenv("NPMC_HANDOFF_EMAIL", "support@npmediconnect.com")

    @property
    def allowed_origins(self) -> list[str]:
        """Websites permitted to embed the widget and call the patient API.

        Defaults to the configured site (both apex and www) plus localhost, so a
        stock install works on npmediconnect.com without extra configuration.
        """
        raw = os.getenv("NPMC_ALLOWED_ORIGINS", "").strip()
        if raw:
            return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()]

        host = urlparse(self.site_url).netloc.replace("www.", "")
        origins = [f"https://{host}", f"https://www.{host}"]
        if self.public_url:
            origins.append(self.public_url)
        origins += [f"http://{self.host}:{self.port}", f"http://localhost:{self.port}"]
        return origins

    @property
    def cookie_samesite(self) -> str:
        return "none" if self.cookie_secure else "lax"

    @property
    def data_dir(self) -> Path:
        raw = os.getenv("NPMC_DATA_DIR", "").strip()
        path = Path(raw) if raw else BASE_DIR / "data"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def upload_dir(self) -> Path:
        path = self.data_dir / "uploads"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "npmediconnect.db"

    @property
    def has_llm(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def has_embeddings(self) -> bool:
        return bool(self.openai_api_key)


settings = Settings()

DISCLAIMER = (
    "NP MediConnect facilitates medical care coordination and does not provide "
    "medical advice, diagnosis, or treatment."
)

# Chosen around where patients actually travel to India from: Bangladesh, Iraq,
# Afghanistan, Nigeria, Kenya, Oman, Yemen, Sudan, Ethiopia, Tanzania, Uzbekistan
# and the Maldives — plus the Indian languages patients meet on arrival.
SUPPORTED_LANGUAGES = {
    # International
    "en": "English",
    "fr": "French",
    "pt": "Portuguese",
    "es": "Spanish",
    "ru": "Russian",
    # India, and its neighbours who travel here most
    "hi": "Hindi",
    "bn": "Bengali",
    "te": "Telugu",
    "ta": "Tamil",
    "mr": "Marathi",
    "gu": "Gujarati",
    "kn": "Kannada",
    "ml": "Malayalam",
    "pa": "Punjabi",
    "or": "Odia",
    "as": "Assamese",
    "ur": "Urdu",
    "ne": "Nepali",
    "si": "Sinhala",
    "dv": "Dhivehi",
    # Middle East & Central Asia
    "ar": "Arabic",
    "fa": "Persian (Farsi/Dari)",
    "ps": "Pashto",
    "ku": "Kurdish",
    "tr": "Turkish",
    "uz": "Uzbek",
    # Africa
    "sw": "Swahili",
    "am": "Amharic",
    "ti": "Tigrinya",
    "om": "Oromo",
    "so": "Somali",
    "ha": "Hausa",
    "yo": "Yoruba",
    "ig": "Igbo",
    "rw": "Kinyarwanda",
    "lg": "Luganda",
    "ln": "Lingala",
    "wo": "Wolof",
    "zu": "Zulu",
    "xh": "Xhosa",
    "af": "Afrikaans",
    "mg": "Malagasy",
}
