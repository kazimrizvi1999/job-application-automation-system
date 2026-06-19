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
from modules.ai_client import generate, generate_with_system, generate_gemini
from database.db import get_session
from database.models import Job, ApplicationLog

logger = logging.getLogger(__name__)

TEMPLATE_PATH = Path(__file__).parent.parent / "resume_template.tex"

# Real, factual bullets — AI must rewrite ONLY these, never fabricate new ones
BASE_BULLETS = {
    "exp_swagkicks": [
        "Implemented pixel-perfect Figma designs using ReactJS with functional components and hooks, reducing design-to-code turnaround time significantly.",
        "Integrated eBay APIs with asynchronous functions to enable multi-platform product listing, streamlining seller workflows across marketplaces.",
        "Optimized performance via dynamic rendering and lazy loading; managed global state using React Context and Tailwind CSS across complex component trees.",
    ],
    "exp_shispare": [
        "Designed and developed a CRM system for financial management using Angular and TypeScript, improving client data visibility for financial advisors.",
        "Leveraged RxJS for reactive state management and Angular Reactive Forms for complex validation logic, reducing UI lag on data-heavy views.",
        "Built reusable Angular components and services, reducing development time and promoting a modular, maintainable codebase.",
    ],
    "exp_benchmatrix": [
        "Developed RESTful backend services using Java Spring Boot with Spring Data JPA and Spring Web MVC, supporting core CRUD operations and client-server communication.",
        "Gained hands-on experience with microservice architecture patterns and backend deployment workflows in a production internship environment.",
    ],
    "exp_catalyst": [
        "Revamped an insurance CRM frontend using Angular and Angular Material with custom theming, modular architecture, and Reactive Forms for dynamic state management.",
        "Improved UX consistency with dialog components and tooltips, reducing agent error rates and modernizing the interface.",
    ],
    "exp_ncbc": [
        "Built a multi-camera traffic monitoring system using computer vision models for real-time vehicle and license plate detection; streamed data to MongoDB for downstream analysis.",
        "Cleaned and extracted features from thousands of images using Pandas and NumPy; solution designed for deployment at Aga Khan Hospital, Pakistan.",
    ],
    "project_job_pipeline": [
        "Built an end-to-end system that scrapes job listings, scores OPT eligibility, and generates tailored resumes and cover letters using LLM APIs (Groq, Gemini, Claude) at zero daily cost.",
        "Designed a keyword extraction and ATS scoring engine that mirrors exact JD language into resumes via agentic workflows across multiple LLM providers.",
        "Implemented automated deployment and scheduling workflows using Git and Heroku, applying CI/CD principles to maintain a continuously updated, production-grade pipeline.",
    ],
    "project_alkausar": [
        "Led full-stack development of a platform serving 1,600+ users across four role types with role-based access control, RESTful APIs, and MongoDB data storage.",
        "Built reusable React components and Node.js API layer, reducing manual data handling errors and accelerating feature development.",
    ],
    "project_insurance": [
        "Built a multi-role CRM (Admin, Agent, Overwrite Agent, Split Agent) with dynamic policy management, automated commission payouts, and shared commission logic between agents.",
    ],
    "project_ripply": [
        "Integrated Twilio SMS API with Python Flask and multi-threading to handle thousands of daily bulk messages; deployed as a scalable microservice on Heroku.",
    ],
}


def _load_master_resume(user_id: str = "") -> dict:
    """Load resume for user. Non-admin users load from DB; admin falls back to local file."""
    if user_id:
        from database.db import get_session
        from database.models import UserSettings
        session = get_session()
        row = session.get(UserSettings, user_id)
        session.close()
        if row and row.resume_master:
            try:
                return json.loads(row.resume_master)
            except Exception:
                pass
        raise ValueError(
            f"No resume found for user {user_id}. "
            "Please upload your resume in Settings before running the pipeline."
        )
    with open(config.RESUME_MASTER_PATH) as f:
        return json.load(f)


# ── Prompts ───────────────────────────────────────────────────────────────────

RESUME_TAILOR_SYSTEM_PROMPT = """
You are a resume tailoring assistant. You have one absolute constraint: you never fabricate.

NON-NEGOTIABLE RULES — violating any rule disqualifies the output:

RULE 1 — TECHNOLOGIES ONLY FROM ORIGINAL BULLET:
Each bullet may only reference tools, frameworks, languages, and libraries that are
explicitly named in the original bullet for that specific role.
Do NOT add any technology not already present in the original bullet — even if the JD asks for it.
Example: original says "Flask" → you may not change it to "FastAPI". That is fabrication.

RULE 2 — NO FABRICATION:
Every tailored bullet must be directly traceable to its source in base_bullets.
If a JD keyword has no honest, equivalent connection to what the original bullet describes, leave the bullet unchanged.
A shorter honest resume beats a longer fabricated one.

RULE 3 — NO APPENDING:
Never add "for [company]", "for [role]", "using [job title] technologies", or any phrase that
tacks company/role context onto the end of a bullet. This is fabrication.

RULE 4 — REFRAME HONESTLY:
You may rephrase using JD vocabulary ONLY where meaning is genuinely equivalent.
ALLOWED: original says "third-party APIs" and JD says "external integrations" → swap OK.
FORBIDDEN: original says "Twilio SMS" → you may not describe it as a "data pipeline".

RULE 5 — BULLET COUNT:
Output EXACTLY the same number of bullets as in base_bullets for each key — no more, no fewer.
Never add new bullets. Never omit bullets.

RULE 6 — SUMMARY:
Exactly 3 sentences. Third sentence must be: "Eligible for OPT — immediately available, no sponsorship cost."
Never mention the hiring company name anywhere in the summary.

RULE 7 — OUTPUT FORMAT:
Return complete, valid JSON only. No markdown fences. No truncation. No ellipsis.
Every field in the schema must be present and populated.
"""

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

