"""Application settings routes."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..constants import AuditAction
from ..database import get_db
from ..deps import get_current_user, require_admin
from ..models import User
from ..schemas import SettingsOut, SettingsUpdate
from ..security import MASKED_SECRET, SECRET_SETTING_KEYS, mask_secrets
from ..services import audit as audit_service
from ..services import settings_store

router = APIRouter(prefix="/api/settings", tags=["settings"])

# Kept for callers that import it from here.
MASKED = MASKED_SECRET


def _mask(values: dict) -> dict:
    return mask_secrets(values)


@router.get("", response_model=SettingsOut)
def read_settings(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return {"values": _mask(settings_store.get_all(db))}


@router.put("", response_model=SettingsOut)
def write_settings(payload: SettingsUpdate, db: Session = Depends(get_db),
                   user: User = Depends(require_admin)):
    before = settings_store.get_all(db)
    # The browser only ever holds the mask for a secret; sending it back
    # means "unchanged".
    incoming = {k: v for k, v in payload.values.items()
                if not (k in SECRET_SETTING_KEYS and v == MASKED)}
    problem = settings_store.validate(incoming)
    if problem:
        raise HTTPException(400, problem)
    after = settings_store.update(db, incoming)
    changed = sorted(k for k, v in after.items() if before.get(k) != v)
    if changed:
        # Every signed-in user can read the audit log; audit_service.record
        # masks the secret settings itself, so a changed password is
        # recorded as "******** (changed)", never by value.
        audit_service.record(
            db, user, AuditAction.SETTINGS_UPDATED, "settings", "app",
            summary=f"Updated {len(changed)} setting(s): {', '.join(changed)}.",
            before={k: before.get(k) for k in changed},
            after={k: after.get(k) for k in changed},
        )
        db.commit()
    return {"values": _mask(after)}
