"""Single choke point for audit logging. Every mutation routes through here.

Every signed-in user can read the audit log (and export it as CSV), so no
secret may ever be stored in it. This module masks them itself, whatever the
caller passes: any key of SECRET_SETTING_KEYS (the portal password) or a
credential field such as `password`, at any depth of before / after, is
replaced by a marker - MASKED_SECRET, or CHANGED_SECRET in `after` when the
value differs from `before`. Entries are masked again when read, so a row
written by an older build or by hand never shows a secret either.
"""
import json
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from ..models import AuditLog, User
from ..security import CHANGED_SECRET, MASKED_SECRET, SECRET_SETTING_KEYS

# Keys whose values are never written to (or shown from) the audit log.
SECRET_KEYS = frozenset(SECRET_SETTING_KEYS | {
    "password", "new_password", "current_password", "temporary_password",
    "password_hash",
})
_MARKERS = (MASKED_SECRET, CHANGED_SECRET)


def _is_secret(key: Any, value: Any) -> bool:
    """A secret key holding a real value (empty and already-masked values pass)."""
    if not isinstance(key, str) or key.lower() not in SECRET_KEYS:
        return False
    return value not in (None, "") and value not in _MARKERS


def mask_state(state: Any, marker: str = MASKED_SECRET) -> Any:
    """A copy of `state` with every secret value (at any depth) replaced by `marker`."""
    if isinstance(state, dict):
        return {key: marker if _is_secret(key, value) else mask_state(value, marker)
                for key, value in state.items()}
    if isinstance(state, (list, tuple)):
        return [mask_state(item, marker) for item in state]
    return state


def _mask_after(before: Optional[Dict[str, Any]],
                after: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """`after` masked; a top-level secret reads "(changed)" unless `before`
    holds the very same value."""
    if not after:
        return after
    masked = mask_state(after)
    previous = before or {}
    for key, value in after.items():
        if _is_secret(key, value) and previous.get(key) != value:
            masked[key] = CHANGED_SECRET
    return masked


def _safe(payload: Optional[Dict[str, Any]]) -> str:
    if not payload:
        return "{}"
    try:
        return json.dumps(payload, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps({"unserializable": str(payload)})


def masked_json(raw: str) -> str:
    """A stored before_state / after_state text with any secret masked (for export)."""
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return raw or ""
    masked = mask_state(value)
    if masked == value:
        return raw or ""
    return json.dumps(masked, ensure_ascii=False, default=str)


def record(
    db: Session,
    actor: Optional[User],
    action: str,
    entity_type: str = "",
    entity_id: Any = "",
    summary: str = "",
    before: Optional[Dict[str, Any]] = None,
    after: Optional[Dict[str, Any]] = None,
) -> AuditLog:
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_name=actor.name if actor else "system",
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        summary=summary,
        before_state=_safe(mask_state(before)),
        after_state=_safe(_mask_after(before, after)),
    )
    db.add(entry)
    db.flush()
    return entry


def to_dict(entry: AuditLog) -> Dict[str, Any]:
    def _load(raw: str) -> Dict[str, Any]:
        try:
            value = json.loads(raw or "{}")
            value = value if isinstance(value, dict) else {"value": value}
        except json.JSONDecodeError:
            return {}
        return mask_state(value)

    return {
        "id": entry.id,
        "actor_name": entry.actor_name,
        "action": entry.action,
        "entity_type": entry.entity_type,
        "entity_id": entry.entity_id,
        "summary": entry.summary,
        "before_state": _load(entry.before_state),
        "after_state": _load(entry.after_state),
        "created_at": entry.created_at,
    }
