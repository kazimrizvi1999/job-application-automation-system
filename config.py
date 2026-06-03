import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent
OUTPUT_DIR = BASE_DIR / "output"
RESUMES_DIR = OUTPUT_DIR / "resumes"
COVER_LETTERS_DIR = OUTPUT_DIR / "cover_letters"
REPORTS_DIR = BASE_DIR / "reports"
LOGS_DIR = BASE_DIR / "logs"

for d in [RESUMES_DIR, COVER_LETTERS_DIR, REPORTS_DIR, LOGS_DIR]:
    d.mkdir(parents=True, exist_ok=True)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = "claude-sonnet-4-5"

# AI provider for resume/cover letter tailoring
# Options: "gemini" (free) or "claude" (paid)
AI_PROVIDER = os.getenv("AI_PROVIDER", "groq")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "AQ.Ab8RN6LcuLHBfYUwT2qUH3eGq-zeHkepOwcFpu3j8o9pMfpHlA")
GEMINI_MODEL = "gemini-2.0-flash-lite"

# Groq — free + ultra fast (1-2 sec responses)
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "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")
GROQ_MODEL = "llama-3.3-70b-versatile"  # best free model on Groq

EMAIL_SENDER = os.getenv("EMAIL_SENDER", "")
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD", "")
EMAIL_RECIPIENT = os.getenv("EMAIL_RECIPIENT", EMAIL_SENDER)
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", 587))

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR}/jobs.db")

SEARCH_RADIUS_DAYS = int(os.getenv("SEARCH_RADIUS_DAYS", 2))

def _clean(val: str) -> str:
    """Strip non-ASCII garbage (← arrows etc.) that may be copied from docs."""
    return val.encode("ascii", errors="ignore").decode().strip()

RAPIDAPI_KEY = _clean(os.getenv("RAPIDAPI_KEY", ""))
HUNTER_API_KEY = _clean(os.getenv("HUNTER_API_KEY", ""))
APOLLO_API_KEY = _clean(os.getenv("APOLLO_API_KEY", ""))
LINKEDIN_EMAIL = _clean(os.getenv("LINKEDIN_EMAIL", ""))
LINKEDIN_PASSWORD = _clean(os.getenv("LINKEDIN_PASSWORD", ""))

def _load_settings() -> dict:
    settings_path = BASE_DIR / "settings.json"
    if settings_path.exists():
        import json as _json
        with open(settings_path) as f:
            return _json.load(f)
    return {}

_settings = _load_settings()

SEARCH_KEYWORDS = _settings.get("search_keywords") or [k.strip() for k in os.getenv(
    "SEARCH_KEYWORDS",
    "Software Engineer,Software Engineer Intern,Full Stack Developer,Backend Developer,Frontend Developer,React Developer,Node.js Developer,Machine Learning Engineer,AI Engineer,MLOps Engineer,LLM Engineer,AI Intern,Machine Learning Intern,Software Development Engineer"
).split(",")]

MIN_MATCH_SCORE = _settings.get("min_match_score") or int(os.getenv("MIN_MATCH_SCORE", 60))

PREFERRED_LOCATIONS = [l.strip() for l in os.getenv(
    "PREFERRED_LOCATIONS",
    "Remote,Chicago,Indiana,Ohio,Michigan,New York,Texas"
).split(",")]

DAILY_RUN_HOUR = int(os.getenv("DAILY_RUN_HOUR", 8))
DAILY_RUN_MINUTE = int(os.getenv("DAILY_RUN_MINUTE", 0))

RESUME_MASTER_PATH = BASE_DIR / "resume_master.json"

# OPT filter keywords
OPT_POSITIVE_SIGNALS = [
    "opt", "cpt", "f-1", "f1", "visa sponsorship", "will sponsor",
    "sponsorship available", "open to sponsorship", "otp friendly",
    "no sponsorship required", "work authorization not required"
]

OPT_NEGATIVE_SIGNALS = [
    "no sponsorship", "will not sponsor", "cannot sponsor", "us citizen only",
    "us citizens only", "must be a us citizen", "permanent resident only",
    "security clearance required", "secret clearance", "top secret",
    "must be authorized to work without sponsorship",
    "not able to provide sponsorship", "does not offer sponsorship",
    "green card", "citizen or permanent resident only"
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

PREFERRED_INDUSTRIES = ["technology", "software", "saas", "artificial intelligence", "ai",
                         "machine learning", "fintech", "startup", "cloud", "cybersecurity",
                         "healthcare tech", "edtech", "consulting"]
