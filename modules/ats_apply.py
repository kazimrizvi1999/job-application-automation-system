"""
ATS form filler for jobs a human has already approved (swipe right).

Supports Greenhouse and Lever application forms via Playwright. Never submits if a
CAPTCHA is present or a required question cannot be answered from the user's saved
profile — those return "needs_attention" so the user finishes them by hand.
Reports "applied" only after a confirmation page is seen.
"""

import logging
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    sync_playwright = None
    PWTimeout = Exception

from datetime import datetime, timedelta, timezone

try:
    from modules import mail_codes
except Exception:  # pragma: no cover
    import mail_codes  # type: ignore

logger = logging.getLogger(__name__)

# Counts CAPTCHAs a person would have to solve (checkbox widget or challenge popup).
# The small invisible-reCAPTCHA badge that sits in the page corner does not count.
_VISIBLE_CAPTCHA_JS = """
() => {
  let n = 0;
  document.querySelectorAll('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[title*="captcha" i]').forEach(f => {
    if (f.closest('.grecaptcha-badge')) return;
    const cs = getComputedStyle(f), r = f.getBoundingClientRect();
    if (cs.visibility === 'hidden' || cs.display === 'none') return;
    if (r.width >= 150 && r.height >= 40) n++;
  });
  document.querySelectorAll('.g-recaptcha, .h-captcha, [data-sitekey]').forEach(e => {
    if ((e.getAttribute('data-size') || '').toLowerCase() === 'invisible') return;
    if (e.closest('.grecaptcha-badge')) return;
    const r = e.getBoundingClientRect();
    if (r.width >= 150 && r.height >= 40) n++;
  });
  return n;
}
"""

_PICK_RESUME_JS = """
() => {
  const inputs = Array.from(document.querySelectorAll('input[type=file]'));
  const text = el => {
    let t = (el.getAttribute('aria-label') || '') + ' ' + (el.id || '') + ' ' + (el.name || '');
    const l = el.id && document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
    if (l) t += ' ' + l.innerText;
    const box = el.closest('.field, .application-question, fieldset, [class*="upload"], [class*="resume"], section, div');
    if (box) t += ' ' + box.innerText.slice(0, 120);
    return t.toLowerCase();
  };
  const scored = inputs.map((el, i) => {
    const t = text(el);
    let score = 0;
    if (/resume|\bcv\b|curriculum/.test(t)) score += 2;
    if (/cover|autofill|auto-fill|linkedin/.test(t)) score -= 3;
    return { i, score };
  });
  scored.sort((a, b) => b.score - a.score);
  return scored.length && scored[0].score > 0 ? scored[0].i : (inputs.length === 1 ? 0 : -1);
}
"""

