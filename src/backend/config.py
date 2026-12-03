"""Configuration: env vars, Google auth, business config."""

import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials

_ROOT = Path(__file__).resolve().parent.parent
_CONFIG = Path(os.getenv("CONFIG_DIR", _ROOT / "config"))

# In Docker: env vars come from env_file directive. Locally: load from file.
load_dotenv(_CONFIG / "backend.env", override=False)

# --- Admin ---
ADMIN_TELEGRAM_IDS = [
    int(x.strip()) for x in os.getenv("ADMIN_TELEGRAM_IDS", "").split(",") if x.strip()
]
ADMIN_TELEGRAM_TAG = os.environ["ADMIN_TELEGRAM_TAG"]

# --- Google ---
GOOGLE_SERVICE_ACCOUNT_FILE = os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"]
GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/drive",
]


def get_google_creds() -> Credentials:
    return Credentials.from_service_account_file(
        GOOGLE_SERVICE_ACCOUNT_FILE, scopes=GOOGLE_SCOPES
    )


# --- Google Sheet IDs ---
CONTRACTORS_SHEET_ID = os.environ["CONTRACTORS_SHEET_ID"]

# --- Google Docs template IDs ---
TEMPLATE_SAMOZANYATY_ID = os.getenv(
    "TEMPLATE_SAMOZANYATY_ID"
)
TEMPLATE_IP_ID = os.getenv(
    "TEMPLATE_IP_ID"
)
TEMPLATE_GLOBAL_ID = os.getenv(
    "TEMPLATE_GLOBAL_ID"
)

# --- Google Docs template IDs (photographer variants) ---
TEMPLATE_IP_PHOTO_ID = os.getenv("TEMPLATE_IP_PHOTO_ID")
TEMPLATE_SAMOZANYATY_PHOTO_ID = os.getenv("TEMPLATE_SAMOZANYATY_PHOTO_ID")
TEMPLATE_GLOBAL_PHOTO_ID = os.getenv("TEMPLATE_GLOBAL_PHOTO_ID")

# --- Google Drive folder IDs ---
DRIVE_FOLDER_RU = os.environ.get("DRIVE_FOLDER_RU", "")
DRIVE_FOLDER_GLOBAL = os.environ.get("DRIVE_FOLDER_GLOBAL", "")

# --- Budget Sheets ---
BUDGET_SHEETS_FOLDER_ID = os.getenv(
    "BUDGET_SHEETS_FOLDER_ID"
)
BUDGET_TEMPLATE_SHEET_ID = os.getenv(
    "BUDGET_TEMPLATE_SHEET_ID"
)

# --- Airtable ---
AIRTABLE_TOKEN = os.getenv("AIRTABLE_TOKEN", "")
AIRTABLE_BASE_ID = os.getenv("AIRTABLE_BASE_ID", "")
AIRTABLE_TABLE_NAME = os.getenv("AIRTABLE_TABLE_NAME", "expenses")
AIRTABLE_REVENUE_TABLE_NAME = os.getenv("AIRTABLE_REVENUE_TABLE_NAME", "revenue")

# --- Special Rules Sheet ---
SPECIAL_RULES_SHEET_ID = os.getenv("SPECIAL_RULES_SHEET_ID")

# --- Republic API ---
REPUBLIC_API_URL = os.environ.get("REPUBLIC_API_URL", "")

