"""Paper mark sheets: photos, scans and PDFs -> the rows of a new batch.

One code path for every way a paper sheet reaches the app (POST /api/scan and
its older alias POST /api/ai/scan). Two engines can read the sheet:

* ``"ocr"`` (the default): the free offline engine in ``app.services.ocr``
  (RapidOCR = PaddleOCR models on onnxruntime, OpenCV page flattening,
  PyMuPDF for PDFs). No key, no network, about 6.5 s per page on a laptop CPU.
* ``"claude"``: the optional Claude service (``ai.extract_sheet``). It is used
  only when an administrator selects it in Settings *and* the service reports
  that it is available, and only for a single photo or PDF it accepts. In
  every other case the OCR engine reads the sheet and a warning says why, so
  a key is never required.

Whichever engine reads it, the result has one shape - rows of enrollment,
name, marks, legibility and note - so the batch then goes through the same
validation, roster matching and human approval as an uploaded spreadsheet. A
value the reader was not sure of carries a note and is held for review.

The OCR engine is CPU heavy, so it runs in a worker thread behind a
process-wide gate sized by the ``ocr_max_concurrent`` setting (default 1):
several teachers uploading at once queue instead of starving the server, and
a long queue is refused politely (``ScanBusy``) instead of growing without end.

The OCR modules (OpenCV, numpy, onnxruntime) are imported only when a sheet is
read, so the rest of the app still starts on a server that lacks them.
"""
from __future__ import annotations

import functools
import importlib.util
import io
import json
import logging
import math
import numbers
import re
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from ..models import BatchRow, Enrollment, Exam, Student, UploadBatch
from . import ai as ai_service
from . import settings_store

logger = logging.getLogger("marks-entry.scan")

ENGINE_OCR = "ocr"
ENGINE_CLAUDE = "claude"
ENGINES = (ENGINE_OCR, ENGINE_CLAUDE)
# UploadBatch.source_type of a batch read by each engine.
SOURCE_TYPES = {ENGINE_OCR: "ocr_scan", ENGINE_CLAUDE: "ai_scan"}

# Upload limits. The OCR engine applies the same ones (ocr.loading); they are
# repeated here so the API can refuse an upload without loading OpenCV.
MAX_FILES = 10
MAX_FILE_MB = 20
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
ACCEPTED_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".pdf")
# The largest request body worth parsing: every file at its limit, plus the
# multipart framing and form fields.
MAX_UPLOAD_BYTES = MAX_FILES * MAX_FILE_BYTES + 1024 * 1024

# How long a sheet waits for its turn, and how many may wait at once. Each
# waiting request holds a worker thread, so the queue is kept short.
QUEUE_WAIT_SECONDS = 150.0
MAX_QUEUED = 8

# Row snippets: padding around the row's box and the widest picture sent.
SNIPPET_PADDING = 12
SNIPPET_MAX_WIDTH = 1000
PAGE_CACHE_SIZE = 2            # decoded pages kept for the snippets of one review

LEGIBILITY = ("clear", "uncertain", "illegible")
# Modules the OCR engine imports; reported missing as a whole, not one by one.
OCR_MODULES = ("rapidocr", "onnxruntime", "cv2", "numpy", "PIL", "pymupdf")
# Stored page images are named by this module; anything else is never served.
_PAGE_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,120}\.png$")


class ScanInputError(ValueError):
    """The upload cannot be read (wrong type, empty, too many pages, no mark
    table...). ``str(error)`` is written for the teacher."""


class ScanBusy(RuntimeError):
    """Too many sheets are being read right now; the message says to retry."""


class ScanUnavailable(RuntimeError):
    """No engine can read sheets on this server (OCR components missing)."""


