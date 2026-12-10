"""
Cover Letter Generator
Uses Claude to write a personalized ~350-word cover letter, renders PDF + DOCX.
"""

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from modules.ai_client import generate
from docx import Document
from docx.shared import Pt, Inches, RGBColor
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer

import config
from database.db import get_session
from database.models import Job, ApplicationLog

logger = logging.getLogger(__name__)


def _load_master(user_id: str = "") -> dict:
    if user_id:
        from database.db import get_session
        from database.models import UserSettings
        s = get_session()
        row = s.get(UserSettings, user_id)
        s.close()
        if row and row.resume_master:
            return json.loads(row.resume_master)
        raise ValueError("No resume on file. Please upload your resume in Settings before generating a cover letter.")
    # CLI / admin path only
    with open(config.RESUME_MASTER_PATH, encoding="utf-8") as f:
        return json.load(f)


def _build_profile_blocks(master: dict) -> tuple[str, str, str]:
    """Return (profile_lines, achievements_lines, signoff) from master resume."""
    contact = master.get("contact", {})
    name    = contact.get("name", "Candidate")
    email   = contact.get("email", "")
    phone   = contact.get("phone", "")
    linkedin = contact.get("linkedin", "")

    edu = master.get("education", [])
    edu_str = " | ".join(
        f"{e.get('degree', '')}, {e.get('institution', '')} ({e.get('dates', '')})"
        for e in edu
    )

    skills   = master.get("skills", {})
    visa_str = master.get("work_authorization", "")

    langs     = ", ".join(skills.get("languages", []))
    frameworks= ", ".join(skills.get("frameworks", []))
    ml        = ", ".join(skills.get("ml_libraries", []))
    dbs       = ", ".join(skills.get("databases", []))
    tools     = ", ".join(skills.get("developer_tools", []))

    profile = (
        f"- Name: {name} | {email} | {phone}\n"
        f"- Education: {edu_str}\n"
        f"- Visa/Authorization: {visa_str}\n"
        f"- Languages: {langs}\n"
        f"- Frameworks: {frameworks}\n"
        f"- AI/ML: {ml}\n"
        f"- Databases: {dbs}\n"
        f"- Tools: {tools}"
    )

    achievements_parts = []
    for exp in master.get("experience", []):
        first = exp["bullets"][0] if exp.get("bullets") else ""
        achievements_parts.append(f"- {exp.get('title')} at {exp.get('company')}: {first}")
    for proj in master.get("projects", []):
        first = proj["bullets"][0] if proj.get("bullets") else ""
        achievements_parts.append(f"- {proj.get('name')}: {first}")
    for comp in master.get("competitions", []):
        achievements_parts.append(f"- {comp.get('name')}: {comp.get('result')} — {comp.get('description', '')}")
    achievements = "\n".join(achievements_parts)

    signoff = f"Sincerely,\n\n{name}\n{phone} | {email} | {linkedin}"
    return profile, achievements, signoff


def _generate_cover_letter(job: Job, user_keys: dict | None = None) -> str:
    master   = _load_master(user_id=getattr(job, "user_id", ""))
    contact  = master.get("contact", {})
    name     = contact.get("name", "Candidate")
    profile, achievements, signoff = _build_profile_blocks(master)

    prompt = f"""Write a compelling, ATS-optimized cover letter for {name}.

ROLE: {job.title} at {job.company} ({job.location or "Remote"})
JOB DESCRIPTION: {job.description[:1200]}

CANDIDATE PROFILE (use ONLY these facts — do not invent or add anything):
{profile}

VERIFIED PROJECTS & ACHIEVEMENTS (reference these specifically):
{achievements}

INSTRUCTIONS:
1. Opening: name-drop {job.company} specifically and show genuine interest — make it compelling, not generic
2. Paragraph 2: Connect 2-3 of {name}'s SPECIFIC projects/achievements to THIS job's requirements using the JD's exact language
3. Paragraph 3: Highlight 2-3 technical skills from the JD that {name} actually has, with brief proof from the projects above
4. Paragraph 4: Mention authorization naturally using the visa/authorization line above
5. Closing: Confident call to action requesting an interview
6. NEVER mention a skill, tool, or project not listed above
7. Tone: Confident, direct, human — NOT generic, not timid, no "I hope this finds you well"
8. Length: 320-360 words
9. Format: Plain text only. Blank line between paragraphs. No bullet points.
10. Sign-off: {signoff}"""

    return generate(prompt, max_tokens=1000, user_keys=user_keys)


