"""
Resume Tailoring Module
Uses Groq to tailor content, injects into LaTeX template,
compiles to PDF via YtoTex free API (no local LaTeX needed).
Falls back to DOCX if compilation fails.
"""

import json
import logging
import re
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.shared import Pt, RGBColor, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH

import config
from modules.ai_client import generate
from database.db import get_session
from database.models import Job, ApplicationLog

logger = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).parent.parent / "resume_template.tex"


def _load_master_resume() -> dict:
    with open(config.RESUME_MASTER_PATH) as f:
        return json.load(f)


# ── Prompts ───────────────────────────────────────────────────────────────────

JD_ANALYSIS_PROMPT = """
You are an expert ATS keyword extraction specialist.

Analyze the job description below and extract the following in JSON format only.
No preamble, no explanation, no markdown backticks. Raw JSON only.

{{
  "job_title": "exact title as written in the JD",
  "seniority_level": "intern/junior/mid/senior",
  "top_keywords": ["exact phrases from JD, max 10"],
  "required_skills": ["exact skill strings, not paraphrased"],
  "preferred_skills": ["bonus/nice-to-have skills"],
  "action_verbs": ["verbs used repeatedly in JD"],
  "domain_keywords": ["industry, methodologies, tools"],
  "soft_skills": ["collaboration, communication, etc."],
  "visa_sponsorship": true
}}

Job Description:
{job_description}
"""

RESUME_TAILOR_PROMPT = """
You are a senior technical recruiter and ATS optimization expert with 15 years of experience.

Your job is to tailor the candidate's resume content to maximize ATS score for the target role.

## STRICT RULES:

### Summary
1. Rewrite summary in exactly 2-3 sentences.
   - Use the EXACT job title from the JD in sentence 1.
   - Include the top 3-5 keywords from the JD naturally.
   - End with: "Eligible for OPT — immediately available, no sponsorship cost."

### Bullet Points
2. Rewrite experience and project bullets using the following rules:
   - Start with the ORIGINAL bullet from the base resume as your foundation.
   - Keep all original facts, technologies, and metrics intact.
   - Only REPLACE or ADD words where a JD keyword naturally fits the same meaning.
   - NEVER change what a project or role actually did.
   - NEVER swap technologies (e.g. do not replace Flask with ReactJS).
   - If a JD keyword does not honestly fit a bullet, do NOT force it in.
   - A bullet with no JD keyword match is better than a fabricated one.
   - Every bullet must start with a strong action verb.

   Example:
   ORIGINAL: "Integrated Twilio SMS API with Python Flask for bulk messaging"
   JD keyword: "data pipelines"
   WRONG:  "Developed a data pipeline using ReactJS and Node.js"
   CORRECT: "Integrated Twilio SMS API with Python Flask for bulk messaging outreach"
            (no JD keyword forced — original preserved as-is)

### Skills Section
3. Update Technical Skills:
   - Add every required and preferred skill the candidate ACTUALLY has, using exact JD phrasing.
   - Move JD-matched skills to the TOP of each category.
   - Do NOT add skills the candidate doesn't have.

### Projects
4. Reorder projects so the most relevant to the JD appears first.
   - Reframe project bullets using JD language where honest.

### Formatting
5. Write plain text only in JSON values.
   - Do NOT add any LaTeX commands or backslashes.
   - The system handles LaTeX escaping automatically.

## CRITICAL OUTPUT RULES:
- You MUST include every bullet point for EVERY job and EVERY project — no exceptions.
- Do NOT skip any experience entry. Do NOT skip any project.
- Every exp_ and project_ key in the JSON must have ALL its bullets filled out.
- If running low on tokens, shorten bullets but NEVER omit them.
- Output must be complete valid JSON with ALL fields populated.
- Never truncate. Never leave a field as an empty list [].

## JD ANALYSIS:
{jd_analysis}

## CANDIDATE BASE RESUME:
{base_resume}

Return ONLY this JSON (no markdown, no code fences, no explanation):
{{
  "summary": "2-3 sentences with exact JD title + keywords + OPT line",
  "skills_languages": "Python, JavaScript, Java, C#, SQL, HTML/CSS, TypeScript",
  "skills_frameworks": "ReactJS, Angular, Node.js, Spring Boot, Flask, Express.js, LangChain, FastAPI",
  "skills_ml": "LangChain, LLM APIs (Groq, Gemini, Claude, OpenAI), RAG Pipelines, TensorFlow, scikit-learn, Prompt Engineering",
  "skills_databases": "MongoDB, SQL Server, PostgreSQL",
  "skills_concepts": "RESTful APIs, Microservices, Agentic AI Systems, Role-Based Access Control, Agile, System Design",
  "skills_tools": "Git, Docker, Postman, VS Code, Jupyter Notebook, Netlify, Heroku",
  "exp_swagkicks": ["bullet 1", "bullet 2", "bullet 3", "bullet 4", "bullet 5"],
  "exp_shispare": ["bullet 1", "bullet 2", "bullet 3", "bullet 4"],
  "exp_benchmatrix": ["bullet 1", "bullet 2", "bullet 3", "bullet 4"],
  "exp_catalyst": ["bullet 1", "bullet 2", "bullet 3", "bullet 4"],
  "exp_ncbc": ["bullet 1", "bullet 2", "bullet 3", "bullet 4"],
  "project_job_pipeline": ["bullet 1", "bullet 2", "bullet 3", "bullet 4"],
  "project_alkausar": ["bullet 1", "bullet 2", "bullet 3", "bullet 4"],
  "project_insurance": ["bullet 1", "bullet 2", "bullet 3"],
  "project_ripply": ["bullet 1", "bullet 2", "bullet 3"],
  "keywords_used": ["keyword1", "keyword2"],
  "ats_score_estimate": 85
}}
"""

