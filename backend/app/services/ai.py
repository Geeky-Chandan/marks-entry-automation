"""Claude-powered assistance.

The AI never writes marks on its own authority. Every feature here produces a
*suggestion* that flows into the existing pipeline, where the rule-based
validator, the matcher and a human approval still decide what reaches the
portal:

* suggest_column_map  - reads unfamiliar header rows the heuristics miss
* extract_sheet       - reads a photo / scan / PDF of a mark sheet into rows
* advise_row          - second opinion on a record held for review
* batch_insights      - plain-language summary of a batch for the approver
* suggest_locator     - proposes a locator when a portal page changed and every
                        profile candidate for an element failed (self-healing)

Credentials come from the Anthropic SDK's normal resolution (ANTHROPIC_API_KEY
or an `ant auth login` profile). With none available, or with AI switched off
in Settings, every call raises AIUnavailable and callers fall back to the
deterministic path.
"""
import base64
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import AI_MODEL
from . import settings_store

logger = logging.getLogger("marks-entry.ai")

FALLBACK_BETA = "server-side-fallback-2026-07-01"

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif"}
PDF_TYPE = "application/pdf"
SCANNABLE_EXTENSIONS = tuple(IMAGE_TYPES) + (".pdf",)
MAX_SCAN_BYTES = 20 * 1024 * 1024


class AIUnavailable(RuntimeError):
    """AI is switched off or has no credentials."""


class AIError(RuntimeError):
    """The model call failed or returned nothing usable."""


# --------------------------------------------------------------- plumbing
def _has_credentials() -> bool:
    if os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"):
        return True
    if os.getenv("ANTHROPIC_PROFILE") or os.getenv("ANTHROPIC_FEDERATION_RULE_ID"):
        return True
    config_home = Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config"))
    return (config_home / "anthropic").is_dir()


def status(db: Session) -> Dict[str, Any]:
    enabled = settings_store.get_bool_setting(db, "ai_enabled", True)
    try:
        import anthropic  # noqa: F401
        sdk = True
    except ImportError:
        sdk = False
    credentials = _has_credentials()
    reason = ""
    if not enabled:
        reason = "AI assistance is switched off in Settings."
    elif not sdk:
        reason = "The 'anthropic' package is not installed in the backend environment."
    elif not credentials:
        reason = ("No Claude API credentials found. Run `ant auth login` on the server "
                  "or set ANTHROPIC_API_KEY in backend/.env, then restart.")
    return {
        "available": enabled and sdk and credentials,
        "enabled": enabled,
        "sdk_installed": sdk,
        "credentials": credentials,
        "model": settings_store.get_setting(db, "ai_model", AI_MODEL) or AI_MODEL,
        "reason": reason,
    }


def _client_and_model(db: Session, timeout: float = 300.0, max_retries: int = 2):
    info = status(db)
    if not info["available"]:
        raise AIUnavailable(info["reason"])
    import anthropic
    return anthropic.Anthropic(timeout=timeout, max_retries=max_retries), info["model"]


