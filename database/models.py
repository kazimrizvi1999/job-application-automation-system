"""
SQLAlchemy ORM models.

All user-facing tables carry a user_id (Supabase UUID) so that every
DB query can be scoped to the requesting user — required for multi-tenancy.
"""

from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Index, Integer, String, Text, Boolean
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Job(Base):
    __tablename__ = "jobs"

    job_id   = Column(String, primary_key=True)
    user_id  = Column(String, nullable=False, index=True)

    title    = Column(String, nullable=False)
    company  = Column(String, nullable=False)
    location = Column(String)
    url      = Column(String, nullable=False)
    description = Column(Text)
    date_posted = Column(DateTime)
    date_found  = Column(DateTime, default=datetime.utcnow)

    # Scoring
    match_score     = Column(Float, default=0.0)
    score_breakdown = Column(Text)   # JSON string
    skip_reason     = Column(Text)

    # OPT compatibility
    opt_compatible  = Column(Boolean, default=True)
    opt_flag_reason = Column(String)

    # Status: pending | qualified | skipped | applied | manual_required | rejected
    status = Column(String, default="pending")

    source = Column(String)

    # Generated file paths
    tailored_resume_pdf  = Column(String)
    tailored_resume_docx = Column(String)
    cover_letter_pdf     = Column(String)
    cover_letter_docx    = Column(String)

    # Application tracking
    applied_at        = Column(DateTime)
    application_notes = Column(Text)

    # LinkedIn Easy Apply: None=unknown, True=EA, False=external
    easy_apply = Column(Boolean, default=None, nullable=True)

    # ATS / sponsorship scores populated after tailoring
    ats_score         = Column(Float, default=0.0)
    sponsorship_score = Column(Integer, default=0)

    # Composite index for the most common query pattern
    __table_args__ = (
        Index("ix_jobs_user_status", "user_id", "status"),
    )

    def __repr__(self) -> str:
        return f"<Job {self.job_id}: {self.title} @ {self.company} [{self.status}]>"


class Application(Base):
    """Tracks every job the user has applied to."""
    __tablename__ = "applications"

    id       = Column(Integer, primary_key=True, autoincrement=True)
    user_id  = Column(String, nullable=False, index=True)
    job_id   = Column(String, nullable=False)

    job_title          = Column(String, nullable=False)
    company            = Column(String, nullable=False)
    job_url            = Column(String)
    ats_score          = Column(Float, default=0.0)
    sponsorship_score  = Column(Integer, default=0)
    resume_path        = Column(String)
    cover_letter_path  = Column(String)
    applied_at         = Column(DateTime, default=datetime.utcnow)
    status             = Column(String, default="applied")
    # status: applied | no_response | interview | rejected | offer

    def __repr__(self) -> str:
        return f"<Application {self.id}: {self.job_title} @ {self.company} [{self.status}]>"


class ApplicationLog(Base):
    __tablename__ = "application_logs"

    id        = Column(Integer, primary_key=True, autoincrement=True)
    user_id   = Column(String, nullable=False, index=True)
    job_id    = Column(String, nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow)
    event     = Column(String)   # found | scored | tailored | applied | error
    detail    = Column(Text)


class RawJob(Base):
    """Global job pool — raw scraped listings shared across all users.
    Deduped by source_hash (MD5 of url+title+company).
    """
    __tablename__ = "raw_jobs"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    source_hash = Column(String, unique=True, index=True)
    url         = Column(String, nullable=False)
    title       = Column(String, nullable=False)
    company     = Column(String, nullable=False)
    location    = Column(String)
    description = Column(Text)
    date_posted = Column(DateTime)
    source      = Column(String)
    easy_apply  = Column(Boolean, nullable=True)
    scraped_at  = Column(DateTime, default=datetime.utcnow, index=True)

    __table_args__ = (
        Index("ix_raw_jobs_scraped", "scraped_at"),
    )


class ScrapeCache(Base):
    """Tracks when each source/keyword was last scraped — drives cache invalidation."""
    __tablename__ = "scrape_cache"

    cache_key    = Column(String, primary_key=True)   # e.g. "__simplify__", "kw:React Developer"
    last_scraped = Column(DateTime, default=datetime.utcnow)
    job_count    = Column(Integer, default=0)


class UserSettings(Base):
    """Per-user settings and profile data stored in the database."""
    __tablename__ = "user_settings"

    user_id  = Column(String, primary_key=True)

    # Pipeline configuration — JSON arrays / scalars
    search_keywords = Column(Text)   # JSON list
    min_match_score = Column(Integer, default=60)
    locations       = Column(Text)   # JSON list

    # Profile data (replaces flat files for multi-user)
    resume_master   = Column(Text)   # JSON — mirrors resume_master.json
    profile_answers = Column(Text)   # JSON — mirrors profile_answers.json

    # Per-user API keys (Fernet-encrypted if ENCRYPTION_KEY is set, else plaintext)
    groq_api_key    = Column(Text)
    gemini_api_key  = Column(Text)
    ai_provider     = Column(String, default="groq")  # groq | gemini | claude

    # Per-user email credentials (encrypted)
    email_sender    = Column(String)
    email_password  = Column(Text)
    smtp_host       = Column(String, default="smtp.gmail.com")
    smtp_port       = Column(Integer, default=587)

    # Per-user third-party API keys (encrypted)
    hunter_api_key  = Column(Text)
    rapidapi_key    = Column(Text)

    # Visa / immigration status — drives eligibility scoring behavior
    # Values: "f1" | "cpt" | "opt" | "h1b" | "professional" | "other"
    visa_status     = Column(String, default="f1")

    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def __repr__(self) -> str:
        return f"<UserSettings user={self.user_id}>"