def _render_cover_letter_pdf(text: str, job: Job, output_path: Path):
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=inch,
        rightMargin=inch,
        topMargin=inch,
        bottomMargin=inch,
    )
    styles = getSampleStyleSheet()
    accent = colors.HexColor("#1a56db")

    header_style = ParagraphStyle("Header", fontSize=16, fontName="Helvetica-Bold",
                                   textColor=accent, spaceAfter=2)
    contact_style = ParagraphStyle("Contact", fontSize=9, fontName="Helvetica",
                                    textColor=colors.HexColor("#555555"), spaceAfter=16)
    date_style = ParagraphStyle("Date", fontSize=10, fontName="Helvetica",
                                 spaceAfter=12)
    body_style = ParagraphStyle("Body", fontSize=10.5, fontName="Helvetica",
                                 leading=16, spaceAfter=10)

    contact = _load_master(user_id=getattr(job, "user_id", "")).get("contact", {})
    name    = contact.get("name", "")
    phone   = contact.get("phone", "")
    email   = contact.get("email", "")
    linkedin = contact.get("linkedin", "")

    story = []
    story.append(Paragraph(name, header_style))
    story.append(Paragraph(
        f"{phone} | {email} | {linkedin}",
        contact_style
    ))
    story.append(Paragraph(datetime.now().strftime("%B %d, %Y"), date_style))

    # Split text into paragraphs and render each
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    for para in paragraphs:
        story.append(Paragraph(para.replace("\n", " "), body_style))

    doc.build(story)
    logger.info("Cover letter PDF: %s", output_path)


def _render_cover_letter_docx(text: str, job: Job, output_path: Path):
    doc = Document()
    for section in doc.sections:
        section.left_margin = Inches(1)
        section.right_margin = Inches(1)
        section.top_margin = Inches(1)
        section.bottom_margin = Inches(1)

    contact  = _load_master(user_id=getattr(job, "user_id", "")).get("contact", {})
    name     = contact.get("name", "")
    phone    = contact.get("phone", "")
    email    = contact.get("email", "")
    linkedin = contact.get("linkedin", "")

    # Header
    h = doc.add_paragraph()
    run = h.add_run(name)
    run.bold = True
    run.font.size = Pt(16)
    run.font.color.rgb = RGBColor(0x1a, 0x56, 0xdb)

    cp = doc.add_paragraph(f"{phone} | {email} | {linkedin}")
    cp.runs[0].font.size = Pt(9)
    cp.runs[0].font.color.rgb = RGBColor(0x55, 0x55, 0x55)

    doc.add_paragraph(datetime.now().strftime("%B %d, %Y"))
    doc.add_paragraph()

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    for para in paragraphs:
        p = doc.add_paragraph(para.replace("\n", " "))
        p.paragraph_format.space_after = Pt(8)

    doc.save(str(output_path))
    logger.info("Cover letter DOCX: %s", output_path)


def generate_cover_letter(job: Job, user_keys: dict | None = None) -> tuple[str, str]:
    """Generate cover letter for job. Returns (pdf_path, docx_path)."""
    session = get_session()

    safe_name = re.sub(r"[^\w]", "_", f"{job.company}_{job.title}")[:50]
    pdf_path = config.COVER_LETTERS_DIR / f"coverletter_{safe_name}.pdf"
    docx_path = config.COVER_LETTERS_DIR / f"coverletter_{safe_name}.docx"

    try:
        logger.info("Generating cover letter for: %s @ %s", job.title, job.company)
        text = _generate_cover_letter(job, user_keys=user_keys)

        _render_cover_letter_pdf(text, job, pdf_path)
        _render_cover_letter_docx(text, job, docx_path)

        db_job = session.get(Job, job.job_id)

        # Upload to Supabase Storage (if service key is configured)
        import config as _cfg
        cl_pdf_ref  = str(pdf_path)
        cl_docx_ref = str(docx_path)
        if _cfg.SUPABASE_SERVICE_KEY and job.user_id:
            try:
                from storage.supabase_storage import upload_cover_letter
                cl_pdf_ref  = upload_cover_letter(job.user_id, pdf_path)
                cl_docx_ref = upload_cover_letter(job.user_id, docx_path)
                logger.info("Uploaded cover letter to Supabase Storage: %s", cl_pdf_ref)
            except Exception as upload_err:
                logger.warning("Storage upload failed — keeping local path: %s", upload_err)

        db_job.cover_letter_pdf  = cl_pdf_ref
        db_job.cover_letter_docx = cl_docx_ref
        session.add(ApplicationLog(
            job_id=job.job_id,
            user_id=getattr(job, "user_id", None),
            event="cover_letter",
            detail=f"Cover letter generated: {pdf_path.name}"
        ))
        session.commit()
    except Exception as e:
        logger.error("Cover letter generation failed for %s: %s", job.job_id, e)
        session.add(ApplicationLog(
            job_id=job.job_id,
            user_id=getattr(job, "user_id", None),
            event="error",
            detail=str(e),
        ))
        session.commit()
        raise
    finally:
        session.close()

    return str(pdf_path), str(docx_path)
