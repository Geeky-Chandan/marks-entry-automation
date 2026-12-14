"""Paper mark sheets: photos, scans and PDFs read into a new batch.

    POST /api/scan                                    files (1-10), exam_id, notes
    GET  /api/scan/status                             engine, limits, typical speed
    GET  /api/scan/batches/{batch_id}/rows/{row_id}/snippet   the row on the paper (PNG)

The sheet is read by the free offline OCR engine (or, when an administrator
chose it and it is available, the optional Claude reader) - see
services/scan.py. The batch it creates then goes through the same validation,
roster matching and approval as an uploaded spreadsheet; a value the reader was
unsure of carries a source note, which holds the row for review.

POST /api/ai/scan is an older alias of the same code (one ``file`` field).
"""
import hashlib
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ..config import UPLOAD_DIR
from ..constants import AuditAction, BatchStatus, RowStatus
from ..database import get_db
from ..deps import get_current_user
from ..models import BatchRow, Exam, UploadBatch, User
from ..schemas import ScanResultOut, ScanStatusOut
from ..services import audit as audit_service
from ..services import scan as scan_service
from ..services.serializers import batch_to_dict

logger = logging.getLogger("marks-entry.scan")

router = APIRouter(prefix="/api/scan", tags=["scan"])

# Lengths of the BatchRow / UploadBatch text columns.
_RAW_LIMITS = {"enrollment": 80, "name": 200, "marks": 80}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


