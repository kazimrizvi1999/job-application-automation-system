"""Generate project documentation PDF."""
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                 TableStyle, PageBreak, HRFlowable)
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.platypus.flowables import Flowable

OUTPUT = r"C:\Users\kazim\OneDrive - Cleveland State University\Desktop\portfolio\job_application_system\PROJECT_DOCUMENTATION.pdf"

doc = SimpleDocTemplate(OUTPUT, pagesize=letter,
    leftMargin=0.9*inch, rightMargin=0.9*inch,
    topMargin=0.9*inch, bottomMargin=0.9*inch)

# ── Colours & Styles ─────────────────────────────────────────────────────────
INDIGO  = colors.HexColor("#4f46e5")
DARK    = colors.HexColor("#1e1b4b")
GRAY    = colors.HexColor("#6b7280")
LIGHT   = colors.HexColor("#f5f3ff")
WHITE   = colors.white

h1 = ParagraphStyle("H1", fontSize=14, fontName="Helvetica-Bold",
    textColor=INDIGO, spaceBefore=18, spaceAfter=6, leading=18)
h2 = ParagraphStyle("H2", fontSize=11, fontName="Helvetica-Bold",
    textColor=DARK, spaceBefore=10, spaceAfter=4, leading=14)
body = ParagraphStyle("Body", fontSize=9.5, fontName="Helvetica",
    leading=15, spaceAfter=4, textColor=colors.HexColor("#374151"))
bul = ParagraphStyle("Bul", fontSize=9.5, fontName="Helvetica",
    leading=14, leftIndent=16, spaceAfter=2,
    bulletIndent=6, bulletText=u"•", textColor=colors.HexColor("#374151"))
toc_s = ParagraphStyle("TOC", fontSize=10, fontName="Helvetica",
    leading=18, leftIndent=20, textColor=DARK)
footer_s = ParagraphStyle("Footer", fontSize=8, fontName="Helvetica",
    textColor=GRAY, alignment=TA_CENTER)

def hr():
    return HRFlowable(width="100%", thickness=1,
                      color=colors.HexColor("#e0e7ff"), spaceAfter=8, spaceBefore=4)

def sec(num, title):
    return [Paragraph(f"Section {num}   {title}", h1), hr()]

def p(txt):  return Paragraph(txt, body)
def bl(txt): return Paragraph(txt, bul)
def sp(n=6): return Spacer(1, n)

