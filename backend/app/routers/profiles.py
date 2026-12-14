"""Portal profiles: create, edit, activate, test and export (spec section 3.1).

A portal profile tells the automation engine and the Chrome extension how to
drive one examination portal (docs/PORTAL_PROFILE_SPEC.md section 1). Exactly
one profile is active; the engine loads it at the start of every run, so a
change here reaches the next run without a restart. Every change is audited.

Who may do what: any signed-in user reads and exports profiles (and records
one with the extension); a HOD or admin creates and edits inactive ones; only
an admin activates, tests and deletes, and only an admin may change how the
*active* profile behaves (its origin or spec). The active profile's origin is
where the engine types the portal service-account password, so editing it is
as sensitive as activating a profile.
"""
import json
import re
from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..automation import diagnostics, profiles
from ..constants import AuditAction
from ..database import get_db
from ..deps import get_current_user, require_admin, require_manager
from ..models import AutomationRun, PortalProfile, User
from ..schemas import ProfileCreate, ProfileOut, ProfileTestOut, ProfileUpdate
from ..services import audit as audit_service

router = APIRouter(prefix="/api/portal/profiles", tags=["portal profiles"])

# Sources a person may give a new profile. "builtin" is reserved for the
# profile the application seeds itself, which can never be deleted.
CREATABLE_SOURCES = ("manual", "import", "recorder")

# Size limits for a stored spec. A real portal needs a few dozen elements
# with a handful of candidates each; these bounds stop a profile upload from
# filling the database (every user downloads every profile).
SPEC_MAX_BYTES = 256 * 1024
SPEC_MAX_ELEMENTS = 100
SPEC_MAX_CANDIDATES = 20
SPEC_MAX_PATHS = 50
SPEC_MAX_STRING = 500
ORIGIN_MAX_LENGTH = 255


# ------------------------------------------------------------------ helpers
def _get_profile(db: Session, profile_id: int) -> PortalProfile:
    profile = db.get(PortalProfile, profile_id)
    if profile is None:
        raise HTTPException(404, "Portal profile not found.")
    return profile


def check_spec(spec: Any) -> None:
    """400 with the validator's message when the spec breaks the contract,
    413 when it is larger than any real portal needs."""
    problem = profiles.validate_spec(spec)
    if problem:
        raise HTTPException(400, problem)
    problem = spec_size_problem(spec)
    if problem:
        raise HTTPException(413, problem)


