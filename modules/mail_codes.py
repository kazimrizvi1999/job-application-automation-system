"""
Read emailed security codes from a DEDICATED application mailbox.

Some Greenhouse boards email a code that must be typed into the form before an
application is accepted. The bot applies with the application mailbox's address and
reads only that mailbox, never the user's personal email.

Configuration (environment, set on the apply worker; never logged):
  APPLY_MAIL_ADDRESS       address used on applications and read here
  APPLY_MAIL_APP_PASSWORD  IMAP app password for that mailbox
  APPLY_MAIL_IMAP_HOST     optional, default imap.gmail.com

Safety: the mailbox is opened read-only, only Greenhouse security-code messages are
looked at, and nothing is deleted, marked or forwarded.
"""
from __future__ import annotations

import email
import imaplib
import logging
import os
import re
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timedelta, timezone
from html import unescape

logger = logging.getLogger(__name__)

_SENDER_RE = re.compile(r"greenhouse-mail\.io", re.I)
_SUBJECT_RE = re.compile(r"security code", re.I)


def configured() -> bool:
    return bool(os.getenv("APPLY_MAIL_ADDRESS") and os.getenv("APPLY_MAIL_APP_PASSWORD"))


def application_address() -> str:
    return os.getenv("APPLY_MAIL_ADDRESS", "").strip()


def extract_code(text: str) -> str | None:
    """Pull the code out of a Greenhouse 'security code' email body."""
    t = unescape(re.sub(r"<[^>]+>", " ", text or ""))
    t = re.sub(r"\s+", " ", t)
    m = re.search(r"security code field on your application:?\s*([A-Za-z0-9]{4,12})\b", t, re.I)
    if m:
        return m.group(1)
    # Fallback: a standalone token that contains a digit, right after the word 'code'.
    for tok in re.findall(r"\b([A-Za-z0-9]{6,10})\b", t.split("code", 1)[-1]):
        if any(c.isdigit() for c in tok):
            return tok
    return None


def _body(msg) -> str:
    parts = []
    for part in msg.walk():
        if part.get_content_type() in ("text/plain", "text/html"):
            try:
                parts.append(part.get_payload(decode=True).decode(
                    part.get_content_charset() or "utf-8", errors="replace"))
            except Exception:
                continue
    return "\n".join(parts)


def fetch_security_code(not_before: datetime, company_hint: str = "", timeout: int = 75) -> str | None:
    """Poll the application mailbox for a fresh Greenhouse security code.

    `not_before` (timezone-aware) filters out older codes. `company_hint` (e.g. 'SingleStore')
    prefers the message whose subject names that company. Returns None if nothing arrives.
    """
    if not configured():
        return None
    host = os.getenv("APPLY_MAIL_IMAP_HOST", "imap.gmail.com")
    deadline = time.time() + timeout
    hint = (company_hint or "").lower()
    while time.time() < deadline:
        try:
            box = imaplib.IMAP4_SSL(host)
            box.login(application_address(), os.getenv("APPLY_MAIL_APP_PASSWORD", ""))
            box.select("INBOX", readonly=True)
            since = (not_before - timedelta(days=1)).strftime("%d-%b-%Y")
            _, data = box.search(None, "SINCE", since, "FROM", '"greenhouse-mail.io"')
            best = None
            for num in reversed(data[0].split()[-15:]):
                _, raw = box.fetch(num, "(RFC822)")
                msg = email.message_from_bytes(raw[0][1])
                if not (_SENDER_RE.search(msg.get("From", "")) and _SUBJECT_RE.search(msg.get("Subject", ""))):
                    continue
                try:
                    sent = parsedate_to_datetime(msg.get("Date"))
                    if sent.tzinfo is None:
                        sent = sent.replace(tzinfo=timezone.utc)
                except Exception:
                    continue
                if sent < not_before:
                    continue
                code = extract_code(_body(msg))
                if not code:
                    continue
                named = hint and hint in msg.get("Subject", "").lower()
                if named:
                    box.logout()
                    return code
                best = best or code
            box.logout()
            if best:
                return best
        except Exception as exc:   # never include credentials in logs
            logger.warning("Mailbox check failed: %s", type(exc).__name__)
        time.sleep(4)
    return None
