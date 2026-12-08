"""Configuration for the Bull Online Assessment gateway.

All settings come from environment variables (or a .env file next to the
project root). See .env.example for the full list with descriptions.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _list(name: str) -> list:
    raw = os.getenv(name, "") or ""
    return [x.strip() for x in raw.split(",") if x.strip()]


_ROOT = Path(__file__).resolve().parents[1]


class Config:
    # "local" = this server is the backend (SQLite database + SMTP mail), no n8n needed.
    # "n8n"   = forward the API to the n8n workflow (original mode).
    BACKEND = os.getenv("BACKEND", "local").strip().lower()

    # ---- local backend
    DATA_DIR = os.getenv("DATA_DIR", "").strip() or str(_ROOT / "data")
    DB_PATH = os.getenv("DB_PATH", "").strip() or str(Path(DATA_DIR) / "assessment.db")
    # Admins created at first start (comma separated). More can be added in the admin console.
    ADMIN_EMAILS = [x.lower() for x in _list("ADMIN_EMAILS")]
    # Anyone with a mail ID in these domains can sign in (OTP to their mailbox) as a read-only Viewer.
    ADMIN_DOMAINS = [x.lower().lstrip("@") for x in (_list("ADMIN_DOMAINS") or ["bullmachine.com"])]
    REQUIRE_CAMERA = _bool("REQUIRE_CAMERA", True)
    # Load 8 sample questions into an empty bank (for testing only)
    SEED_SAMPLE_QUESTIONS = _bool("SEED_SAMPLE_QUESTIONS", False)   # placeholder Aptitude questions
    SEED_QUESTION_BANK = _bool("SEED_QUESTION_BANK", True)          # HR question bank, loaded into an empty database
    # DEVELOPMENT ONLY: every OTP is this value and mail may be off. Must be blank on a server.
    DEV_FIXED_OTP = os.getenv("DEV_FIXED_OTP", "").strip()

    SMTP_HOST = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT = _int("SMTP_PORT", 587)
    SMTP_SSL = _bool("SMTP_SSL", False)          # true for port 465
    SMTP_STARTTLS = _bool("SMTP_STARTTLS", True)  # used when SMTP_SSL is false
    SMTP_USER = os.getenv("SMTP_USER", "").strip()
    SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM = os.getenv("SMTP_FROM", "").strip()
    SMTP_FROM_NAME = os.getenv("SMTP_FROM_NAME", "Bull Machines Recruitment").strip()
    SMTP_TIMEOUT_SECONDS = _int("SMTP_TIMEOUT_SECONDS", 20)
    SEND_CONFIRMATION_MAIL = _bool("SEND_CONFIRMATION_MAIL", True)

    # n8n instance and webhook paths (workflow "Bull Online Assessment - Portal and API")
    N8N_BASE_URL = os.getenv("N8N_BASE_URL", "https://bullmachines.app.n8n.cloud").rstrip("/")
    N8N_WEBHOOK_PREFIX = os.getenv("N8N_WEBHOOK_PREFIX", "webhook").strip("/")
    N8N_CANDIDATE_PATH = os.getenv("N8N_CANDIDATE_PATH", "bull-assessment").strip("/")
    N8N_ADMIN_PATH = os.getenv("N8N_ADMIN_PATH", "bull-assessment-admin").strip("/")
    N8N_API_PATH = os.getenv("N8N_API_PATH", "bull-assessment-api").strip("/")

    # Optional header sent to n8n on every call (use with n8n Webhook "Header Auth")
    N8N_AUTH_HEADER_NAME = os.getenv("N8N_AUTH_HEADER_NAME", "").strip()
    N8N_AUTH_HEADER_VALUE = os.getenv("N8N_AUTH_HEADER_VALUE", "").strip()

    N8N_TIMEOUT_SECONDS = _int("N8N_TIMEOUT_SECONDS", 60)
    VERIFY_TLS = _bool("VERIFY_TLS", True)

    # Where the HTML pages come from: "n8n" (live, with local fallback) or "local"
    PAGE_SOURCE = os.getenv("PAGE_SOURCE", "n8n").strip().lower()
    PAGE_CACHE_SECONDS = _int("PAGE_CACHE_SECONDS", 300)

    # Public URL prefix on this server, e.g. "/assessment" -> /assessment/bull-assessment
    URL_PREFIX = "/" + os.getenv("URL_PREFIX", "").strip("/") if os.getenv("URL_PREFIX", "").strip("/") else ""

    # Request size limit (Excel question upload with images can be large)
    MAX_BODY_MB = _int("MAX_BODY_MB", 25)

    # Set to the number of reverse proxies in front of this app (nginx = 1)
    TRUSTED_PROXY_COUNT = _int("TRUSTED_PROXY_COUNT", 1)

    # Optional IP allow-list for the admin page and admin_* API actions (comma separated)
    ADMIN_ALLOWED_IPS = _list("ADMIN_ALLOWED_IPS")

    # Simple per-IP limit on OTP requests (per worker process); 0 disables
    OTP_LIMIT_PER_WINDOW = _int("OTP_LIMIT_PER_WINDOW", 10)
    OTP_WINDOW_SECONDS = _int("OTP_WINDOW_SECONDS", 600)

    # Google Sheet results feed: the Apps Script web-app URL (deploy/google_sheet_webhook.gs) and its shared
    # secret. Blank URL = feature off. PUBLIC_BASE_URL is used for the "Summary" links written to the sheet.
    SHEET_WEBHOOK_URL = os.getenv("SHEET_WEBHOOK_URL", "").strip()
    SHEET_WEBHOOK_SECRET = os.getenv("SHEET_WEBHOOK_SECRET", "").strip()
    # Results workbook kept up to date on this server after every submitted test (blank = off).
    # Relative paths are inside the project folder. Close the file in Excel if an update is skipped.
    RESULTS_XLSX = os.getenv("RESULTS_XLSX", "results/candidate_results.xlsx").strip()
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8080").strip().rstrip("/")

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

    @classmethod
    def n8n_url(cls, path: str) -> str:
        return f"{cls.N8N_BASE_URL}/{cls.N8N_WEBHOOK_PREFIX}/{path}"