# ------------------------------------------------------------------ status
@router.get("/status", response_model=ScanStatusOut)
def scan_status(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """Which engine reads a sheet now, the upload limits and the typical speed."""
    return scan_service.status(db)


# ------------------------------------------------------------------- scan
@router.post("", status_code=201, response_model=ScanResultOut)
async def scan_sheet(
    files: Optional[List[UploadFile]] = File(default=None),
    exam_id: int = Form(...),
    notes: str = Form(default=""),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Read photos / scans / PDFs of one paper mark sheet into a new batch.

    Send every file under the repeated ``files`` field, in page order (page 1,
    page 2, ...): they become one batch. At most 10 files of up to 20 MB each,
    10 pages in total.
    """
    return await scan_upload(db, user, exam_id, files or [], notes)


async def scan_upload(db: Session, user: User, exam_id: int, uploads: Sequence[UploadFile],
                      notes: str = "") -> Dict:
    """The whole upload: POST /api/scan and its alias POST /api/ai/scan."""
    exam = _exam_for_upload(db, exam_id)
    files = await _read_uploads(uploads)
    job = scan_service.prepare(db, exam, files)
    # End the read transaction: no database connection is held while the sheet
    # is read, which can take minutes when other sheets are queued.
    db.rollback()

    try:
        result = await run_in_threadpool(
            scan_service.read_paper_sheet, files, job,
            db if job.engine == scan_service.ENGINE_CLAUDE else None)
    except scan_service.ScanBusy as exc:
        raise HTTPException(429, str(exc)) from exc
    except scan_service.ScanUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except scan_service.ScanInputError as exc:      # written for the teacher
        raise HTTPException(400, str(exc)) from exc

    rows = result["rows"]
    if not rows:
        raise HTTPException(422, " ".join(["No student rows could be read from that sheet."]
                                          + result["warnings"]))
    if len(rows) > job.max_rows:
        raise HTTPException(400, f"The sheet has {len(rows)} rows; the limit is {job.max_rows}.")

    # The exam may have been locked (or deleted) while the sheet was read.
    exam = _exam_for_upload(db, exam_id)
    stored = await run_in_threadpool(_store_files, files, result["pages"])
    try:
        batch, uncertain = _create_batch(db, user, exam, files, stored, result, notes)
    except Exception:
        db.rollback()
        _remove_files(stored["originals"] + stored["pages"])
        raise
    return {
        "batch": batch_to_dict(batch),
        "uncertain": uncertain,
        "warnings": result["warnings"],
        "sheet_title": result["sheet_title"],
        "pages": result["page_count"],
        "seconds": result["seconds"],
        "engine": result["engine"],
    }


def _exam_for_upload(db: Session, exam_id: int) -> Exam:
    exam = db.get(Exam, exam_id)
    if exam is None:
        raise HTTPException(404, "Exam not found.")
    if exam.is_locked:
        raise HTTPException(409, f"{exam.course.code} {exam.exam_type} is locked for mark "
                                 "entry. Ask the exam cell to unlock it.")
    return exam


def _display_name(filename: Optional[str], index: int) -> str:
    """The file's own name (browsers on Windows may send a whole path)."""
    name = re.split(r"[\\/]", filename or "")[-1].strip()
    return name[:200] or f"file {index + 1}"


async def _read_uploads(uploads: Sequence[UploadFile]) -> List[Tuple[str, bytes]]:
    """[(name, bytes)] of every upload, refusing an empty or oversized file and
    more files than the engine reads at once. A file is never read past its
    limit, so an oversized one costs no memory."""
    if not uploads:
        raise HTTPException(400, "No file was uploaded. Choose a photo or PDF of the mark sheet.")
    if len(uploads) > scan_service.MAX_FILES:
        raise HTTPException(400, f"{len(uploads)} files were chosen; at most "
                                 f"{scan_service.MAX_FILES} can be read at once. Upload the rest "
                                 "as another sheet.")
    files = []
    for index, upload in enumerate(uploads):
        name = _display_name(upload.filename, index)
        data = await upload.read(scan_service.MAX_FILE_BYTES + 1)
        if not data:
            raise HTTPException(400, f"'{name}' is empty. Choose the photo or PDF again.")
        if len(data) > scan_service.MAX_FILE_BYTES:
            size = max(upload.size or 0, len(data))
            raise HTTPException(400, f"'{name}' is {size / 1048576:.1f} MB; each file can be at "
                                     f"most {scan_service.MAX_FILE_MB} MB. Lower the photo "
                                     "resolution or split the PDF.")
        files.append((name, data))
    return files


def _store_files(files: Sequence[Tuple[str, bytes]], pages: Sequence[bytes]) -> Dict[str, List[str]]:
    """Write the originals and the normalised page images under UPLOAD_DIR.

    Every file gets a fresh uuid name; a page that could not be encoded is
    recorded as '' so page numbers keep pointing at the right image."""
    stored: Dict[str, List[str]] = {"originals": [], "pages": []}
    try:
        for name, data in files:
            safe = _SAFE_NAME.sub("_", name).strip("._") or "scan"
            stored_name = f"{uuid.uuid4().hex}-{safe[-100:]}"
            (UPLOAD_DIR / stored_name).write_bytes(data)
            stored["originals"].append(stored_name)
        for number, png in enumerate(pages, start=1):
            if not png:
                stored["pages"].append("")
                continue
            page_name = f"{uuid.uuid4().hex}-page{number}.png"
            (UPLOAD_DIR / page_name).write_bytes(png)
            stored["pages"].append(page_name)
    except OSError:
        _remove_files(stored["originals"] + stored["pages"])
        raise
    return stored


def _remove_files(names: Sequence[str]) -> None:
    for name in names:
        if name:
            try:
                (UPLOAD_DIR / name).unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove %s after a failed scan upload", name)


def _batch_notes(notes: str, result: Dict) -> str:
    reader = "AI" if result["engine"] == scan_service.ENGINE_CLAUDE else "offline OCR"
    title = result["sheet_title"]
    pages = result["page_count"]
    text = (f"Read by {reader} from a scanned sheet"
            + (f" titled '{title}'" if title else "")
            + (f" ({pages} pages)" if pages > 1 else "") + ".")
    return (notes.strip() + "\n" if notes.strip() else "") + text


def _create_batch(db: Session, user: User, exam: Exam, files: Sequence[Tuple[str, bytes]],
                  stored: Dict[str, List[str]], result: Dict, notes: str):
    engine = result["engine"]
    source_type = scan_service.SOURCE_TYPES[engine]
    rows = result["rows"]
    first = files[0][0]
    original = first if len(files) == 1 else f"{first} (+{len(files) - 1} more)"
    digest = hashlib.sha256()          # over every original, in upload order
    for _name, data in files:
        digest.update(data)

    batch = UploadBatch(
        exam_id=exam.id, uploaded_by=user.id, original_filename=original[:255],
        stored_filename=stored["originals"][0], file_hash=digest.hexdigest(),
        file_size=sum(len(data) for _name, data in files), row_count=len(rows),
        status=BatchStatus.UPLOADED, column_map=json.dumps({"source": source_type}),
        source_type=source_type, notes=_batch_notes(notes, result),
        source_pages=json.dumps(stored["pages"]),
    )
    db.add(batch)
    db.flush()

    uncertain = 0
    for number, row in enumerate(rows, start=1):
        note = scan_service.source_note(row)
        uncertain += row["legibility"] != "clear"
        db.add(BatchRow(
            batch_id=batch.id, row_number=number,
            raw_enrollment=row["enrollment"][:_RAW_LIMITS["enrollment"]],
            raw_name=row["name"][:_RAW_LIMITS["name"]],
            raw_marks=row["marks"][:_RAW_LIMITS["marks"]],
            source_note=note, source_page=row["page"],
            source_box=json.dumps(row["box"]) if row["box"] else None,
            source_confidence=row["confidence"], final_status=RowStatus.PENDING,
        ))

    who = "AI" if engine == scan_service.ENGINE_CLAUDE else "Offline OCR"
    after = {
        "engine": engine, "rows": len(rows), "uncertain": uncertain,
        "pages": result["page_count"], "seconds": result["seconds"],
        "warnings": result["warnings"], "sha256": batch.file_hash,
        "files": [{"name": name, "bytes": len(data),
                   "sha256": hashlib.sha256(data).hexdigest(), "stored": stored_name}
                  for (name, data), stored_name in zip(files, stored["originals"])],
    }
    if result.get("model"):
        after["model"] = result["model"]
    audit_service.record(
        db, user, AuditAction.AI_SCAN, "batch", batch.id,
        summary=f"{who} read {len(rows)} rows ({uncertain} uncertain) from '{original}' into "
                f"batch #{batch.id} for {exam.course.code} {exam.exam_type}.",
        after=after,
    )
    db.commit()
    db.refresh(batch)
    return batch, uncertain


# ----------------------------------------------------------------- snippet
@router.get("/batches/{batch_id}/rows/{row_id}/snippet")
def row_snippet(batch_id: int, row_id: int, db: Session = Depends(get_db),
                user: User = Depends(get_current_user)):
    """The row cut out of the flattened page it was read from (PNG, padded,
    at most 1000 px wide), to compare with what was read.

    Only page images recorded for the batch are ever opened, by the name the
    upload gave them, from the upload folder itself.
    """
    batch = db.get(UploadBatch, batch_id)
    row = db.get(BatchRow, row_id)
    if batch is None or row is None or row.batch_id != batch.id:
        raise HTTPException(404, "Row not found in this batch.")
    source = scan_service.snippet_source(row)
    if source is None:
        raise HTTPException(404, "There is no picture of this row: it was not read from a "
                                 "scanned page.")
    page_name, box = source
    path = page_path(page_name)
    if path is None or not path.is_file():
        raise HTTPException(404, "The page image of this row is no longer stored.")
    try:
        png = scan_service.render_snippet(path, box)
    except (OSError, ValueError) as exc:
        logger.warning("Snippet of row %s (batch %s) failed: %s", row.id, batch.id, exc)
        message = "The picture of this row could not be cut from its page."
        raise HTTPException(404, message) from exc
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "private, max-age=3600"})


def page_path(name: str) -> Optional[Path]:
    """The stored page image ``name`` directly inside UPLOAD_DIR, or None for
    anything that is not a page name this app wrote (no path tricks)."""
    if not scan_service.is_page_name(name):
        return None
    folder = UPLOAD_DIR.resolve()
    path = (folder / name).resolve()
    return path if path.parent == folder else None
