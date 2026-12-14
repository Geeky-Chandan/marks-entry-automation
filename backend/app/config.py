"""Application configuration and filesystem layout.

Every deploy-specific value is read from the environment. A `.env` file in the
backend folder (or the project root) is loaded first, so local setups need no
shell exports. See `backend/.env.example` for the full list.
"""
import logging
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BASE_DIR.parent


def _load_dotenv() -> None:
    """Minimal .env loader (KEY=VALUE lines). Real environment variables win."""
    for candidate in (BASE_DIR / ".env", PROJECT_ROOT / ".env"):
        if not candidate.is_file():
            continue
        for raw in candidate.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export "):].strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


_load_dotenv()

from .branding import INSTITUTION as _INSTITUTION  # noqa: E402  (after .env load)


def env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: list) -> list:
    raw = os.getenv(name)
    if not raw:
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


ARTIFACTS_DIR = Path(os.getenv("ARTIFACTS_DIR", str(BASE_DIR / "artifacts")))
UPLOAD_DIR = ARTIFACTS_DIR / "uploads"
SCREENSHOT_DIR = ARTIFACTS_DIR / "screenshots"
REPORT_DIR = ARTIFACTS_DIR / "reports"
BRANDING_DIR = ARTIFACTS_DIR / "branding"

for _d in (ARTIFACTS_DIR, UPLOAD_DIR, SCREENSHOT_DIR, REPORT_DIR, BRANDING_DIR):
    _d.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR / 'marks.db'}")

_DEV_SECRET = "dev-only-insecure-secret-change-me"
SECRET_KEY = os.getenv("SECRET_KEY", _DEV_SECRET)
TOKEN_TTL_SECONDS = int(os.getenv("TOKEN_TTL_HOURS", "12")) * 3600

APP_ENV = os.getenv("APP_ENV", "development").lower()
IS_PRODUCTION = APP_ENV == "production"

# Demo data (the sample roster, faculty and courses in branding.json). On by
# default in development so the sample sheets work out of the box; off by
# default in production, where the institution's real roster is imported
# through the admin screens instead.
SEED_DEMO_DATA = env_bool("SEED_DEMO_DATA", not IS_PRODUCTION)

# The first administrator. Created on start-up if no admin account exists, so a
# fresh production database is never locked out.
BOOTSTRAP_ADMIN_EMAIL = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
BOOTSTRAP_ADMIN_PASSWORD = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
BOOTSTRAP_ADMIN_NAME = os.getenv("BOOTSTRAP_ADMIN_NAME", "System Administrator")

CORS_ORIGINS = env_list("CORS_ORIGINS", [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:4173",
])

# The built React app. When present, the API also serves it, so production is a
# single process behind one port.
FRONTEND_DIST = Path(os.getenv("FRONTEND_DIST", str(PROJECT_ROOT / "frontend" / "dist")))

MOCK_PORTAL_URL = os.getenv("PORTAL_URL", os.getenv("MOCK_PORTAL_URL", "http://localhost:9000"))
MOCK_PORTAL_USERNAME = os.getenv("PORTAL_USERNAME", os.getenv("MOCK_PORTAL_USERNAME", "examcell"))
MOCK_PORTAL_PASSWORD = os.getenv("PORTAL_PASSWORD", os.getenv("MOCK_PORTAL_PASSWORD", "portal123"))
# Shared secret for pushing roster and mark sheets to the bundled mock portal.
PORTAL_SYNC_TOKEN = os.getenv("PORTAL_SYNC_TOKEN", "mock-portal-sync")

# --- AI (Claude) ------------------------------------------------------------
# Credentials are resolved by the Anthropic SDK: ANTHROPIC_API_KEY, or a
# profile from `ant auth login`. AI features switch themselves off when no
# credential is available; the rule-based pipeline never depends on them.
AI_MODEL = os.getenv("AI_MODEL", "claude-opus-5-5")
AI_ENABLED_DEFAULT = env_bool("AI_ENABLED", True)

DEFAULT_SETTINGS = {
    "auto_accept_threshold": "92",
    "review_threshold": "72",
    "name_mismatch_threshold": "62",
    "require_dry_run": "true",
    "max_rows_per_batch": "500",
    "portal_url": MOCK_PORTAL_URL,
    "portal_username": MOCK_PORTAL_USERNAME,
    "portal_password": MOCK_PORTAL_PASSWORD,
    "portal_headless": "true",
    # JSON object overriding entries of app/automation/selectors.py; "{}" keeps
    # the built-in profile for the bundled portal.
    "portal_selectors": "{}",
    # --- automation engine v2 ---
    "automation_max_workers": "2",        # concurrent Playwright runs
    "automation_retry_attempts": "3",     # per action, includes the first try
    "automation_backoff_ms": "400",       # base for exponential backoff + jitter
    "automation_circuit_breaker": "5",    # consecutive row failures that stop a run
    "automation_action_timeout_ms": "15000",
    "automation_type_delay_ms": "0",      # per keystroke; >0 types like a person
    "automation_trace": "true",           # Playwright trace.zip per run
    "automation_video": "false",          # .webm recording per run
    "automation_reconcile": "true",       # read back the portal after a live submit
    "automation_ai_heal": "true",         # ask Claude for a locator when every candidate fails
    "automation_artifact_keep_runs": "30",  # newest run folders that keep trace.zip/video.webm
    # --- validation rules, editable from the Settings screen ---
    "enrollment_pattern": r"^[A-Z0-9]{6,20}$",
    "min_name_length": "3",
    "absent_tokens": "AB, A, ABS, ABSENT, -, --, NA, N/A, NIL",
    "allow_absent": "true",
    "allow_half_marks": "true",
    "allow_other_decimals": "false",
    "enable_anomaly_detection": "true",
    "outlier_zscore": "2.6",
    "uniform_share_percent": "85",
    "full_marks_share_percent": "40",
    "anomaly_min_sample": "5",

    # --- paper mark sheets (POST /api/scan) ---
    # "ocr": the free offline OCR engine (default, no key). "claude": the
    # optional Claude reader, used only while it is available; otherwise the
    # OCR engine reads the sheet and the upload says so.
    "scan_engine": "ocr",
    # Sheets the OCR engine reads at the same time (1-4). Reading is CPU
    # heavy; further uploads wait for a free slot.
    "ocr_max_concurrent": "1",

    # --- AI assistance ---
    "ai_enabled": "true" if AI_ENABLED_DEFAULT else "false",
    "ai_model": AI_MODEL,
    "ai_auto_column_mapping": "true",

    # --- institution (shown on sign-in, sidebar and reports) ---
    "institution_name": _INSTITUTION.get("name", ""),
    "institution_short_name": _INSTITUTION.get("short_name", ""),
    "institution_campus": _INSTITUTION.get("campus", ""),
    "institution_website": _INSTITUTION.get("website", ""),
    "department_name": _INSTITUTION.get("department", ""),
    "academic_year": _INSTITUTION.get("academic_year", "2025-26"),
}

if SECRET_KEY == _DEV_SECRET:
    msg = ("SECRET_KEY is not set; using an insecure development key. "
           "Set SECRET_KEY in backend/.env before deploying.")
    if IS_PRODUCTION:
        raise RuntimeError(msg)
    logging.getLogger("marks-entry").warning(msg)
