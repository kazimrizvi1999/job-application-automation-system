# Job Application Automation System

A fully automated job application pipeline built for F-1 OPT job seekers in the USA. It finds jobs, scores them, filters out sponsorship-incompatible listings, tailors your resume with AI, writes cover letters, and tracks everything in a local dashboard.

---

## Features

- **Job Discovery** — scrapes LinkedIn, Simplify Jobs (3,000+ internships), Remotive, Jobicy, Indeed, JSearch
- **Smart Scoring** — ranks each job 0–100 based on skills match, OPT compatibility, seniority, industry, and role title
- **Auto-rejection** — filters out "no sponsorship", "US citizens only", "security clearance required"
- **AI Resume Tailoring** — uses Groq (Llama 3.3 70B, free) or Google Gemini to customize your LaTeX resume per job → compiles to PDF
- **Cover Letter Generation** — personalized cover letter for each company
- **SQLite Tracking** — all jobs, scores, and applications stored locally
- **Web Dashboard** — manage everything at `http://localhost:5000`
- **Daily Email Reports** — optional summary of new jobs found

---

## Tech Stack

| Layer | Tools |
|-------|-------|
| Language | Python 3.13 |
| Web UI | Flask |
| Database | SQLite + SQLAlchemy |
| AI | Groq (Llama 3.3 70B) · Google Gemini · Anthropic Claude |
| Resume | LaTeX + MiKTeX (`pdflatex`) |
| Scraping | Playwright · Requests |
| Scheduling | APScheduler |

---

## Prerequisites

1. **Python 3.10+** — [python.org](https://python.org)
2. **MiKTeX** (for LaTeX → PDF) — [miktex.org](https://miktex.org/download)
   - After install, open MiKTeX Console and run `Update` once
3. **Git**

---

## Setup

### 1. Clone the repo

```bash
git clone https://github.com/YOUR_USERNAME/job-application-system.git
cd job-application-system
```

### 2. Create a virtual environment

```bash
python -m venv venv
# Windows
venv\Scripts\activate
# macOS/Linux
source venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 4. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` and fill in your keys:

| Variable | Where to get it | Required? |
|----------|----------------|-----------|
| `GEMINI_API_KEY` | [aistudio.google.com](https://aistudio.google.com/app/apikey) — free | Yes (default AI) |
| `ANTHROPIC_API_KEY` | [console.anthropic.com](https://console.anthropic.com) | Only if `AI_PROVIDER=claude` |
| `EMAIL_SENDER` / `EMAIL_PASSWORD` | Gmail App Password ([guide](https://support.google.com/accounts/answer/185833)) | Optional |
| `RAPIDAPI_KEY` | [rapidapi.com](https://rapidapi.com) — for Indeed API | Optional |
| `LINKEDIN_EMAIL` / `LINKEDIN_PASSWORD` | Your LinkedIn credentials | Optional |

### 5. Add your resume

Edit `resume_template.tex` — replace the placeholder content with your own information. The AI will inject job-specific content into this template for each application.

### 6. Run the dashboard

```bash
python ui/app.py
```

Open [http://localhost:5000](http://localhost:5000) in your browser.

---

## Project Structure

```
job_application_system/
├── ui/
│   ├── app.py               # Flask dashboard
│   └── templates/
│       └── index.html
├── modules/
│   ├── job_discovery.py     # Scrapes job boards
│   ├── eligibility_checker.py  # OPT/sponsorship filter + scoring
│   ├── resume_tailor.py     # AI resume customization + LaTeX → PDF
│   ├── cover_letter.py      # AI cover letter generation
│   ├── application_auto.py  # Auto-apply logic
│   ├── daily_report.py      # Email summary
│   └── ai_client.py         # Groq / Gemini / Claude wrapper
├── database/
│   ├── db.py
│   └── models.py
├── main.py                  # Run full pipeline manually
├── scheduler.py             # APScheduler daily run
├── config.py                # Loads .env settings
├── resume_template.tex      # Your LaTeX resume template
├── resume_master.json       # Structured resume data for AI
├── settings.json            # UI-editable search settings
├── requirements.txt
└── .env.example
```

---

## Running the Pipeline Manually

```bash
python main.py
```

This runs the full pipeline: discover → score → filter → tailor → generate cover letters.

---

## Automated Daily Run

```bash
python scheduler.py
```

Runs the pipeline automatically at the time set in `.env` (`DAILY_RUN_HOUR`, `DAILY_RUN_MINUTE`).

---

## License

MIT
