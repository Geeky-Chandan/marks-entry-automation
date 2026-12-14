"""Portal profiles: how to drive one examination portal.

A profile is JSON (docs/PORTAL_PROFILE_SPEC.md, section 1): URL paths, an
ordered list of locator candidates per page element, and flow options. The
same profile drives the server-side Playwright engine and the Chrome
extension, so supporting a new portal is a data change, not a code change.

This module owns the pure spec logic (validation, normalisation, legacy
override mapping) and the small amount of database access around the
`portal_profiles` table (seeding the builtin profile, finding the active one,
accumulating heal statistics).
"""
import copy
import json
import re
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import PortalProfile
from ..services import settings_store

SCHEMA_VERSION = 2
BUILTIN_SOURCE = "builtin"

BUILTIN_SPEC: Dict[str, Any] = {
    "schema": SCHEMA_VERSION,
    "name": "Bundled examination portal",
    "origin": "http://localhost:9000",
    "paths": {
        "login": "/login",
        "courses": "/courses",
        "entry": "/entry/{portal_code}",
        "records": "/records/{portal_code}",
    },
    "elements": {
        "username_input": ["#username", "input[name='username']", "label=User ID"],
        "password_input": ["#password", "input[type='password']", "label=Password"],
        "login_submit": ["#btn-login", "text=Sign In", "button[type='submit']"],
        "login_error": [".portal-error"],
        "session_marker": ["#session-user",
                           "xpath=//span[contains(normalize-space(.), 'Logged in as')]"],
        "entry_table": ["#marks-table", "table.grid"],
        "entry_row": ["tr[data-enrollment='{enrollment}']",
                      "xpath=//tr[td[normalize-space()='{enrollment}']]"],
        "marks_input": ["input[name='marks_{enrollment}']",
                        "#marks_{enrollment}",
                        "tr[data-enrollment='{enrollment}'] input[type='text']",
                        "xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']"],
        "next_page": ["#btn-save-next", "text=Save & Next"],
        "page_indicator": ["#page-indicator"],
        "preview_submit": ["#btn-preview", "text=Save & Preview"],
        "final_submit": ["#btn-final-submit", "text=Final Submit"],
        "confirm_table": ["#confirm-table"],
        # Read before Final Submit: the confirmation page must list exactly the
        # approved marks, or the engine does not commit the sheet.
        "confirm_row": ["#confirm-table tr[data-enrollment='{enrollment}']",
                        "#confirm-table tr:has(> td:text-is('{enrollment}'))"],
        "confirm_marks": ["#confirm-table tr[data-enrollment='{enrollment}'] > td:last-child",
                          "#confirm-table tr:has(> td:text-is('{enrollment}')) > td:last-child"],
        "confirm_rows": ["#confirm-table tr:has(> td)"],
        "success_banner": ["#submission-success"],
        "reference_number": ["#reference-number"],
        "validation_error": ["#portal-validation-error"],
        "records_row": ["#records-table tr[data-enrollment='{enrollment}']",
                        "xpath=//table[@id='records-table']"
                        "//tr[td[normalize-space()='{enrollment}']]"],
        "records_marks": ["#records-table tr[data-enrollment='{enrollment}'] td.marks",
                          "xpath=//table[@id='records-table']"
                          "//tr[td[normalize-space()='{enrollment}']]/td[4]"],
        "error_page": ["#portal-server-error", "text=Service Temporarily Unavailable"],
    },
    "flow": {
        "pagination": "auto",
        "absent_value": "AB",
        "max_pages": 50,
        "page_param": "page",
    },
}

# Elements the engine cannot work without. A profile that omits one falls back
# to the builtin candidates (spec 1.1).
REQUIRED_ELEMENTS = (
    "username_input", "password_input", "login_submit", "session_marker",
    "entry_table", "entry_row", "marks_input", "preview_submit", "final_submit",
    "confirm_table", "success_banner",
)
REQUIRED_PATHS = ("login", "courses", "entry")

