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


def _generate_cover_letter(job: Job) -> str:
    prompt = f"""Write a compelling, ATS-optimized cover letter for Kazim Raza.

ROLE: {job.title} at {job.company} ({job.location})
JOB DESCRIPTION: {job.description[:1200]}

CANDIDATE PROFILE:
- Name: Kazim Raza | kazimrizvi1999@gmail.com | 224-262-0563
- Degree: MS Information Systems, Indiana Institute of Technology (Dec 2026)
- Visa: F-1, authorized for OPT — zero sponsorship cost to employer
- Skills: ReactJS, Angular, Node.js, Python, JavaScript, MongoDB, SQL Server, REST APIs, Spring Boot
- Built Insurance CRM system handling 4 user roles and automated commission payouts
- Built Application Management System serving 1,600 users with role-based access
- Built Inventory Management System with ASP.NET MVC and SQL Server
- Won 1st place SwagKicks Hackathon (Python/web scraping), Runner-up SastaTicket Hackathon

INSTRUCTIONS:
1. Opening line: name-drop {job.company} specifically and show you know what they do — make it compelling
2. Paragraph 2: Connect 2-3 of Kazim's specific projects/achievements directly to THIS job's requirements using the JD's exact language
3. Paragraph 3: Highlight 2-3 technical skills from the JD that Kazim has, with brief proof
4. Paragraph 4: Mention OPT authorization naturally ("As an F-1 student eligible for OPT, I am immediately available and require no sponsorship cost")
5. Closing: Confident call to action requesting an interview
6. Tone: Confident, enthusiastic, professional — NOT generic or timid
7. Length: 320-360 words
8. Format: Plain text only. Blank line between paragraphs. No bullet points.
9. Sign-off: Sincerely,\\n\\nKazim Raza\\n224-262-0563 | kazimrizvi1999@gmail.com | linkedin.com/in/rizvi-kazim/"""

    return generate(prompt, max_tokens=1000)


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

    story = []
    story.append(Paragraph("Kazim Raza", header_style))
    story.append(Paragraph(
        "224-262-0563 | kazimrizvi1999@gmail.com | linkedin.com/in/rizvi-kazim/",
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

    # Header
    h = doc.add_paragraph()
    run = h.add_run("Kazim Raza")
    run.bold = True
    run.font.size = Pt(16)
    run.font.color.rgb = RGBColor(0x1a, 0x56, 0xdb)

    cp = doc.add_paragraph("224-262-0563 | kazimrizvi1999@gmail.com | linkedin.com/in/rizvi-kazim/")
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


def generate_cover_letter(job: Job) -> tuple[str, str]:
    """Generate cover letter for job. Returns (pdf_path, docx_path)."""
    session = get_session()

    safe_name = re.sub(r"[^\w]", "_", f"{job.company}_{job.title}")[:50]
    pdf_path = config.COVER_LETTERS_DIR / f"coverletter_{safe_name}.pdf"
    docx_path = config.COVER_LETTERS_DIR / f"coverletter_{safe_name}.docx"

    try:
        logger.info("Generating cover letter for: %s @ %s", job.title, job.company)
        text = _generate_cover_letter(job)

        _render_cover_letter_pdf(text, job, pdf_path)
        _render_cover_letter_docx(text, job, docx_path)

        db_job = session.get(Job, job.job_id)
        db_job.cover_letter_pdf = str(pdf_path)
        db_job.cover_letter_docx = str(docx_path)
        session.add(ApplicationLog(
            job_id=job.job_id,
            event="cover_letter",
            detail=f"Cover letter generated: {pdf_path.name}"
        ))
        session.commit()
    except Exception as e:
        logger.error("Cover letter generation failed for %s: %s", job.job_id, e)
        session.add(ApplicationLog(job_id=job.job_id, event="error", detail=str(e)))
        session.commit()
        raise
    finally:
        session.close()

    return str(pdf_path), str(docx_path)
