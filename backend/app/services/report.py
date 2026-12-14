"""Final processing report and audit summary assembly."""
from datetime import datetime
from typing import Any, Dict

from sqlalchemy.orm import Session

from ..models import AuditLog, UploadBatch
from . import audit as audit_service
from . import settings_store
from .serializers import batch_to_dict, count_rows, row_to_dict, run_to_dict


def build_report(db: Session, batch: UploadBatch) -> Dict[str, Any]:
    settings = settings_store.get_all(db)
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.entity_type.in_(("batch", "batch_row", "automation_run")))
        .filter(
            (AuditLog.entity_id == str(batch.id))
            | (AuditLog.summary.like(f"%batch #{batch.id}%"))
        )
        .order_by(AuditLog.created_at.asc())
        .all()
    )
    rows = sorted(batch.rows, key=lambda r: r.row_number)
    return {
        "batch": batch_to_dict(batch),
        "generated_at": datetime.utcnow(),
        "institution": settings.get("institution_name", ""),
        "department": settings.get("department_name", ""),
        "faculty": batch.uploader.name if batch.uploader else "",
        "approver": batch.approver.name if batch.approver else None,
        "totals": count_rows(batch),
        "runs": [run_to_dict(r) for r in sorted(batch.runs, key=lambda r: r.id)],
        "rows": [row_to_dict(r) for r in rows],
        "audit_summary": [audit_service.to_dict(log) for log in logs],
    }