ATS_SCORE_PROMPT = """
You are an ATS scoring engine.

Compare the tailored resume against the job description and score it.
Return JSON only. No explanation. No markdown.

{{
  "ats_score": 0-100,
  "matched_keywords": ["keywords found in both resume and JD"],
  "missing_keywords": ["important JD keywords not in resume"],
  "title_match": true,
  "improvements": ["up to 3 specific suggestions"]
}}

Job Description:
{job_description}

Tailored Resume (plain text):
{resume_plain_text}
"""


def _analyze_jd(job: Job) -> dict:
    """Step 1: Extract keywords and structure from the JD."""
    prompt = JD_ANALYSIS_PROMPT.format(job_description=job.description[:2500])
    raw = generate(prompt, max_tokens=800)
    raw = re.sub(r"^```json\s*|^```\s*|```$", "", raw, flags=re.MULTILINE).strip()
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)
    try:
        return json.loads(raw)
    except Exception:
        logger.warning("JD analysis JSON parse failed — using raw text")
        return {"raw": raw}


def _tailor_with_ai(resume: dict, job: Job) -> dict:
    # Step 1: Analyze JD
    jd_analysis = _analyze_jd(job)
    logger.info("JD Analysis complete: %s", jd_analysis.get("job_title", job.title))

    # ✅ FIX — read raw LaTeX file directly, NOT json.dumps(resume)
    base_resume_latex = TEMPLATE_PATH.read_text(encoding="utf-8")

    # DEBUG — verify it's the real LaTeX file
    print(f"Base resume length: {len(base_resume_latex)} chars")
    print(f"Base resume preview: {base_resume_latex[:100]}")
    assert len(base_resume_latex) > 1000, "Base resume LaTeX is empty or too short!"
    assert "resumeItem" in base_resume_latex, "Base resume has no bullets — wrong file?"
    logger.info("Base resume LaTeX loaded: %d chars", len(base_resume_latex))

    # Step 2: Tailor resume using JD analysis
    # Prepend confirmation request so AI must read the resume before tailoring
    confirmation_prefix = (
        "BEFORE YOU WRITE ANYTHING, repeat back the first 3 bullet points "
        "from the base resume exactly as written. This confirms you have read it. "
        "Then proceed with tailoring and return the JSON.\n\n"
    )

    prompt = confirmation_prefix + RESUME_TAILOR_PROMPT.format(
        jd_analysis=json.dumps(jd_analysis, indent=2),
        base_resume=base_resume_latex
    )
    raw = generate(prompt, max_tokens=3500)
    # Strip markdown fences
    raw = re.sub(r"^```json\s*|^```\s*|```$", "", raw, flags=re.MULTILINE).strip()
    # Extract just the JSON object if there's extra text around it
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)
    # Fix invalid escape sequences that AIs sometimes produce (e.g. \e, \s, \r inside strings)
    raw = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        logger.error("JSON parse failed: %s\nRaw output:\n%s", e, raw[:500])
        raise ValueError(f"AI returned invalid JSON: {e}") from e


# ── LaTeX helpers ─────────────────────────────────────────────────────────────

def _escape_latex(text: str) -> str:
    """Escape special LaTeX characters."""
    replacements = [
        ("\\", "\\textbackslash{}"),
        ("&", "\\&"),
        ("%", "\\%"),
        ("$", "\\$"),
        ("#", "\\#"),
        ("^", "\\^{}"),
        ("~", "\\textasciitilde{}"),
        ("<", "\\textless{}"),
        (">", "\\textgreater{}"),
    ]
    for char, escaped in replacements:
        if char == "\\":
            continue  # handled first above
        text = text.replace(char, escaped)
    return text