# ------------------------------------------------------------- read gate
class ReadGate:
    """A process-wide counting semaphore whose size may change between calls.

    The limit is passed on every ``acquire`` (it is the ocr_max_concurrent
    setting, which an administrator may change at any time), so no restart is
    needed. At most ``max_waiting`` callers wait for a slot; one more is
    refused at once, and a caller that waited ``timeout`` seconds gives up.
    """

    def __init__(self, max_waiting: int = MAX_QUEUED):
        self._cond = threading.Condition()
        self._active = 0
        self._waiting = 0
        self.max_waiting = max_waiting

    def acquire(self, limit: int, timeout: float) -> bool:
        limit = max(1, int(limit))
        with self._cond:
            if self._active < limit:
                self._active += 1
                return True
            if self._waiting >= self.max_waiting:
                return False
            self._waiting += 1
            try:
                if not self._cond.wait_for(lambda: self._active < limit, timeout):
                    return False
                self._active += 1
                return True
            finally:
                self._waiting -= 1

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify_all()

    @contextmanager
    def slot(self, limit: int, timeout: float) -> Iterator[None]:
        if not self.acquire(limit, timeout):
            raise ScanBusy("Other paper sheets are being read on the server right now. "
                           "Try again in a minute.")
        try:
            yield
        finally:
            self.release()

    def snapshot(self) -> Dict[str, int]:
        with self._cond:
            return {"active": self._active, "waiting": self._waiting}


GATE = ReadGate()

# Typical seconds per page of each engine: a running average of the reads this
# process has done, starting from what the engine takes on a laptop CPU.
_speed_lock = threading.Lock()
_SECONDS_PER_PAGE: Dict[str, float] = {ENGINE_OCR: 6.5, ENGINE_CLAUDE: 20.0}


def seconds_per_page(engine: str) -> float:
    with _speed_lock:
        return round(_SECONDS_PER_PAGE.get(engine, _SECONDS_PER_PAGE[ENGINE_OCR]), 1)


def _record_speed(engine: str, seconds: float, pages: int) -> None:
    if pages <= 0 or seconds <= 0:
        return
    with _speed_lock:
        previous = _SECONDS_PER_PAGE.get(engine, seconds / pages)
        _SECONDS_PER_PAGE[engine] = 0.7 * previous + 0.3 * (seconds / pages)


# --------------------------------------------------------------- settings
def configured_engine(db: Session) -> str:
    """The scan_engine setting ("ocr" or "claude"); anything else means OCR."""
    value = str(settings_store.get_setting(db, "scan_engine", ENGINE_OCR) or "").strip().lower()
    return value if value in ENGINES else ENGINE_OCR


def ocr_limit(db: Session) -> int:
    """The ocr_max_concurrent setting (sheets read at once in this process), as
    a whole number inside its range."""
    low, high = (int(v) for v in settings_store.NUMERIC_KEYS["ocr_max_concurrent"])
    try:
        value = int(float(settings_store.get_setting(db, "ocr_max_concurrent", str(low))))
    except (TypeError, ValueError):
        value = low
    return max(low, min(high, value))


@functools.lru_cache(maxsize=1)
def _missing_modules() -> Tuple[str, ...]:
    return tuple(name for name in OCR_MODULES if importlib.util.find_spec(name) is None)


def missing_ocr_modules() -> List[str]:
    """OCR components not installed in this Python (empty when all are there).
    Looked up once per process: installing them needs a restart anyway."""
    return list(_missing_modules())


def _ocr_missing_message(missing: Sequence[str]) -> str:
    return ("The offline OCR engine is not installed on this server (missing: "
            f"{', '.join(missing)}). Run `pip install -r backend/requirements.txt` there and "
            "restart it.")


def status(db: Session) -> Dict[str, Any]:
    """GET /api/scan/status: what a single-file upload would use right now."""
    engine = ENGINE_OCR
    if configured_engine(db) == ENGINE_CLAUDE and ai_service.status(db)["available"]:
        engine = ENGINE_CLAUDE
    return {
        "available": engine == ENGINE_CLAUDE or not missing_ocr_modules(),
        "engine": engine,
        "max_files": MAX_FILES,
        "max_file_mb": MAX_FILE_MB,
        "accepted": list(ACCEPTED_EXTENSIONS),
        "seconds_per_page": seconds_per_page(engine),
    }