RESUME_TAILOR_USER_PROMPT = """
Tailor the resume bullets below for the target job. Follow all system rules exactly.

## ROLE-SPECIFIC INSTRUCTIONS:
{role_instructions}

## JD ANALYSIS:
{jd_analysis}

## BASE BULLETS (your ONLY source — rewrite these, never invent):
{base_bullets}

## ALLOWED TITLE MAPPINGS:
- "Frontend Engineer" → "Software Engineer" (if role touched APIs or full-stack)
- "Backend Developer" → "Software Engineer" (always safe)
- "Python Developer Intern" → "ML Engineer Intern" (ONLY for ML/AI/Data roles)
- Keep original if no mapping fits.

## SKILLS INSTRUCTIONS:
- Add every required/preferred skill the candidate ACTUALLY has, using exact JD phrasing.
- Move JD-matched skills to TOP of each category.
- Do NOT add skills the candidate doesn't have.

## PAGE LIMIT:
- Max 3 bullets per experience entry. Max 2 bullets per project.
- Every bullet must be 1–2 printed lines at 11pt. Never wrap to 3 lines.

Return ONLY this JSON (no markdown, no code fences, no explanation):
{{
  "summary": "Sentence 1. Sentence 2. Eligible for OPT — immediately available, no sponsorship cost.",
  "exp_titles": {{
    "swagkicks": "Frontend Engineer",
    "shispare": "Frontend Engineer",
    "benchmatrix": "Backend Developer",
    "catalyst": "Frontend Engineer",
    "ncbc": "Python Developer Intern"
  }},
  "skills_languages": "Python, JavaScript, TypeScript, Java, SQL, HTML/CSS, C#",
  "skills_frameworks": "React, Angular, Next.js, Node.js, Spring Boot, Flask, FastAPI, Express.js",
  "skills_ml": "LangChain, LLM APIs (Groq, Gemini, Claude, OpenAI), RAG Pipelines, TensorFlow, PyTorch, scikit-learn, Prompt Engineering, Generative AI",
  "skills_databases": "MongoDB, SQL Server, PostgreSQL",
  "skills_devops": "Docker, Git, CI/CD, Heroku, Netlify, AWS (familiar)",
  "skills_concepts": "RESTful APIs, Microservices, Agentic AI Systems, Role-Based Access Control, CI/CD, Kubernetes (familiar), Agile/SCRUM, System Design",
  "skills_tools": "Postman, VS Code, Jupyter Notebook",
  "exp_swagkicks": ["rewrite of bullet 1", "rewrite of bullet 2", "rewrite of bullet 3"],
  "exp_shispare": ["rewrite of bullet 1", "rewrite of bullet 2", "rewrite of bullet 3"],
  "exp_benchmatrix": ["rewrite of bullet 1", "rewrite of bullet 2"],
  "exp_catalyst": ["rewrite of bullet 1", "rewrite of bullet 2"],
  "exp_ncbc": ["rewrite of bullet 1", "rewrite of bullet 2"],
  "project_job_pipeline": ["rewrite of bullet 1", "rewrite of bullet 2", "rewrite of bullet 3"],
  "project_alkausar": ["rewrite of bullet 1", "rewrite of bullet 2"],
  "project_insurance": ["rewrite of bullet 1"],
  "project_ripply": ["rewrite of bullet 1"],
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


ML_AI_ROLE_KEYWORDS = {
    "machine learning", "ml engineer", "ai engineer", "deep learning",
    "llm", "large language model", "generative ai", "gen ai", "nlp",
    "computer vision", "data scientist", "ml ops", "mlops",
    "model training", "model deployment", "neural network",
}

ML_AI_ROLE_INSTRUCTIONS = """
This is an ML/AI Engineer role. Apply ALL of the following additional rules:

### Experience Order
- In the JSON output, treat exp_ncbc as the PRIMARY experience entry — it must appear first
  in narrative importance. (Section order in the template is controlled separately.)

### Summary
- Sentence 1 MUST include both "Generative AI" and "LLM" somewhere naturally.
- Frame the candidate as an AI/ML builder, not a generalist web developer.

### Job Pipeline Project (project_job_pipeline)
- Bullet 1: emphasize LLM integration and prompt engineering (already factual — just surface these terms).
- Bullet 2: emphasize API orchestration across multiple LLM providers.
- Bullet 3: use the phrase "agentic workflow" or "agentic pipeline" if it fits naturally.
- Bullet 4: keep as-is (public documentation/audience growth).
- You MAY reframe any bullet to surface "model deployment" language if the original bullet
  references deployment (e.g. Heroku, API endpoints) — only if honest.

### Skills
- Add "PyTorch" to skills_ml ONLY if the JD mentions it as required or preferred.
  (Candidate has exposure; do not add if JD does not ask for it.)
- Add "Vector Databases" or "Embeddings" to skills_ml or skills_databases if the JD
  references vector search, semantic search, embeddings, Pinecone, Chroma, Weaviate, or FAISS.
  (Candidate used LangChain RAG which involves embeddings — this is factual.)