# What each element is, in words. Used by the AI healer prompt and by the
# profile test report.
ELEMENT_DESCRIPTIONS: Dict[str, str] = {
    "username_input": "Text input for the user id on the sign-in form",
    "password_input": "Password input on the sign-in form",
    "login_submit": "Button that submits the sign-in form",
    "login_error": "Message shown after a rejected sign-in",
    "session_marker": "Element shown on every page while signed in (e.g. 'Logged in as')",
    "entry_table": "The table that holds the marks entry rows",
    "entry_row": "The table row for the student with enrollment number {enrollment}",
    "marks_input": "The marks text input in the row of enrollment number {enrollment}",
    "next_page": "Button that saves the current page and opens the next page",
    "page_indicator": "Text such as 'Page 2 of 3'",
    "preview_submit": "Button that saves the marks and shows the confirmation page",
    "final_submit": "Button on the confirmation page that commits the sheet",
    "confirm_table": "Table on the confirmation page listing the entered marks",
    "confirm_row": "Row of enrollment {enrollment} on the confirmation page",
    "confirm_marks": "Cell with the marks of enrollment {enrollment} on the confirmation page",
    "confirm_rows": "Every entry row of the confirmation table (not the header)",
    "success_banner": "Message shown after a successful final submission",
    "reference_number": "Acknowledgement reference number after submission",
    "validation_error": "Message the portal shows when it rejects entered marks",
    "records_row": "Row of enrollment {enrollment} on the recorded-marks page",
    "records_marks": "Cell with the recorded marks of enrollment {enrollment}",
    "error_page": "Marker of the portal's temporary server error page",
}

# v1 `portal_selectors` setting keys (selectors.py) -> v2 profile entries.
# Element keys map to an element name; path keys map to "paths.<name>".
LEGACY_KEY_MAP: Dict[str, str] = {
    "LOGIN_PATH": "paths.login",
    "COURSES_PATH": "paths.courses",
    "ENTRY_PATH": "paths.entry",
    "USERNAME_INPUT": "username_input",
    "PASSWORD_INPUT": "password_input",
    "LOGIN_SUBMIT": "login_submit",
    "LOGIN_ERROR": "login_error",
    "SESSION_MARKER": "session_marker",
    "ENTRY_TABLE": "entry_table",
    "ENTRY_ROW": "entry_row",
    "MARKS_INPUT": "marks_input",
    "PREVIEW_SUBMIT": "preview_submit",
    "FINAL_SUBMIT": "final_submit",
    "CONFIRM_TABLE": "confirm_table",
    "SUCCESS_BANNER": "success_banner",
    "REFERENCE_NUMBER": "reference_number",
    "PORTAL_VALIDATION_ERROR": "validation_error",
}

# Elements the AI healer may propose a locator for: only fields the engine
# fills or reads and then verifies. Never a button: a wrong click on
# login_submit, next_page, preview_submit or final_submit could save or
# commit data (a dry run must never be able to reach Final Submit), and never
# the elements of the pre-submit confirmation check.
AI_HEALABLE_ELEMENTS = frozenset({"username_input", "password_input", "marks_input",
                                  "records_marks"})
# Per-record elements and the row element that must contain them. A locator
# for one of these must match exactly one element inside that record's row.
ROW_SCOPED_ELEMENTS: Dict[str, str] = {
    "marks_input": "entry_row",
    "records_marks": "records_row",
    "confirm_marks": "confirm_row",
}
# Filled in from the profile's confirm_table when a profile does not list them.
CONFIRM_ELEMENTS = ("confirm_row", "confirm_marks", "confirm_rows")

LOCATOR_PREFIXES = ("css", "xpath", "text", "label", "placeholder")
TEMPLATE_VARS = ("enrollment", "portal_code")
PAGINATION_MODES = ("auto", "none")
MAX_PAGES_LIMIT = 1000

_PREFIX_RE = re.compile(r"^([A-Za-z][A-Za-z_-]*)=")
_PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")
_PAGE_PARAM_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