# ------------------------------------------------------------ preparation
@dataclass
class ScanJob:
    """Everything a read needs, captured before the slow part (no ORM objects,
    so no database connection is held while the sheet is read)."""
    exam_label: str
    max_marks: float
    roster: List[Dict[str, str]]
    engine: str
    ocr_limit: int
    max_rows: int
    model: str = ""
    warnings: List[str] = field(default_factory=list)


def exam_label(exam: Exam) -> str:
    return f"{exam.course.code} {exam.course.name} - {exam.exam_type}"


def roster_hint(db: Session, course_id: int) -> List[Dict[str, str]]:
    """The course's active students. The OCR engine learns only the *shape* of
    enrollment numbers from it; the Claude reader gets it to help with
    handwriting. Neither may fill a gap from it - the matcher matches."""
    students = (db.query(Student).join(Enrollment, Enrollment.student_id == Student.id)
                .filter(Enrollment.course_id == course_id, Student.is_active.is_(True))
                .order_by(Student.enrollment_no).all())
    return [{"enrollment_no": s.enrollment_no, "name": s.name} for s in students]


def choose_engine(db: Session, files: Sequence[Tuple[str, bytes]]) -> Tuple[str, List[str], str]:
    """(engine, warnings explaining a fallback, Claude model name or '')."""
    if configured_engine(db) != ENGINE_CLAUDE:
        return ENGINE_OCR, [], ""
    info = ai_service.status(db)
    reason = ""
    if not info["available"]:
        reason = f"it is not available ({info['reason'].rstrip('.')})"
    elif len(files) != 1:
        reason = f"it reads one file at a time and {len(files)} were uploaded"
    elif ai_service.media_type_for(files[0][0]) is None:
        reason = f"it does not take '{Path(files[0][0]).suffix or 'unnamed'}' files"
    if reason:
        return ENGINE_OCR, [f"The Claude reader chosen in Settings was not used because "
                            f"{reason}; the offline OCR engine read the sheet."], ""
    return ENGINE_CLAUDE, [], info["model"]


def prepare(db: Session, exam: Exam, files: Sequence[Tuple[str, bytes]]) -> ScanJob:
    engine, warnings, model = choose_engine(db, files)
    return ScanJob(
        exam_label=exam_label(exam), max_marks=exam.max_marks,
        roster=roster_hint(db, exam.course_id), engine=engine, ocr_limit=ocr_limit(db),
        max_rows=int(settings_store.get_float_setting(db, "max_rows_per_batch", 500)),
        model=model, warnings=warnings)


# ---------------------------------------------------------------- reading
def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 3) if math.isfinite(number) else None


def _box(value: Any) -> Optional[List[float]]:
    """[x0, y0, x1, y1] in page pixels with x1 > x0 and y1 > y0, or None.
    A corner a little off the page (text boxes may overhang) is moved onto it."""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    values = [_number(v) for v in value]
    if any(v is None for v in values):
        return None
    x0, y0, x1, y1 = (max(0.0, v) for v in values)
    if x1 <= x0 or y1 <= y0:
        return None
    return [round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1)]


def _clean_row(raw: Dict[str, Any]) -> Dict[str, Any]:
    """One row as both engines report it, in one shape. ``page`` becomes
    1-based (the first page is 1), like the row numbers of a sheet."""
    legibility = _text(raw.get("legibility")).lower() or "clear"
    if legibility not in LEGIBILITY:
        legibility = "uncertain"
    page = raw.get("page")
    if isinstance(page, numbers.Integral) and not isinstance(page, bool) and page >= 0:
        page = int(page) + 1
    else:
        page = None
    return {
        "enrollment": _text(raw.get("enrollment")),
        "name": _text(raw.get("name")),
        "marks": _text(raw.get("marks")),
        "legibility": legibility,
        "note": _text(raw.get("note")),
        "confidence": _number(raw.get("confidence")),
        "page": page,
        "box": _box(raw.get("box")),
    }