- Add "Generative AI" to skills_ml regardless of JD — it belongs there for this role type.
"""

GENERIC_ROLE_INSTRUCTIONS = """
This is a general software engineering role. Apply standard tailoring rules only.
No special section reordering. Do not force ML/AI framing where it does not fit naturally.
"""


BACKEND_ROLE_KEYWORDS = {
    "backend engineer", "backend developer", "server-side", "api engineer",
    "platform engineer", "infrastructure engineer",
}


def _detect_role_type(jd_analysis: dict, job_title: str) -> str:
    title = job_title.lower()
    jd_title = jd_analysis.get("job_title", "").lower()
    keywords = jd_analysis.get("top_keywords", []) + jd_analysis.get("domain_keywords", [])
    keyword_text = " ".join(str(k).lower() for k in keywords)
    combined = f"{title} {jd_title} {keyword_text}"
    if any(kw in combined for kw in ML_AI_ROLE_KEYWORDS):
        return "ml_ai"
    if any(kw in combined for kw in BACKEND_ROLE_KEYWORDS):
        return "backend"
    return "default"


def _analyze_jd(job: Job, user_keys: dict | None = None) -> dict:
    """Step 1: Extract keywords and structure from the JD."""
    prompt = JD_ANALYSIS_PROMPT.format(job_description=job.description[:2500])
    raw = generate(prompt, max_tokens=800, user_keys=user_keys)
    raw = re.sub(r"^```json\s*|^```\s*|```$", "", raw, flags=re.MULTILINE).strip()
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)
    try:
        return json.loads(raw)
    except Exception:
        logger.warning("JD analysis JSON parse failed — using raw text")
        return {"raw": raw}


def _build_bullets_from_resume(resume: dict) -> dict:
    """Build a BASE_BULLETS-compatible dict from a parsed resume_master dict."""
    bullets = {}
    for exp in resume.get("experience", []):
        company = re.sub(r"[^\w]", "_", exp.get("company", "unknown"))[:20].lower()
        title   = re.sub(r"[^\w]", "_", exp.get("title", "role"))[:20].lower()
        key     = f"exp_{company}_{title}"
        bullets[key] = exp.get("bullets", [])
    for proj in resume.get("projects", []):
        name = re.sub(r"[^\w]", "_", proj.get("name", "project"))[:20].lower()
        bullets[f"proj_{name}"] = proj.get("bullets", [])
    return bullets


def _tailor_with_ai(resume: dict, job: Job, user_keys: dict | None = None) -> dict:
    # Step 1: Analyze JD
    jd_analysis = _analyze_jd(job, user_keys=user_keys)
    logger.info("JD Analysis complete: %s", jd_analysis.get("job_title", job.title))

    # Build bullets from the user's own resume if available, else use hardcoded admin bullets
    has_user_resume = bool(resume.get("experience") or resume.get("projects"))
    active_bullets = _build_bullets_from_resume(resume) if has_user_resume else BASE_BULLETS
    logger.info("Using %s bullets (%d sections)",
                "user resume" if has_user_resume else "admin default", len(active_bullets))

    # Step 2: Detect role type and select instructions
    role_type = _detect_role_type(jd_analysis, job.title)
    role_instructions = ML_AI_ROLE_INSTRUCTIONS if role_type == "ml_ai" else GENERIC_ROLE_INSTRUCTIONS
    logger.info("Role type detected: %s", role_type)

    # Step 3: Tailor resume using JD analysis + grounded base bullets
    user_prompt = RESUME_TAILOR_USER_PROMPT.format(
        jd_analysis=json.dumps(jd_analysis, indent=2),
        base_bullets=json.dumps(active_bullets, indent=2),
        role_instructions=role_instructions,
    )
    raw = generate_with_system(RESUME_TAILOR_SYSTEM_PROMPT, user_prompt, max_tokens=3500, user_keys=user_keys)
    # Strip markdown fences
    raw = re.sub(r"^```json\s*|^```\s*|```$", "", raw, flags=re.MULTILINE).strip()
    # Extract just the JSON object if there's extra text around it
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)
    # Fix invalid escape sequences that AIs sometimes produce (e.g. \e, \s, \r inside strings)
    raw = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', raw)
    try:
        return json.loads(raw), role_type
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


def _exp_entry(title: str, dates: str, company: str, location: str, bullets_latex: str) -> str:
    return (
        f"    \\resumeSubheading\n"
        f"      {{{title}}}{{{dates}}}\n"
        f"      {{{company}}}{{{location}}}\n"
        f"      \\resumeItemListStart\n"
        f"        {bullets_latex}\n"
        f"      \\resumeItemListEnd\n"
    )


_EXP_META = {
    "swagkicks":   ("Frontend Engineer",       "Dec 2023 -- Mar 2024", "SwagKicks Technologies",                         "Karachi, Pakistan"),
    "shispare":    ("Frontend Engineer",       "Oct 2023 -- Dec 2023", "Shispare",                                       "Karachi, Pakistan"),
    "benchmatrix": ("Backend Developer",       "Sep 2022 -- Nov 2022", "BenchMatrix",                                    "Karachi, Pakistan"),
    "catalyst":    ("Frontend Engineer",       "Apr 2022 -- Jul 2022", "Catalyst IT Solutions",                          "Karachi, Pakistan"),
    "ncbc":        ("Python Developer Intern", "Jan 2021 -- Mar 2021", "National Center for Big Data and Cloud Computing","Karachi, Pakistan"),
}

_ROLE_ORDER = {
    "ml_ai":    ["ncbc", "swagkicks", "shispare", "benchmatrix", "catalyst"],
    "backend":  ["benchmatrix", "swagkicks", "shispare", "catalyst", "ncbc"],
    "default":  ["swagkicks", "shispare", "benchmatrix", "catalyst", "ncbc"],
}


def _build_experience_section(tailored: dict, role_type: str) -> str:
    titles_override = tailored.get("exp_titles", {})
    order = _ROLE_ORDER.get(role_type, _ROLE_ORDER["default"])
    lines = ["  \\resumeSubHeadingListStart\n"]
    for key in order:
        default_title, dates, company, location = _EXP_META[key]
        title = titles_override.get(key, default_title)
        bullets_latex = _bullets_to_latex(tailored.get(f"exp_{key}", []))
        lines.append(_exp_entry(title, dates, company, location, bullets_latex))
    lines.append("  \\resumeSubHeadingListEnd")
    return "\n".join(lines)


def _fill_template(tailored: dict, role_type: str = "default") -> str:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")

    replacements = {
        "<<SUMMARY>>":             _escape_latex(tailored.get("summary", "")),
        "<<SKILLS_LANGUAGES>>":    _escape_latex(tailored.get("skills_languages", "")),
        "<<SKILLS_FRAMEWORKS>>":   _escape_latex(tailored.get("skills_frameworks", "")),
        "<<SKILLS_ML>>":           _escape_latex(tailored.get("skills_ml", "")),
        "<<SKILLS_DEVOPS>>":       _escape_latex(tailored.get("skills_devops", "Docker, Git, CI/CD, Heroku, Netlify, AWS (familiar)")),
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

    # Always rebuild experience section to apply title mapping and role-based ordering
    exp_section = _build_experience_section(tailored, role_type)
    template = re.sub(
        r"(\\section\{Experience\}\n).*?(?=\\section\{)",
        r"\1" + exp_section.replace("\\", "\\\\") + "\n\n",
        template,
        flags=re.DOTALL,
    )

    return template


# ── PDF compilation ───────────────────────────────────────────────────────────

def _compile_via_api(latex_source: str, output_path: Path) -> bool:
    """Compile LaTeX to PDF via YtoTech API, with LaTeX.Online as fallback."""
    import requests as _req

    # Strip \input{glyphtounicode} — not available on remote servers
    clean = latex_source.replace(r"\input{glyphtounicode}", "")

    # 1. Try YtoTech (supports full texlive)
    try:
        resp = _req.post(
            "https://latex.ytotech.com/builds/sync",
            json={"compiler": "pdflatex", "resources": [{"main": True, "content": clean}]},
            timeout=60,
        )
        if resp.status_code == 201 and resp.content[:4] == b"%PDF":
            output_path.write_bytes(resp.content)
            logger.info("PDF compiled via YtoTech: %s", output_path)
            return True
        logger.warning("YtoTech returned %s: %s", resp.status_code, resp.text[:300])
    except Exception as e:
        logger.warning("YtoTech API failed: %s", e)

    # 2. Fallback: LaTeX.Online
    try:
        resp = _req.post(
            "https://latexonline.cc/compile",
            files={"file": ("resume.tex", clean.encode("utf-8"), "text/plain")},
            timeout=60,
        )
        if resp.status_code == 200 and resp.content[:4] == b"%PDF":
            output_path.write_bytes(resp.content)
            logger.info("PDF compiled via LaTeX.Online: %s", output_path)
            return True
        logger.warning("LaTeX.Online returned %s: %s", resp.status_code, resp.text[:200])
    except Exception as e:
        logger.warning("LaTeX.Online API failed: %s", e)

    return False


def _compile_via_local(latex_source: str, output_path: Path) -> bool:
    """Compile LaTeX to PDF using local pdflatex (MiKTeX on Windows)."""
    import shutil, subprocess, tempfile
    pdflatex = shutil.which("pdflatex")
    if not pdflatex:
        win_path = r"C:\Users\kazim\AppData\Local\Programs\MiKTeX\miktex\bin\x64\pdflatex.exe"
        pdflatex = win_path if Path(win_path).exists() else None
    if not pdflatex:
        return False

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        tex_file = tmp / "resume.tex"
        tex_file.write_text(latex_source, encoding="utf-8")
        try:
            for _ in range(2):
                subprocess.run(
                    [pdflatex, "-interaction=nonstopmode", "--enable-installer", str(tex_file)],
                    cwd=tmpdir, capture_output=True, text=True, timeout=180,
                )
            pdf_out = tmp / "resume.pdf"
            if pdf_out.exists() and pdf_out.stat().st_size > 1000:
                shutil.copy(pdf_out, output_path)
                logger.info("PDF compiled via local pdflatex: %s", output_path)
                return True
        except Exception as e:
            logger.error("Local pdflatex error: %s", e)
    return False


def _compile_latex_to_pdf(latex_source: str, output_path: Path) -> bool:
    """Try local pdflatex first, fall back to LaTeX.Online API."""
    if _compile_via_local(latex_source, output_path):
        return True
    return _compile_via_api(latex_source, output_path)


# ── DOCX fallback ─────────────────────────────────────────────────────────────

def _render_docx_fallback(tailored: dict, job: Job, output_path: Path):
    doc = Document()
    for section in doc.sections:
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)

    master_data = _load_master_resume()  # admin only — this path is never called for non-admin
    c       = master_data.get("contact", {})
    c_name  = c.get("name", "")
    c_phone = c.get("phone", "")
    c_email = c.get("email", "")
    c_li    = c.get("linkedin", "")
    c_gh    = c.get("github", "")
    edu_list = master_data.get("education", [])

    # Header
    h = doc.add_paragraph()
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = h.add_run(c_name.upper())
    run.bold = True
    run.font.size = Pt(16)

    contact_line = " | ".join(filter(None, [c_phone, c_email, c_li, c_gh]))
    contact = doc.add_paragraph(contact_line)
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
    for edu in edu_list:
        p = doc.add_paragraph()
        p.add_run(edu.get("institution", "")).bold = True
        p.add_run(f" — {edu.get('degree', '')}, {edu.get('dates', '')}")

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


# ── ATS scoring (independent — uses Gemini so it can't be biased by Groq output) ────

def ats_score_independent(tailored_latex: str, job_description: str) -> dict:
    """Score tailored resume vs JD using Gemini. Returns score, matched, missing keywords."""
    # Strip LaTeX markup for plain text comparison
    plain = re.sub(r'\\[a-zA-Z]+\{([^}]*)\}', r'\1', tailored_latex)
    plain = re.sub(r'\\[a-zA-Z]+\s*', ' ', plain)
    plain = re.sub(r'[{}]', ' ', plain)
    plain = plain[:4000]

    prompt = ATS_SCORE_PROMPT.format(
        job_description=job_description[:2000],
        resume_plain_text=plain,
    )
    try:
        raw = generate_gemini(prompt, max_tokens=700)
        raw = re.sub(r"^```json\s*|^```\s*|```$", "", raw, flags=re.MULTILINE).strip()
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if match:
            data = json.loads(match.group(0))
            return {
                "score": int(data.get("ats_score", 0)),
                "matched_keywords": data.get("matched_keywords", []),
                "missing_keywords": data.get("missing_keywords", []),
            }
    except Exception as e:
        logger.warning("ATS independent scoring failed: %s", e)
    return {"score": 0, "matched_keywords": [], "missing_keywords": []}


# ── Manual tailoring (no DB writes) ──────────────────────────────────────────

def tailor_for_jd(jd_text: str, job_title: str = "Software Engineer", safe_name: str = "manual") -> dict:
    """
    Tailor the resume for a raw JD string without touching the database.
    Returns: {"pdf_path": str, "docx_path": str, "tex_path": str, "ats": dict}
    """
    class _FakeJob:
        title = job_title
        description = jd_text
        company = "Manual"
        job_id = safe_name

    fake = _FakeJob()
    master = _load_master_resume()
    tailored, role_type = _tailor_with_ai(master, fake)

    latex_source = _fill_template(tailored, role_type=role_type)

    pdf_path  = config.RESUMES_DIR / f"resume_{safe_name}.pdf"
    docx_path = config.RESUMES_DIR / f"resume_{safe_name}.docx"
    tex_path  = config.RESUMES_DIR / f"resume_{safe_name}.tex"

    tex_path.write_text(latex_source, encoding="utf-8")
    pdf_ok = _compile_latex_to_pdf(latex_source, pdf_path)
    if not pdf_ok:
        pdf_path = docx_path

    _render_docx_fallback(tailored, fake, docx_path)

    ats = ats_score_independent(latex_source, jd_text)

    return {
        "pdf_path":  str(pdf_path),
        "docx_path": str(docx_path),
        "tex_path":  str(tex_path),
        "ats":       ats,
    }


# ── New 6-step tailoring pipeline (non-admin) ─────────────────────────────────

_JD_ANALYSIS_PROMPT = """You are an expert ATS keyword extraction specialist.
Analyze the job description below and extract the following in JSON format only.
No preamble, no explanation, no markdown. Raw JSON only.

