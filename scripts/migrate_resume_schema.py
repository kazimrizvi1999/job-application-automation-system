"""
One-time migration: convert old resume_master JSON schema to new schema.

Old schema keys:
  contact.name, summary, education[].institution/gpa/relevant_coursework,
  experience[].type/skills, projects (no always_first),
  certifications, visa_status, work_authorization, cold_email_summary

New schema adds:
  name (top-level), summary_seed, years_experience, visa_status_line,
  target_pages, font_size, max_bullets_experience, max_bullets_project,
  experience[].ml_relevant, experience[].honest_title_alts,
  projects[].always_first, achievements[]

Run once:  python scripts/migrate_resume_schema.py
"""

import json
import sys
import re
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import config
from database.db import get_session, init_db
from database.models import UserSettings

ML_TITLE_PATTERNS = re.compile(
    r"(machine learning|ml|data sci|data eng|AI|NLP|computer vision|deep learning|"
    r"analytics|research|scientist|python developer|big data)",
    re.IGNORECASE,
)

def _estimate_years(experience: list) -> int:
    """Rough estimate: count distinct years from date ranges."""
    years = set()
    for exp in experience:
        dates = exp.get("dates", "")
        found = re.findall(r"\b(20\d{2})\b", dates)
        for y in found:
            years.add(int(y))
    if len(years) >= 2:
        return max(years) - min(years)
    return max(1, len(experience))


def _migrate_one(old: dict) -> dict:
    """Convert a single old resume_master dict to the new schema."""
    contact = old.get("contact", {})
    experience = old.get("experience", [])
    projects   = old.get("projects", [])

    # Build new experience entries
    new_experience = []
    for exp in experience:
        title = exp.get("title", "")
        ml_relevant = bool(ML_TITLE_PATTERNS.search(title))
        new_experience.append({
            "title":             title,
            "company":           exp.get("company", ""),
            "location":          exp.get("location", ""),
            "dates":             exp.get("dates", ""),
            "bullets":           exp.get("bullets", []),
            "ml_relevant":       ml_relevant,
            "honest_title_alts": [],
        })

    # Build new projects entries
    new_projects = []
    for i, proj in enumerate(projects):
        new_projects.append({
            "name":         proj.get("name", ""),
            "tech":         proj.get("tech", []),
            "bullets":      proj.get("bullets", []),
            "always_first": i == 0,  # first project stays pinned by default
        })

    # Build achievements from certifications (if any)
    achievements = []
    for cert in old.get("certifications", []):
        if isinstance(cert, str):
            achievements.append({"name": cert, "subtitle": "", "date": "", "bullets": []})
        elif isinstance(cert, dict):
            achievements.append({
                "name":     cert.get("name", ""),
                "subtitle": cert.get("subtitle", ""),
                "date":     cert.get("date", ""),
                "bullets":  cert.get("bullets", []),
            })

    years_exp = _estimate_years(experience)

    visa_line = old.get("work_authorization", "") or old.get("visa_status", "")
    if not visa_line:
        visa_line = "Work authorization details not specified."

    summary = old.get("summary", "")

    return {
        "name":                   contact.get("name", ""),
        "contact": {
            "phone":     contact.get("phone", ""),
            "email":     contact.get("email", ""),
            "linkedin":  contact.get("linkedin", ""),
            "github":    contact.get("github", ""),
            "portfolio": contact.get("portfolio", ""),
        },
        "summary_seed":           summary,
        "education":              [
            {
                "school":   e.get("institution", e.get("school", "")),
                "degree":   e.get("degree", ""),
                "location": e.get("location", ""),
                "dates":    e.get("dates", ""),
            }
            for e in old.get("education", [])
        ],
        "experience":             new_experience,
        "projects":               new_projects,
        "skills":                 old.get("skills", {}),
        "achievements":           achievements,
        "years_experience":       years_exp,
        "visa_status_line":       visa_line,
        "target_pages":           1,
        "font_size":              11,
        "max_bullets_experience": 3,
        "max_bullets_project":    3,
        "cold_email_summary":     old.get("cold_email_summary", ""),
    }


def run_migration(dry_run: bool = False):
    init_db()
    session = get_session()
    rows = session.query(UserSettings).filter(UserSettings.resume_master.isnot(None)).all()
    print(f"Found {len(rows)} users with resume_master data.")

    migrated = 0
    skipped  = 0
    errors   = 0

    for row in rows:
        try:
            old = json.loads(row.resume_master)

            # Already migrated if top-level "name" key exists
            if "name" in old and "summary_seed" in old:
                print(f"  SKIP {row.user_id[:8]}… — already new schema")
                skipped += 1
                continue

            new = _migrate_one(old)

            if dry_run:
                print(f"  DRY  {row.user_id[:8]}… — would migrate ({old.get('contact',{}).get('name','?')})")
            else:
                row.resume_master = json.dumps(new)
                session.add(row)
                print(f"  OK   {row.user_id[:8]}… — migrated ({new['name']})")
            migrated += 1

        except Exception as exc:
            print(f"  ERR  {row.user_id[:8]}… — {exc}")
            errors += 1

    if not dry_run:
        session.commit()
        print(f"\nDone. Migrated: {migrated} | Skipped: {skipped} | Errors: {errors}")
    else:
        print(f"\nDry run. Would migrate: {migrated} | Skip: {skipped} | Errors: {errors}")

    session.close()


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    run_migration(dry_run=dry)