# --------------------------------------------------------------- spec logic
def split_candidate(candidate: str):
    """Return (kind, body) for a locator candidate. CSS is the default kind."""
    match = _PREFIX_RE.match(candidate)
    if match and match.group(1).lower() in LOCATOR_PREFIXES:
        return match.group(1).lower(), candidate[match.end():]
    return "css", candidate


def candidate_error(candidate: Any) -> Optional[str]:
    """Why a single locator candidate is malformed, or None when it is fine."""
    if not isinstance(candidate, str) or not candidate.strip():
        return "candidates must be non-empty strings"
    match = _PREFIX_RE.match(candidate)
    if match and match.group(1).lower() not in LOCATOR_PREFIXES:
        return (f"unknown locator prefix '{match.group(1)}=' in {candidate!r} "
                f"(use {', '.join(p + '=' for p in LOCATOR_PREFIXES)} or plain CSS)")
    _, body = split_candidate(candidate)
    if not body.strip():
        return f"{candidate!r} has nothing after its prefix"
    return _template_error(candidate)


def _template_error(text: str) -> Optional[str]:
    for name in _PLACEHOLDER_RE.findall(text):
        if name not in TEMPLATE_VARS:
            return (f"unknown template variable {{{name}}} in {text!r}; only "
                    + " and ".join("{" + v + "}" for v in TEMPLATE_VARS) + " are allowed")
    return None


def validate_spec(spec: Any) -> Optional[str]:
    """Return a human-readable reason the spec is invalid, or None when valid."""
    if not isinstance(spec, dict):
        return "The profile spec must be a JSON object."
    schema = spec.get("schema", SCHEMA_VERSION)
    if schema not in (1, SCHEMA_VERSION) or isinstance(schema, bool):
        return f"Unsupported profile schema {schema!r}; this engine understands schema 2."
    for field in ("name", "origin"):
        if field in spec and not isinstance(spec[field], str):
            return f"'{field}' must be a string."
    origin = spec.get("origin") or ""
    if origin and not origin.startswith(("http://", "https://")):
        return "'origin' must start with http:// or https://."

    paths = spec.get("paths", {})
    if not isinstance(paths, dict):
        return "'paths' must be an object of name -> path."
    for name, path in paths.items():
        if not isinstance(path, str) or not path.startswith("/"):
            return f"Path '{name}' must be a string starting with '/'."
        problem = _template_error(path)
        if problem:
            return f"Path '{name}': {problem}."

    elements = spec.get("elements", {})
    if not isinstance(elements, dict):
        return "'elements' must be an object of element key -> list of candidates."
    for key, candidates in elements.items():
        if not isinstance(candidates, list) or not candidates:
            return f"Element '{key}' must be a non-empty list of locator candidates."
        for candidate in candidates:
            problem = candidate_error(candidate)
            if problem:
                return f"Element '{key}': {problem}."

    flow = spec.get("flow", {})
    if not isinstance(flow, dict):
        return "'flow' must be an object."
    if "pagination" in flow and flow["pagination"] not in PAGINATION_MODES:
        return f"flow.pagination must be one of {', '.join(PAGINATION_MODES)}."
    if "absent_value" in flow and (not isinstance(flow["absent_value"], str)
                                   or not flow["absent_value"].strip()):
        return "flow.absent_value must be a non-empty string."
    if "max_pages" in flow:
        value = flow["max_pages"]
        if isinstance(value, bool) or not isinstance(value, int) \
                or not 1 <= value <= MAX_PAGES_LIMIT:
            return f"flow.max_pages must be a whole number from 1 to {MAX_PAGES_LIMIT}."
    if "page_param" in flow and (not isinstance(flow["page_param"], str)
                                 or not _PAGE_PARAM_RE.match(flow["page_param"])):
        return "flow.page_param must be a URL query parameter name such as 'page'."
    return None