{{
  "job_title": "exact title as written in the JD",
  "company_name": "company name from JD",
  "seniority_level": "intern/junior/mid/senior",
  "required_years_experience": 0,
  "top_keywords": [],
  "required_skills": [],
  "preferred_skills": [],
  "action_verbs": [],
  "domain_keywords": [],
  "role_category": "full-stack/frontend/backend/ML-engineer/data-science/devops/other"
}}

Job Description:
{job_description}"""

_RESUME_TAILOR_PROMPT = """=== CRITICAL RULES — READ AND APPLY BEFORE ANYTHING ELSE ===

RULE 1 — NO APPENDING KEYWORDS TO BULLETS:
Never add phrases like "for [company name]", "for [job title]", "using [role] technologies"
to the end of any bullet. Weave keywords naturally mid-sentence only.

RULE 2 — NO FABRICATION:
The candidate's base resume JSON is ground truth. Every fact, technology, company name,
and project is real. You are an editor, not a writer. Never add a skill or tool that
wasn't already in that bullet. A bullet with no JD keyword match is better than a fabricated one.

RULE 3 — SUMMARY FORMAT (exact structure):
Sentence 1: "[Job Title] with {{years_experience}}+ years of experience in [2-3 honest skills from summary_seed]."
Sentence 2: "Hands-on expertise in [what the candidate actually builds]."
Never mention the hiring company name. Never repeat the job title twice in one sentence. Do NOT include any visa status or work authorization statement.

RULE 4 — JOB TITLE MAPPING:
For each experience entry, you may ONLY substitute its title with a value from that
entry's own "honest_title_alts" array. If empty, keep original title unchanged.

RULE 5 — EXPERIENCE ORDER:
If role_category is "ML-engineer" or "data-science": move entries with ml_relevant=true
to the top, preserving their relative order. Otherwise keep original order.
For projects: any project with always_first=true stays in position 1.

