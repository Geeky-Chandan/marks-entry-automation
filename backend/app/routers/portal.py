"""Examination portal connection: live test and (mock portal only) roster sync."""
import time
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ..automation import diagnostics, profiles
from ..automation.errors import PortalError
from ..automation.portal_driver import PortalDriver
from ..automation.runner import EngineSettings
from ..config import PORTAL_SYNC_TOKEN
from ..constants import AuditAction
from ..database import get_db
from ..deps import require_admin
from ..models import Course, Enrollment, Exam, PortalProfile, Student, User
from ..services import audit as audit_service
from ..services import settings_store

router = APIRouter(prefix="/api/portal", tags=["portal"])

# diagnostics.test_profile names its sign-in step this way; the course list is
# only worth reading once that step has passed.
SIGN_IN_STEP = "Sign in"


@router.post("/test")
async def test_portal(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Check the saved portal settings against the live portal.

    Runs the active profile's diagnostics (sign in, open the first exam's
    sheet, resolve every element), then reads the course list to see which
    exams have a sheet. Browser work (Playwright sync API) runs in the
    threadpool.
    """
    return await run_in_threadpool(_test_portal, db, user)


def _read_sheet_codes(db: Session, profile: PortalProfile) -> List[str]:
    values = settings_store.get_all(db)
    settings = EngineSettings.from_values(values)
    driver = PortalDriver(profiles.portal_base_url(profile, values), headless=True,
                          spec=profiles.effective_spec(db, profile),
                          action_timeout_ms=settings.action_timeout_ms)
    try:
        driver.start()
        driver.login(settings.username, settings.password)
        return driver.list_sheet_codes()
    finally:
        driver.stop()


def _elements_step(elements: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    checked = {key: e for key, e in elements.items() if e["ok"] is not None}
    missing = sorted(key for key, e in checked.items() if e["ok"] is False)
    healed = sorted(key for key, e in checked.items() if e["ok"] and e["index"])
    detail = f"{len(checked) - len(missing)} of {len(checked)} checked element(s) found"
    if healed:
        detail += f"; only through a fallback candidate: {', '.join(healed)}"
    if missing:
        detail += f"; not found: {', '.join(missing)}"
    return {"step": "Profile elements", "ok": not missing, "detail": detail + "."}


def _test_portal(db: Session, user: User) -> Dict[str, Any]:
    started = time.monotonic()
    profile = profiles.get_active(db)
    diagnosis = diagnostics.test_profile(db, profile)
    steps = [{"step": s["name"], "ok": s["ok"], "detail": s["detail"]}
             for s in diagnosis["steps"]]

    sheet_codes: List[str] = []
    if any(s["ok"] and s["name"] == SIGN_IN_STEP for s in diagnosis["steps"]):
        try:
            sheet_codes = _read_sheet_codes(db, profile)
            steps.append({"step": "Read course list", "ok": True,
                          "detail": f"{len(sheet_codes)} mark sheet(s) visible."})
        except PortalError as exc:
            steps.append({"step": "Read course list", "ok": False, "detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 - surface anything Playwright raises
            steps.append({"step": "Read course list", "ok": False,
                          "detail": f"{type(exc).__name__}: {exc}"})
    if any(e["ok"] is not None for e in diagnosis["elements"].values()):
        steps.append(_elements_step(diagnosis["elements"]))
    ok = bool(steps) and all(s["ok"] for s in steps)

    exams = db.query(Exam).join(Course).filter(Course.is_active.is_(True)).all()
    lowered = {c.lower() for c in sheet_codes}
    coverage = [{"exam_id": e.id, "label": f"{e.course.code} {e.exam_type}",
                 "portal_code": e.portal_code, "found": e.portal_code.lower() in lowered}
                for e in exams]
    result = {"ok": ok, "steps": steps, "sheet_codes": sheet_codes, "coverage": coverage,
              "elapsed_ms": int((time.monotonic() - started) * 1000),
              "elements": diagnosis["elements"],
              "profile": {"id": profile.id, "name": profile.name, "version": profile.version}}
    audit_service.record(db, user, AuditAction.PORTAL_TESTED, "settings", "portal",
                         summary=f"Tested the portal connection with profile "
                                 f"'{profile.name}': {'ok' if ok else 'failed'}.",
                         after={"ok": ok, "steps": steps, "profile_id": profile.id})
    db.commit()
    return result


@router.post("/sync-mock")
def sync_mock_portal(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    """Push active courses, exams and rosters to the bundled mock portal.

    Only meaningful for the development portal in mock-portal/. A real
    university portal maintains its own rosters.
    """
    url = settings_store.get_setting(db, "portal_url").rstrip("/")
    sheets = []
    exams = db.query(Exam).join(Course).filter(Course.is_active.is_(True)).all()
    for exam in exams:
        enrollments = [s.enrollment_no for s in
                       db.query(Student).join(Enrollment, Enrollment.student_id == Student.id)
                       .filter(Enrollment.course_id == exam.course_id,
                               Student.is_active.is_(True)).all()]
        sheets.append({"code": exam.portal_code, "course": exam.course.code,
                       "title": exam.course.name, "exam": exam.exam_type,
                       "max_marks": exam.max_marks, "enrollments": enrollments})
    students = [{"enrollment_no": s.enrollment_no, "name": s.name}
                for s in db.query(Student).filter(Student.is_active.is_(True)).all()]
    try:
        response = httpx.post(f"{url}/__dev/sync", json={"sheets": sheets, "students": students},
                              headers={"X-Sync-Token": PORTAL_SYNC_TOKEN}, timeout=30)
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Could not reach the portal at {url}: {exc}") from exc
    if response.status_code == 404:
        raise HTTPException(400, "This portal has no sync endpoint. Sync only works with the "
                                 "bundled mock portal.")
    if response.status_code == 403:
        raise HTTPException(400, "The portal rejected the sync token. Set the same "
                                 "PORTAL_SYNC_TOKEN for the backend and the mock portal.")
    if response.status_code >= 400:
        raise HTTPException(502, f"The portal answered {response.status_code}.")
    audit_service.record(db, user, AuditAction.PORTAL_SYNCED, "settings", "portal",
                         summary=f"Synced {len(sheets)} sheet(s) and {len(students)} student(s) "
                                 f"to the mock portal.")
    db.commit()
    return {"sheets": len(sheets), "students": len(students)}