def normalize_spec(spec: Any) -> Dict[str, Any]:
    """A complete schema-2 spec: a deep copy with gaps filled from the builtin.

    Missing required elements, paths and flow options take the builtin values.
    Unknown element keys are kept (spec 1.1). Tolerates partial or slightly
    malformed input so a stored profile can never crash the engine; use
    validate_spec() to reject bad input at the API boundary.
    """
    source = copy.deepcopy(spec) if isinstance(spec, dict) else {}
    builtin = copy.deepcopy(BUILTIN_SPEC)

    elements: Dict[str, List[str]] = {}
    raw_elements = source.get("elements") if isinstance(source.get("elements"), dict) else {}
    for key, candidates in raw_elements.items():
        if isinstance(candidates, str):
            candidates = [candidates]
        if isinstance(candidates, list):
            cleaned = [c.strip() for c in candidates if isinstance(c, str) and c.strip()]
            if cleaned:
                elements[str(key)] = cleaned
    for key in REQUIRED_ELEMENTS:
        elements.setdefault(key, builtin["elements"][key])
    missing_confirm = [k for k in CONFIRM_ELEMENTS if k not in elements]
    if missing_confirm:
        if elements["confirm_table"] == builtin["elements"]["confirm_table"]:
            derived = {k: builtin["elements"][k] for k in CONFIRM_ELEMENTS}
        else:
            derived = confirm_defaults(elements["confirm_table"])
        for key in missing_confirm:
            elements[key] = derived.get(key) or builtin["elements"][key]

    paths = {k: v for k, v in (source.get("paths") or {}).items()
             if isinstance(v, str) and v.startswith("/")} \
        if isinstance(source.get("paths"), dict) else {}
    for key in REQUIRED_PATHS:
        paths.setdefault(key, builtin["paths"][key])

    flow = dict(builtin["flow"])
    if isinstance(source.get("flow"), dict):
        flow.update({k: v for k, v in source["flow"].items() if v is not None})

    normalized = dict(source)
    normalized.update({
        "schema": SCHEMA_VERSION,
        "name": source.get("name") if isinstance(source.get("name"), str) else "",
        "origin": source.get("origin") if isinstance(source.get("origin"), str) else "",
        "paths": paths,
        "elements": elements,
        "flow": flow,
    })
    return normalized


def confirm_defaults(confirm_table: List[str]) -> Dict[str, List[str]]:
    """confirm_row / confirm_marks / confirm_rows derived from confirm_table.

    Assumes the common layout: one table row per entry, a cell holding the
    enrollment number and the marks in the last cell. CSS and XPath
    candidates are derived; other kinds (and CSS selector lists) are skipped.
    """
    rows: List[str] = []
    marks: List[str] = []
    every: List[str] = []
    for candidate in confirm_table:
        kind, body = split_candidate(candidate)
        body = body.strip()
        if kind == "css" and body and "," not in body:
            row = f"{body} tr:has(> td:text-is('{{enrollment}}'))"
            rows.append(row)
            marks.append(f"{row} > td:last-child")
            every.append(f"{body} tr:has(> td)")
        elif kind == "xpath" and body:
            row = f"{body}//tr[td[normalize-space()='{{enrollment}}']]"
            rows.append(f"xpath={row}")
            marks.append(f"xpath={row}/td[last()]")
            every.append(f"xpath={body}//tr[td]")
    return {"confirm_row": rows, "confirm_marks": marks, "confirm_rows": every}


def apply_legacy_overrides(spec: Dict[str, Any], overrides: Any) -> Dict[str, Any]:
    """Apply the v1 `portal_selectors` setting to a normalized spec (spec 1.3).

    Element overrides are prepended to the element's candidate list so they
    are tried first; path overrides replace the path. Unknown keys and
    non-string values are ignored. Returns a new spec.
    """
    result = copy.deepcopy(spec)
    if not isinstance(overrides, dict):
        return result
    for raw_key, value in overrides.items():
        target = LEGACY_KEY_MAP.get(str(raw_key).strip().upper())
        if not target or not isinstance(value, str) or not value.strip():
            continue
        value = value.strip()
        if target.startswith("paths."):
            result.setdefault("paths", {})[target.split(".", 1)[1]] = value
        else:
            candidates = [c for c in result.setdefault("elements", {}).get(target, [])
                          if c != value]
            result["elements"][target] = [value] + candidates
    return result