def make_table(data, widths):
    t = Table(data, colWidths=widths)
    t.setStyle(TableStyle([
        ("BACKGROUND",    (0,0), (-1,0), INDIGO),
        ("TEXTCOLOR",     (0,0), (-1,0), WHITE),
        ("FONTNAME",      (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE",      (0,0), (-1,-1), 8.5),
        ("ROWBACKGROUNDS",(0,1), (-1,-1), [WHITE, LIGHT]),
        ("GRID",          (0,0), (-1,-1), 0.4, colors.HexColor("#ddd6fe")),
        ("TOPPADDING",    (0,0), (-1,-1), 5),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
        ("LEFTPADDING",   (0,0), (-1,-1), 7),
        ("RIGHTPADDING",  (0,0), (-1,-1), 7),
        ("VALIGN",        (0,0), (-1,-1), "MIDDLE"),
        ("FONTNAME",      (0,1), (-1,-1), "Helvetica"),
    ]))
    return t

story = []

# ── COVER PAGE ───────────────────────────────────────────────────────────────
cover_inner = Paragraph(
    "<br/><br/><br/><br/><br/>"
    "<font color='#a5b4fc' size='10'>TECHNICAL DOCUMENTATION</font><br/><br/>"
    "<font color='white' size='26'><b>Job Application</b></font><br/>"
    "<font color='white' size='26'><b>Automation System</b></font><br/><br/>"
    "<font color='#c7d2fe' size='12'>Built for Kazim Raza &nbsp;|&nbsp; F-1 OPT Job Search</font><br/><br/>"
    "<font color='#a5b4fc' size='10'>June 2, 2026</font><br/><br/><br/>"
    "<font color='#818cf8' size='9'>Python &nbsp;|&nbsp; Groq AI (Llama 3.3) &nbsp;|&nbsp; "
    "LaTeX / MiKTeX &nbsp;|&nbsp; Playwright &nbsp;|&nbsp; Flask &nbsp;|&nbsp; SQLite</font>"
    "<br/><br/><br/><br/><br/>",
    ParagraphStyle("cv", alignment=TA_CENTER)
)
cover_tbl = Table([[cover_inner]], colWidths=[6.6*inch])
cover_tbl.setStyle(TableStyle([
    ("BACKGROUND",    (0,0), (-1,-1), INDIGO),
    ("ALIGN",         (0,0), (-1,-1), "CENTER"),
    ("TOPPADDING",    (0,0), (-1,-1), 0),
    ("BOTTOMPADDING", (0,0), (-1,-1), 0),
    ("LEFTPADDING",   (0,0), (-1,-1), 30),
    ("RIGHTPADDING",  (0,0), (-1,-1), 30),
]))
story.append(cover_tbl)
story.append(PageBreak())

# ── TABLE OF CONTENTS ────────────────────────────────────────────────────────
story.append(Paragraph("Table of Contents", h1))
story.append(hr())
toc = [
    ("1",  "Project Overview"),
    ("2",  "System Architecture"),
    ("3",  "Job Sources & APIs"),
    ("4",  "AI Models Used"),
    ("5",  "Scoring Algorithm"),
    ("6",  "Resume & Cover Letter Pipeline"),
    ("7",  "Tech Stack"),
    ("8",  "File Structure"),
    ("9",  "Configuration (.env)"),
    ("10", "Dashboard Features"),
    ("11", "How to Run"),
    ("12", "Known Issues & Notes"),
    ("13", "Candidate Profile"),
]
for num, title in toc:
    story.append(Paragraph(f"<font color='#6366f1'>{num}.</font>  {title}", toc_s))
story.append(PageBreak())

# ── SECTION 1 ────────────────────────────────────────────────────────────────
story += sec(1, "Project Overview")
story.append(p("This system is a fully automated job application pipeline built specifically for <b>Kazim Raza</b>, "
               "an F-1 international student pursuing a Master of Science in Information Systems at Indiana "
               "Institute of Technology, seeking OPT (Optional Practical Training) employment in the United States."))
story.append(sp())
story.append(p("The system automates the entire job search workflow: discovering new jobs daily from multiple "
               "platforms, scoring them for relevance and OPT compatibility, tailoring resumes and cover letters "
               "using AI, compiling them into professional PDFs using LaTeX, and tracking all applications in a "
               "local database with a web dashboard UI."))
story.append(sp(8))
story.append(Paragraph("Target Roles", h2))
for r in ["Software Engineer", "Software Engineer Intern", "AI Intern", "Machine Learning Intern",
          "Agentic AI Intern", "Full Stack Developer", "Backend Developer",
          "Frontend Developer", "LLM Engineer", "IT Intern"]:
    story.append(bl(r))

# ── SECTION 2 ────────────────────────────────────────────────────────────────
story += sec(2, "System Architecture")
story.append(p("The system consists of <b>6 core modules</b>, each handling a distinct pipeline stage:"))
story.append(sp())
modules = [
    ("1. Job Discovery", "modules/job_discovery.py", [
        "Scrapes and fetches jobs from 7 sources simultaneously",
        "Filters non-US and German jobs (regex + location check)",
        "Detects OPT-incompatible jobs and marks them skipped",
        "De-duplicates listings using MD5 hash of URL+title+company",
    ]),
    ("2. Eligibility Checker", "modules/eligibility_checker.py", [
        "Scores each job 0-100 across 5 weighted dimensions",
        "Minimum score threshold: 40 (configurable via settings.json)",
        "Logs detailed skip reasons for every rejected job",
        "Reloads seniority settings at runtime so UI changes apply immediately",
    ]),
    ("3. Resume Tailor", "modules/resume_tailor.py", [
        "Calls Groq AI (llama-3.3-70b) to tailor resume content per job",
        "Injects tailored content into LaTeX template (exact original formatting)",
        "Compiles to PDF using local MiKTeX pdflatex",
        "Generates DOCX as backup format using python-docx",
    ]),
    ("4. Cover Letter Generator", "modules/cover_letter.py", [
        "Calls Groq AI to write a personalized 320-360 word cover letter",
        "Outputs both PDF (ReportLab) and DOCX (python-docx) formats",
    ]),
    ("5. Application Automation", "modules/application_automation.py", [
        "Playwright browser automation for Indeed and LinkedIn Easy Apply",
        "Handles multi-step forms, file uploads, and work auth questions",
        "Falls back to manual browser mode for complex portals",
    ]),
    ("6. Daily Report", "modules/daily_report.py", [
        "Generates Markdown reports with job stats and tables",
        "Sends HTML email summary via Gmail SMTP (port 587 TLS)",
    ]),
]
for name, path, bullets in modules:
    story.append(Paragraph(f"{name}  --  {path}", h2))
    for b in bullets:
        story.append(bl(b))
    story.append(sp(4))

# ── SECTION 3 ────────────────────────────────────────────────────────────────
story += sec(3, "Job Sources & APIs")
src_data = [
    ["Source", "Type", "Cost", "Volume", "Notes"],
    ["Simplify Jobs", "GitHub JSON API", "Free", "3,000+ internships", "Best SWE/AI intern source, updated daily"],
    ["LinkedIn", "Playwright scraper", "Free", "~100-200/run", "Public search + f_JT=I internship filter"],
    ["Indeed", "RSS Feed", "Free", "Variable", "Blocked intermittently (403)"],
    ["Remotive", "REST API", "Free", "~50/run", "Remote tech jobs globally"],
    ["Jobicy", "REST API", "Free", "Variable", "Auth issues intermittently (401)"],
    ["JSearch/RapidAPI", "REST API", "Free (500/mo)", "~100/run", "Wraps Indeed + LinkedIn + more"],
    ["USAJobs", "REST API", "Free", "Variable", "Federal IT positions"],
]
story.append(make_table(src_data, [1.1*inch, 1.1*inch, 0.85*inch, 1.1*inch, 2.35*inch]))

# ── SECTION 4 ────────────────────────────────────────────────────────────────
story += sec(4, "AI Models Used")
ai_data = [
    ["Provider", "Model", "Cost", "Speed", "Purpose"],
    ["Groq (Primary)", "llama-3.3-70b-versatile", "FREE", "1-3 sec", "Resume tailoring + cover letters"],
    ["Google Gemini", "gemini-2.0-flash-lite", "Free tier", "5-15 sec", "Fallback when Groq unavailable"],
    ["Anthropic Claude", "claude-sonnet-4-5", "~$0.03/job", "5-10 sec", "Premium fallback ($4.98 balance)"],
]
story.append(make_table(ai_data, [1.3*inch, 1.75*inch, 0.9*inch, 0.85*inch, 1.8*inch]))
story.append(sp(8))
story.append(p("<b>AI Provider Selection:</b> Set <font name='Courier'>AI_PROVIDER=groq</font> / "
               "<font name='Courier'>gemini</font> / <font name='Courier'>claude</font> in .env"))
story.append(sp(6))
story.append(p("<b>Why Groq?</b> Groq runs Llama 3.3 70B on custom LPU chips, delivering inference 10-20x "
               "faster than GPU-based providers. The free tier supports hundreds of tailoring requests per day."))

# ── SECTION 5 ────────────────────────────────────────────────────────────────
story += sec(5, "Scoring Algorithm")
story.append(p("Each job is scored <b>0-100</b> across 5 dimensions:"))
story.append(sp(6))
score_data = [
    ["Dimension", "Max Score", "Logic"],
    ["Skills Match", "35 pts", "Word-boundary regex against 40+ weighted technical keywords"],
    ["OPT Compatibility", "30 pts", "30=positive signal found, 0=blocker found, 15=neutral/no mention"],
    ["Seniority Level", "20 pts", "20=entry-level/intern, 0=senior/lead/director, 10=unclear"],
    ["Industry Match", "10 pts", "10 if preferred industry detected (tech, SaaS, AI, fintech)"],
    ["Role Title Match", "5-20 pts", "20 if 'intern' in title, 5 if title matches target role list"],
]
story.append(make_table(score_data, [1.55*inch, 1.0*inch, 4.05*inch]))
story.append(sp(8))
story.append(p("<b>OPT Positive Signals:</b> 'opt', 'cpt', 'f-1', 'f1', 'visa sponsorship', "
               "'will sponsor', 'open to sponsorship', 'no sponsorship required'"))
story.append(p("<b>OPT Negative Signals (auto-reject):</b> 'no sponsorship', 'us citizens only', "
               "'security clearance required', 'must be authorized to work without sponsorship', 'green card'"))

# ── SECTION 6 ────────────────────────────────────────────────────────────────
story += sec(6, "Resume & Cover Letter Pipeline")
story.append(Paragraph("6.1  LaTeX Resume Pipeline", h2))
for i, s in enumerate([
    "Groq AI reads the job description and resume_master.json",
    "AI returns tailored JSON: summary, skill highlights, STAR-format bullets, project emphasis, ATS score estimate",
    "Tailored content injected into resume_template.tex (Kazim's exact LaTeX format with <<PLACEHOLDERS>>)",
    "Local MiKTeX pdflatex compiles .tex to PDF -- pixel-perfect, same formatting every time",
    "DOCX generated as backup via python-docx",
], 1):
    story.append(bl(f"<b>Step {i}:</b> {s}"))
story.append(sp(8))
story.append(Paragraph("6.2  Cover Letter Pipeline", h2))
for i, s in enumerate([
    "Groq AI generates a 320-360 word personalized cover letter",
    "Opening line specifically references the company by name",
    "Connects Kazim's projects to role requirements using JD language",
    "Mentions F-1 OPT status: 'no sponsorship cost to employer'",
    "Rendered to PDF via ReportLab and DOCX via python-docx",
], 1):
    story.append(bl(f"<b>Step {i}:</b> {s}"))
story.append(sp(8))
story.append(Paragraph("6.3  ATS Optimization Strategy", h2))
for s in [
    "Exact keyword mirroring from job description (e.g. 'RESTful APIs' not 'REST APIs')",
    "STAR format bullet points: Situation / Task / Action / Result with measurable impact",
    "Job title from JD used verbatim in resume summary",
    "Skills section reordered to put JD-matching skills first",
    "AI estimates ATS match score (shown in job activity log)",
]:
    story.append(bl(s))

# ── SECTION 7 ────────────────────────────────────────────────────────────────
story += sec(7, "Tech Stack")
stack_data = [
    ["Category", "Technology", "Version", "Purpose"],
    ["Language", "Python", "3.13", "Core application"],
    ["Web Framework", "Flask", "Latest", "Dashboard UI (localhost:5000)"],
    ["Database", "SQLite + SQLAlchemy", "2.0+", "Job tracking and application logs"],
    ["Browser Automation", "Playwright", "1.40+", "LinkedIn/Indeed scraping and auto-apply"],
    ["AI Primary", "Groq SDK", "Latest", "llama-3.3-70b resume tailoring"],
    ["AI Fallback", "Google GenAI SDK", "1.0+", "gemini-2.0-flash-lite"],
    ["AI Premium", "Anthropic SDK", "0.40+", "claude-sonnet-4-5"],
    ["PDF Compilation", "MiKTeX pdflatex", "25.12", "LaTeX to PDF (local Windows install)"],
    ["DOCX Generation", "python-docx", "1.1+", "Resume and cover letter DOCX"],
    ["PDF Fallback", "ReportLab", "4.0+", "Cover letter PDFs"],
    ["Scheduling", "APScheduler", "3.10+", "Daily 8am pipeline runs"],
    ["HTTP", "requests", "2.31+", "API calls and RSS feeds"],
    ["Config", "python-dotenv", "1.0+", ".env file management"],
    ["Frontend Styling", "Tailwind CSS", "CDN", "Dashboard dark theme"],
    ["Frontend Icons", "Lucide.js", "CDN", "UI icons"],
]
story.append(make_table(stack_data, [1.3*inch, 1.5*inch, 0.8*inch, 3.0*inch]))

# ── SECTION 8 ────────────────────────────────────────────────────────────────
story += sec(8, "File Structure")
files = [
    ["ui/app.py",                       "Flask web dashboard -- all API endpoints and SSE log streaming"],
    ["ui/templates/index.html",         "Single-page dashboard UI with modals, tables, live logs"],
    ["modules/ai_client.py",            "Unified AI client routing to Groq / Gemini / Claude"],
    ["modules/job_discovery.py",        "Multi-source job fetching (7 sources)"],
    ["modules/eligibility_checker.py",  "Scoring algorithm with runtime settings reload"],
    ["modules/resume_tailor.py",        "LaTeX resume tailoring and PDF compilation"],
    ["modules/cover_letter.py",         "Personalized cover letter generation"],
    ["modules/application_automation.py","Playwright auto-apply for Easy Apply portals"],
    ["modules/daily_report.py",         "Markdown reports and Gmail SMTP email"],
    ["database/models.py",              "SQLAlchemy Job and ApplicationLog ORM models"],
    ["database/db.py",                  "SQLite engine, session factory, init_db()"],
    ["resume_master.json",              "Kazim's structured master resume (JSON)"],
    ["resume_template.tex",             "LaTeX template with <<PLACEHOLDERS>>"],
    ["settings.json",                   "UI-editable: keywords, seniority filters, min score"],
    ["config.py",                       "All constants loaded from .env + settings.json"],
    ["main.py",                         "Pipeline orchestrator with --discover-only, --no-apply flags"],
    ["scheduler.py",                    "APScheduler daily runner (8:00 AM Chicago time)"],
    ["setup.py",                        "One-time setup: DB init, directories, .env copy"],
    [".env",                            "API keys and secrets -- never commit to git"],
    ["requirements.txt",                "All Python dependencies"],
]
file_data = [["File", "Purpose"]] + files
story.append(make_table(file_data, [2.2*inch, 4.4*inch]))

# ── SECTION 9 ────────────────────────────────────────────────────────────────
story += sec(9, "Configuration (.env file)")
env_data = [
    ["Variable", "Purpose"],
    ["ANTHROPIC_API_KEY", "Claude API key (fallback AI provider)"],
    ["AI_PROVIDER", "Active provider: groq / gemini / claude (default: groq)"],
    ["GEMINI_API_KEY", "Google Gemini API key"],
    ["GROQ_API_KEY", "Groq API key (primary -- free)"],
    ["EMAIL_SENDER", "Gmail address for sending daily reports"],
    ["EMAIL_PASSWORD", "Gmail App Password (16 chars, not account password)"],
    ["EMAIL_RECIPIENT", "Address to receive daily reports"],
    ["SMTP_HOST / PORT", "smtp.gmail.com / 587 (TLS)"],
    ["DATABASE_URL", "sqlite:///jobs.db"],
    ["SEARCH_RADIUS_DAYS", "How many days back to search (default: 2)"],
    ["RAPIDAPI_KEY", "Optional: JSearch API key for RapidAPI"],
    ["DAILY_RUN_HOUR", "Scheduler run hour 24h format (default: 8)"],
]
story.append(make_table(env_data, [2.0*inch, 4.6*inch]))

# ── SECTION 10 ───────────────────────────────────────────────────────────────
story += sec(10, "Dashboard Features")
story.append(p("The web dashboard runs at <b>http://localhost:5000</b> and provides:"))
dash_data = [
    ["Feature", "Description"],
    ["Stats Row", "Live counts: Total, Qualified, Applied, Manual, Skipped, Pending"],
    ["Jobs Table", "Search + filter by status/source/keyword, color-coded score column"],
    ["Job Detail Modal", "5-dimension score breakdown, activity log, status updater"],
    ["Tailor Resume Button", "One-click AI tailoring with live Groq log streaming"],
    ["Pipeline Runner", "4 modes: Discover Only / Discover+Tailor / Full / Report Only"],
    ["Live Log Streaming", "Server-Sent Events stream pipeline stdout to browser"],
    ["Settings Panel", "Edit keywords, seniority exclusions, min score slider"],
    ["Download Links", "Resume PDF/DOCX and Cover Letter PDF/DOCX per job"],
    ["Manual Status Override", "Mark jobs as applied / rejected / qualified / pending"],
]
story.append(make_table(dash_data, [1.8*inch, 4.8*inch]))

# ── SECTION 11 ───────────────────────────────────────────────────────────────
story += sec(11, "How to Run")
story.append(Paragraph("Daily Usage", h2))
for i, s in enumerate([
    "cd job_application_system",
    "python ui/app.py",
    "Open http://localhost:5000 in your browser",
    "Click Run Pipeline -> Discover Only to find new jobs",
    "Filter by Qualified status to review scored jobs",
    "Click any job -> Tailor Resume + Cover Letter",
    "Download tailored PDF and apply via the job link",
], 1):
    story.append(bl(f"<b>Step {i}:</b>  {s}"))
story.append(sp(8))
story.append(Paragraph("Scheduled Automation", h2))
story.append(p("Run <font name='Courier'>python scheduler.py</font> -- pipeline runs automatically "
               "every day at 8:00 AM Chicago time."))
story.append(sp(8))
story.append(Paragraph("Command Line Options", h2))
cli_data = [
    ["Command", "Description"],
    ["python main.py", "Full pipeline: discover + score + tailor + auto-apply"],
    ["python main.py --discover-only", "Find and score jobs only (no AI calls, free)"],
    ["python main.py --no-apply", "Discover + tailor resumes but skip applying"],
    ["python main.py --report-only", "Generate report and send email summary"],
]
story.append(make_table(cli_data, [2.8*inch, 3.8*inch]))

# ── SECTION 12 ───────────────────────────────────────────────────────────────
story += sec(12, "Known Issues & Notes")
issues = [
    ["MiKTeX first compile", "First PDF may take 10-15 sec as packages are downloaded and cached"],
    ["Indeed blocking", "Indeed returns 403 intermittently -- Simplify and LinkedIn are primary sources"],
    ["Jobicy auth", "Jobicy returns 401 occasionally -- silently skipped, other sources cover it"],
    ["Groq rate limits", "Free tier has daily limits -- auto-falls back to Gemini then Claude"],
    ["LinkedIn scraping", "LinkedIn may block headless Chrome -- reduce frequency if needed"],
    ["OPT on Simplify", "Simplify listings rarely mention OPT -- scored as neutral (15/30)"],
    ["API keys in config", "Keys hardcoded as defaults in config.py -- move to .env for security"],
    ["MiKTeX updates", "pdflatex warns about updates -- run MiKTeX Console to update if needed"],
]
issue_data = [["Issue", "Details"]] + issues
story.append(make_table(issue_data, [1.8*inch, 4.8*inch]))

# ── SECTION 13 ───────────────────────────────────────────────────────────────
story += sec(13, "Candidate Profile")
profile_data = [
    ["Field", "Value"],
    ["Name", "Kazim Raza"],
    ["Email", "kazimrizvi1999@gmail.com"],
    ["Phone", "224-262-0563"],
    ["LinkedIn", "linkedin.com/in/rizvi-kazim/"],
    ["GitHub", "github.com/kazimrizvi1999"],
    ["Degree", "MS Information Systems -- Indiana Institute of Technology (Dec 2026)"],
    ["Visa Status", "F-1 Student -- OPT Eligible (no sponsorship cost to employer)"],
    ["Target Roles", "SWE Intern, AI Intern, ML Intern, IT Intern, Full Stack Dev"],
    ["Preferred Locations", "Remote, Chicago, Indiana, Ohio, Michigan, New York, Texas"],
    ["Core Skills", "ReactJS, Angular, Node.js, Python, MongoDB, SQL, Spring Boot, TensorFlow"],
    ["Hackathons", "1st Place SwagKicks Hackathon, Runner-Up SastaTicket Hackathon"],
]
story.append(make_table(profile_data, [1.6*inch, 5.0*inch]))

# ── FOOTER ───────────────────────────────────────────────────────────────────
story.append(sp(20))
story.append(hr())
story.append(Paragraph(
    "Generated by Job Application Automation System  |  June 2, 2026  |  Kazim Raza",
    footer_s))

doc.build(story)
print("SUCCESS: PROJECT_DOCUMENTATION.pdf created!")