def _call(db: Session, *, system: str, content: List[Dict], schema: type,
          effort: str = "low", max_tokens: int = 16000, timeout: float = 300.0,
          max_retries: int = 2):
    """One structured-output request. Returns a validated `schema` instance.

    `timeout` bounds each HTTP attempt and the SDK makes up to `max_retries`
    more attempts (timeouts included), so the worst-case wait is roughly
    timeout x (max_retries + 1) plus backoff.
    """
    import anthropic

    client, model = _client_and_model(db, timeout=timeout, max_retries=max_retries)
    try:
        response = client.beta.messages.parse(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
            output_format=schema,
            output_config={"effort": effort},
            # Server-side fallback: if the model declines on a policy
            # classifier, the API retries on a default fallback model.
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise AIUnavailable("Claude rejected the API credentials. Sign in again with "
                            "`ant auth login` or replace ANTHROPIC_API_KEY.") from exc
    except anthropic.PermissionDeniedError as exc:
        raise AIError(f"The API key cannot use {model}: {exc.message}") from exc
    except anthropic.NotFoundError as exc:
        raise AIError(f"Model '{model}' was not found. Check the AI model in Settings.") from exc
    except anthropic.RateLimitError as exc:
        raise AIError("Claude is rate limiting requests. Try again in a minute.") from exc
    except anthropic.BadRequestError as exc:
        raise AIError(f"Claude could not process that request: {exc.message}") from exc
    except anthropic.APIStatusError as exc:
        raise AIError(f"Claude returned an error ({exc.status_code}). Try again shortly.") from exc
    except anthropic.APITimeoutError as exc:
        raise AIError(f"Claude did not answer within {timeout:g} s.") from exc
    except anthropic.APIConnectionError as exc:
        raise AIError("Could not reach the Claude API. Check the server's internet "
                      "connection.") from exc

    if response.stop_reason == "refusal":
        raise AIError("Claude declined to process this content.")
    if response.stop_reason == "max_tokens":
        raise AIError("The response was cut off because the document is too long. "
                      "Split it into smaller pages and try again.")
    parsed = response.parsed_output
    if parsed is None:
        raise AIError("Claude did not return a usable answer.")
    logger.info("AI call ok model=%s request=%s in=%s out=%s", response.model,
                getattr(response, "_request_id", ""), response.usage.input_tokens,
                response.usage.output_tokens)
    return parsed


# ---------------------------------------------------------- column mapping
class ColumnMapSuggestion(BaseModel):
    header_row_index: int = Field(description="0-based index of the header row in the sample")
    enrollment: Optional[int] = Field(description="0-based column index, or null if absent")
    name: Optional[int] = Field(description="0-based column index, or null if absent")
    marks: Optional[int] = Field(description="0-based column index, or null if absent")
    confidence: float = Field(description="0-100 confidence in the whole mapping")
    notes: str = Field(description="One sentence on anything ambiguous, else empty")


def suggest_column_map(db: Session, rows: List[List[str]], exam_label: str = "",
                       max_marks: Optional[int] = None) -> Dict[str, Any]:
    sample = [[str(c)[:60] for c in row[:25]] for row in rows[:15]]
    table = "\n".join(f"{i}: " + json.dumps(r, ensure_ascii=False) for i, r in enumerate(sample))
    prompt = (
        "Below are the first rows of a spreadsheet of internal examination marks"
        + (f" for {exam_label}" if exam_label else "")
        + (f" (maximum marks {max_marks})" if max_marks else "")
        + ". Each line is `row index: JSON array of cells`.\n\n"
        f"{table}\n\n"
        "Identify the header row, and the columns holding (a) the student's enrollment/roll/"
        "registration number, (b) the student's name, and (c) the marks to be entered for this "
        "exam. When several numeric columns exist, choose the one that is this exam's marks "
        "(not serial numbers, totals of other exams, or attendance). Use null for a field that "
        "has no column."
    )
    result = _call(db, system="You map spreadsheet columns for an examination office. "
                              "Be precise; never guess a column that is not there.",
                   content=[{"type": "text", "text": prompt}],
                   schema=ColumnMapSuggestion, effort="low", max_tokens=2000)
    mapping = {k: v for k, v in (("enrollment", result.enrollment), ("name", result.name),
                                  ("marks", result.marks)) if v is not None and v >= 0}
    return {"header_row_index": max(0, result.header_row_index), "column_map": mapping,
            "confidence": round(result.confidence, 1), "notes": result.notes}


# ------------------------------------------------------------ sheet scan
class ScannedRow(BaseModel):
    enrollment: str = Field(description="Enrollment/roll number exactly as written; '' if unreadable")
    name: str = Field(description="Student name as written; '' if absent")
    marks: str = Field(description="Marks exactly as written, e.g. '17', '15.5', 'AB'; '' if blank")
    legibility: Literal["clear", "uncertain", "illegible"]
    note: str = Field(description="Why a value is uncertain (overwritten, smudged...), else ''")


class ScannedSheet(BaseModel):
    rows: List[ScannedRow]
    sheet_title: str = Field(description="Any title/course/exam text printed on the sheet")
    warnings: List[str] = Field(description="Problems with the document as a whole")


def media_type_for(filename: str) -> Optional[str]:
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return PDF_TYPE
    return IMAGE_TYPES.get(ext)


def extract_sheet(db: Session, filename: str, content: bytes, exam_label: str,
                  max_marks: int, roster_hint: List[Dict[str, str]]) -> Dict[str, Any]:
    media_type = media_type_for(filename)
    if media_type is None:
        raise ValueError("Upload a photo (JPG, PNG, WEBP) or a PDF of the mark sheet.")
    if len(content) > MAX_SCAN_BYTES:
        raise ValueError("Scans are limited to 20 MB. Lower the resolution or split the PDF.")
    data = base64.standard_b64encode(content).decode("ascii")
    block = ({"type": "document", "source": {"type": "base64", "media_type": PDF_TYPE,
                                                "data": data}}
             if media_type == PDF_TYPE else
             {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                          "data": data}})
    # The roster helps the model read handwriting, but it must transcribe what is
    # on the page, not "correct" it - the matcher does the matching afterwards.
    roster_text = "\n".join(f"{s['enrollment_no']}  {s['name']}" for s in roster_hint[:400])
    prompt = (
        f"This is a mark sheet for {exam_label} (maximum marks {max_marks}).\n"
        "Transcribe every student row, top to bottom, across all pages: enrollment number, "
        "name and marks.\n"
        "Rules:\n"
        "- Copy values exactly as written. Do not correct, round or infer marks.\n"
        "- Write absent students' marks as written (e.g. 'AB', 'A', '-').\n"
        "- If a digit is ambiguous or overwritten, give your best reading, set legibility to "
        "'uncertain' and explain in note.\n"
        "- Skip header, title, signature and total lines.\n\n"
        "For reference only (to help read handwriting, NOT to fill gaps), the enrolled students "
        "are:\n" + roster_text
    )
    result = _call(db, system="You transcribe examination mark sheets for a university exam "
                              "office. Accuracy matters more than completeness: flag anything "
                              "you are not sure of.",
                   content=[block, {"type": "text", "text": prompt}],
                   schema=ScannedSheet, effort="medium", max_tokens=32000)
    return result.model_dump()


