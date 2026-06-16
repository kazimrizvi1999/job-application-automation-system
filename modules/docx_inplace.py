"""
In-place DOCX resume editor.

Downloads the user's original DOCX from Supabase Storage, then replaces
only text content (summary, bullets, titles) while leaving every run's
font, size, bold, italic, color, and spacing untouched.

Strategy:
- Build a text → paragraph index from the original DOCX.
- For each tailored field, fuzzy-match to find the right paragraph.
- Replace text by putting new content on the first run and clearing the rest
  (preserving the first run's formatting as the paragraph's style).
- Fall back to the from-scratch DOCX builder if anything fails.
"""

import io
import logging
from difflib import SequenceMatcher

logger = logging.getLogger(__name__)

_MATCH_THRESHOLD = 0.55  # minimum similarity to accept a paragraph match


# ── Text helpers ──────────────────────────────────────────────────────────────

def _para_text(para) -> str:
    return "".join(r.text for r in para.runs).strip()


def _similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


def _find_best_match(index: list, target: str, threshold: float = _MATCH_THRESHOLD):
    """Return (paragraph, score) for the closest match above threshold."""
    if not target:
        return None, 0.0
    best_score, best_para = 0.0, None
    for text, para in index:
        score = _similarity(text, target)
        if score > best_score:
            best_score, best_para = score, para
    if best_score >= threshold:
        return best_para, best_score
    return None, best_score


def _replace_para_text(para, new_text: str) -> None:
    """
    Replace the text of a paragraph while keeping run-level formatting.
    All new text goes on the first non-empty run; remaining runs are cleared.
    """
    runs = para.runs
    if not runs:
        para.add_run(new_text)
        return

    # Find first run that currently has text (it carries the primary style)
    primary = next((r for r in runs if r.text.strip()), runs[0])
    primary.text = new_text

    # Clear all other runs
    for r in runs:
        if r is not primary:
            r.text = ""


# ── Index builder ─────────────────────────────────────────────────────────────

def _build_index(doc) -> list:
    """Return [(text, paragraph), ...] for every non-empty paragraph."""
    result = []
    for para in doc.paragraphs:
        t = _para_text(para)
        if t:
            result.append((t, para))
    return result


# ── Download original DOCX from Supabase Storage ─────────────────────────────

def _download_original_docx(user_id: str) -> bytes | None:
    """
    Fetch the user's uploaded resume from Supabase Storage.
    Returns raw bytes if a DOCX was found, None otherwise.
    """
    import os
    try:
        from supabase import create_client
        client = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_KEY"])
        bucket = client.storage.from_("resumes")

        # Try docx first, then doc
        for ext in ("docx", "doc"):
            path = f"{user_id}/resume.{ext}"
            try:
                data = bucket.download(path)
                if data:
                    logger.info("Downloaded original DOCX for user %s (%d bytes)", user_id, len(data))
                    return data
            except Exception:
                pass
    except Exception as e:
        logger.warning("Could not download original DOCX: %s", e)
    return None


# ── Main entry point ──────────────────────────────────────────────────────────

def edit_docx_inplace(original_bytes: bytes, tailored: dict, master: dict) -> bytes:
    """
    Replace text in the original DOCX with tailored content.
    Returns new DOCX bytes. Raises on hard failure (caller should fall back).
    """
    from docx import Document

    doc = Document(io.BytesIO(original_bytes))
    index = _build_index(doc)
    replaced = 0

    def _try_replace(orig_text: str, new_text: str, label: str = "") -> bool:
        nonlocal replaced
        if not orig_text or not new_text or orig_text.strip() == new_text.strip():
            return False
        para, score = _find_best_match(index, orig_text)
        if para:
            _replace_para_text(para, new_text)
            replaced += 1
            logger.debug("Replaced %s (score=%.2f): %.60s…", label, score, new_text)
            return True
        logger.debug("No match for %s (best=%.2f): %.60s", label, score, orig_text[:60])
        return False

    # ── Summary ──────────────────────────────────────────────────────────────
    orig_summary = master.get("summary_seed") or master.get("summary", "")
    new_summary  = tailored.get("summary") or tailored.get("summary_seed", "")
    _try_replace(orig_summary, new_summary, "summary")

    # ── Experience bullets ────────────────────────────────────────────────────
    orig_exps = master.get("experience", [])
    new_exps  = tailored.get("experience", orig_exps)
    for i, (orig_exp, new_exp) in enumerate(zip(orig_exps, new_exps)):
        # Title (only replace if tailoring changed it via honest_title_alts)
        if orig_exp.get("title", "") != new_exp.get("title", ""):
            _try_replace(orig_exp.get("title", ""), new_exp.get("title", ""),
                         f"exp[{i}].title")

        # Bullets — match each original bullet to a paragraph and swap text
        for j, (ob, nb) in enumerate(zip(orig_exp.get("bullets", []),
                                          new_exp.get("bullets", []))):
            _try_replace(ob, nb, f"exp[{i}].bullet[{j}]")

    # ── Project bullets ───────────────────────────────────────────────────────
    orig_projs = master.get("projects", [])
    new_projs  = tailored.get("projects", orig_projs)
    for i, (op, np_) in enumerate(zip(orig_projs, new_projs)):
        for j, (ob, nb) in enumerate(zip(op.get("bullets", []),
                                          np_.get("bullets", []))):
            _try_replace(ob, nb, f"proj[{i}].bullet[{j}]")

    logger.info("In-place DOCX edit complete: %d/%d paragraphs replaced",
                replaced, len(index))

    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
