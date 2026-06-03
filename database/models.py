from datetime import datetime
from sqlalchemy import Column, String, Integer, Float, Text, DateTime, Boolean
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Job(Base):
    __tablename__ = "jobs"

    job_id = Column(String, primary_key=True)
    title = Column(String, nullable=False)
    company = Column(String, nullable=False)
    location = Column(String)
    url = Column(String, nullable=False)
    description = Column(Text)
    date_posted = Column(DateTime)
    date_found = Column(DateTime, default=datetime.utcnow)

    # Scoring
    match_score = Column(Float, default=0.0)
    score_breakdown = Column(Text)   # JSON string
    skip_reason = Column(Text)

    # OPT flags
    opt_compatible = Column(Boolean, default=True)
    opt_flag_reason = Column(String)

    # Status: pending / qualified / skipped / applied / manual_required / rejected
    status = Column(String, default="pending")

    # Source platform
    source = Column(String)

    # Output file paths
    tailored_resume_pdf = Column(String)
    tailored_resume_docx = Column(String)
    cover_letter_pdf = Column(String)
    cover_letter_docx = Column(String)

    # Application tracking
    applied_at = Column(DateTime)
    application_notes = Column(Text)

    def __repr__(self):
        return f"<Job {self.job_id}: {self.title} @ {self.company} [{self.status}]>"


class ApplicationLog(Base):
    __tablename__ = "application_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(String, nullable=False)
    timestamp = Column(DateTime, default=datetime.utcnow)
    event = Column(String)   # found / scored / tailored / applied / error
    detail = Column(Text)