def _bullets_to_latex(bullets: list[str]) -> str:
    return "\n        ".join(
        f"\\resumeItem{{{_escape_latex(b)}}}" for b in bullets
    )


def _fill_template(tailored: dict) -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")

    replacements = {
        "<<SUMMARY>>":             _escape_latex(tailored.get("summary", "")),
        "<<SKILLS_LANGUAGES>>":    _escape_latex(tailored.get("skills_languages", "")),
        "<<SKILLS_FRAMEWORKS>>":   _escape_latex(tailored.get("skills_frameworks", "")),
        "<<SKILLS_ML>>":           _escape_latex(tailored.get("skills_ml", "")),
        "<<SKILLS_DATABASES>>":    _escape_latex(tailored.get("skills_databases", "")),
        "<<SKILLS_CONCEPTS>>":     _escape_latex(tailored.get("skills_concepts", "")),
        "<<SKILLS_TOOLS>>":        _escape_latex(tailored.get("skills_tools", "")),
        "<<EXP_SWAGKICKS>>":       _bullets_to_latex(tailored.get("exp_swagkicks", [])),
        "<<EXP_SHISPARE>>":        _bullets_to_latex(tailored.get("exp_shispare", [])),
        "<<EXP_BENCHMATRIX>>":     _bullets_to_latex(tailored.get("exp_benchmatrix", [])),
        "<<EXP_CATALYST>>":        _bullets_to_latex(tailored.get("exp_catalyst", [])),
        "<<EXP_NCBC>>":            _bullets_to_latex(tailored.get("exp_ncbc", [])),
        "<<PROJECT_JOB_PIPELINE>>":_bullets_to_latex(tailored.get("project_job_pipeline", [])),
        "<<PROJECT_ALKAUSAR>>":    _bullets_to_latex(tailored.get("project_alkausar", [])),
        "<<PROJECT_INSURANCE>>":   _bullets_to_latex(tailored.get("project_insurance", [])),
        "<<PROJECT_RIPPLY>>":      _bullets_to_latex(tailored.get("project_ripply", [])),
    }

    for placeholder, value in replacements.items():
        template = template.replace(placeholder, value)

    return template


# ── PDF compilation via local MiKTeX ─────────────────────────────────────────

PDFLATEX = r"C:\Users\kazim\AppData\Local\Programs\MiKTeX\miktex\bin\x64\pdflatex.exe"


def _compile_latex_to_pdf(latex_source: str, output_path: Path) -> bool:
    """Compile LaTeX to PDF using local MiKTeX pdflatex."""
    import subprocess
    import tempfile
    import shutil

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tex_file = tmp / "resume.tex"
        tex_file.write_text(latex_source, encoding="utf-8")

        try:
            # Run pdflatex twice for proper rendering
            for _ in range(2):
                result = subprocess.run(
                    [PDFLATEX,
                     "-interaction=nonstopmode",
                     "--enable-installer",   # auto-install missing packages
                     str(tex_file)],
                    cwd=tmpdir,
                    capture_output=True,
                    text=True,
                    timeout=180,            # 3 min — first run downloads packages
                )

            pdf_out = tmp / "resume.pdf"
            if pdf_out.exists() and pdf_out.stat().st_size > 1000:
                shutil.copy(pdf_out, output_path)
                logger.info("PDF compiled locally: %s", output_path)
                return True
            else:
                # Log LaTeX errors for debugging
                log_file = tmp / "resume.log"
                if log_file.exists():
                    errors = [l for l in log_file.read_text(errors="ignore").splitlines()
                              if l.startswith("!") or "Error" in l]
                    logger.error("LaTeX errors:\n%s", "\n".join(errors[:10]))
                return False

        except subprocess.TimeoutExpired:
            logger.error("pdflatex timed out")
            return False
        except Exception as e:
            logger.error("pdflatex error: %s", e)
            return False


# ── DOCX fallback ─────────────────────────────────────────────────────────────