def spec_size_problem(spec: Dict[str, Any]) -> str:
    """Why a (shape-valid) spec is too large to store, or ''."""
    try:
        size = len(json.dumps(spec, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        return "The profile spec could not be serialised."
    if size > SPEC_MAX_BYTES:
        return (f"The profile spec is {size // 1024} KB; the limit is "
                f"{SPEC_MAX_BYTES // 1024} KB.")
    elements = spec.get("elements") or {}
    if len(elements) > SPEC_MAX_ELEMENTS:
        return f"The profile has {len(elements)} elements; the limit is {SPEC_MAX_ELEMENTS}."
    for key, candidates in elements.items():
        if len(str(key)) > SPEC_MAX_STRING:
            return f"An element key is longer than {SPEC_MAX_STRING} characters."
        if len(candidates) > SPEC_MAX_CANDIDATES:
            return (f"Element '{key}' has {len(candidates)} locator candidates; the limit is "
                    f"{SPEC_MAX_CANDIDATES}.")
        if any(len(str(c)) > SPEC_MAX_STRING for c in candidates):
            return (f"Element '{key}' has a locator candidate longer than "
                    f"{SPEC_MAX_STRING} characters.")
    paths = spec.get("paths") or {}
    if len(paths) > SPEC_MAX_PATHS:
        return f"The profile has {len(paths)} paths; the limit is {SPEC_MAX_PATHS}."
    if any(len(str(k)) > SPEC_MAX_STRING or len(str(v)) > SPEC_MAX_STRING
           for k, v in paths.items()):
        return f"A path is longer than {SPEC_MAX_STRING} characters."
    return ""


def clean_origin(origin: str) -> str:
    """The portal origin without a trailing slash; 400 unless it is http(s)."""
    origin = (origin or "").strip().rstrip("/")
    if origin and not origin.startswith(("http://", "https://")):
        raise HTTPException(400, "The portal origin must start with http:// or https://.")
    if len(origin) > ORIGIN_MAX_LENGTH:
        raise HTTPException(400, f"The portal origin is longer than {ORIGIN_MAX_LENGTH} "
                                 "characters.")
    return origin


def _canonical(spec: Dict[str, Any]) -> str:
    return json.dumps(spec, sort_keys=True, ensure_ascii=False)


def summarize(profile: PortalProfile) -> Dict[str, Any]:
    """The audit view of a profile: everything except the (large) spec."""
    return {"name": profile.name, "origin": profile.origin, "version": profile.version,
            "is_active": bool(profile.is_active), "source": profile.source}


def new_profile(db: Session, user: User, *, name: str, origin: str,
                spec: Dict[str, Any], notes: str, source: str) -> PortalProfile:
    """Validate and add an inactive profile. The caller audits and commits.

    Shared by the web app (POST /api/portal/profiles) and the extension's
    recorder upload (POST /api/extension/profiles). The spec is stored exactly
    as sent; the engine normalizes it at run time.
    """
    check_spec(spec)
    name = name.strip()
    if not name:
        raise HTTPException(400, "Give the profile a name.")
    profile = PortalProfile(
        name=name,
        origin=clean_origin(origin or spec.get("origin") or ""),
        spec=json.dumps(spec, indent=2, ensure_ascii=False),
        version=1,
        is_active=False,
        source=source,
        notes=notes or "",
        created_by=user.id,
    )
    db.add(profile)
    db.flush()
    return profile


def _make_active(db: Session, profile_id: int) -> None:
    """Activate one profile and deactivate the rest in one transaction.

    Direct UPDATEs that keep updated_at: activation is not an edit of the
    profile itself.
    """
    db.execute(update(PortalProfile)
               .where(PortalProfile.id != profile_id, PortalProfile.is_active.is_(True))
               .values(is_active=False, updated_at=PortalProfile.updated_at))
    db.execute(update(PortalProfile)
               .where(PortalProfile.id == profile_id)
               .values(is_active=True, updated_at=PortalProfile.updated_at))


# ------------------------------------------------------------------- routes
# Collection routes answer with and without the trailing slash: the SPA
# catch-all in main.py would otherwise turn "/api/portal/profiles/" into a 404
# instead of a redirect.
@router.get("", response_model=List[ProfileOut])
@router.get("/", response_model=List[ProfileOut], include_in_schema=False)
def list_profiles(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Every profile, the active one first."""
    profiles.ensure_builtin(db)
    rows = (db.query(PortalProfile)
            .order_by(PortalProfile.is_active.desc(), PortalProfile.id.asc()).all())
    return [profiles.profile_to_dict(p) for p in rows]


@router.get("/active", response_model=ProfileOut)
def active_profile(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """The profile the next run will use (seeds the builtin one if none exists)."""
    return profiles.profile_to_dict(profiles.get_active(db))


@router.get("/{profile_id}", response_model=ProfileOut)
def get_profile(profile_id: int, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    return profiles.profile_to_dict(_get_profile(db, profile_id))


@router.post("", response_model=ProfileOut, status_code=201)
@router.post("/", response_model=ProfileOut, status_code=201, include_in_schema=False)
def create_profile(payload: ProfileCreate, db: Session = Depends(get_db),
                   user: User = Depends(require_manager)):
    """Create an inactive profile. An admin activates it once it tests clean."""
    source = payload.source.strip().lower() or "manual"
    if source not in CREATABLE_SOURCES:
        raise HTTPException(400, f"Source must be one of: {', '.join(CREATABLE_SOURCES)}.")
    profile = new_profile(db, user, name=payload.name, origin=payload.origin,
                          spec=payload.spec, notes=payload.notes, source=source)
    audit_service.record(
        db, user, AuditAction.PROFILE_CREATED, "portal_profile", profile.id,
        summary=f"{user.name} created portal profile '{profile.name}' (#{profile.id}, {source}).",
        after=summarize(profile),
    )
    db.commit()
    db.refresh(profile)
    return profiles.profile_to_dict(profile)


@router.patch("/{profile_id}", response_model=ProfileOut)
def update_profile(profile_id: int, payload: ProfileUpdate, db: Session = Depends(get_db),
                   user: User = Depends(require_manager)):
    """Partial update. A change to the spec or origin bumps `version`.

    Runs record the profile version they used (run.start event), so a bumped
    version tells an operator which configuration a run was driven by.
    """
    profile = _get_profile(db, profile_id)
    before = summarize(profile)
    changed: List[str] = []
    # The active profile drives every run, and its origin is where the engine
    # signs in with the portal service account: changing what it does is an
    # admin decision, exactly like activating a profile is.
    if profile.is_active and user.role != "admin" and (
            payload.origin is not None or payload.spec is not None):
        origin_same = payload.origin is None or clean_origin(payload.origin) == profile.origin
        spec_same = payload.spec is None or \
            _canonical(payload.spec) == _canonical(profiles.load_spec(profile))
        if not (origin_same and spec_same):
            raise HTTPException(
                403, "Only an Exam cell admin can change the origin or the spec of the "
                     "active profile. Create a copy, edit that, and ask an admin to test "
                     "and activate it.")

    if payload.name is not None and payload.name.strip() != profile.name:
        if not payload.name.strip():
            raise HTTPException(400, "Give the profile a name.")
        profile.name = payload.name.strip()
        changed.append("name")
    if payload.notes is not None and payload.notes != profile.notes:
        profile.notes = payload.notes
        changed.append("notes")
    behaviour_changed = False
    if payload.origin is not None:
        origin = clean_origin(payload.origin)
        if origin != profile.origin:
            profile.origin = origin
            changed.append("origin")
            behaviour_changed = True
    if payload.spec is not None:
        check_spec(payload.spec)
        if _canonical(payload.spec) != _canonical(profiles.load_spec(profile)):
            profile.spec = json.dumps(payload.spec, indent=2, ensure_ascii=False)
            changed.append("spec")
            behaviour_changed = True

    if not changed:
        return profiles.profile_to_dict(profile)
    if behaviour_changed:
        profile.version = (profile.version or 1) + 1
    audit_service.record(
        db, user, AuditAction.PROFILE_UPDATED, "portal_profile", profile.id,
        summary=(f"{user.name} updated portal profile '{profile.name}' (#{profile.id}): "
                 f"{', '.join(changed)}" + (f"; now version {profile.version}."
                                            if behaviour_changed else ".")),
        before=before, after={**summarize(profile), "changed": changed},
    )
    db.commit()
    db.refresh(profile)
    return profiles.profile_to_dict(profile)


@router.post("/{profile_id}/activate", response_model=ProfileOut)
def activate_profile(profile_id: int, db: Session = Depends(get_db),
                     user: User = Depends(require_admin)):
    """Make this the profile every new run (engine and extension) uses."""
    profile = _get_profile(db, profile_id)
    if profile.is_active:
        return profiles.profile_to_dict(profile)
    # Stored specs were validated on the way in; re-check in case a row was
    # written some other way, so a broken profile can never become active.
    check_spec(profiles.load_spec(profile))
    previous = (db.query(PortalProfile).filter(PortalProfile.is_active.is_(True))
                .order_by(PortalProfile.id.asc()).first())
    _make_active(db, profile.id)
    audit_service.record(
        db, user, AuditAction.PROFILE_ACTIVATED, "portal_profile", profile.id,
        summary=(f"{user.name} activated portal profile '{profile.name}' (#{profile.id}, "
                 f"version {profile.version})"
                 + (f" in place of '{previous.name}' (#{previous.id})." if previous else ".")),
        before={"active_profile": previous.id if previous else None},
        after={"active_profile": profile.id, "version": profile.version},
    )
    db.commit()
    db.refresh(profile)
    return profiles.profile_to_dict(profile)


@router.delete("/{profile_id}", status_code=204)
def delete_profile(profile_id: int, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    profile = _get_profile(db, profile_id)
    if profile.source == profiles.BUILTIN_SOURCE:
        raise HTTPException(409, "The builtin profile ships with the application and "
                                 "cannot be deleted.")
    if profile.is_active:
        raise HTTPException(409, "This profile is active. Activate another profile first.")
    before = summarize(profile)
    # Runs keep the profile name they recorded; only the link goes.
    db.query(AutomationRun).filter(AutomationRun.profile_id == profile.id) \
        .update({AutomationRun.profile_id: None}, synchronize_session=False)
    db.delete(profile)
    audit_service.record(
        db, user, AuditAction.PROFILE_DELETED, "portal_profile", profile_id,
        summary=f"{user.name} deleted portal profile '{before['name']}' (#{profile_id}).",
        before=before,
    )
    db.commit()
    return Response(status_code=204)


@router.post("/{profile_id}/test", response_model=ProfileTestOut)
async def test_profile(profile_id: int, db: Session = Depends(get_db),
                       user: User = Depends(require_admin)):
    """Sign in to the portal and resolve every element of the profile.

    Playwright's sync API cannot run on the event loop thread, so the whole
    check (several seconds of browser work) runs in the threadpool.
    """
    return await run_in_threadpool(_run_profile_test, db, user, profile_id)


def _run_profile_test(db: Session, user: User, profile_id: int) -> Dict[str, Any]:
    profile = _get_profile(db, profile_id)
    result = diagnostics.test_profile(db, profile)
    missing = sorted(k for k, e in result["elements"].items() if e["ok"] is False)
    audit_service.record(
        db, user, AuditAction.PORTAL_TESTED, "portal_profile", profile.id,
        summary=(f"Tested portal profile '{profile.name}' (#{profile.id}, version "
                 f"{profile.version}): {'ok' if result['ok'] else 'failed'}."),
        after={"ok": result["ok"], "steps": result["steps"], "missing_elements": missing},
    )
    db.commit()
    return result


@router.get("/{profile_id}/export")
def export_profile(profile_id: int, db: Session = Depends(get_db),
                   user: User = Depends(get_current_user)):
    """The profile's spec as a JSON file, ready to import on another installation."""
    profile = _get_profile(db, profile_id)
    spec = profiles.load_spec(profile)
    spec.setdefault("schema", profiles.SCHEMA_VERSION)
    spec["name"] = profile.name
    if profile.origin:
        spec["origin"] = profile.origin
    slug = re.sub(r"[^a-z0-9]+", "-", profile.name.lower()).strip("-") or "portal-profile"
    filename = f"{slug}-v{profile.version}.json"
    return Response(
        content=json.dumps(spec, indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