def _kept(row: Dict[str, Any]) -> bool:
    """A row with nothing on it is dropped; one the reader saw but could not
    read stays, so a person decides what it was."""
    return bool(row["enrollment"] or row["name"] or row["marks"] or row["legibility"] != "clear")


def source_note(row: Dict[str, Any]) -> str:
    """BatchRow.source_note: why a row needs checking against the paper, or ''.
    A non-empty note makes the validator flag the row and the matcher hold it."""
    if row["legibility"] == "clear":
        return ""
    note = row["note"] or f"The reader marked this row {row['legibility']}."
    return note if note.endswith(".") else note + "."


def _pdf_pages(name: str, data: bytes) -> int:
    """Pages of a PDF (1 for anything else, or when PyMuPDF is missing)."""
    if b"%PDF-" not in data[:1024]:
        return 1
    try:
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as doc:
            return max(1, doc.page_count)
    except Exception:  # noqa: BLE001 - only a count for the response
        logger.debug("Could not count the pages of %s", name, exc_info=True)
        return 1


def _read_with_ocr(files: Sequence[Tuple[str, bytes]], job: ScanJob) -> Dict[str, Any]:
    missing = missing_ocr_modules()
    if missing:
        raise ScanUnavailable(_ocr_missing_message(missing))
    from . import ocr  # loads OpenCV / numpy: only when a sheet is read

    with GATE.slot(job.ocr_limit, QUEUE_WAIT_SECONDS):
        started = time.perf_counter()
        try:
            raw = ocr.read_sheet(list(files), max_marks=job.max_marks, roster=job.roster,
                                 options={"include_pages": True})
        except ocr.SheetReadError as exc:
            raise ScanInputError(str(exc)) from exc
        except ImportError as exc:
            raise ScanUnavailable(_ocr_missing_message([exc.name or str(exc)])) from exc
        seconds = time.perf_counter() - started
    stats = raw.get("stats") or {}
    pages = [p if isinstance(p, (bytes, bytearray)) else b"" for p in raw.get("pages") or []]
    return {
        "engine": ENGINE_OCR,
        "rows": [_clean_row(r) for r in raw.get("rows") or []],
        "warnings": [str(w) for w in raw.get("warnings") or []],
        "sheet_title": _text(raw.get("sheet_title")),
        "pages": pages,
        "page_count": int(stats.get("pages") or len(pages) or 1),
        "seconds": round(seconds, 2),
        "model": "",
    }


def _read_with_claude(db: Session, files: Sequence[Tuple[str, bytes]],
                      job: ScanJob) -> Dict[str, Any]:
    name, data = files[0]
    started = time.perf_counter()
    try:
        raw = ai_service.extract_sheet(db, name, data, job.exam_label, job.max_marks,
                                       job.roster)
    except ValueError as exc:        # its own input checks (file type, size)
        raise ScanInputError(str(exc)) from exc
    rows = []
    for item in raw.get("rows") or []:
        row = _clean_row(item)
        row.update(page=None, box=None, confidence=None)   # the model reports no geometry
        rows.append(row)
    return {
        "engine": ENGINE_CLAUDE,
        "rows": rows,
        "warnings": [str(w) for w in raw.get("warnings") or []],
        "sheet_title": _text(raw.get("sheet_title")),
        "pages": [],
        "page_count": _pdf_pages(name, data),
        "seconds": round(time.perf_counter() - started, 2),
        "model": job.model,
    }