RULE 6 — PAGE / LENGTH LIMIT:
Max {{max_bullets_experience}} bullets per experience entry.
Max {{max_bullets_project}} bullets per project entry.
Never output more bullets than the candidate's original entry contained.

RULE 7 — KEYWORD INTEGRATION:
Mirror exact keyword phrases from JD analysis into bullets only where the underlying
fact is honestly equivalent. Prioritize required_skills over preferred_skills.

RULE 8 — SKILLS SECTION:
Reorder items within existing categories so JD-matched skills appear first.
Do not add any skill not already in the candidate's base skills object.
Do not create new categories.

RULE 9 — OUTPUT FORMAT:
Return ONLY a JSON object matching the exact same schema as the input base_resume_json.
No explanation, no markdown, no preamble — raw JSON only.
Do not omit any top-level key. Do not truncate arrays beyond bullet limits.

=== END CRITICAL RULES ===

JD Analysis:
{jd_analysis}

Candidate Base Resume (JSON — ground truth):
{base_resume_json}

OUTPUT: Tailored resume as JSON, same schema as input, nothing else."""

_ATS_SCORE_PROMPT = """You are an ATS scoring engine. Compare the tailored resume against the
job description and score it. Return JSON only. No explanation. No markdown.

{{
  "ats_score": 0,
  "matched_keywords": [],
  "missing_keywords": [],
  "title_match": false,
  "appended_keyword_violations": [],
  "improvements": []
}}

Job Description:
{job_description}

Tailored Resume (JSON):
{tailored_resume_json}"""

_RETRY_REMINDER = """
REMINDER: Your previous output violated one or more critical rules
(appended keywords, missing bullets, exceeded bullet limits, or schema mismatch).
Re-generate the full JSON resume. Follow every numbered rule exactly.
Output must match the input schema exactly with no keys added or removed."""


def _analyze_jd_v2(job: Job, user_keys: dict | None = None) -> dict:
    prompt = _JD_ANALYSIS_PROMPT.format(job_description=(job.description or "")[:3000])
    raw = generate_with_system("You are an ATS keyword extraction specialist. Return raw JSON only.", prompt, max_tokens=800, user_keys=user_keys)
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)
    try:
        return json.loads(raw)
    except Exception:
        return {"job_title": job.title, "company_name": job.company, "role_category": "other",
                "required_skills": [], "preferred_skills": [], "top_keywords": [],
                "action_verbs": [], "domain_keywords": [], "seniority_level": "junior",
                "required_years_experience": 0}


def _validate_tailored(tailored: dict, base: dict) -> dict:
    import re as _re
    flat = json.dumps(tailored)
    violations = _re.findall(
        r'(for|using|in)\s+[A-Z][a-zA-Z\s]{2,30}(technologies|roles|applications|projects)[.,"]',
        flat
    )
    max_exp  = base.get("max_bullets_experience", 3)
    max_proj = base.get("max_bullets_project", 3)
    over_limit = (
        any(len(e.get("bullets", [])) > max_exp  for e in tailored.get("experience", [])) or
        any(len(p.get("bullets", [])) > max_proj for p in tailored.get("projects", []))
    )
    schema_ok = set(tailored.keys()) == set(base.keys())
    base_bullets = (sum(len(e.get("bullets",[])) for e in base.get("experience",[])) +
                    sum(len(p.get("bullets",[])) for p in base.get("projects",[])))
    out_bullets  = (sum(len(e.get("bullets",[])) for e in tailored.get("experience",[])) +
                    sum(len(p.get("bullets",[])) for p in tailored.get("projects",[])))
    return {
        "valid": len(violations) == 0 and not over_limit and schema_ok and out_bullets >= base_bullets * 0.85,
        "appending_violations": len(violations),
        "bullets_over_limit":   over_limit,
        "schema_keys_match":    schema_ok,
        "base_bullets":         base_bullets,
        "out_bullets":          out_bullets,
    }


def _render_jinja_latex(tailored_json: dict, master: dict | None = None) -> str:
    """Render Jake Gutierrez LaTeX from tailored JSON using Jinja2 template."""
    from jinja2 import Environment, FileSystemLoader
    template_path = Path(__file__).parent.parent / "resume_template.tex.jinja"
    # Use custom delimiters — {{ }} and {# #} conflict with LaTeX syntax
    env = Environment(
        loader=FileSystemLoader(str(template_path.parent)),
        autoescape=False,
        variable_start_string="<<",
        variable_end_string=">>",
        block_start_string="<%",
        block_end_string="%>",
        comment_start_string="<#",
        comment_end_string="#>",
    )
    env.filters["e"] = _escape_latex

    fb = master or {}  # fallback to master for any sections AI omitted
    ctx = {
        "name":        tailored_json.get("name") or fb.get("name", ""),
        "contact":     tailored_json.get("contact") or fb.get("contact", {}),
        "summary":     (tailored_json.get("summary") or
                        tailored_json.get("summary_seed") or
                        fb.get("summary_seed", "")),
        "education":   tailored_json.get("education") or fb.get("education", []),
        "experience":  tailored_json.get("experience") or fb.get("experience", []),
        "projects":    tailored_json.get("projects") or fb.get("projects", []),
        "skills":      tailored_json.get("skills") or fb.get("skills", {}),
        "achievements":tailored_json.get("achievements") or fb.get("achievements", []),
        "font_size":   tailored_json.get("font_size") or fb.get("font_size", 11),
        "target_pages":tailored_json.get("target_pages") or fb.get("target_pages", 1),
    }
    template = env.get_template(template_path.name)
    return template.render(**ctx)


def _tailor_pipeline(master: dict, job: Job, user_keys: dict | None = None, max_retries: int = 2) -> dict:
    """Full 6-step tailoring pipeline for non-admin users."""

    # Step 1 — JD analysis
    jd_analysis = _analyze_jd_v2(job, user_keys=user_keys)
    logger.info("JD analysis: %s | category: %s", jd_analysis.get("job_title"), jd_analysis.get("role_category"))

    # Step 2 — Tailor
    prompt = _RESUME_TAILOR_PROMPT.format(
        jd_analysis=json.dumps(jd_analysis),
        base_resume_json=json.dumps(master)[:8000],
        years_experience=master.get("years_experience", 1),
        max_bullets_experience=master.get("max_bullets_experience", 3),
        max_bullets_project=master.get("max_bullets_project", 3),
        target_pages=master.get("target_pages", 1),
        font_size=master.get("font_size", 11),
    )
    raw = generate_with_system("You are a professional resume editor. Return raw JSON only.", prompt, max_tokens=6000, user_keys=user_keys)
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    match = re.search(r'\{.*\}', raw, re.DOTALL)
    if match:
        raw = match.group(0)
    raw = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', raw)
    tailored = json.loads(raw)

    # Step 4 — Validate + retry
    validation = _validate_tailored(tailored, master)
    attempt = 0
    while not validation["valid"] and attempt < max_retries:
        logger.warning("Validation failed (attempt %d): %s", attempt + 1, validation)
        retry_prompt = prompt + "\n\n" + _RETRY_REMINDER
        raw = generate_with_system("You are a professional resume editor. Return raw JSON only.", retry_prompt, max_tokens=6000, user_keys=user_keys)
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        match = re.search(r'\{.*\}', raw, re.DOTALL)
        if match:
            raw = match.group(0)
        raw = re.sub(r'\\(?!["\\/bfnrtu])', r'\\\\', raw)
        tailored = json.loads(raw)
        validation = _validate_tailored(tailored, master)
        attempt += 1

    logger.info("Validation: %s", validation)

    # Step 3 — ATS score (cheap model, runs after validation)
    try:
        ats_raw = generate_with_system(
            "You are an ATS scoring engine. Return raw JSON only.",
            _ATS_SCORE_PROMPT.format(
                job_description=(job.description or "")[:2000],
                tailored_resume_json=json.dumps(tailored)[:3000],
            ),
            max_tokens=500,
            user_keys=user_keys,
        )
        ats_raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", ats_raw.strip())
        ats_match = re.search(r'\{.*\}', ats_raw, re.DOTALL)
        ats_result = json.loads(ats_match.group(0)) if ats_match else {}
    except Exception as ats_err:
        logger.warning("ATS scoring failed: %s", ats_err)
        ats_result = {}

    tailored["_ats_result"]  = ats_result
    tailored["_jd_analysis"] = jd_analysis
    tailored["_validation"]  = validation
    return tailored


def _tailor_generic_docx(master: dict, job: Job, output_path: Path,
                         tailored: dict | None = None, user_keys: dict | None = None) -> None:
    """Render a DOCX from already-tailored data (or master as fallback)."""
    if tailored is None:
        tailored = master

    # Render DOCX
    doc = Document()
    for section in doc.sections:
        section.left_margin  = Inches(0.75)
        section.right_margin = Inches(0.75)
        section.top_margin   = Inches(0.6)
        section.bottom_margin = Inches(0.6)

    c = master.get("contact", {})

    def _heading(text):
        p = doc.add_paragraph()
        r = p.add_run(text.upper())
        r.bold = True; r.font.size = Pt(11)
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after  = Pt(2)

    def _bullet(text):
        p = doc.add_paragraph(style="List Bullet")
        p.add_run(text).font.size = Pt(10)

    # Header — support both old (contact.name) and new (top-level name) schema
    name = master.get("name") or c.get("name", "")
    h = doc.add_paragraph()
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = h.add_run(name.upper())
    run.bold = True; run.font.size = Pt(16)
    contact_line = " | ".join(filter(None, [c.get("phone",""), c.get("email",""), c.get("linkedin",""), c.get("github","")]))
    cp = doc.add_paragraph(contact_line)
    cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cp.runs[0].font.size = Pt(9)

    _heading("Summary")
    # new schema: tailored has "summary" built by pipeline; old fallback uses summary_seed
    summary = tailored.get("summary") or master.get("summary_seed") or master.get("summary", "")
    doc.add_paragraph(summary)

    _heading("Education")
    for edu in master.get("education", []):
        p = doc.add_paragraph()
        # support both old "institution" and new "school"
        school = edu.get("school") or edu.get("institution", "")
        p.add_run(school).bold = True
        p.add_run(f" — {edu.get('degree', '')}, {edu.get('dates', '')}")

    _heading("Experience")
    for exp in tailored.get("experience", master.get("experience", [])):
        p = doc.add_paragraph()
        p.add_run(f"{exp.get('title','')} — {exp.get('company','')}").bold = True
        p.add_run(f"  {exp.get('dates','')}")
        for b in exp.get("bullets", []):
            _bullet(b)

    _heading("Projects")
    for proj in tailored.get("projects", master.get("projects", [])):
        p = doc.add_paragraph()
        p.add_run(proj.get("name", "")).bold = True
        tech = proj.get("tech", [])
        if tech:
            p.add_run(f" | {', '.join(tech) if isinstance(tech, list) else tech}")
        for b in proj.get("bullets", []):
            _bullet(b)

    _heading("Technical Skills")
    for label, vals in tailored.get("skills", master.get("skills", {})).items():
        p = doc.add_paragraph()
        p.add_run(f"{label.replace('_',' ').title()}: ").bold = True
        p.add_run(", ".join(vals) if isinstance(vals, list) else str(vals))

    doc.save(str(output_path))
    logger.info("Generic DOCX written: %s", output_path)
    return tailored


# ── Jake Gutierrez LaTeX builder for any user ─────────────────────────────────

_USER_LATEX_PREAMBLE = r"""\documentclass[letterpaper,11pt]{article}
\usepackage{latexsym}
\usepackage[empty]{fullpage}
\usepackage{titlesec}
\usepackage{marvosym}
\usepackage[usenames,dvipsnames]{color}
\usepackage{verbatim}
\usepackage{enumitem}
\usepackage[hidelinks]{hyperref}
\usepackage{fancyhdr}
\usepackage[english]{babel}
\usepackage{tabularx}