_COMBO_FILLED_JS = """
el => {
  const box = el.closest('[class*="select__control"]') || el.closest('div[class*="select"]') || el.parentElement;
  return !!(box && box.querySelector('[class*="single-value"], [class*="singleValue"]'));
}
"""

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
    const f = el.closest('.application-question, fieldset, .field') || el.closest('div');
    if (f) { const l = f.querySelector('label, legend, .application-label'); if (l) t = l.innerText; }
  }
  t = (t || '').trim();
  const required = el.required || el.getAttribute('aria-required') === 'true' || /\\*|required/i.test(t);
  return { label: t, required: required };
}
"""

# (label regex, profile key) — first match wins
_RULES = [
    (r"current student|currently enrolled|enrolled in",               "is_student"),
    # "authorized to work ... WITHOUT sponsorship" is the inverse of "I need sponsorship".
    (r"without (the )?(need for )?(visa |employer )?sponsorship|not require (visa )?sponsorship|no sponsorship", "authorized_no_sponsorship"),
    (r"\bgpa\b|grade point|academic score",                      "gpa"),
    (r"expect(ed)? to graduate|when do you graduate|graduation date|expected graduation|date of graduation", "grad_date"),
    (r"pronoun",                                 "pronouns"),
    (r"are you a (u\.?s\.?|united states|american) ?citizen",       "us_citizen"),
    (r"citizenship status|country of citizenship|^citizenship", "citizenship"),
    (r"(have you|did you).{0,25}(worked|interviewed|applied|been employed)|previously (worked|interviewed|applied)", "prior_employer"),
    (r"level of education|education level",     "degree"),
    (r"home address|street address|mailing address|residential address|legal address|^address", "address"),
    (r"\bzip\b|postal",                          "zip"),
    (r"country.{0,30}reside|reside.{0,30}country", "country"),
    (r"ending your internship|internship end|end of (your )?internship", "internship_end"),
    (r"on-?site|in[- ]office|office location|days (per|a|each) week|work from (the )?office|hybrid", "onsite"),
    (r"start date.*month|start month",           "start_month"),
    (r"start date.*year|start year",             "start_year"),
    (r"end date.*month|end month",               "end_month"),
    (r"end date.*year|end year",                 "end_year"),
    (r"^school|university|college|institution",  "school"),
    (r"^degree",                                 "degree"),
    (r"discipline|major|field of study",         "discipline"),
    (r"shareable link|link to your",             "share_link"),
    (r"currently located|where are you (located|based)", "location"),
    (r"how did you hear|where did you (hear|find|learn)", "hear_about"),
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
    (r"start date|when can you start|availab|able to join|when can you join",   "start_date"),
    (r"sponsor",                                 "require_sponsorship"),
    (r"authori[sz]ed|legally|work authori[sz]ation", "work_authorization"),
    (r"relocat",                                 "relocate"),
    (r"racial|race\b|ethnic",                    "ethnicity"),
    (r"gender",                                  "gender"),
    (r"veteran",                                 "veteran"),
    (r"disabilit",                               "disability"),
    (r"\bstate\b|province",                      "state"),
    (r"\bcity\b|location",                       "location"),
    (r"^country|country of residence|country code", "country"),
]


@dataclass
class ApplyResult:
    status: str            # applied | dry_run | needs_attention
    notes: str = ""
    screenshot: bytes | None = None
    # Questions the bot could not answer: [{label, kind, options, required}]. The user answers
    # them in the Applications tab and the job is re-run with those answers.
    questions: list = field(default_factory=list)


def detect_ats(url: str) -> str | None:
    host = urlparse(url).netloc.lower()
    if "greenhouse.io" in host:
        return "greenhouse"
    if "lever.co" in host:
        return "lever"
    return None


_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]


def _month_year(text: str) -> tuple[str, str]:
    """'Aug 2023' / 'August 2023' / '08/2023' -> ('August', '2023'); missing parts -> ''."""
    t = (text or "").strip()
    year = (re.search(r"(19|20)\d{2}", t) or [""])[0] if re.search(r"(19|20)\d{2}", t) else ""
    month = ""
    m = re.search(r"[A-Za-z]{3,9}", t)
    if m:
        for name in _MONTHS:
            if name.lower().startswith(m.group(0).lower()[:3]):
                month = name
                break
    if not month:
        n = re.match(r"\s*(\d{1,2})\s*[/-]", t)
        if n and 1 <= int(n.group(1)) <= 12:
            month = _MONTHS[int(n.group(1)) - 1]
    return month, year


def _degree_level(text: str) -> str:
    t = (text or "").lower()
    if re.search(r"master|\bm\.?s\b|\bm\.?eng|\bmba\b", t):
        return "Master"
    if re.search(r"bachelor|\bb\.?s\b|\bb\.?a\b|\bb\.?tech", t):
        return "Bachelor"
    if re.search(r"ph\.?d|doctor", t):
        return "Doctor"
    if re.search(r"associate", t):
        return "Associate"
    return text or ""


def build_profile(resume_master: dict, answers: dict) -> dict:
    resume_master = resume_master or {}
    contact = resume_master.get("contact", {}) or {}
    answers = answers or {}
    full = (answers.get("full_name") or contact.get("name", "") or "").strip()
    parts = full.split()
    addr = answers.get("address", {}) or {}
    city = answers.get("city") or addr.get("city") or ""
    state = answers.get("state") or addr.get("state") or ""
    edu = (resume_master.get("education") or [{}])[0] or {}
    degree_text = answers.get("degree") or edu.get("degree", "") or ""
    discipline = answers.get("discipline") or ""
    if not discipline:
        m = re.search(r"\bin\s+([A-Za-z &/,-]+)$", edu.get("degree", "") or "")
        discipline = m.group(1).strip() if m else ""
    dates = re.split(r"\s*[–—-]\s*|\s+to\s+", edu.get("dates", "") or "", maxsplit=1)
    s_text = answers.get("edu_start") or (dates[0] if dates else "")
    e_text = answers.get("edu_end") or (dates[1] if len(dates) > 1 else "")
    s_month, s_year = _month_year(s_text)
    e_month, e_year = _month_year(e_text)
    github = answers.get("github") or contact.get("github", "") or ""
    website = contact.get("website") or contact.get("portfolio", "") or ""
    linkedin = answers.get("linkedin") or contact.get("linkedin", "") or ""
    return {
        "school":              answers.get("school") or edu.get("institution", "") or "",
        "degree":              _degree_level(degree_text),
        "discipline":          discipline,
        "start_month": s_month, "start_year": s_year,
        "end_month":   e_month, "end_year":   e_year,
        "is_student":          answers.get("is_student", ""),
        "hear_about":          "Other",
        "authorized_no_sponsorship": {"yes": "No", "no": "Yes"}.get(
            str(answers.get("require_sponsorship", "")).strip().lower(), ""),
        "share_link":          github or website or linkedin,
        "first_name":          parts[0] if parts else "",
        "last_name":           " ".join(parts[1:]) if len(parts) > 1 else "",
        "full_name":           full,
        "email":               contact.get("email", ""),
        "phone":               answers.get("phone") or contact.get("phone", ""),
        "linkedin":            linkedin,
        "github":              github,
        "website":             website,
        "current_company":     "",
        "location":            ", ".join(x for x in (city, state) if x),
        "address":             answers.get("home_address", ""),
        "zip":                 answers.get("zip", ""),
        "state":               state,
        "gpa":                 str(answers.get("gpa", "")),
        "grad_date":           answers.get("expected_graduation") or " ".join(x for x in (e_month, e_year) if x),
        "pronouns":            answers.get("pronouns", ""),
        "us_citizen":          answers.get("us_citizen", ""),
        "citizenship":         answers.get("citizenship_status", ""),
        "prior_employer":      answers.get("prior_employer", ""),
        "internship_end":      answers.get("internship_end", ""),
        "country":             answers.get("country") or "United States",
        "salary":              str(answers.get("expected_salary", "")),
        "start_date":          answers.get("start_availability", ""),
        "require_sponsorship": answers.get("require_sponsorship", ""),
        "work_authorization":  answers.get("work_authorization", ""),
        "relocate":            answers.get("willing_to_relocate", ""),
        "onsite":              answers.get("willing_onsite", ""),
        "gender":              answers.get("gender") or "Decline to self-identify",
        "ethnicity":           answers.get("ethnicity") or "Decline to self-identify",
        "veteran":             answers.get("veteran_status") or "Decline to self-identify",
        "disability":          answers.get("disability_status") or "Decline to self-identify",
    }


def _norm_label(label: str) -> str:
    """Stable key for a question: lowercase, no asterisks/punctuation noise, single spaces."""
    t = re.sub(r"[\u2731*]", " ", (label or "").lower())
    t = re.sub(r"[^a-z0-9?' ]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:200]


def _answer_for(label: str, profile: dict) -> str | None:
    # An answer the user typed for this exact question wins over the generic rules.
    saved = (profile.get("_bank") or {}).get(_norm_label(label))
    if saved:
        return saved
    low = label.lower()
    for pattern, key in _RULES:
        if re.search(pattern, low):
            return profile.get(key, "") or None
    return None


_PLAIN_DEGREE = {"master", "bachelor", "doctor", "associate"}


def _plain_degree_index(texts: list[str], wanted: str) -> int | None:
    """For 'Master' prefer the plain "Master's Degree" over e.g. 'Master of Business Administration'."""
    w = wanted.strip().lower()
    if w not in _PLAIN_DEGREE:
        return None
    for i, t in enumerate(texts):
        if re.fullmatch(rf"{w}(?:'|\u2019)?s?(?: degree)?", t.strip().lower()):
            return i
    return None


def _select_option(select_el, wanted: str) -> bool:
    options = select_el.evaluate("el => Array.from(el.options).map(o => o.text.trim())")
    w = wanted.lower()
    di = _plain_degree_index(options, wanted)
    if di is not None:
        select_el.select_option(label=options[di])
        return True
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


_DECLINE_RE = re.compile(r"decline|prefer not|do not wish|don't wish|choose not", re.I)


def _fill_combobox(page, el, wanted: str) -> bool:
    """Operate a React-select style dropdown: open, type to filter, click the best option."""
    is_decline = wanted.lower().startswith(("prefer", "i don't wish", "decline"))
    typed = "Decline" if is_decline else wanted.split(",")[0].strip()
    try:
        el.click()
        el.press_sequentially(typed, delay=40)
        options = page.locator('[role="option"]:visible:not(.iti__country)')
        options.first.wait_for(state="visible", timeout=5000)
        page.wait_for_timeout(300)
        texts = [t.strip() for t in options.all_inner_texts()]
        pick = _plain_degree_index(texts, wanted)
        for i, t in enumerate(texts if pick is None else []):
            tl, wl = t.lower(), wanted.lower()
            if (is_decline and _DECLINE_RE.search(t)) or tl == wl or tl.startswith(typed.lower()):
                pick = i
                break
        if pick is None:
            for i, t in enumerate(texts):
                if typed.lower() in t.lower():
                    pick = i
                    break
        if pick is None:
            raise ValueError("no matching option")
        options.nth(pick).click()
        page.wait_for_timeout(250)
        return bool(el.evaluate(_COMBO_FILLED_JS))
    except Exception:
        try:
            el.press("Escape")
        except Exception:
            pass
        return False


def _combo_options(page, el) -> list[str]:
    """Open a React-select style dropdown just long enough to read its options."""
    try:
        el.click()
        page.wait_for_timeout(500)
        texts = [t.strip() for t in page.locator('[role="option"]:visible:not(.iti__country)').all_inner_texts()]
        el.press("Escape")
        return [t for t in texts if t][:60]
    except Exception:
        return []


def _fill_form(page, profile: dict, collect: list | None = None) -> list[str]:
    """Fill every visible empty field we can answer. Returns labels of required fields we could not.

    If `collect` is given, a {label, kind, options, required} dict is appended for each one.
    """
    unresolved: list[str] = []
    controls = page.locator(
        "form input:not([type=hidden]):not([type=file]):not([type=submit])"
        ":not([type=checkbox]):not([type=radio]):not([role=combobox]):not([aria-hidden=true]), "
        "form textarea:not([aria-hidden=true]), form select:not([aria-hidden=true])"
    ).all()
    combos = page.locator("form input[role=combobox]:not(.iti__search-input)").all()
    for el in combos:
        try:
            if not el.is_visible() or el.evaluate(_COMBO_FILLED_JS):
                continue
            info = el.evaluate(_FIELD_INFO_JS)
            label, required = info["label"], info["required"]
            answer = _answer_for(label, profile) if label else None
            if answer and _fill_combobox(page, el, answer):
                continue
            # "Select 'Other' if your institution is not listed" style questions.
            if answer and re.search(r"\bother\b.*(not listed|isn.t listed)|not listed", label, re.I):
                if _fill_combobox(page, el, "Other"):
                    continue
            if required:
                unresolved.append(label or "(unlabeled required dropdown)")
                if collect is not None and label:
                    collect.append({"label": label, "kind": "select", "required": True,
                                    "options": _combo_options(page, el)})
        except Exception as exc:
            logger.debug("Combobox skipped: %s", exc)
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
                if collect is not None and label:
                    tag = el.evaluate("e => e.tagName")
                    opts = el.evaluate("e => Array.from(e.options).map(o => o.text.trim()).filter(Boolean)") \
                        if is_select else []
                    collect.append({"label": label, "required": True, "options": opts[:60],
                                    "kind": "select" if is_select else ("textarea" if tag == "TEXTAREA" else "text")})
        except Exception as exc:
            logger.debug("Field skipped: %s", exc)
    return unresolved


_CHOICE_GROUPS_JS = """
() => {
  const groups = {};
  const all = Array.from(document.querySelectorAll('form input[type=radio], form input[type=checkbox]'));
  all.forEach((el, idx) => {
    const kind = el.type;
    const key = kind + ':' + (el.name || ('anon-' + idx));
    const g = groups[key] = groups[key] || { kind, inputs: [], checked: false, required: false, label: '' };
    g.inputs.push(idx);
    if (el.checked) g.checked = true;
    if (el.required || el.getAttribute('aria-required') === 'true') g.required = true;
    const own = (() => {
      const l = (el.id && document.querySelector('label[for="' + CSS.escape(el.id) + '"]')) || el.closest('label');
      return ((l && l.innerText) || el.getAttribute('aria-label') || el.value || '').trim();
    })();
    g.options = g.options || [];
    g.options.push(own);
    if (!g.label) {
      const f = el.closest('fieldset, .field, .application-question, [role=group], [role=radiogroup]');
      if (f) {
        const cands = Array.from(f.querySelectorAll('legend, .application-label, label'))
          .filter(c => !c.contains(el) && !(c.htmlFor && f.querySelector('#' + CSS.escape(c.htmlFor)) && c.htmlFor && all.some(a => a.id === c.htmlFor)));
        const c = cands.find(x => (x.innerText || '').trim());
        if (c) g.label = c.innerText.trim();
      }
      if (!g.label) g.label = el.name || '';
    }
  });
  return Object.values(groups)
    .filter(g => g.kind === 'radio' || g.inputs.length >= 2)
    .map(g => ({ ...g, required: g.required || /\\*|\u2731|required/i.test(g.label) }));
}
"""


def _fill_choice_groups(page, profile: dict, collect: list | None = None) -> list[str]:
    """Answer radio and checkbox groups from the profile/answer bank; report required ones left open."""
    left: list[str] = []
    try:
        groups = page.evaluate(_CHOICE_GROUPS_JS)
    except Exception:
        return left
    boxes = page.locator("form input[type=radio], form input[type=checkbox]")
    for g in groups:
        if g["checked"] or not g["required"]:
            continue
        label, options = g["label"], g["options"]
        answer = _answer_for(label, profile) if label else None
        picked = False
        if answer:
            wanted = [a.strip().lower() for a in re.split(r"\s*\|\s*", answer) if a.strip()]
            if g["kind"] == "radio":
                wanted = wanted[:1]
            for w in wanted:
                for pos, text in enumerate(options):
                    t = text.strip().lower()
                    if t and (t == w or t.startswith(w) or (len(w) > 3 and w in t)):
                        try:
                            boxes.nth(g["inputs"][pos]).check(force=True)
                            picked = True
                        except Exception:
                            pass
                        break
        if not picked:
            left.append(label)
            if collect is not None and label:
                collect.append({"label": label, "required": True, "options": [o for o in options if o][:60],
                                "kind": "radio" if g["kind"] == "radio" else "checkbox"})
    return left


def _confirmed(page, ats: str) -> bool:
    url = page.url.lower()
    body = page.inner_text("body").lower() if page.locator("body").count() else ""
    if ats == "greenhouse":
        return "confirmation" in url or any(
            s in body for s in ("thank you for applying", "application has been received",
                                "application has been submitted"))
    return url.rstrip("/").endswith("/thanks") or any(
        s in body for s in ("application submitted", "thanks for applying"))


def _enter_security_code(page, code: str) -> bool:
    """Type an emailed Greenhouse security code into the form and resubmit."""
    field = page.locator(
        'input[aria-label*="security code" i], input[placeholder*="security code" i], '
        'input[name*="security" i], input[id*="security" i]').first
    try:
        if field.count() and field.is_visible():
            field.fill(code)
        else:                                   # segmented one-character boxes
            boxes = page.locator("input[maxlength='1']:visible")
            if boxes.count() < 4:
                return False
            boxes.first.click()
            page.keyboard.type(code, delay=60)
        page.wait_for_timeout(500)
        page.locator('button[type=submit], input[type=submit], #btn-submit').first.click()
        return True
    except Exception:
        logger.warning("Could not enter the security code")
        return False


def apply_to_job(url: str, profile: dict, resume_path: str, dry_run: bool = True) -> ApplyResult:
    if sync_playwright is None:
        return ApplyResult("needs_attention", "Playwright is not installed on this worker.")
    ats = detect_ats(url)
    if not ats:
        return ApplyResult("needs_attention", "Unsupported application site — apply manually.")
    if ats == "lever" and not url.rstrip("/").endswith("/apply"):
        url = url.rstrip("/") + "/apply"

    with sync_playwright() as pw:
        # Low-memory launch: the apply worker has only 512MB and a heavy page used to get it OOM-killed.
        browser = pw.chromium.launch(headless=True, args=[
            "--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions",
            "--disable-background-networking", "--disable-sync", "--mute-audio",
            "--no-zygote", "--renderer-process-limit=1",
            "--js-flags=--max-old-space-size=256",
        ])
        ctx = browser.new_context(viewport={"width": 1280, "height": 1200})
        # Skip video/audio/fonts and analytics: not needed to fill a form, and they cost memory.
        ctx.route("**/*", lambda r: r.abort() if (
            r.request.resource_type in ("media", "font")
            or re.search(r"(googletagmanager|google-analytics|doubleclick|hotjar|segment\.io|fullstory|intercom|facebook\.net|linkedin\.com/px)",
                         r.request.url)) else r.continue_())
        page = ctx.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_selector("form", timeout=20000)
            page.wait_for_timeout(1500)   # let the form hydrate before touching it

            idx = page.evaluate(_PICK_RESUME_JS)
            resume_ok = False
            if idx >= 0:
                page.locator("input[type=file]").nth(idx).set_input_files(resume_path)
                name = os.path.basename(resume_path)
                for _ in range(15):          # uploads finish asynchronously; filename shows when done
                    page.wait_for_timeout(1000)
                    if page.get_by_text(name, exact=False).count() > 0:
                        resume_ok = True
                        break

            questions: list = []
            unresolved = _fill_form(page, profile, questions) + _fill_choice_groups(page, profile, questions)
            if not resume_ok:
                unresolved.insert(0, "Résumé upload did not register")
            shot = page.screenshot(full_page=True)

            if page.evaluate(_VISIBLE_CAPTCHA_JS):
                return ApplyResult("needs_attention", "A CAPTCHA is on this form — finish it by hand.", shot)
            if unresolved:
                seen, uniq = set(), []
                for q in questions:
                    k = _norm_label(q["label"])
                    if k and k not in seen:
                        seen.add(k)
                        uniq.append(q)
                return ApplyResult("needs_attention",
                                   "Needs your answer: " + "; ".join(dict.fromkeys(unresolved))[:500], shot, uniq)
            if dry_run:
                return ApplyResult("dry_run", "Dry run — form filled, nothing submitted.", shot)

            page.locator('button[type=submit], input[type=submit], #btn-submit').first.click()
            # The click only starts the submission: wait for the confirmation page (it can
            # take several seconds) rather than screenshotting the still-disabled form.
            confirmed = False
            clicked_at = datetime.now(timezone.utc)
            code_tried = False
            for _ in range(30):
                page.wait_for_timeout(1000)
                try:
                    if _confirmed(page, ats):
                        confirmed = True
                        break
                    if page.evaluate(_VISIBLE_CAPTCHA_JS):
                        break
                    if not code_tried and ats == "greenhouse" and mail_codes.configured() and \
                            "security code" in page.inner_text("body").lower():
                        code_tried = True
                        code = mail_codes.fetch_security_code(clicked_at - timedelta(seconds=30))
                        if code and _enter_security_code(page, code):
                            clicked_at = datetime.now(timezone.utc)
                            continue
                        break
                except Exception:
                    continue   # page is navigating; look again
            shot = page.screenshot(full_page=True)
            if confirmed:
                return ApplyResult("applied", "Confirmation page seen.", shot)
            if page.evaluate(_VISIBLE_CAPTCHA_JS):
                return ApplyResult("needs_attention", "A CAPTCHA challenge appeared on submit — finish it by hand.", shot)
            try:
                body = page.inner_text("body").lower()
            except Exception:
                body = ""
            if "security code" in body or "verification code" in body:
                why = ("the application mailbox did not receive the code in time"
                       if mail_codes.configured() else "no application mailbox is configured")
                return ApplyResult("needs_attention",
                                   f"NOT submitted: Greenhouse emailed a security code and {why}. "
                                   "Apply by hand on the posting (a new code will be emailed).", shot)
            return ApplyResult("needs_attention",
                               "Clicked Submit but no confirmation page appeared within 30s. It may or may not "
                               "have gone through — check your email for a confirmation from the employer "
                               "before applying again.", shot)
        except PWTimeout:
            return ApplyResult("needs_attention", "The application page timed out or changed layout.")
        except Exception as exc:
            logger.exception("ATS apply failed")
            return ApplyResult("needs_attention", f"Automation error: {exc}")
        finally:
            browser.close()
