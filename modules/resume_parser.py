"""
Resume Parser
Extracts text from PDF or DOCX, then uses AI to convert it into
the new resume_master schema (v2) with ml_relevant, honest_title_alts, etc.
"""

import json
import logging
import os
import re
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

RESUME_SCHEMA_EXAMPLE = """{
  "name": "Full Name",
  "contact": {
    "phone": "", "email": "", "linkedin": "", "github": "", "portfolio": ""
  },
  "summary_seed": "raw facts and keywords to build summary from — extract from resume summary/objective if present",
  "education": [
    {"school": "", "degree": "", "location": "", "dates": ""}
  ],
  "experience": [
    {
      "title": "",
      "company": "",
      "location": "",
      "dates": "",
      "bullets": [],
      "ml_relevant": false,
      "honest_title_alts": []
    }
  ],
  "projects": [
    {
      "name": "",
      "tech": [],
      "bullets": [],
      "always_first": false
    }
  ],
  "skills": {
    "languages": [],
    "frameworks": [],
    "databases": [],
    "developer_tools": [],
    "ml_libraries": [],
    "cloud": [],
    "other": []
  },
  "achievements": [
    {"name": "", "subtitle": "", "date": "", "bullets": []}
  ],
  "years_experience": 0,
  "visa_status_line": "",
  "target_pages": 1,
  "font_size": 11,
  "max_bullets_experience": 3,
  "max_bullets_project": 3,
  "cold_email_summary": ""
}"""

PARSE_SYSTEM_PROMPT = """You are an expert resume parser. Extract all information from the resume text and return ONLY valid JSON matching the schema exactly. No markdown, no explanation, no backticks — raw JSON only.

Critical rules:
- name: full name from resume header
- summary_seed: copy the summary/objective section verbatim if present; otherwise synthesize 1-2 sentences of raw facts about the candidate
- education: use "school" not "institution"; omit gpa and coursework
- experience bullets: copy verbatim from resume — never paraphrase
- ml_relevant: true ONLY if the role involved ML, data science, AI, NLP, computer vision, or heavy Python/data work
- honest_title_alts: list 1-3 truthful alternative titles for this role that could appear on a resume (e.g. "Software Engineer Intern" → ["SWE Intern", "Software Development Intern"]). Never invent titles that misrepresent the role.
- projects: set always_first=true for the most impressive/relevant project only
- achievements: extract hackathons, competitions, awards, scholarships, publications, certifications
- years_experience: estimate total professional experience in years (internships count as 0.5 each)
- visa_status_line: copy verbatim any work authorization line; if absent leave empty string
- target_pages: 1 for under 5 years experience, 2 for 5+
- font_size: always 11
- max_bullets_experience: 3
- max_bullets_project: 3
- cold_email_summary: 2-sentence professional summary for cold email outreach"""


def extract_text_from_pdf(file_bytes: bytes) -> str:
    import pdfplumber
    text_parts = []
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        tmp.write(file_bytes)
        tmp_path = tmp.name
    try:
        with pdfplumber.open(tmp_path) as pdf:
            for page in pdf.pages:
                t = page.extract_text()
                if t:
                    text_parts.append(t)
    finally:
        os.unlink(tmp_path)
    return "\n".join(text_parts)


def extract_text_from_docx(file_bytes: bytes) -> str:
    from docx import Document
    import io
    doc = Document(io.BytesIO(file_bytes))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def extract_text(file_bytes: bytes, filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return extract_text_from_pdf(file_bytes)
    elif ext in (".docx", ".doc"):
        return extract_text_from_docx(file_bytes)
    else:
        raise ValueError(f"Unsupported file type: {ext}. Upload PDF or DOCX.")


def parse_resume_with_ai(raw_text: str, user_keys: dict | None = None) -> dict:
    """Feed raw resume text to AI and get back new resume_master schema."""
    from modules.ai_client import generate_with_system

    prompt = f"""Parse this resume into the exact JSON schema below. Return ONLY the JSON object.

SCHEMA:
{RESUME_SCHEMA_EXAMPLE}

RESUME TEXT:
{raw_text[:8000]}"""

    raw = generate_with_system(PARSE_SYSTEM_PROMPT, prompt, max_tokens=4000, user_keys=user_keys)
    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw)
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        logger.error("AI resume parse returned invalid JSON: %s", e)
        raise ValueError(f"AI returned invalid JSON: {e}")

    # Ensure required top-level keys exist with safe defaults
    parsed.setdefault("name", "")
    parsed.setdefault("contact", {})
    parsed.setdefault("summary_seed", "")
    parsed.setdefault("education", [])
    parsed.setdefault("experience", [])
    parsed.setdefault("projects", [])
    parsed.setdefault("skills", {})
    parsed.setdefault("achievements", [])
    parsed.setdefault("years_experience", 1)
    parsed.setdefault("visa_status_line", "")
    parsed.setdefault("target_pages", 1)
    parsed.setdefault("font_size", 11)
    parsed.setdefault("max_bullets_experience", 3)
    parsed.setdefault("max_bullets_project", 3)
    parsed.setdefault("cold_email_summary", "")

    # Ensure each experience entry has new fields
    for exp in parsed.get("experience", []):
        exp.setdefault("ml_relevant", False)
        exp.setdefault("honest_title_alts", [])

    # Ensure each project has always_first
    for i, proj in enumerate(parsed.get("projects", [])):
        proj.setdefault("always_first", i == 0)

    return parsed


def parse_resume(file_bytes: bytes, filename: str, user_keys: dict | None = None) -> dict:
    """Full pipeline: file bytes → structured resume dict."""
    raw_text = extract_text(file_bytes, filename)
    if not raw_text.strip():
        raise ValueError("Could not extract text from the uploaded file.")
    logger.info("Extracted %d chars from resume: %s", len(raw_text), filename)
    return parse_resume_with_ai(raw_text, user_keys=user_keys)