def legacy_overrides(db: Session) -> Dict[str, str]:
    """The v1 `portal_selectors` setting as a dict ({} when unset or invalid)."""
    try:
        parsed = json.loads(settings_store.get_setting(db, "portal_selectors") or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


# ------------------------------------------------------------ persistence
def load_spec(profile: PortalProfile) -> Dict[str, Any]:
    """The profile's stored spec as a dict ({} if the column is not valid JSON)."""
    try:
        value = json.loads(profile.spec or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _load_stats(profile: PortalProfile) -> Dict[str, Dict[str, int]]:
    try:
        value = json.loads(profile.heal_stats or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def ensure_builtin(db: Session) -> PortalProfile:
    """Seed the builtin profile into an empty table and guarantee one is active.

    Returns the active profile. When nothing is active, the builtin profile
    (or, if it was deleted, the oldest profile) is activated.
    """
    if db.query(PortalProfile).count() == 0:
        db.add(PortalProfile(
            name=BUILTIN_SPEC["name"],
            origin=BUILTIN_SPEC["origin"],
            spec=json.dumps(BUILTIN_SPEC, indent=2),
            version=1,
            is_active=True,
            source=BUILTIN_SOURCE,
            notes="Ships with the application and drives the bundled mock portal. "
                  "It follows the Settings portal URL rather than its origin.",
        ))
        db.commit()

    active = (db.query(PortalProfile).filter(PortalProfile.is_active.is_(True))
              .order_by(PortalProfile.id.asc()).first())
    if active is not None:
        return active
    fallback = (db.query(PortalProfile).filter(PortalProfile.source == BUILTIN_SOURCE)
                .order_by(PortalProfile.id.asc()).first()
                or db.query(PortalProfile).order_by(PortalProfile.id.asc()).first())
    fallback.is_active = True
    db.commit()
    return fallback


def get_active(db: Session) -> PortalProfile:
    """The active profile, seeding the builtin one when necessary."""
    return ensure_builtin(db)


def effective_spec(db: Session, profile: Optional[PortalProfile] = None) -> Dict[str, Any]:
    """The spec the engine actually runs with.

    The normalized spec of `profile` (default: the active profile) with the
    legacy `portal_selectors` overrides prepended (spec 1.3).
    """
    profile = profile or get_active(db)
    return apply_legacy_overrides(normalize_spec(load_spec(profile)), legacy_overrides(db))


def portal_base_url(profile: Optional[PortalProfile], settings: Dict[str, str]) -> str:
    """Where the engine points the browser for this profile.

    A profile created for a specific portal (recorder, import, manual) uses its
    own origin. The builtin profile, and any profile without an origin,
    follows the `portal_url` setting, so the bundled portal can run on any
    host or port without editing the profile.
    """
    if profile is not None and profile.source != BUILTIN_SOURCE and profile.origin:
        return profile.origin.rstrip("/")
    return (settings.get("portal_url") or BUILTIN_SPEC["origin"]).rstrip("/")


_HEAL_STATS_LOCK = threading.Lock()
_HEAL_STATS_ATTEMPTS = 20
# heal_stats key holding where AI-found locators came from:
# {element: [{"candidate", "at" (naive UTC ISO), "run_id"}]}, oldest first.
# Keys starting with "_" are never element keys.
AI_SUGGESTIONS_KEY = "_ai_suggestions"
AI_SUGGESTIONS_KEPT = 10   # per element; the oldest are dropped


def _parse_stats(raw: Optional[str]) -> Dict[str, Dict[str, int]]:
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _merge_ai_suggestions(stats: Dict[str, Any],
                          suggestions: Dict[str, List[Dict[str, Any]]]) -> None:
    """Add AI suggestions ({element: [{candidate, at, run_id}]}) to stats.

    One entry per element and candidate: a candidate suggested again moves
    to the end with the newer time and run. Entries in another shape (none
    were ever written by this backend) are dropped.
    """
    store = stats.get(AI_SUGGESTIONS_KEY)
    if not isinstance(store, dict):
        store = stats[AI_SUGGESTIONS_KEY] = {}
    for element, entries in suggestions.items():
        existing = store.get(element)
        kept = [entry for entry in existing
                if isinstance(entry, dict) and isinstance(entry.get("candidate"), str)] \
            if isinstance(existing, list) else []
        for entry in entries:
            candidate = entry.get("candidate")
            if not isinstance(candidate, str) or not candidate:
                continue
            kept = [old for old in kept if old["candidate"] != candidate]
            kept.append({"candidate": candidate, "at": entry.get("at"),
                         "run_id": entry.get("run_id")})
        store[element] = kept[-AI_SUGGESTIONS_KEPT:]


def record_heals(db: Session, profile_id: Optional[int],
                 heals: Dict[str, Dict[str, int]],
                 ai_suggestions: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> None:
    """Merge locator hit counts ({element: {candidate: hits}}) into heal_stats.

    `ai_suggestions` ({element: [{candidate, at, run_id}]}) are the locators
    the AI found that a run used; they are kept under AI_SUGGESTIONS_KEY so
    the profile page can tell them from candidates removed from the spec.
    Their hits are counted in `heals` like any other candidate's.

    Safe when several runs finish at once. Within this process a lock
    serialises the read-modify-write; the current value is read from the
    database (never from the session's cached profile, which may have been
    loaded minutes earlier) and written back with a compare-and-swap UPDATE
    in the same transaction, so a concurrent writer in another process makes
    the swap miss and the merge is redone on the fresh value. The UPDATE
    keeps `updated_at`, which tracks edits to the spec rather than telemetry.
    """
    if not profile_id or not (heals or ai_suggestions):
        return
    with _HEAL_STATS_LOCK:
        for _ in range(_HEAL_STATS_ATTEMPTS):
            current = db.execute(
                select(PortalProfile.heal_stats)
                .where(PortalProfile.id == profile_id)
                .with_for_update()
            ).scalar_one_or_none()
            if current is None and db.get(PortalProfile, profile_id) is None:
                db.rollback()
                return
            stats = _parse_stats(current)
            for element, hits in heals.items():
                bucket = stats.setdefault(element, {})
                if not isinstance(bucket, dict):
                    bucket = stats[element] = {}
                for candidate, count in hits.items():
                    bucket[candidate] = int(bucket.get(candidate, 0) or 0) + int(count)
            if ai_suggestions:
                _merge_ai_suggestions(stats, ai_suggestions)
            condition = (PortalProfile.heal_stats.is_(None) if current is None
                         else PortalProfile.heal_stats == current)
            swapped = db.execute(
                update(PortalProfile)
                .where(PortalProfile.id == profile_id, condition)
                .values(heal_stats=json.dumps(stats, ensure_ascii=False),
                        updated_at=PortalProfile.updated_at)
                .execution_options(synchronize_session=False)
            ).rowcount
            db.commit()
            if swapped == 1:
                cached = db.get(PortalProfile, profile_id)
                if cached is not None:
                    db.expire(cached)
                return
        raise RuntimeError(f"heal_stats of profile #{profile_id} kept changing; "
                           "the locator statistics of this run were not recorded.")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def profile_to_dict(profile: PortalProfile) -> Dict[str, Any]:
    """ProfileOut (spec 3.1): spec and heal_stats as objects, ISO datetimes."""
    return {
        "id": profile.id,
        "name": profile.name,
        "origin": profile.origin,
        "version": profile.version,
        "is_active": bool(profile.is_active),
        "source": profile.source,
        "notes": profile.notes,
        "spec": load_spec(profile),
        "heal_stats": _load_stats(profile),
        "created_at": _iso(profile.created_at),
        "updated_at": _iso(profile.updated_at),
    }