# ------------------------------------------------------------- row advice
class RowAdvice(BaseModel):
    action: Literal["accept", "assign", "skip", "absent", "review"]
    student_id: Optional[int] = Field(description="Roster student id to bind, if any")
    confidence: float = Field(description="0-100")
    reasoning: str = Field(description="Two or three sentences a faculty member can check")
    marks_comment: str = Field(description="Any concern about the marks value, else ''")


def advise_row(db: Session, row: Dict[str, Any], candidates: List[Dict[str, Any]],
               exam_label: str, max_marks: int, issues: List[Dict[str, Any]]) -> Dict[str, Any]:
    prompt = (
        f"Exam: {exam_label}, maximum marks {max_marks}.\n"
        f"A record from the uploaded mark sheet (sheet row {row.get('row_number')}):\n"
        f"  enrollment as written: {row.get('raw_enrollment')!r}\n"
        f"  name as written:       {row.get('raw_name')!r}\n"
        f"  marks as written:      {row.get('raw_marks')!r}\n"
        f"Validation issues: {json.dumps(issues, ensure_ascii=False)}\n"
        f"Current automatic match: {json.dumps(row.get('current_match'), ensure_ascii=False)}\n"
        f"Roster candidates (id, enrollment, name, similarity score):\n"
        + "\n".join(f"  id={c['student_id']} {c['enrollment_no']} {c['name']} "
                    f"score={c.get('score')}" for c in candidates)
        + "\n\nDecide what the reviewing faculty member should do:\n"
        "- accept: the current automatic match is right\n"
        "- assign: bind to a different candidate (give student_id)\n"
        "- absent: the student was absent\n"
        "- skip: the row should not be entered (e.g. not a student of this course)\n"
        "- review: not enough evidence; a person must check the physical sheet\n"
        "Weigh Indian naming conventions (initials, surname order, Kumar/Kr, Mohd/Mohammed, "
        "transliteration variants) and common digit slips (O/0, I/1, S/5, transposed digits). "
        "A matching enrollment with a clearly different person's name must NOT be accepted."
    )
    result = _call(db, system="You assist a university exam office in reconciling mark sheet "
                              "records with the official roster. You recommend; a person "
                              "decides. Be conservative.",
                   content=[{"type": "text", "text": prompt}],
                   schema=RowAdvice, effort="medium", max_tokens=4000)
    valid_ids = {c["student_id"] for c in candidates}
    advice = result.model_dump()
    if advice["student_id"] is not None and advice["student_id"] not in valid_ids:
        advice["student_id"] = None
        if advice["action"] in ("accept", "assign"):
            advice["action"] = "review"
    return advice


# --------------------------------------------------------- batch insights
class BatchInsights(BaseModel):
    headline: str = Field(description="One sentence verdict on the batch")
    summary: str = Field(description="Short paragraph for the approving HOD")
    risks: List[str] = Field(description="Specific things to check before approval")
    statistics_comment: str = Field(description="What the marks distribution suggests")
    recommended_actions: List[str]
    ready_for_approval: bool