# --- LLM (Claude) + embeddings (Gemini) ---
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL_FAST = os.getenv("CLAUDE_MODEL_FAST", "")
CLAUDE_MODEL_SMART = os.getenv("CLAUDE_MODEL_SMART", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Thinking depth and token spend per call (low | medium | high | xhigh | max); empty = the model's default.
CLAUDE_EFFORT_ROUTER = os.getenv("CLAUDE_EFFORT_ROUTER", "low")
CLAUDE_EFFORT_REACT = os.getenv("CLAUDE_EFFORT_REACT", "medium")

# --- LLM spend: weekly summary and alerts to the admin ---
# USD per million tokens (input, output, cache read), by model id prefix; the first matching prefix wins.
# Cache reads are priced per model: from 0.025 of the input price (Fable 5.1/5.2) to 0.1 of it.
# A model missing here is reported in tokens only.
LLM_PRICES_USD_PER_MTOK: dict[str, tuple[float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-haiku-4-5": (1.00, 5.00, 0.10),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-sonnet-4-6": (3.00, 15.00, 0.30),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4": (5.00, 25.00, 0.50),
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-fable-5-1": (10.00, 50.00, 0.25),
    "claude-fable-5": (10.00, 50.00, 1.00),
}
LLM_WEEKLY_SPEND_ALERT_USD = float(os.getenv("LLM_WEEKLY_SPEND_ALERT_USD", "50"))  # over the last 7 days
LLM_ALERT_INTERVAL_MINUTES = int(os.getenv("LLM_ALERT_INTERVAL_MINUTES", "60"))  # one kind of API failure, not more often


def _positive_seconds(name: str, default: float) -> float:
    """A bad value must not stop the service: fall back to the default and say so."""
    raw = os.getenv(name, "")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = 0
    if value > 0 and value != float("inf"):
        return value
    logging.getLogger(__name__).warning("%s=%r is not a positive number, using %s", name, raw, default)
    return default


EMBEDDING_TIMEOUT_SECONDS = _positive_seconds("EMBEDDING_TIMEOUT_SECONDS", 5)

# --- Knowledge watch: entries with prices or dates older than this are reported for review ---
STALE_KNOWLEDGE_MONTHS = int(os.getenv("STALE_KNOWLEDGE_MONTHS", "6"))

# --- Database ---
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://agent:agent_dev_pass@db:5432/republic_agent")
# Password of the read-only role agent_ro (migration 023) that the agent_db tool connects as.
# Not set — the tool is not registered: it never runs as the DATABASE_URL user, a superuser.
AGENT_RO_DB_PASSWORD = os.getenv("AGENT_RO_DB_PASSWORD", "")

# --- Email (support inbox via Gmail API) ---
EMAIL_ADDRESS = os.getenv("EMAIL_ADDRESS", "")
GMAIL_CLIENT_ID = os.getenv("GMAIL_CLIENT_ID", "")
GMAIL_CLIENT_SECRET = os.getenv("GMAIL_CLIENT_SECRET", "")
GMAIL_REFRESH_TOKEN = os.getenv("GMAIL_REFRESH_TOKEN", "")
CHIEF_EDITOR_EMAIL = os.getenv("CHIEF_EDITOR_EMAIL", "")


def get_gmail_creds():
    """Build Gmail OAuth2 credentials from refresh token."""
    return OAuthCredentials(
        token=None,
        refresh_token=GMAIL_REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=GMAIL_CLIENT_ID,
        client_secret=GMAIL_CLIENT_SECRET,
        scopes=["https://mail.google.com/"],
    )

# --- Subscription service ---
SUBSCRIPTION_SERVICE_URL = os.getenv("SUBSCRIPTION_SERVICE_URL", "")

# --- Support APIs (user data lookup) ---
REPUBLIC_SUPPORT_API_KEY = os.getenv("REPUBLIC_SUPPORT_API_KEY", "")
REDEFINE_API_URL = os.getenv("REDEFINE_API_URL", "")
REDEFINE_SUPPORT_API_KEY = os.getenv("REDEFINE_SUPPORT_API_KEY", "")

# --- Yandex Metrica ---
YANDEX_METRICA_TOKEN = os.getenv("YANDEX_METRICA_TOKEN", "")
YANDEX_METRICA_COUNTER_ID = os.getenv("YANDEX_METRICA_COUNTER_ID", "")

# --- Cloudflare ---
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "")
CLOUDFLARE_ZONE_ID = os.getenv("CLOUDFLARE_ZONE_ID", "")

# --- Site URLs ---
REPUBLIC_SITE_URL = os.environ["REPUBLIC_SITE_URL"]
REDEFINE_SITE_URL = os.environ["REDEFINE_SITE_URL"]

# --- PNL (uses Redefine API) ---
EUR_RUB_CELL = os.getenv("EUR_RUB_CELL", "")

# --- Repos ---
REPOS_DIR = os.getenv("REPOS_DIR", "/opt/repos")

# Dynamic: every REPO_* env var becomes a clone target (REPO_FOO_BAR=url -> "foo-bar": url)
REPO_URLS: dict[str, str] = {}
for _k, _v in os.environ.items():
    if _k.startswith("REPO_") and _k != "REPOS_DIR" and _v:
        REPO_URLS[_k[5:].lower().replace("_", "-")] = _v

# --- Product name (used in user-facing strings) ---
PRODUCT_NAME = os.getenv("PRODUCT_NAME", "")

# --- Entity constants (for invoice templates) ---
ENTITY_RU_NAME = os.getenv("ENTITY_RU_NAME", "")
ENTITY_RU_INN_KPP = os.getenv("ENTITY_RU_INN_KPP", "")
ENTITY_RU_OGRN = os.getenv("ENTITY_RU_OGRN", "")
ENTITY_RU_ADDRESS = os.getenv("ENTITY_RU_ADDRESS", "")
ENTITY_RU_EMAIL = os.getenv("ENTITY_RU_EMAIL", "")
ENTITY_UAE_NAME = os.getenv("ENTITY_UAE_NAME", "")
ENTITY_UAE_REG = os.getenv("ENTITY_UAE_REG", "")
ENTITY_UAE_ADDRESS = os.getenv("ENTITY_UAE_ADDRESS", "")

# --- Business config ---
_BUSINESS_CONFIG_PATH = _CONFIG / "business_config.json"


def _load_business_config() -> dict:
    with open(_BUSINESS_CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


_biz = _load_business_config()

SERVICE_MAP: dict[str, dict] = _biz.get("service_map", {})
KNOWN_PEOPLE: dict[str, dict] = _biz.get("known_people", {})
OWNER_NAME: str = _biz.get("owner_name", "")
OWNER_KEYWORDS: list[str] = _biz.get("owner_keywords", [])
UNIT_PRIMARY: str = _biz.get("unit_primary", "")
UNIT_SECONDARY: str = _biz.get("unit_secondary", "")
DEFAULT_ENTITY: str = _biz.get("default_entity", "")
TBANK_STATEMENT: dict = _biz.get("tbank_statement", {})

# --- Tech config ---
_TECH_CONFIG_PATH = _CONFIG / "tech_config.json"


def _load_tech_config() -> dict:
    if _TECH_CONFIG_PATH.exists():
        with open(_TECH_CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {}


_tech = _load_tech_config()

SUPPORT_ADDRESSES: list[str] = _tech.get("support_addresses", [])
# Regexes over the sender address: mail from these never reaches the LLM.
AUTOMATED_SENDERS: list[str] = _tech.get("automated_senders", [
    r"^(no-?reply|do-?not-?reply|mailer-daemon|postmaster|abuse|notifications?|alerts?|devops|webmaster)(\+[^@]*)?@",
    r"@(.+\.)?(hetzner\.com|gsl\.org|google\.com|facebookmail\.com|sentry\.io|cloudflare\.com)$",
])

# --- Groupchat ---
EDITORIAL_CHAT_ID = int(os.getenv("EDITORIAL_CHAT_ID", "0"))
BOT_USERNAME = os.getenv("BOT_USERNAME", "")

# --- Scheduling intervals (seconds) ---
EMAIL_POLL_INTERVAL = int(os.getenv("EMAIL_POLL_INTERVAL", "60"))
# Letters are tracked by Gmail id (table email_inbox), not by arrival time. The window only bounds how
# far back a poll looks, and so for how long a failing letter is retried. Gmail syntax: 3d, 12h.
EMAIL_LOOKBACK = os.getenv("EMAIL_LOOKBACK", "3d")
# One poll is one HTTP request from the bot (its timeout is 300 s): no new letter is started past these.
EMAIL_POLL_BUDGET = int(os.getenv("EMAIL_POLL_BUDGET", "150"))
EMAIL_MAX_ITEMS_PER_POLL = int(os.getenv("EMAIL_MAX_ITEMS_PER_POLL", "5"))
EMAIL_IDLE_TIMEOUT = int(os.getenv("EMAIL_IDLE_TIMEOUT", "300"))
EMAIL_ERROR_RETRY_DELAY = int(os.getenv("EMAIL_ERROR_RETRY_DELAY", "30"))

# --- Conversation history handed to the assistant ---
HISTORY_MAX_MESSAGES = int(os.getenv("HISTORY_MAX_MESSAGES", "12"))
HISTORY_MAX_CHARS = int(os.getenv("HISTORY_MAX_CHARS", "12000"))

# --- Knowledge expiry (days) ---
EXPIRY_CONVERSATION_FACTS_DAYS = int(os.getenv("EXPIRY_CONVERSATION_FACTS_DAYS", "30"))
EXPIRY_ARTICLE_SUMMARY_DAYS = int(os.getenv("EXPIRY_ARTICLE_SUMMARY_DAYS", "90"))
EXPIRY_COMPETITOR_SUMMARY_DAYS = int(os.getenv("EXPIRY_COMPETITOR_SUMMARY_DAYS", "90"))

# --- External DBs (read-only, via SSH tunnel) ---
REPUBLIC_SSH_HOST = os.getenv("REPUBLIC_SSH_HOST", "")
REPUBLIC_SSH_USER = os.getenv("REPUBLIC_SSH_USER", "")
REPUBLIC_SSH_KEY_PATH = os.getenv("REPUBLIC_SSH_KEY_PATH", "")
REPUBLIC_RO_DB_HOST = os.getenv("REPUBLIC_RO_DB_HOST", "127.0.0.1")
REPUBLIC_RO_DB_PORT = int(os.getenv("REPUBLIC_RO_DB_PORT", "5432"))
REPUBLIC_RO_DB_NAME = os.getenv("REPUBLIC_RO_DB_NAME", "")
REPUBLIC_RO_DB_USER = os.getenv("REPUBLIC_RO_DB_USER", "")
REPUBLIC_RO_DB_PASS = os.getenv("REPUBLIC_RO_DB_PASS", "")

REDEFINE_SSH_HOST = os.getenv("REDEFINE_SSH_HOST", "")
REDEFINE_SSH_USER = os.getenv("REDEFINE_SSH_USER", "")
REDEFINE_SSH_KEY_PATH = os.getenv("REDEFINE_SSH_KEY_PATH", "")
REDEFINE_RO_DB_HOST = os.getenv("REDEFINE_RO_DB_HOST", "127.0.0.1")
REDEFINE_RO_DB_PORT = int(os.getenv("REDEFINE_RO_DB_PORT", "5432"))
REDEFINE_RO_DB_NAME = os.getenv("REDEFINE_RO_DB_NAME", "")
REDEFINE_RO_DB_USER = os.getenv("REDEFINE_RO_DB_USER", "")
REDEFINE_RO_DB_PASS = os.getenv("REDEFINE_RO_DB_PASS", "")

# --- External DBs: writing roles for support fixes (same hosts and tunnels as read-only) ---
REPUBLIC_RW_DB_USER = os.getenv("REPUBLIC_RW_DB_USER", "")
REPUBLIC_RW_DB_PASS = os.getenv("REPUBLIC_RW_DB_PASS", "")
REDEFINE_RW_DB_USER = os.getenv("REDEFINE_RW_DB_USER", "")
REDEFINE_RW_DB_PASS = os.getenv("REDEFINE_RW_DB_PASS", "")

# --- Healthcheck ---
HEALTHCHECK_DOMAINS = [
    d.strip() for d in os.getenv("HEALTHCHECK_DOMAINS", "republicmag.io,redefine.media").split(",") if d.strip()
]
KUBECTL_ENABLED = os.getenv("KUBECTL_ENABLED", "").lower() in ("1", "true", "yes")

# --- Backend API ---
BACKEND_URL = os.getenv("BACKEND_URL")