def read_paper_sheet(files: Sequence[Tuple[str, bytes]], job: ScanJob,
                     db: Optional[Session] = None) -> Dict[str, Any]:
    """Read every student row of a paper sheet (blocking: call it in a worker thread).

    ``files``: [(file name, bytes)] in page order. Returns ``{"engine", "rows",
    "warnings", "sheet_title", "pages" (normalised page PNGs, OCR only),
    "page_count", "seconds", "model"}``; each row is ``{"enrollment", "name",
    "marks", "legibility", "note", "confidence", "page" (1-based), "box"}``.
    Empty rows are dropped. Raises ``ScanInputError`` with a message for the
    teacher when the upload cannot be read, ``ScanBusy`` when the queue is
    full, ``ScanUnavailable`` when no engine is installed. A Claude failure
    falls back to the OCR engine with a warning.
    """
    warnings = list(job.warnings)
    result = None
    if job.engine == ENGINE_CLAUDE and db is not None:
        try:
            result = _read_with_claude(db, files, job)
        except (ai_service.AIUnavailable, ai_service.AIError) as exc:
            logger.warning("Claude could not read the sheet, using OCR instead: %s", exc)
            warnings.append(f"The Claude reader failed ({str(exc).rstrip('.')}); the offline "
                            "OCR engine read the sheet instead.")
    if result is None:
        result = _read_with_ocr(files, job)
    result["rows"] = [r for r in result["rows"] if _kept(r)]
    result["warnings"] = warnings + result["warnings"]
    _record_speed(result["engine"], result["seconds"], result["page_count"])
    return result


# ---------------------------------------------------------------- snippets
def page_names(batch: Optional[UploadBatch]) -> List[str]:
    """Stored page image names of a scanned batch, in page order ('' = not stored)."""
    try:
        value = json.loads(getattr(batch, "source_pages", None) or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [v if isinstance(v, str) else "" for v in value]


def is_page_name(name: str) -> bool:
    """A page image name this module wrote: a plain file name, no path in it."""
    return bool(name) and _PAGE_FILE.match(name) is not None


def snippet_source(row: BatchRow) -> Optional[Tuple[str, List[float]]]:
    """(stored page image name, box) for the row's snippet, or None when the
    row was not read from a stored page (spreadsheets, the Claude reader)."""
    if row.source_page is None or not row.source_box:
        return None
    try:
        box = _box(json.loads(row.source_box))
    except (TypeError, ValueError):
        return None
    names = page_names(row.batch)
    index = row.source_page - 1
    if box is None or not 0 <= index < len(names) or not is_page_name(names[index]):
        return None
    return names[index], box


_page_cache: "OrderedDict[Tuple[str, int, int], Any]" = OrderedDict()
_page_cache_lock = threading.Lock()


def _open_page(path: Path):
    """The decoded page image, from a small cache: a reviewer looks at the rows
    of one page in turn, and decoding a whole page per row costs ~0.1 s."""
    from PIL import Image

    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _page_cache_lock:
        image = _page_cache.get(key)
        if image is not None:
            _page_cache.move_to_end(key)
            return image
    with Image.open(path) as opened:
        opened.load()
        image = opened.convert("RGB") if opened.mode not in ("RGB", "L") else opened.copy()
    with _page_cache_lock:
        _page_cache[key] = image
        while len(_page_cache) > PAGE_CACHE_SIZE:
            _page_cache.popitem(last=False)
    return image


def render_snippet(path: Path, box: Sequence[float], padding: int = SNIPPET_PADDING,
                   max_width: int = SNIPPET_MAX_WIDTH) -> bytes:
    """PNG of ``box`` cut out of the page image at ``path``, padded and at most
    ``max_width`` wide. Raises ValueError when the box lies outside the page."""
    from PIL import Image

    page = _open_page(path)
    width, height = page.size
    x0 = max(0, int(math.floor(box[0])) - padding)
    y0 = max(0, int(math.floor(box[1])) - padding)
    x1 = min(width, int(math.ceil(box[2])) + padding)
    y1 = min(height, int(math.ceil(box[3])) + padding)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ValueError("The row's box lies outside its page.")
    with _page_cache_lock:          # the cached image is shared between threads
        crop = page.crop((x0, y0, x1, y1))
    if crop.width > max_width:
        crop = crop.resize((max_width, max(1, round(crop.height * max_width / crop.width))),
                           Image.Resampling.LANCZOS)
    out = io.BytesIO()
    crop.save(out, format="PNG")
    return out.getvalue()