def batch_insights(db: Session, facts: Dict[str, Any]) -> Dict[str, Any]:
    prompt = (
        "Here are the facts about one uploaded batch of internal examination marks, after "
        "automatic validation and roster matching:\n\n"
        + json.dumps(facts, ensure_ascii=False, indent=1, default=str)
        + "\n\nWrite a briefing for the Head of Department who must approve it before the "
        "marks are entered into the university portal. Cite row numbers where relevant. "
        "Do not invent facts that are not in the data."
    )
    result = _call(db, system="You are an examination quality analyst. Precise, brief, "
                              "no filler.",
                   content=[{"type": "text", "text": prompt}],
                   schema=BatchInsights, effort="medium", max_tokens=8000)
    return result.model_dump()


# -------------------------------------------------------- locator healing
LOCATOR_HTML_LIMIT = 12000
_HTML_NOISE = (
    (re.compile(r"<(script|style|noscript|svg)\b.*?</\1\s*>", re.S | re.I), ""),
    (re.compile(r"<!--.*?-->", re.S), ""),
    (re.compile(r"\s+"), " "),
)


class LocatorSuggestion(BaseModel):
    candidates: List[str] = Field(
        description="Up to 3 locator candidates, most robust first, in the profile syntax")
    reasoning: str = Field(description="One sentence on which element was chosen and why")


def _compact_html(html: str) -> str:
    """Strip scripts, styles and comments, collapse whitespace, cap the length."""
    for pattern, replacement in _HTML_NOISE:
        html = pattern.sub(replacement, html)
    return html.strip()[:LOCATOR_HTML_LIMIT]


# The locator healer runs inside a portal run, so it must answer quickly or
# not at all: one attempt, bounded, and no SDK retries on top.
LOCATOR_TIMEOUT_SECONDS = 20.0


def suggest_locator(db: Session, element_key: str, description: str,
                    html: str, enrollment: str = "",
                    timeout: float = LOCATOR_TIMEOUT_SECONDS) -> List[str]:
    """Propose locator candidates for a portal element no profile candidate matched.

    Returns at most 3 candidates in the portal profile syntax
    (docs/PORTAL_PROFILE_SPEC.md 1.2). Suggestions that are syntactically
    invalid are dropped. The request is a single attempt bounded by `timeout`
    (no retries), so a slow API cannot stall a run. The engine verifies each
    suggestion on the live page before using it, never asks for buttons
    that save or submit, and requires a per-record element to match exactly
    one element inside that record's row (see automation/locators.py).
    """
    from ..automation.profiles import candidate_error

    page = _compact_html(html or "")
    enrollment = (enrollment or "").strip()
    if enrollment:
        description = description.replace("{enrollment}", enrollment)
    row_note = (f"The record being entered has enrollment number {enrollment}. "
                if enrollment else "")
    prompt = (
        f"An examination portal automation could not find the element '{element_key}': "
        f"{description}.\n{row_note}"
        "Every configured locator failed, so the page has probably changed. Propose up to "
        "three locator candidates for that element on the page below, most robust first.\n"
        "Syntax (one string per candidate):\n"
        "- plain CSS, e.g. table.grid or input[name='x']\n"
        "- xpath=//tr[td[normalize-space()='x']]//input\n"
        "- text=Save & Next  (a button or link by its visible text)\n"
        "- label=User ID     (form control by its label)\n"
        "- placeholder=...   (input by placeholder)\n"
        "Prefer stable hooks (labels, visible text, structure, classes) over random-looking "
        "ids or names. When the element belongs to one student row, write the template "
        "variable {enrollment} where the enrollment number goes, never a literal number; "
        "{portal_code} likewise for the sheet code. No other {braces}.\n\n"
        f"Page HTML (truncated):\n{page}"
    )
    result = _call(db, system="You write resilient UI locators for browser automation. "
                              "Only propose locators that match the given HTML.",
                   content=[{"type": "text", "text": prompt}],
                   schema=LocatorSuggestion, effort="low", max_tokens=2000,
                   timeout=timeout, max_retries=0)
    candidates = [c.strip() for c in result.candidates if isinstance(c, str) and c.strip()]
    if len(enrollment) >= 4:
        # A per-record locator must work for every record: put the template
        # variable back where the model wrote this record's number.
        candidates = [c.replace(enrollment, "{enrollment}") for c in candidates]
    allowed = [c for c in candidates if candidate_error(c) is None]
    logger.info("AI locator suggestion for %s: %s", element_key, allowed)
    return list(dict.fromkeys(allowed))[:3]