def _render_docx_fallback(tailored: dict, job: Job, output_path: Path):
    doc = Document()
    for section in doc.sections:
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)

    # Header
    h = doc.add_paragraph()
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = h.add_run("KAZIM RAZA")
    run.bold = True
    run.font.size = Pt(16)

    contact = doc.add_paragraph("224-262-0563 | kazimrizvi1999@gmail.com | linkedin.com/in/rizvi-kazim/ | github.com/kazimrizvi1999")
    contact.alignment = WD_ALIGN_PARAGRAPH.CENTER
    contact.runs[0].font.size = Pt(9)

    def section_heading(text):
        p = doc.add_paragraph()
        r = p.add_run(text.upper())
        r.bold = True
        r.font.size = Pt(11)
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(2)

    def bullet(text):
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(text).font.size = Pt(10)

    section_heading("Summary")
    doc.add_paragraph(tailored.get("summary", ""))

    section_heading("Education")
    p = doc.add_paragraph()
    p.add_run("Indiana Institute of Technology").bold = True
    p.add_run(" — MS Information Systems, Aug 2025 – Dec 2026")
    p = doc.add_paragraph()
    p.add_run("NED University").bold = True
    p.add_run(" — BS Electrical Engineering, Aug 2019 – Aug 2023")

    section_heading("Experience")
    exp_map = [
        ("Frontend Engineer", "SwagKicks Technologies", "Dec 2023 – Mar 2024", "exp_swagkicks"),
        ("Frontend Engineer", "Shispare", "Oct 2023 – Dec 2023", "exp_shispare"),
        ("Backend Developer", "BenchMatrix", "Sep 2022 – Nov 2022", "exp_benchmatrix"),
        ("Frontend Engineer", "Catalyst IT Solutions", "Apr 2022 – Jul 2022", "exp_catalyst"),
    ]
    for title, company, dates, key in exp_map:
        p = doc.add_paragraph()
        p.add_run(f"{title} — {company}").bold = True
        p.add_run(f"  {dates}")
        for b in tailored.get(key, []):
            bullet(b)

    section_heading("Projects")
    proj_map = [
        ("Insurance CRM System", "React JS, Node JS, MongoDB", "project_insurance"),
        ("Al Kausar Application Management System", "ReactJS, NodeJS, MongoDB, RESTful APIs", "project_alkausar"),
        ("Inventory Management System", "ASP.NET MVC, C#, SQL Server", "project_inventory"),
    ]
    for name, tech, key in proj_map:
        p = doc.add_paragraph()
        p.add_run(f"{name}").bold = True
        p.add_run(f" | {tech}")
        for b in tailored.get(key, []):
            bullet(b)

    section_heading("Technical Skills")
    skills_map = [
        ("Languages", tailored.get("skills_languages", "")),
        ("Frameworks & Libraries", tailored.get("skills_frameworks", "")),
        ("Machine Learning", tailored.get("skills_ml", "")),
        ("Concepts", tailored.get("skills_concepts", "")),
        ("Developer Tools", tailored.get("skills_tools", "")),
    ]
    for label, val in skills_map:
        p = doc.add_paragraph()
        p.add_run(f"{label}: ").bold = True
        p.add_run(val)

    doc.save(str(output_path))
    logger.info("DOCX fallback written: %s", output_path)


# ── Main entry point ──────────────────────────────────────────────────────────

def tailor_resume(job: Job) -> tuple[str, str]:
    session = get_session()
    master = _load_master_resume()

    safe_name = re.sub(r"[^\w]", "_", f"{job.company}_{job.title}")[:50]
    pdf_path = config.RESUMES_DIR / f"resume_{safe_name}.pdf"
    docx_path = config.RESUMES_DIR / f"resume_{safe_name}.docx"
    tex_path = config.RESUMES_DIR / f"resume_{safe_name}.tex"

    try:
        logger.info("Tailoring resume for: %s @ %s", job.title, job.company)
        tailored = _tailor_with_ai(master, job)

        # Fill LaTeX template
        latex_source = _fill_template(tailored)
        tex_path.write_text(latex_source, encoding="utf-8")
        logger.info("LaTeX source saved: %s", tex_path)

        # Compile to PDF
        pdf_ok = _compile_latex_to_pdf(latex_source, pdf_path)
        if not pdf_ok:
            logger.warning("LaTeX compilation failed — generating DOCX only")
            pdf_path = docx_path  # point pdf_path to docx as fallback

        # Always generate DOCX too
        _render_docx_fallback(tailored, job, docx_path)

        ats_score = tailored.get("ats_score_estimate", "N/A")
        keywords = ", ".join(tailored.get("keywords_used", [])[:8])

        db_job = session.get(Job, job.job_id)
        db_job.tailored_resume_pdf = str(pdf_path)
        db_job.tailored_resume_docx = str(docx_path)
        session.add(ApplicationLog(
            job_id=job.job_id,
            event="tailored",
            detail=f"ATS score estimate: {ats_score}/100. Keywords: {keywords}"
        ))
        session.commit()

    except Exception as e:
        logger.error("Resume tailoring failed for %s: %s", job.job_id, e)
        session.add(ApplicationLog(job_id=job.job_id, event="error", detail=str(e)))
        session.commit()
        raise
    finally:
        session.close()

    return str(pdf_path), str(docx_path)
