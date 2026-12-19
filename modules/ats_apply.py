"""
ATS form filler for jobs a human has already approved (swipe right).

Supports Greenhouse and Lever application forms via Playwright. Never submits if a
CAPTCHA is present or a required question cannot be answered from the user's saved
profile — those return "needs_attention" so the user finishes them by hand.
Reports "applied" only after a confirmation page is seen.
"""

import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    sync_playwright = None
    PWTimeout = Exception

logger = logging.getLogger(__name__)

_CAPTCHA_SELECTOR = (
    'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], .h-captcha, .g-recaptcha, '
    '[data-sitekey]'
)

_FIELD_INFO_JS = """
el => {
  let t = '';
  if (el.id) {
    const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
    if (l) t = l.innerText;
  }
  if (!t) t = el.getAttribute('aria-label') || '';
  if (!t) { const l = el.closest('label'); if (l) t = l.innerText; }
  if (!t) {
    const f = el.closest('.field, .application-question, .application-field, fieldset, div');
    if (f) { const l = f.querySelector('label, legend'); if (l) t = l.innerText; }
  }
  t = (t || '').trim();
  const required = el.required || el.getAttribute('aria-required') === 'true' || /\\*|required/i.test(t);
  return { label: t, required: required };
}
"""

# (label regex, profile key) — first match wins
_RULES = [
    (r"first name",                              "first_name"),
    (r"last name|surname|family name",           "last_name"),
    (r"full name|^name\b|your name",             "full_name"),
    (r"e-?mail",                                 "email"),
    (r"phone|mobile",                            "phone"),
    (r"linkedin",                                "linkedin"),
    (r"github",                                  "github"),
    (r"website|portfolio|personal site",         "website"),
    (r"current company|current employer|organi[sz]ation", "current_company"),
    (r"salary|compensation",                     "salary"),
    (r"start date|when can you start|availab",   "start_date"),
    (r"sponsor",                                 "require_sponsorship"),
    (r"authori[sz]ed|legally|work authori[sz]ation", "work_authorization"),
    (r"relocat",                                 "relocate"),
    (r"gender",                                  "gender"),
    (r"veteran",                                 "veteran"),
    (r"disabilit",                               "disability"),
    (r"\bcity\b|location",                       "location"),
]


@dataclass
class ApplyResult:
    status: str            # applied | dry_run | needs_attention
    notes: str = ""
    screenshot: bytes | None = None


def detect_ats(url: str) -> str | None:
    host = urlparse(url).netloc.lower()
    if "greenhouse.io" in host:
        return "greenhouse"
    if "lever.co" in host:
        return "lever"
    return None


def build_profile(resume_master: dict, answers: dict) -> dict:
    contact = (resume_master or {}).get("contact", {})
    answers = answers or {}
    full = contact.get("name", "") or ""
    parts = full.split()
    addr = answers.get("address", {}) or {}
    return {
        "first_name":          parts[0] if parts else "",
        "last_name":           " ".join(parts[1:]) if len(parts) > 1 else "",
        "full_name":           full,
        "email":               contact.get("email", ""),
        "phone":               contact.get("phone") or answers.get("phone", ""),
        "linkedin":            contact.get("linkedin", ""),
        "github":              contact.get("github", ""),
        "website":             contact.get("website") or contact.get("portfolio", ""),
        "current_company":     "",
        "location":            ", ".join(x for x in (addr.get("city"), addr.get("state")) if x),
        "salary":              str(answers.get("expected_salary", "")),
        "start_date":          answers.get("start_availability", ""),
        "require_sponsorship": answers.get("require_sponsorship", ""),
        "work_authorization":  answers.get("work_authorization", ""),
        "relocate":            answers.get("willing_to_relocate", ""),
        "gender":              answers.get("gender", ""),
        "veteran":             answers.get("veteran_status", ""),
        "disability":          answers.get("disability_status", ""),
    }


def _answer_for(label: str, profile: dict) -> str | None:
    low = label.lower()
    for pattern, key in _RULES:
        if re.search(pattern, low):
            value = profile.get(key, "")
            return value or None
    return None


def _select_option(select_el, wanted: str) -> bool:
    options = select_el.evaluate("el => Array.from(el.options).map(o => o.text.trim())")
    w = wanted.lower()
    for text in options:
        if text and (w in text.lower() or text.lower() in w):
            select_el.select_option(label=text)
            return True
    if w.startswith("prefer") or "don't wish" in w or "decline" in w:
        for text in options:
            if re.search(r"decline|prefer not|do not wish|don't wish", text.lower()):
                select_el.select_option(label=text)
                return True
    return False


