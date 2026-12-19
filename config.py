"""
Central configuration — reads from environment variables / .env file.

NEVER put real secrets as fallback values here.
All keys must live in .env (git-ignored).
"""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# ── Directories ───────────────────────────────────────────────────────────────

BASE_DIR         = Path(__file__).parent
OUTPUT_DIR       = BASE_DIR / "output"
RESUMES_DIR      = OUTPUT_DIR / "resumes"
COVER_LETTERS_DIR = OUTPUT_DIR / "cover_letters"
REPORTS_DIR      = BASE_DIR / "reports"
LOGS_DIR         = BASE_DIR / "logs"

for _d in [RESUMES_DIR, COVER_LETTERS_DIR, REPORTS_DIR, LOGS_DIR]:
    _d.mkdir(parents=True, exist_ok=True)

# ── Supabase (auth + Postgres + Storage) ─────────────────────────────────────

SUPABASE_URL         = os.getenv("SUPABASE_URL", "")
SUPABASE_ANON_KEY    = os.getenv("SUPABASE_ANON_KEY", "")
SUPABASE_JWT_SECRET  = os.getenv("SUPABASE_JWT_SECRET", "")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY", "")  # for server-side Storage ops

# ── Redis / Celery ────────────────────────────────────────────────────────────

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

# ── Encryption (API keys at rest) ─────────────────────────────────────────────
# Generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY", "")

# ── Database ──────────────────────────────────────────────────────────────────

# Local dev:  leave DATABASE_URL unset → SQLite
# Production: set DATABASE_URL to Supabase Postgres connection string
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR}/jobs.db")

# ── AI providers ──────────────────────────────────────────────────────────────

AI_PROVIDER    = os.getenv("AI_PROVIDER", "groq")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL      = "claude-sonnet-4-6"

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
# Model names change as providers retire them; override via env without a code change.
GEMINI_MODEL   = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL   = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
OPENROUTER_MODEL   = "meta-llama/llama-3.3-70b-instruct:free"

# ── Email ─────────────────────────────────────────────────────────────────────

EMAIL_SENDER    = os.getenv("EMAIL_SENDER", "")
EMAIL_PASSWORD  = os.getenv("EMAIL_PASSWORD", "")
EMAIL_RECIPIENT = os.getenv("EMAIL_RECIPIENT", EMAIL_SENDER)
SMTP_HOST       = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT       = int(os.getenv("SMTP_PORT", 587))

# ── Third-party APIs ──────────────────────────────────────────────────────────

def _clean(val: str) -> str:
    """Strip non-ASCII chars that may be copied from docs/terminals."""
    return val.encode("ascii", errors="ignore").decode().strip()

RAPIDAPI_KEY    = _clean(os.getenv("RAPIDAPI_KEY", ""))
HUNTER_API_KEY  = _clean(os.getenv("HUNTER_API_KEY", ""))
APOLLO_API_KEY  = _clean(os.getenv("APOLLO_API_KEY", ""))
PROSPEO_API_KEY = _clean(os.getenv("PROSPEO_API_KEY", ""))
SNOV_USER_ID    = _clean(os.getenv("SNOV_USER_ID", ""))
SNOV_SECRET     = _clean(os.getenv("SNOV_SECRET", ""))
LINKEDIN_EMAIL    = _clean(os.getenv("LINKEDIN_EMAIL", ""))
LINKEDIN_PASSWORD = _clean(os.getenv("LINKEDIN_PASSWORD", ""))

# ── Pipeline defaults (overridden by per-user settings in DB) ─────────────────

SEARCH_RADIUS_DAYS = int(os.getenv("SEARCH_RADIUS_DAYS", 3))
DAILY_RUN_HOUR     = int(os.getenv("DAILY_RUN_HOUR", 8))
DAILY_RUN_MINUTE   = int(os.getenv("DAILY_RUN_MINUTE", 0))
DISABLE_PLAYWRIGHT = os.getenv("DISABLE_PLAYWRIGHT", "").lower() in ("1", "true", "yes")

# Swipe-to-apply: only true on deployments that run the browser worker (queue "apply").
APPLY_WORKER_ENABLED = os.getenv("APPLY_WORKER_ENABLED", "").lower() in ("1", "true", "yes")
# When true the apply worker fills forms and screenshots them but never clicks Submit.
APPLY_DRY_RUN        = os.getenv("APPLY_DRY_RUN", "true").lower() in ("1", "true", "yes")
APPLY_DAILY_CAP      = int(os.getenv("APPLY_DAILY_CAP", 25))

SEARCH_KEYWORDS = [k.strip() for k in os.getenv(
    "SEARCH_KEYWORDS",
    "Software Engineer,Software Engineer Intern,Full Stack Developer,Backend Developer,"
    "Frontend Developer,React Developer,Node.js Developer,Machine Learning Engineer,"
    "AI Engineer,MLOps Engineer,LLM Engineer,AI Intern,Machine Learning Intern,"
    "Software Development Engineer"
).split(",")]

MIN_MATCH_SCORE = int(os.getenv("MIN_MATCH_SCORE", 60))

PREFERRED_LOCATIONS = [l.strip() for l in os.getenv(
    "PREFERRED_LOCATIONS",
    "Remote,Chicago,Indiana,Ohio,Michigan,New York,Texas"
).split(",")]

RESUME_MASTER_PATH = BASE_DIR / "resume_master.json"


def get_contact() -> dict:
    """Return the contact block from resume_master.json."""
    import json
    with open(RESUME_MASTER_PATH, encoding="utf-8") as f:
        return json.load(f).get("contact", {})


def _load_settings() -> dict:
    settings_path = BASE_DIR / "settings.json"
    if settings_path.exists():
        import json
        with open(settings_path) as f:
            return json.load(f)
    return {}


_settings = _load_settings()

# Allow settings.json overrides for local dev
if _settings.get("search_keywords"):
    SEARCH_KEYWORDS = _settings["search_keywords"]
if _settings.get("min_match_score"):
    MIN_MATCH_SCORE = _settings["min_match_score"]

# ── OPT / eligibility signals ─────────────────────────────────────────────────

OPT_POSITIVE_SIGNALS = [
    "opt", "cpt", "f-1", "f1", "visa sponsorship", "will sponsor",
    "sponsorship available", "open to sponsorship", "otp friendly",
    "no sponsorship required", "work authorization not required",
]

OPT_NEGATIVE_SIGNALS = [
    "no sponsorship", "will not sponsor", "cannot sponsor", "us citizen only",
    "us citizens only", "must be a us citizen", "permanent resident only",
    "security clearance required", "secret clearance", "top secret",
    "must be authorized to work without sponsorship",
    "not able to provide sponsorship", "does not offer sponsorship",
    "green card", "citizen or permanent resident only",
]

TARGET_ROLES = [
    "software engineer", "software developer", "software development engineer",
    "full stack", "fullstack", "backend developer", "backend engineer",
    "frontend developer", "frontend engineer", "web developer",
    "react developer", "node.js developer", "python developer",
    "machine learning engineer", "ml engineer", "ai engineer",
    "llm engineer", "mlops", "generative ai", "deep learning",
    "software intern", "engineering intern", "developer intern",
    "machine learning intern", "ai intern", "swe intern",
]

PREFERRED_INDUSTRIES = [
    "technology", "software", "saas", "artificial intelligence", "ai",
    "machine learning", "fintech", "startup", "cloud", "cybersecurity",
    "healthcare tech", "edtech", "consulting",
]
