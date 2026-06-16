"""
Resume Parser
Extracts text from PDF or DOCX, then uses AI to convert it into
the resume_master.json schema used by tailor_resume.
"""

import json
import logging
import os
import re
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

RESUME_SCHEMA_EXAMPLE = """{
  "contact": {"name": "", "phone": "", "email": "", "linkedin": "", "github": ""},
  "summary": "",
  "education": [{"institution": "", "location": "", "degree": "", "dates": "", "gpa": null, "relevant_coursework": []}],
  "skills": {"languages": [], "frameworks": [], "databases": [], "developer_tools": [], "ml_libraries": [], "data_tools": [], "cloud": [], "other": []},
  "experience": [{"title": "", "company": "", "type": "", "location": "", "dates": "", "bullets": [], "skills": []}],
  "projects": [{"name": "", "tech": [], "bullets": []}],
  "certifications": [],
  "visa_status": "",
  "work_authorization": "",
  "cold_email_summary": ""
}"""

PARSE_SYSTEM_PROMPT = """You are a resume parser. Extract all information from the resume text and return ONLY valid JSON matching the schema exactly.

Rules:
- Never fabricate information not present in the resume
- Keep all bullet points verbatim from the resume
- Put all skills into the most appropriate category
- visa_status: infer from context (e.g. "OPT", "F1", "H1B", "Citizen", etc.) or leave empty
- work_authorization: copy verbatim any authorization statement, or leave empty
- cold_email_summary: write a 2-sentence professional summary for cold emails based on the resume
- Return ONLY the JSON object, no markdown, no explanation"""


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
    """Feed raw resume text to AI and get back resume_master.json structure."""
    from modules.ai_client import generate_with_system

    prompt = f"""Parse this resume into the JSON schema below. Return ONLY the JSON.

SCHEMA:
{RESUME_SCHEMA_EXAMPLE}

RESUME TEXT:
{raw_text[:8000]}"""

    raw = generate_with_system(PARSE_SYSTEM_PROMPT, prompt, max_tokens=4000, user_keys=user_keys)

    # Strip markdown fences if present
    raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    raw = re.sub(r"\s*```$", "", raw)

    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        logger.error("AI resume parse returned invalid JSON: %s", e)
        raise ValueError(f"AI returned invalid JSON: {e}")


def parse_resume(file_bytes: bytes, filename: str, user_keys: dict | None = None) -> dict:
    """Full pipeline: file bytes → structured resume dict."""
    raw_text = extract_text(file_bytes, filename)
    if not raw_text.strip():
        raise ValueError("Could not extract text from the uploaded file.")
    logger.info("Extracted %d chars from resume: %s", len(raw_text), filename)
    return parse_resume_with_ai(raw_text, user_keys=user_keys)
