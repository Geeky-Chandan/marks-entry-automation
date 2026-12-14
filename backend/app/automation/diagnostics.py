"""Profile diagnostics: check a portal profile against the live portal.

test_profile() signs in with the Settings credentials, opens the first
active exam's marks sheet and resolves every element of the profile,
reporting which candidate matched (index > 0 means the profile only works
through a fallback and its first candidate is stale). Nothing is typed,
saved or submitted, so elements that only appear later in the flow
(confirmation, success, records, error pages) are reported as "not checked"
(ok = None) rather than failed.
"""
import time
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..models import Course, Enrollment, Exam, PortalProfile, Student
from ..services import settings_store
from . import profiles
from .errors import LocatorNotFound, PortalError
from .portal_driver import PortalDriver
from .runner import EngineSettings

LOGIN_PAGE = ("username_input", "password_input", "login_submit")
ENTRY_PAGE = ("session_marker", "entry_table", "entry_row", "marks_input",
              "preview_submit", "page_indicator", "next_page")
# Only present after an action the diagnostic deliberately does not take.
LATER_ONLY = {
    "login_error": "Shown only after a rejected sign-in.",
    "validation_error": "Shown only when the portal rejects entered marks.",
    "error_page": "Shown only when the portal has a temporary server error.",
    "confirm_table": "On the confirmation page, which needs a Save & Preview.",
    "confirm_row": "Checked against the confirmation page before every Final Submit.",
    "confirm_marks": "Checked against the confirmation page before every Final Submit.",
    "confirm_rows": "Checked against the confirmation page before every Final Submit.",
    "final_submit": "On the confirmation page, which needs a Save & Preview.",
    "success_banner": "Shown only after a final submission.",
    "reference_number": "Shown only after a final submission.",
    "records_row": "Checked when a live run is reconciled.",
    "records_marks": "Checked when a live run is reconciled.",
}
OPTIONAL_ON_ENTRY = {
    "page_indicator": "Not shown; the sheet is probably a single page.",
    "next_page": "Not shown; this is the last (or only) page of the sheet.",
}


def _first_exam(db: Session) -> Optional[Exam]:
    return (db.query(Exam).join(Course).filter(Course.is_active.is_(True))
            .order_by(Exam.id.asc()).first())


def _roster(db: Session, exam: Exam) -> List[str]:
    return [s.enrollment_no for s in
            db.query(Student).join(Enrollment, Enrollment.student_id == Student.id)
            .filter(Enrollment.course_id == exam.course_id, Student.is_active.is_(True))
            .order_by(Student.enrollment_no.asc()).limit(200).all()]


def _check(driver: PortalDriver, key: str, **variables) -> Dict[str, Any]:
    try:
        driver.locators.resolve(key, wait_ms=0, **variables)
    except LocatorNotFound as exc:
        return {"ok": False, "candidate": None, "index": None, "note": str(exc)}
    candidate, index = driver.locators.last_match(key)
    note = ("" if index == 0 else
            f"Matched only by fallback #{index + 1}; consider moving it first.")
    return {"ok": True, "candidate": candidate, "index": index, "note": note}


def test_profile(db: Session, profile: PortalProfile) -> Dict[str, Any]:
    """Sign in, open the first active exam's sheet and resolve every element.

    Returns {ok, steps:[{name, ok, detail}], elements:{key:{ok, candidate,
    index, note}}, duration_ms}. ok is False if a step failed or any element
    that should be on the pages visited was not found.
    """
    started = time.monotonic()
    values = settings_store.get_all(db)
    settings = EngineSettings.from_values(values)
    spec = profiles.effective_spec(db, profile)
    steps: List[Dict[str, Any]] = []
    elements: Dict[str, Dict[str, Any]] = {}
    base_url = profiles.portal_base_url(profile, values)
    driver = PortalDriver(base_url, headless=True, spec=spec,
                          action_timeout_ms=settings.action_timeout_ms)

    def step(name: str, ok: bool, detail: str) -> None:
        steps.append({"name": name, "ok": ok, "detail": detail})

    try:
        driver.start()
        step("Launch browser", True, "Chromium started.")

        driver.open_login_page()
        for key in LOGIN_PAGE:
            elements[key] = _check(driver, key)
        driver.login(settings.username, settings.password)
        step("Sign in", True, f"Signed in to {base_url} as {settings.username}.")

        exam = _first_exam(db)
        if exam is None:
            step("Open marks sheet", False, "No active exam is set up, so there is no "
                                            "sheet to open.")
        else:
            code = exam.portal_code or exam.course.code
            driver.open_entry_page(code)
            step("Open marks sheet", True, f"Opened the sheet for {code}.")
            enrollment = next((e for e in _roster(db, exam) if driver.has_row(e)), None)
            for key in ENTRY_PAGE:
                if key in ("entry_row", "marks_input") and enrollment is None:
                    elements[key] = {"ok": False, "candidate": None, "index": None,
                                     "note": "None of the exam's enrolled students was "
                                             "found on the sheet."}
                    continue
                result = _check(driver, key, enrollment=enrollment or "",
                                portal_code=code)
                if not result["ok"] and key in OPTIONAL_ON_ENTRY:
                    result.update(ok=None, note=OPTIONAL_ON_ENTRY[key])
                elif result["ok"] and enrollment and key in ("entry_row", "marks_input"):
                    result["note"] = (result["note"] + f" Checked with {enrollment}.").strip()
                elements[key] = result
    except PortalError as exc:
        step("Portal", False, str(exc))
    except Exception as exc:  # noqa: BLE001 - report whatever Playwright raised
        step("Portal", False, f"{type(exc).__name__}: {exc}")
    finally:
        driver.stop()

    for key in spec["elements"]:
        if key in elements:
            continue
        note = LATER_ONLY.get(key)
        if note is None and key not in profiles.ELEMENT_DESCRIPTIONS:
            note = "Not an element the engine uses; kept for other tools."
        elements[key] = {"ok": None, "candidate": None, "index": None,
                         "note": note or "Not checked because an earlier step failed."}

    ok = bool(steps) and all(s["ok"] for s in steps) \
        and all(e["ok"] is not False for e in elements.values())
    return {"ok": ok, "steps": steps, "elements": elements,
            "duration_ms": int((time.monotonic() - started) * 1000)}