def _fill_form(page, profile: dict) -> list[str]:
    """Fill every visible empty field we can answer. Returns labels of required fields we could not."""
    unresolved: list[str] = []
    controls = page.locator(
        "form input:not([type=hidden]):not([type=file]):not([type=submit])"
        ":not([type=checkbox]):not([type=radio]), form textarea, form select"
    ).all()
    for el in controls:
        try:
            if not el.is_visible():
                continue
            is_select = el.evaluate("e => e.tagName") == "SELECT"
            current = el.evaluate("e => e.selectedIndex > 0 ? e.value : ''") if is_select else el.input_value()
            if current:
                continue
            info = el.evaluate(_FIELD_INFO_JS)
            label, required = info["label"], info["required"]
            answer = _answer_for(label, profile) if label else None
            if answer:
                if is_select:
                    ok = _select_option(el, answer)
                else:
                    el.fill(answer)
                    ok = True
                if ok:
                    continue
            if required:
                unresolved.append(label or "(unlabeled required field)")
        except Exception as exc:
            logger.debug("Field skipped: %s", exc)
    return unresolved


def _unanswered_radio_groups(page) -> list[str]:
    groups = page.evaluate("""
      () => {
        const out = {};
        document.querySelectorAll('form input[type=radio]').forEach(r => {
          const n = r.name; if (!n) return;
          out[n] = out[n] || { checked: false, required: false, label: '' };
          if (r.checked) out[n].checked = true;
          if (r.required) out[n].required = true;
          if (!out[n].label) {
            const f = r.closest('fieldset, .field, .application-question');
            const l = f && f.querySelector('legend, label');
            out[n].label = l ? l.innerText.trim() : n;
          }
        });
        return Object.values(out).filter(g => g.required && !g.checked).map(g => g.label);
      }
    """)
    return groups


def _confirmed(page, ats: str) -> bool:
    url = page.url.lower()
    body = page.inner_text("body").lower() if page.locator("body").count() else ""
    if ats == "greenhouse":
        return "confirmation" in url or any(
            s in body for s in ("thank you for applying", "application has been received",
                                "application has been submitted"))
    return url.rstrip("/").endswith("/thanks") or any(
        s in body for s in ("application submitted", "thanks for applying"))


def apply_to_job(url: str, profile: dict, resume_path: str, dry_run: bool = True) -> ApplyResult:
    if sync_playwright is None:
        return ApplyResult("needs_attention", "Playwright is not installed on this worker.")
    ats = detect_ats(url)
    if not ats:
        return ApplyResult("needs_attention", "Unsupported application site — apply manually.")
    if ats == "lever" and not url.rstrip("/").endswith("/apply"):
        url = url.rstrip("/") + "/apply"

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_context(viewport={"width": 1280, "height": 1600}).new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_selector("form", timeout=20000)

            resume_input = page.locator('input[type=file]').first
            resume_input.set_input_files(resume_path)

            unresolved = _fill_form(page, profile) + _unanswered_radio_groups(page)
            shot = page.screenshot(full_page=True)

            if page.locator(_CAPTCHA_SELECTOR).count():
                return ApplyResult("needs_attention", "A CAPTCHA is on this form — finish it by hand.", shot)
            if unresolved:
                return ApplyResult("needs_attention",
                                   "Needs your answer: " + "; ".join(dict.fromkeys(unresolved))[:500], shot)
            if dry_run:
                return ApplyResult("dry_run", "Dry run — form filled, nothing submitted.", shot)

            page.locator('button[type=submit], input[type=submit], #btn-submit').first.click()
            page.wait_for_load_state("networkidle", timeout=30000)
            shot = page.screenshot(full_page=True)
            if _confirmed(page, ats):
                return ApplyResult("applied", "Confirmation page seen.", shot)
            return ApplyResult("needs_attention",
                               "Submitted but no confirmation page detected — check the screenshot.", shot)
        except PWTimeout:
            return ApplyResult("needs_attention", "The application page timed out or changed layout.")
        except Exception as exc:
            logger.exception("ATS apply failed")
            return ApplyResult("needs_attention", f"Automation error: {exc}")
        finally:
            browser.close()
