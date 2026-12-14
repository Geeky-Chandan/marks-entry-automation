"""Audit log browsing and CSV export."""
import csv
import io
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models import AuditLog, User
from ..schemas import AuditLogOut
from ..services import audit as audit_service

router = APIRouter(prefix="/api/audit", tags=["audit"])


def _apply_filters(query, actor, action, entity_type, entity_id, search, date_from, date_to):
    if actor:
        query = query.filter(AuditLog.actor_name.ilike(f"%{actor}%"))
    if action:
        query = query.filter(AuditLog.action == action)
    if entity_type:
        query = query.filter(AuditLog.entity_type == entity_type)
    if entity_id:
        query = query.filter(AuditLog.entity_id == str(entity_id))
    if search:
        like = f"%{search}%"
        query = query.filter(
            AuditLog.summary.ilike(like) | AuditLog.action.ilike(like)
            | AuditLog.actor_name.ilike(like)
        )
    if date_from:
        try:
            query = query.filter(AuditLog.created_at >= datetime.fromisoformat(date_from))
        except ValueError:
            pass
    if date_to:
        try:
            query = query.filter(AuditLog.created_at <= datetime.fromisoformat(date_to))
        except ValueError:
            pass
    return query


@router.get("", response_model=List[AuditLogOut])
def list_logs(
    actor: Optional[str] = None,
    action: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = Query(default=200, le=1000),
    offset: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = _apply_filters(db.query(AuditLog), actor, action, entity_type,
                           entity_id, search, date_from, date_to)
    logs = query.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()) \
        .offset(offset).limit(limit).all()
    return [audit_service.to_dict(log) for log in logs]


@router.get("/actions", response_model=List[str])
def list_actions(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    rows = db.query(AuditLog.action).distinct().order_by(AuditLog.action).all()
    return [r[0] for r in rows]


@router.get("/export.csv")
def export_csv(
    actor: Optional[str] = None,
    action: Optional[str] = None,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    query = _apply_filters(db.query(AuditLog), actor, action, entity_type,
                           entity_id, search, date_from, date_to)
    logs = query.order_by(AuditLog.created_at.asc()).all()

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "timestamp_utc", "actor", "action", "entity_type",
                     "entity_id", "summary", "before_state", "after_state"])
    for log in logs:
        # Masked again on the way out (audit_service.masked_json), so an entry
        # written by an older build cannot leak a secret through the export.
        writer.writerow([log.id, log.created_at.isoformat(), log.actor_name, log.action,
                         log.entity_type, log.entity_id, log.summary,
                         audit_service.masked_json(log.before_state),
                         audit_service.masked_json(log.after_state)])
    buffer.seek(0)
    filename = f"audit-log-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