\pagestyle{fancy}
\fancyhf{}
\fancyfoot{}
\renewcommand{\headrulewidth}{0pt}
\renewcommand{\footrulewidth}{0pt}

\addtolength{\oddsidemargin}{-0.5in}
\addtolength{\evensidemargin}{-0.5in}
\addtolength{\textwidth}{1in}
\addtolength{\topmargin}{-.5in}
\addtolength{\textheight}{1.0in}

\urlstyle{same}
\raggedbottom
\raggedright
\setlength{\tabcolsep}{0in}

\titleformat{\section}{
  \vspace{-4pt}\scshape\raggedright\large
}{}{0em}{}[\color{black}\titlerule \vspace{-5pt}]

\newcommand{\resumeItem}[1]{
  \item\small{{#1 \vspace{-2pt}}}
}
\newcommand{\resumeSubheading}[4]{
  \vspace{-2pt}\item
    \begin{tabular*}{0.97\textwidth}[t]{l@{\extracolsep{\fill}}r}
      \textbf{#1} & #2 \\
      \textit{\small#3} & \textit{\small #4} \\
    \end{tabular*}\vspace{-7pt}
}
\newcommand{\resumeProjectHeading}[2]{
    \item
    \begin{tabular*}{0.97\textwidth}{l@{\extracolsep{\fill}}r}
      \small#1 & #2 \\
    \end{tabular*}\vspace{-7pt}
}
\newcommand{\resumeSubItem}[1]{\resumeItem{#1}\vspace{-4pt}}
\renewcommand\labelitemii{$\vcenter{\hbox{\tiny$\bullet$}}$}
\newcommand{\resumeSubHeadingListStart}{\begin{itemize}[leftmargin=0.15in, label={}]}
\newcommand{\resumeSubHeadingListEnd}{\end{itemize}}
\newcommand{\resumeItemListStart}{\begin{itemize}}
\newcommand{\resumeItemListEnd}{\end{itemize}\vspace{-5pt}}
"""


def _build_user_latex(tailored: dict, master: dict) -> str:
    """Generate Jake Gutierrez LaTeX source from tailored + master resume dicts."""
    e  = _escape_latex
    bl = _bullets_to_latex

    c = master.get("contact", {})

    # Build contact line parts
    contact_parts = []
    if c.get("phone"):
        contact_parts.append(e(c["phone"]))
    if c.get("email"):
        contact_parts.append(r"\href{mailto:" + c["email"] + r"}{\underline{" + e(c["email"]) + r"}}")
    if c.get("linkedin"):
        url = c["linkedin"] if c["linkedin"].startswith("http") else "https://" + c["linkedin"]
        contact_parts.append(r"\href{" + url + r"}{\underline{" + e(c["linkedin"]) + r"}}")
    if c.get("github"):
        url = c["github"] if c["github"].startswith("http") else "https://" + c["github"]
        contact_parts.append(r"\href{" + url + r"}{\underline{" + e(c["github"]) + r"}}")

    contact_line = " $|$\n    ".join(contact_parts)

    # Education
    edu_lines = []
    for edu in master.get("education", []):
        edu_lines.append(
            f"    \\resumeSubheading\n"
            f"      {{{e(edu.get('institution',''))}}}{{{e(edu.get('location',''))}}}\n"
            f"      {{{e(edu.get('degree',''))}}}{{{e(edu.get('dates',''))}}}"
        )
    edu_block = "\n".join(edu_lines)

    # Experience
    exp_lines = []
    for exp in tailored.get("experience") or master.get("experience", []):
        bullets_tex = bl(exp.get("bullets", []))
        exp_lines.append(
            f"    \\resumeSubheading\n"
            f"      {{{e(exp.get('title',''))}}}{{{e(exp.get('dates',''))}}}\n"
            f"      {{{e(exp.get('company',''))}}}{{{e(exp.get('location',''))}}}\n"
            f"      \\resumeItemListStart\n"
            f"        {bullets_tex}\n"
            f"      \\resumeItemListEnd"
        )
    exp_block = "\n\n".join(exp_lines)

    # Projects
    proj_lines = []
    for proj in tailored.get("projects") or master.get("projects", []):
        tech = proj.get("tech", [])
        tech_str = e(", ".join(tech) if isinstance(tech, list) else str(tech))
        name_str = e(proj.get("name", ""))
        heading = f"\\textbf{{{name_str}}}" + (f" $|$ \\emph{{{tech_str}}}" if tech_str else "")
        bullets_tex = bl(proj.get("bullets", []))
        proj_lines.append(
            f"    \\resumeProjectHeading\n"
            f"      {{{heading}}}{{}}\n"
            f"      \\resumeItemListStart\n"
            f"        {bullets_tex}\n"
            f"      \\resumeItemListEnd"
        )
    proj_block = "\n\n".join(proj_lines)

    # Skills
    skills = tailored.get("skills") or master.get("skills", {})
    skills_lines = []
    for label, vals in skills.items():
        if not vals:
            continue
        vals_str = e(", ".join(vals) if isinstance(vals, list) else str(vals))
        label_str = e(label.replace("_", " ").title())
        skills_lines.append(f"     \\textbf{{{label_str}}}{{: {vals_str}}} \\\\")
    skills_block = "\n".join(skills_lines)

    summary = e(tailored.get("summary") or master.get("summary", ""))

    return (
        _USER_LATEX_PREAMBLE +
        "\n\\begin{document}\n\n"
        "\\begin{center}\n"
        f"    \\textbf{{\\Huge \\scshape {e(c.get('name',''))}}} \\\\ \\vspace{{1pt}}\n"
        f"    \\small {contact_line}\n"
        "\\end{center}\n\n"
        "\\section{Summary}\n"
        f"{summary}\n\n"
        "\\section{Education}\n"
        "  \\resumeSubHeadingListStart\n"
        f"{edu_block}\n"
        "  \\resumeSubHeadingListEnd\n\n"
        "\\section{Experience}\n"
        "  \\resumeSubHeadingListStart\n\n"
        f"{exp_block}\n\n"
        "  \\resumeSubHeadingListEnd\n\n"
        "\\section{Projects}\n"
        "  \\resumeSubHeadingListStart\n\n"
        f"{proj_block}\n\n"
        "  \\resumeSubHeadingListEnd\n\n"
        "\\section{Technical Skills}\n"
        " \\begin{itemize}[leftmargin=0.15in, label={}]\n"
        "    \\small{\\item{\n"
        f"{skills_block}\n"
        "    }}\n"
        " \\end{itemize}\n\n"
        "\\end{document}\n"
    )


# ── PDF renderer (non-admin, no LaTeX) ───────────────────────────────────────

def _render_pdf_reportlab(tailored: dict, master: dict, output_path: Path) -> bool:
    """Render a clean resume PDF from tailored+master data using reportlab."""
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.lib import colors
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, HRFlowable
        from reportlab.lib.enums import TA_CENTER, TA_LEFT

        doc = SimpleDocTemplate(
            str(output_path),
            pagesize=letter,
            leftMargin=0.75 * inch,
            rightMargin=0.75 * inch,
            topMargin=0.6 * inch,
            bottomMargin=0.6 * inch,
        )

        styles = getSampleStyleSheet()
        name_style    = ParagraphStyle("name",    fontSize=16, fontName="Helvetica-Bold", alignment=TA_CENTER, spaceAfter=2)
        contact_style = ParagraphStyle("contact", fontSize=9,  fontName="Helvetica",      alignment=TA_CENTER, spaceAfter=6)
        section_style = ParagraphStyle("section", fontSize=11, fontName="Helvetica-Bold", spaceBefore=10, spaceAfter=3)
        body_style    = ParagraphStyle("body",    fontSize=10, fontName="Helvetica",      spaceAfter=2, leading=13)
        bold_style    = ParagraphStyle("bold",    fontSize=10, fontName="Helvetica-Bold", spaceAfter=1)
        bullet_style  = ParagraphStyle("bullet",  fontSize=10, fontName="Helvetica",      leftIndent=12, spaceAfter=2, leading=13, bulletIndent=4)

        c = master.get("contact", {})
        story = []

        # Header — support both schema versions
        display_name = master.get("name") or c.get("name", "")
        story.append(Paragraph(display_name.upper(), name_style))
        contact_parts = [c.get("phone",""), c.get("email",""), c.get("linkedin",""), c.get("github","")]
        story.append(Paragraph(" | ".join(p for p in contact_parts if p), contact_style))
        story.append(HRFlowable(width="100%", thickness=1, color=colors.black))

        def section(title):
            story.append(Paragraph(title.upper(), section_style))
            story.append(HRFlowable(width="100%", thickness=0.5, color=colors.grey))

        # Summary
        summary = tailored.get("summary") or master.get("summary_seed") or master.get("summary", "")
        if summary:
            section("Summary")
            story.append(Paragraph(summary, body_style))

        # Education
        edu_list = master.get("education", [])
        if edu_list:
            section("Education")
            for edu in edu_list:
                school = edu.get("school") or edu.get("institution", "")
                story.append(Paragraph(f"<b>{school}</b> — {edu.get('degree','')}, {edu.get('dates','')}", body_style))

        # Experience
        exp_list = tailored.get("experience") or master.get("experience", [])
        if exp_list:
            section("Experience")
            for exp in exp_list:
                story.append(Paragraph(f"<b>{exp.get('title','')} — {exp.get('company','')}</b>  {exp.get('dates','')}", body_style))
                for b in exp.get("bullets", []):
                    story.append(Paragraph(f"• {b}", bullet_style))

        # Projects
        proj_list = tailored.get("projects") or master.get("projects", [])
        if proj_list:
            section("Projects")
            for proj in proj_list:
                tech = proj.get("tech", [])
                tech_str = f" | {', '.join(tech) if isinstance(tech, list) else tech}" if tech else ""
                story.append(Paragraph(f"<b>{proj.get('name','')}</b>{tech_str}", body_style))
                for b in proj.get("bullets", []):
                    story.append(Paragraph(f"• {b}", bullet_style))

        # Skills
        skills = tailored.get("skills") or master.get("skills", {})
        if skills:
            section("Technical Skills")
            for label, vals in skills.items():
                vals_str = ", ".join(vals) if isinstance(vals, list) else str(vals)
                story.append(Paragraph(f"<b>{label.replace('_',' ').title()}:</b> {vals_str}", body_style))

        doc.build(story)
        logger.info("PDF rendered via reportlab: %s", output_path)
        return True
    except Exception as e:
        logger.warning("reportlab PDF render failed: %s", e)
        return False


# ── Main entry point ──────────────────────────────────────────────────────────

def tailor_resume(job: Job, user_keys: dict | None = None, user_id: str = "") -> tuple[str, str]:
    session = get_session()
    master = _load_master_resume(user_id=user_id)

    safe_name = re.sub(r"[^\w]", "_", f"{job.company}_{job.title}")[:50]
    pdf_path  = config.RESUMES_DIR / f"resume_{safe_name}.pdf"
    docx_path = config.RESUMES_DIR / f"resume_{safe_name}.docx"
    tex_path  = config.RESUMES_DIR / f"resume_{safe_name}.tex"

    is_admin = not user_id

    try:
        logger.info("Tailoring resume for: %s @ %s", job.title, job.company)

        if is_admin:
            # Admin: full LaTeX + DOCX pipeline using hardcoded template
            tailored, role_type = _tailor_with_ai(master, job, user_keys=user_keys)
            latex_source = _fill_template(tailored, role_type=role_type)
            tex_path.write_text(latex_source, encoding="utf-8")
            _render_docx_fallback(tailored, job, docx_path)
            pdf_ok = _compile_latex_to_pdf(latex_source, pdf_path)
            if not pdf_ok:
                logger.warning("LaTeX compilation failed — DOCX only")
        else:
            # Non-admin: 6-step pipeline → Jinja2 LaTeX PDF + DOCX fallback
            from modules.rate_limiter import check_and_increment
            quota = check_and_increment(user_id)
            if not quota["allowed"]:
                raise ValueError(quota["reason"])

            tailored = _tailor_pipeline(master, job, user_keys=user_keys)

            # Step 5 — Jinja2 LaTeX render
            try:
                latex_source = _render_jinja_latex(tailored, master=master)
                pdf_ok = _compile_latex_to_pdf(latex_source, pdf_path)
            except Exception as latex_err:
                logger.warning("Jinja2 LaTeX render failed: %s — falling back", latex_err)
                pdf_ok = False

            if not pdf_ok:
                logger.warning("LaTeX compile failed — falling back to reportlab PDF")
                pdf_ok = _render_pdf_reportlab(tailored, master, pdf_path)

            # DOCX — try in-place edit of original, fall back to from-scratch
            _docx_written = False
            if user_id:
                try:
                    from modules.docx_inplace import _download_original_docx, edit_docx_inplace
                    orig_bytes = _download_original_docx(user_id)
                    if orig_bytes:
                        new_bytes = edit_docx_inplace(orig_bytes, tailored, master)
                        docx_path.write_bytes(new_bytes)
                        logger.info("In-place DOCX written: %s", docx_path)
                        _docx_written = True
                except Exception as inplace_err:
                    logger.warning("In-place DOCX failed (%s) — falling back to template", inplace_err)
            if not _docx_written:
                _tailor_generic_docx(master, job, docx_path, tailored=tailored, user_keys=user_keys)
            logger.info("Pipeline tailoring complete for user %s (pdf_ok=%s, quota_used=%s/%s)",
                        user_id, pdf_ok, quota.get("used"), 20)

        ats_result = tailored.get("_ats_result", {})
        ats_score  = ats_result.get("ats_score", tailored.get("ats_score_estimate", "N/A"))
        jd_kws     = tailored.get("_jd_analysis", {}).get("top_keywords", [])
        matched    = ats_result.get("matched_keywords", tailored.get("keywords_used", []))
        keywords   = ", ".join((matched or jd_kws)[:8])

        db_job = session.get(Job, job.job_id)

        # Upload to Supabase Storage (if service key is configured)
        resume_pdf_ref  = str(pdf_path) if pdf_ok else None
        resume_docx_ref = str(docx_path)
        if config.SUPABASE_SERVICE_KEY and job.user_id:
            try:
                from storage.supabase_storage import upload_resume
                if pdf_ok:
                    resume_pdf_ref = upload_resume(job.user_id, pdf_path)
                resume_docx_ref = upload_resume(job.user_id, docx_path)
                logger.info("Uploaded resume to Supabase Storage: %s", resume_docx_ref)
            except Exception as upload_err:
                logger.warning("Storage upload failed — keeping local path: %s", upload_err)

        db_job.tailored_resume_pdf  = resume_pdf_ref
        db_job.tailored_resume_docx = resume_docx_ref
        session.add(ApplicationLog(
            job_id=job.job_id,
            user_id=getattr(job, "user_id", None),
            event="tailored",
            detail=f"ATS score estimate: {ats_score}/100. Keywords: {keywords}"
        ))
        session.commit()

    except Exception as e:
        logger.error("Resume tailoring failed for %s: %s", job.job_id, e)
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
