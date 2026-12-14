"""Paper mark sheets through the API: POST /api/scan, its alias, snippets, status.

    python backend/test_paper_scan.py

Self-contained like test_api_guards.py: no running stack. It imports the
FastAPI app against a throwaway SQLite database and artifact folder (system
temp directory, or SCAN_TEST_DIR) and calls the real endpoints through
Starlette's TestClient. No AI key is used (AI_ENABLED=false): the sample
sheets in docs/sample-data/paper/ are read by the offline OCR engine, which
takes a few seconds to half a minute per page on a laptop CPU, so a full run
takes a few minutes. Checks of the gate, the error paths and the optional
Claude reader use stand-ins for the engines and run in moments.

Covers: the status endpoint; single photo (01), sideways 8.3 MB phone photo
(03), one sheet in two photos sent as one request (04) and the messy sheet
(05) for ARO373 IA1 - rows read, source_type ocr_scan, stored originals and
page images, file hash over all originals, row source fields, snippets (PNG,
size, cache header, any signed-in user), uncertain rows carrying a source
note and never READY after validation and matching; the /api/ai/scan alias;
upload errors (no file, empty, unsupported, HEIC, too many pages, 11 files,
oversized file and body, locked and unknown exam, nothing on the page) and
anonymous 401s; snippet refusals (no box, other batch, path tricks, missing
image, box off the page); the scan settings; the read gate (queueing, limit,
busy refusal); 422 when nothing was read; the row limit; an exam locked while
its sheet was read; the Claude reader (used, falling back to OCR with a
warning) and a server without the OCR engine; the additive migration.

Every check prints PASS or FAIL; the exit code is 1 if anything failed.
Matching outcomes (which student a row is bound to, names-only sheets) are
the matcher's business and deliberately not asserted here.
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# --- isolated environment, set BEFORE the app is imported --------------------
WORK = Path(os.getenv("SCAN_TEST_DIR") or Path(tempfile.gettempdir()) / "paper-scan-test")
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{(WORK / 'api.db').as_posix()}"
os.environ["ARTIFACTS_DIR"] = str(WORK / "artifacts")
os.environ["SECRET_KEY"] = "paper-scan-test-secret"
os.environ["AI_ENABLED"] = "false"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["APP_ENV"] = "development"

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
SAMPLES = HERE.parent / "docs" / "sample-data" / "paper"
EXPECTED = json.loads((SAMPLES / "expected.json").read_text(encoding="utf-8"))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402

from app import main  # noqa: E402
from app.config import UPLOAD_DIR  # noqa: E402
from app.constants import AuditAction, RowStatus  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.migrations import run_migrations  # noqa: E402
from app.models import AuditLog, BatchRow, Course, Exam, UploadBatch  # noqa: E402
from app.services import ai as ai_service  # noqa: E402
from app.services import scan as scan_service  # noqa: E402

client = TestClient(main.app)          # no `with`: no lifespan, so no worker pool
RESULTS = {"pass": 0, "fail": 0}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CONTRACT_ACCEPTED = [".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".pdf"]
MEDIA = {".jpg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}


def check(label, condition, detail=""):
    ok = bool(condition)
    RESULTS["pass" if ok else "fail"] += 1
    print(("PASS " if ok else "FAIL ") + label + ("" if ok or not detail else f"  [{detail}]"),
          flush=True)
    return ok


def section(fn):
    print(f"--- {fn.__name__}", flush=True)
    try:
        fn()
    except Exception:  # noqa: BLE001
        check(f"{fn.__name__} raised\n{traceback.format_exc()}", False)
    return fn


# ------------------------------------------------------------------ fixtures
def login(email, password):
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


ADMIN = login("admin@demo.edu", "admin123")
FACULTY = login("rohit.singh@ggsipu.ac.in", "faculty123")


def find_exam(course_code="ARO373", exam_type="Internal Assessment 1"):
    db = SessionLocal()
    try:
        return (db.query(Exam).join(Course, Course.id == Exam.course_id)
                .filter(Course.code == course_code, Exam.exam_type == exam_type).one().id)
    finally:
        db.close()


EXAM_ID = find_exam()
_sheet_counter = {"n": 0}


def new_exam(locked=False):
    """Another exam of the ARO373 course (its own batches, optionally locked)."""
    db = SessionLocal()
    try:
        _sheet_counter["n"] += 1
        base = db.get(Exam, EXAM_ID)
        exam = Exam(course_id=base.course_id, exam_type=f"Scan test {_sheet_counter['n']}",
                    max_marks=base.max_marks, portal_code=f"SCAN-{_sheet_counter['n']}",
                    is_locked=locked)
        db.add(exam)
        db.commit()
        return exam.id
    finally:
        db.close()


def sample(name):
    return SAMPLES / name


def upload(paths_or_files, exam_id=EXAM_ID, headers=None, url="/api/scan", field="files",
           notes=""):
    """POST files (paths, or (name, bytes) pairs) under one repeated field."""
    files = []
    for item in paths_or_files:
        if isinstance(item, Path):
            files.append((field, (item.name, item.read_bytes(),
                                  MEDIA.get(item.suffix.lower(), "application/octet-stream"))))
        else:
            name, data = item
            files.append((field, (name, data, "application/octet-stream")))
    data = {"exam_id": str(exam_id)}
    if notes:
        data["notes"] = notes
    return client.post(url, headers=ADMIN if headers is None else headers, data=data,
                       files=files)


def rows_of(batch_id, headers=None):
    r = client.get(f"/api/batches/{batch_id}/rows", headers=headers or ADMIN)
    assert r.status_code == 200, r.text
    return r.json()


def snippet(batch_id, row_id, headers=None):
    return client.get(f"/api/scan/batches/{batch_id}/rows/{row_id}/snippet",
                      headers=ADMIN if headers is None else headers)


def png_size(content):
    with Image.open(io.BytesIO(content)) as img:
        return img.size


def png_bytes(width=600, height=400, colour=(250, 250, 245)):
    out = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(out, format="PNG")
    return out.getvalue()


def detail(response):
    try:
        return response.json().get("message") or response.json().get("detail") or ""
    except ValueError:
        return response.text


def batch_record(batch_id):
    db = SessionLocal()
    try:
        batch = db.get(UploadBatch, batch_id)
        return {"source_pages": json.loads(batch.source_pages or "[]"),
                "stored_filename": batch.stored_filename, "file_hash": batch.file_hash,
                "file_size": batch.file_size, "notes": batch.notes,
                "boxes": {r.id: r.source_box for r in batch.rows}}
    finally:
        db.close()


def scan_audit(batch_id):
    db = SessionLocal()
    try:
        entry = (db.query(AuditLog).filter(AuditLog.action == AuditAction.AI_SCAN,
                                           AuditLog.entity_id == str(batch_id)).one_or_none())
        return None if entry is None else {"summary": entry.summary,
                                           "after": json.loads(entry.after_state or "{}")}
    finally:
        db.close()


def batch_count():
    db = SessionLocal()
    try:
        return db.query(UploadBatch).count()
    finally:
        db.close()


def upload_files():
    return sorted(p.name for p in UPLOAD_DIR.iterdir())


def set_settings(**values):
    r = client.put("/api/settings", headers=ADMIN,
                   json={"values": {k: str(v) for k, v in values.items()}})
    return r


def check_scan_contract(label, body):
    keys = {"batch", "uncertain", "warnings", "sheet_title", "pages", "seconds", "engine"}
    check(f"{label}: payload has exactly the contract keys", set(body) == keys, sorted(body))
    check(f"{label}: types (uncertain int, warnings list, pages int, seconds number)",
          isinstance(body.get("uncertain"), int) and isinstance(body.get("warnings"), list)
          and isinstance(body.get("pages"), int)
          and isinstance(body.get("seconds"), (int, float)) and isinstance(
              body.get("sheet_title"), str))


def check_snippets(label, batch_id, rows, limit=None):
    """Every row (or the first `limit`) has a snippet that is a sensible PNG."""
    chosen = rows if limit is None else rows[:limit]
    bad = []
    for row in chosen:
        r = snippet(batch_id, row["id"])
        if r.status_code != 200 or not r.content.startswith(PNG_SIGNATURE):
            bad.append((row["row_number"], r.status_code))
            continue
        width, height = png_size(r.content)
        if not (300 <= width <= 1000 and 30 <= height <= 400):
            bad.append((row["row_number"], (width, height)))
    check(f"{label}: snippets of {len(chosen)} row(s) are PNG crops of a sensible size",
          not bad, bad[:5])


# ===================================================================== tests
@section
def status_endpoint():
    r = client.get("/api/scan/status", headers=FACULTY)
    check("status: 200 for a signed-in faculty member", r.status_code == 200, r.text)
    body = r.json()
    check("status: exactly the contract keys",
          set(body) == {"available", "engine", "max_files", "max_file_mb", "accepted",
                        "seconds_per_page"}, sorted(body))
    check("status: available, OCR engine, 10 files of 20 MB",
          body.get("available") is True and body.get("engine") == "ocr"
          and body.get("max_files") == 10 and body.get("max_file_mb") == 20, body)
    check("status: the accepted extensions of the contract",
          body.get("accepted") == CONTRACT_ACCEPTED, body.get("accepted"))
    check("status: seconds_per_page is a positive number",
          isinstance(body.get("seconds_per_page"), (int, float)) and body["seconds_per_page"] > 0)
    check("status: anonymous 401", client.get("/api/scan/status").status_code == 401)
    from app.services.ocr import loading
    check("limits agree with the OCR engine (20 MB per file, 10 pages)",
          scan_service.MAX_FILE_BYTES == loading.MAX_FILE_BYTES
          and scan_service.MAX_FILES == loading.MAX_PAGES)


SCANNED = {}


@section
def scan_01_single_photo():
    path = sample("01_enrollment_name_marks_scan.jpg")
    expected = EXPECTED["files"][path.name]["rows"]
    started = time.perf_counter()
    r = upload([path], notes="IA1 marks from the paper copy")
    took = time.perf_counter() - started
    check("01: 201 Created", r.status_code == 201, r.text[:300])
    if r.status_code != 201:
        return
    body = r.json()
    check_scan_contract("01", body)
    batch = body["batch"]
    SCANNED["01"] = batch["id"]
    print(f"     01 read in {body['seconds']:.1f} s ({took:.1f} s for the request)")
    check("01: engine ocr, one page, seconds > 0",
          body["engine"] == "ocr" and body["pages"] == 1 and body["seconds"] > 0, body)
    check("01: every row read (25)", batch["row_count"] == len(expected) == 25,
          batch["row_count"])
    check("01: source_type ocr_scan and column_map {source: ocr_scan}",
          batch["source_type"] == "ocr_scan" and batch["column_map"] == {"source": "ocr_scan"},
          (batch["source_type"], batch["column_map"]))
    check("01: original file name kept", batch["original_filename"] == path.name)
    check("01: status UPLOADED", batch["status"] == "UPLOADED", batch["status"])
    data = path.read_bytes()
    record = batch_record(batch["id"])
    check("01: file_hash is the sha256 of the photo",
          batch["file_hash"] == hashlib.sha256(data).hexdigest())
    check("01: file_size is the photo's size", batch["file_size"] == len(data))
    check("01: notes keep the teacher's note and say how the sheet was read",
          record["notes"].startswith("IA1 marks from the paper copy\n")
          and "offline OCR" in record["notes"], record["notes"])
    stored = UPLOAD_DIR / record["stored_filename"]
    check("01: the original is stored byte for byte under a uuid name",
          stored.is_file() and stored.read_bytes() == data
          and len(record["stored_filename"].split("-", 1)[0]) == 32)
    pages = record["source_pages"]
    check("01: one normalised page image recorded and stored as PNG",
          len(pages) == 1 and (UPLOAD_DIR / pages[0]).is_file()
          and (UPLOAD_DIR / pages[0]).read_bytes().startswith(PNG_SIGNATURE), pages)
    if pages:
        width, height = png_size((UPLOAD_DIR / pages[0]).read_bytes())
        check("01: the page image is at most 2200 px on its long side",
              max(width, height) <= 2200, (width, height))
    rows = rows_of(batch["id"])
    check("01: rows come back in sheet order", [r["row_number"] for r in rows]
          == list(range(1, 26)))
    check("01: every row carries the new source fields",
          all({"source_page", "source_confidence", "has_snippet"} <= set(r) for r in rows))
    check("01: every row is from page 1 with a confidence between 0 and 1",
          all(r["source_page"] == 1 and isinstance(r["source_confidence"], float)
              and 0.0 <= r["source_confidence"] <= 1.0 for r in rows))
    check("01: every row has a snippet", all(r["has_snippet"] for r in rows))
    read = [r["raw_enrollment"] for r in rows]
    exact = sum(a == b["enrollment"] for a, b in zip(read, expected))
    check("01: enrollment numbers come through as read (>= 24 of 25 exact)", exact >= 24,
          f"{exact}/25")
    check("01: rows start PENDING (validation and matching come next)",
          all(r["final_status"] == RowStatus.PENDING for r in rows))
    check("01: uncertain count matches rows with a source note",
          body["uncertain"] == sum(bool(r["source_note"]) for r in rows))

    first = snippet(batch["id"], rows[0]["id"])
    check("01: snippet 200 image/png", first.status_code == 200
          and first.headers.get("content-type") == "image/png", first.status_code)
    check("01: snippet Cache-Control private, max-age=3600",
          first.headers.get("cache-control") == "private, max-age=3600",
          first.headers.get("cache-control"))
    check_snippets("01", batch["id"], rows)
    check("01: any signed-in user may see a snippet (faculty)",
          snippet(batch["id"], rows[0]["id"], headers=FACULTY).status_code == 200)
    check("01: snippet anonymous 401",
          client.get(f"/api/scan/batches/{batch['id']}/rows/{rows[0]['id']}/snippet")
          .status_code == 401)

    audit = scan_audit(batch["id"])
    check("01: audited as AI_SHEET_SCANNED, the summary says offline OCR",
          audit is not None and audit["summary"].startswith("Offline OCR read 25 rows"),
          audit and audit["summary"])
    check("01: the audit entry records engine, pages and the file's sha256",
          audit is not None and audit["after"].get("engine") == "ocr"
          and audit["after"].get("pages") == 1
          and audit["after"].get("files", [{}])[0].get("sha256")
          == hashlib.sha256(data).hexdigest(), audit and audit["after"])
    one = client.get(f"/api/batches/{batch['id']}", headers=ADMIN).json()
    check("01: GET /api/batches/{id} reports source_type ocr_scan",
          one.get("source_type") == "ocr_scan")
    report = client.get(f"/api/batches/{batch['id']}/report", headers=ADMIN)
    check("01: the batch report's rows carry has_snippet / source_page",
          report.status_code == 200 and all(r.get("has_snippet") and r.get("source_page") == 1
                                            for r in report.json()["rows"]), report.status_code)


@section
def scan_03_phone_photo():
    path = sample("03_enrollment_only_phone_photo.jpg")
    expected = EXPECTED["files"][path.name]["rows"]
    check("03: the sample is the 8.3 MB phone photo", path.stat().st_size > 8 * 1024 * 1024)
    r = upload([path])
    check("03: 201 Created", r.status_code == 201, r.text[:300])
    if r.status_code != 201:
        return
    body = r.json()
    batch = body["batch"]
    SCANNED["03"] = batch["id"]
    print(f"     03 read in {body['seconds']:.1f} s")
    check("03: every row read (30)", batch["row_count"] == len(expected) == 30,
          batch["row_count"])
    check("03: source_type ocr_scan, engine ocr",
          batch["source_type"] == "ocr_scan" and body["engine"] == "ocr")
    rows = rows_of(batch["id"])
    exact = sum(a["raw_enrollment"] == b["enrollment"] for a, b in zip(rows, expected))
    check("03: enrollment numbers read from the sideways photo (>= 29 of 30 exact)",
          exact >= 29, f"{exact}/30")
    check("03: every row has a snippet from page 1",
          all(r["has_snippet"] and r["source_page"] == 1 for r in rows))
    check_snippets("03", batch["id"], rows, limit=5)


@section
def scan_04_two_photos_one_request():
    page1, page2 = sample("04_two_photos_page1.jpg"), sample("04_two_photos_page2.jpg")
    key = "04_two_photos_page1.jpg + 04_two_photos_page2.jpg"
    expected = EXPECTED["files"][key]["rows"]
    r = upload([page1, page2])
    check("04: 201 Created for both photos in one request", r.status_code == 201, r.text[:300])
    if r.status_code != 201:
        return
    body = r.json()
    batch = body["batch"]
    SCANNED["04"] = batch["id"]
    print(f"     04 read in {body['seconds']:.1f} s")
    check("04: one batch with all 40 rows", batch["row_count"] == len(expected) == 40,
          batch["row_count"])
    check("04: two pages read", body["pages"] == 2, body["pages"])
    check("04: original_filename names the first photo (+1 more)",
          batch["original_filename"] == "04_two_photos_page1.jpg (+1 more)",
          batch["original_filename"])
    both = page1.read_bytes() + page2.read_bytes()
    check("04: file_hash is over both originals in order",
          batch["file_hash"] == hashlib.sha256(both).hexdigest())
    check("04: file_size is both photos together", batch["file_size"] == len(both))
    record = batch_record(batch["id"])
    check("04: two page images recorded, in order, both stored",
          len(record["source_pages"]) == 2
          and all((UPLOAD_DIR / name).is_file() for name in record["source_pages"]),
          record["source_pages"])
    audit = scan_audit(batch["id"])
    files = (audit or {}).get("after", {}).get("files", [])
    check("04: both originals stored and listed in the audit entry",
          len(files) == 2 and [f["name"] for f in files] == [page1.name, page2.name]
          and all((UPLOAD_DIR / f["stored"]).is_file() for f in files)
          and (UPLOAD_DIR / files[1]["stored"]).read_bytes() == page2.read_bytes(), files)
    rows = rows_of(batch["id"])
    pages = [r["source_page"] for r in rows]
    want = [e["photo"] for e in expected]
    check("04: rows 1-20 come from page 1 and rows 21-40 from page 2", pages == want,
          pages)
    exact = sum(a["raw_enrollment"] == b["enrollment"] for a, b in zip(rows, expected))
    check("04: enrollment numbers in sheet order across both photos (>= 38 of 40)",
          exact >= 38, f"{exact}/40")
    page2_rows = [r for r in rows if r["source_page"] == 2]
    check_snippets("04 page 2", batch["id"], page2_rows, limit=3)
    check_snippets("04 page 1", batch["id"], rows, limit=2)


@section
def scan_05_messy_sheet():
    path = sample("05_messy_corrections_photo.jpg")
    expected = EXPECTED["files"][path.name]["rows"]
    r = upload([path])
    check("05: 201 Created", r.status_code == 201, r.text[:300])
    if r.status_code != 201:
        return
    body = r.json()
    batch = body["batch"]
    SCANNED["05"] = batch["id"]
    print(f"     05 read in {body['seconds']:.1f} s; uncertain {body['uncertain']}; "
          f"warnings {body['warnings']}")
    check("05: every row read (13)", batch["row_count"] == len(expected) == 13,
          batch["row_count"])
    check("05: uncertain > 0 (the correction and the illegible scrawl)",
          body["uncertain"] > 0, body["uncertain"])
    check("05: a warning says rows need checking against the paper",
          any("checking" in w for w in body["warnings"]), body["warnings"])
    rows = rows_of(batch["id"])
    noted = [r for r in rows if r["source_note"]]
    check("05: uncertain rows carry a source note", len(noted) == body["uncertain"],
          [(r["row_number"], r["source_note"]) for r in noted])
    illegible = rows[5] if len(rows) > 5 else {}
    check("05: the illegible mark is left empty and explained (row 6)",
          illegible.get("raw_marks") == "" and bool(illegible.get("source_note")), illegible)
    check("05: the struck-out 23 corrected to 28 is read as 28 and flagged (row 1)",
          rows and rows[0]["raw_marks"] == "28" and bool(rows[0]["source_note"]),
          rows and rows[0])
    check("05: the 45 above the maximum is reported as written (row 8)",
          len(rows) > 7 and rows[7]["raw_marks"] == "45", len(rows) > 7 and rows[7])
    v = client.post(f"/api/batches/{batch['id']}/validate", headers=ADMIN)
    m = client.post(f"/api/batches/{batch['id']}/match", headers=ADMIN)
    check("05: the batch validates and matches like any other",
          v.status_code == 200 and m.status_code == 200, (v.status_code, m.status_code))
    after = rows_of(batch["id"])
    unsafe = [(r["row_number"], r["final_status"]) for r in after
              if r["source_note"] and r["final_status"] == RowStatus.READY]
    check("05: no row with a source note is READY (held for a person)", not unsafe, unsafe)
    check("05: the source fields survive validation and matching",
          all(r["has_snippet"] and r["source_page"] == 1 for r in after))


@section
def alias_endpoint():
    path = sample("07_typed_list_screenshot.png")
    expected = EXPECTED["files"][path.name]["rows"]
    check("alias: choosing the Claude reader is accepted in Settings",
          set_settings(scan_engine="claude").status_code == 200)
    status = client.get("/api/scan/status", headers=ADMIN).json()
    check("alias: status still says ocr while Claude is not available",
          status.get("engine") == "ocr", status)
    r = upload([path], url="/api/ai/scan", field="file")
    set_settings(scan_engine="ocr")
    check("alias: POST /api/ai/scan with one 'file' field -> 201", r.status_code == 201,
          r.text[:300])
    if r.status_code != 201:
        return
    body = r.json()
    check_scan_contract("alias", body)
    batch = body["batch"]
    check("alias: read by OCR into an ocr_scan batch (no AI key needed)",
          body["engine"] == "ocr" and batch["source_type"] == "ocr_scan", body["engine"])
    check("alias: every row of the screenshot read (15)",
          batch["row_count"] == len(expected) == 15, batch["row_count"])
    check("alias: a warning says the unavailable Claude reader was not used",
          any("Claude reader" in w and "not available" in w for w in body["warnings"]),
          body["warnings"])
    rows = rows_of(batch["id"])
    check("alias: rows have snippets", all(r["has_snippet"] for r in rows))
    check("alias: anonymous 401",
          client.post("/api/ai/scan", data={"exam_id": str(EXAM_ID)},
                      files={"file": ("x.png", png_bytes(), "image/png")}).status_code == 401)


@section
def upload_errors():
    before_batches, before_files = batch_count(), upload_files()

    r = upload([("empty.jpg", b"")])
    check("errors: empty file -> 400 naming the file", r.status_code == 400
          and "empty.jpg" in detail(r) and "empty" in detail(r), (r.status_code, detail(r)))
    r = upload([("notes.txt", b"Enrollment, Name, Marks\n001, A, 12\n")])
    check("errors: unsupported type -> 400 with the engine's message",
          r.status_code == 400 and "not a supported file" in detail(r),
          (r.status_code, detail(r)))
    heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64
    r = upload([("IMG_0001.HEIC", heic)])
    check("errors: iPhone HEIC -> 400 explaining what to do",
          r.status_code == 400 and "HEIC" in detail(r), (r.status_code, detail(r)))
    import pymupdf
    doc = pymupdf.open()
    for _ in range(11):
        doc.new_page()
    r = upload([("register.pdf", doc.tobytes())])
    check("errors: a PDF with more than 10 pages -> 400",
          r.status_code == 400 and "pages" in detail(r), (r.status_code, detail(r)))
    eleven = [(f"page{i}.png", png_bytes(40, 40)) for i in range(11)]
    r = upload(eleven)
    check("errors: 11 files -> 400 (at most 10)",
          r.status_code == 400 and "at most 10" in detail(r), (r.status_code, detail(r)))
    big = b"\xff\xd8\xff\xe0" + b"\0" * (scan_service.MAX_FILE_BYTES - 3)
    r = upload([("huge.jpg", big)])
    check("errors: a file over 20 MB -> 400 naming the limit",
          r.status_code == 400 and "20 MB" in detail(r) and "huge.jpg" in detail(r),
          (r.status_code, detail(r)))
    r = client.post("/api/scan", headers={**ADMIN, "content-length":
                                          str(scan_service.MAX_UPLOAD_BYTES + 1)},
                    content=b"x")
    check("errors: a body over the upload cap -> 413 before parsing",
          r.status_code == 413 and r.json().get("error_code") == "PAYLOAD_TOO_LARGE",
          (r.status_code, r.text[:200]))
    r = client.post("/api/scan", headers=ADMIN, data={"exam_id": str(EXAM_ID)})
    check("errors: no file at all -> 400", r.status_code == 400
          and "No file" in detail(r), (r.status_code, detail(r)))
    r = upload([("sheet.png", png_bytes())], exam_id=999999)
    check("errors: unknown exam -> 404", r.status_code == 404, r.status_code)
    locked = new_exam(locked=True)
    r = upload([("sheet.png", png_bytes())], exam_id=locked)
    check("errors: locked exam -> 409", r.status_code == 409 and "locked" in detail(r),
          (r.status_code, detail(r)))
    r = upload([("blank.png", png_bytes(1200, 1600, (255, 255, 255)))])
    check("errors: a page with no mark table -> 400 with the engine's advice",
          r.status_code == 400 and "No mark table" in detail(r), (r.status_code, detail(r)))
    r = client.post("/api/scan", data={"exam_id": str(EXAM_ID)},
                    files=[("files", ("sheet.png", png_bytes(), "image/png"))])
    check("errors: anonymous 401", r.status_code == 401, r.status_code)
    check("errors: no batch was created by any refused upload",
          batch_count() == before_batches, batch_count() - before_batches)
    check("errors: no file was stored by any refused upload",
          upload_files() == before_files, sorted(set(upload_files()) - set(before_files)))


@section
def snippet_rules():
    batch_id = SCANNED.get("01")
    other_id = SCANNED.get("05")
    if not batch_id or not other_id:
        check("snippets: needs the batches of 01 and 05", False)
        return
    rows = rows_of(batch_id)
    other = rows_of(other_id)
    check("snippets: a row of another batch -> 404",
          snippet(batch_id, other[0]["id"]).status_code == 404)
    check("snippets: an unknown batch -> 404", snippet(987654, rows[0]["id"]).status_code == 404)
    check("snippets: an unknown row -> 404", snippet(batch_id, 987654).status_code == 404)

    real_page = batch_record(batch_id)["source_pages"][0]
    secret = WORK / "secret.png"
    secret.write_bytes(png_bytes(200, 200))
    db = SessionLocal()
    try:
        exam_id = new_exam()
        cases = {
            "spreadsheet row (no box)": ("[]", None, None),
            "page name with ..": (json.dumps(["../secret.png"]), 1, [0, 0, 50, 50]),
            "page name with a backslash": (json.dumps(["..\\secret.png"]), 1, [0, 0, 50, 50]),
            "absolute page path": (json.dumps([str(secret)]), 1, [0, 0, 50, 50]),
            "page number past the pages": (json.dumps([real_page]), 2, [0, 0, 50, 50]),
            "page image deleted": (json.dumps(["0" * 32 + "-page1.png"]), 1, [0, 0, 50, 50]),
            "box off the page": (json.dumps([real_page]), 1, [9000, 9000, 9500, 9100]),
            "malformed box": (json.dumps([real_page]), 1, "nonsense"),
        }
        made = {}
        for label, (pages, page, box) in cases.items():
            batch = UploadBatch(exam_id=exam_id, uploaded_by=1, original_filename=label,
                                source_type="ocr_scan", source_pages=pages)
            db.add(batch)
            db.flush()
            row = BatchRow(batch_id=batch.id, row_number=1, raw_enrollment="00119051724",
                           raw_name="Bhavya Jain", raw_marks="29", source_page=page,
                           source_box=(box if isinstance(box, str) else
                                       json.dumps(box) if box else None))
            db.add(row)
            db.flush()
            made[label] = (batch.id, row.id)
        db.commit()
    finally:
        db.close()
    for label, (b_id, r_id) in made.items():
        listed = rows_of(b_id)[0]
        r = snippet(b_id, r_id)
        served_secret = r.status_code == 200 and r.content == secret.read_bytes()
        check(f"snippets: {label} -> 404", r.status_code == 404 and not served_secret,
              r.status_code)
        if label != "page image deleted" and label != "box off the page":
            check(f"snippets: {label} -> has_snippet false", listed["has_snippet"] is False)


@section
def scan_settings():
    values = client.get("/api/settings", headers=ADMIN).json()["values"]
    check("settings: defaults scan_engine=ocr, ocr_max_concurrent=1",
          values.get("scan_engine") == "ocr" and values.get("ocr_max_concurrent") == "1",
          {k: values.get(k) for k in ("scan_engine", "ocr_max_concurrent")})
    for bad in ("gpt", "", "tesseract"):
        r = set_settings(scan_engine=bad)
        check(f"settings: scan_engine '{bad}' refused (400)", r.status_code == 400, r.text)
    for good in ("claude", "OCR", "ocr"):
        check(f"settings: scan_engine '{good}' accepted",
              set_settings(scan_engine=good).status_code == 200)
    for bad in ("0", "5", "1.5", "abc", "-1"):
        r = set_settings(ocr_max_concurrent=bad)
        check(f"settings: ocr_max_concurrent '{bad}' refused (400)", r.status_code == 400,
              r.text)
    check("settings: ocr_max_concurrent 3 accepted",
          set_settings(ocr_max_concurrent=3).status_code == 200)
    db = SessionLocal()
    try:
        check("settings: the gate uses the new limit", scan_service.ocr_limit(db) == 3)
    finally:
        db.close()
    check("settings: back to 1", set_settings(ocr_max_concurrent=1).status_code == 200)
    r = client.put("/api/settings", headers=FACULTY, json={"values": {"scan_engine": "claude"}})
    check("settings: faculty cannot change the scan engine (403)", r.status_code == 403)


@section
def read_gate_unit():
    gate = scan_service.ReadGate(max_waiting=1)
    check("gate: first slot granted at limit 1", gate.acquire(1, 0.1))
    started = time.perf_counter()
    check("gate: second caller times out while the slot is taken", not gate.acquire(1, 0.2))
    check("gate: ... after about the timeout", 0.15 <= time.perf_counter() - started < 2)
    check("gate: a higher limit lets a second caller in", gate.acquire(2, 0.1))
    gate.release()
    waiter = {}

    def wait_for_slot():
        waiter["got"] = gate.acquire(1, 5)

    t = threading.Thread(target=wait_for_slot)
    t.start()
    time.sleep(0.2)
    check("gate: one caller waiting", gate.snapshot()["waiting"] == 1, gate.snapshot())
    check("gate: a caller beyond the queue length is refused at once",
          not gate.acquire(1, 5))
    gate.release()
    t.join(5)
    check("gate: the waiting caller gets the slot when it is released", waiter.get("got"))
    gate.release()
    check("gate: all released", gate.snapshot() == {"active": 0, "waiting": 0},
          gate.snapshot())
    with gate.slot(1, 0.1):
        check("gate: slot() holds a slot", gate.snapshot()["active"] == 1)
    check("gate: slot() releases it", gate.snapshot()["active"] == 0)


# ------------------------------------------------------- engine stand-ins
class FakeReader:
    """Stands in for ocr.read_sheet: returns `rows` after `delay` seconds and
    records how many reads ran at the same time."""

    def __init__(self, rows=None, delay=0.0, during=None):
        self.rows = rows
        self.delay = delay
        self.during = during
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.lock = threading.Lock()

    def __call__(self, files, *, max_marks=None, roster=None, options=None):
        with self.lock:
            self.calls += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.during:
                self.during()
            time.sleep(self.delay)
            rows = self.rows if self.rows is not None else [
                {"enrollment": "00119051724", "name": "Bhavya Jain", "marks": "29",
                 "legibility": "clear", "note": "", "confidence": 0.98, "page": 0,
                 "box": [10, 10, 500, 60]},
                {"enrollment": "00219051724", "name": "Kaushal Kumar", "marks": "2?",
                 "legibility": "uncertain", "note": "Second digit unclear", "confidence": 0.4,
                 "page": 0, "box": [10, 60, 500, 110]},
            ]
            return {"rows": rows, "warnings": ["Fake reader."], "sheet_title": "Fake sheet",
                    "pages": [png_bytes(600, 300) for _ in files], "page_info": [],
                    "stats": {"pages": len(files), "seconds": self.delay}}
        finally:
            with self.lock:
                self.active -= 1


class Patched:
    """Temporarily replace attributes: Patched((module, "name", value), ...)."""

    def __init__(self, *changes):
        self.changes = changes
        self.saved = []

    def __enter__(self):
        for target, name, value in self.changes:
            self.saved.append((target, name, getattr(target, name)))
            setattr(target, name, value)
        return self

    def __exit__(self, *exc):
        for target, name, value in reversed(self.saved):
            setattr(target, name, value)
        return False


import app.services.ocr as ocr_package  # noqa: E402


def fake_upload(exam_id=None, files=None):
    return upload(files or [("sheet.jpg", b"\xff\xd8\xff fake photo")],
                  exam_id=exam_id or new_exam())


@section
def gate_limits_reads():
    reader = FakeReader(delay=0.8)
    with Patched((ocr_package, "read_sheet", reader)):
        for limit in (1, 2):
            set_settings(ocr_max_concurrent=limit)
            reader.max_active = 0
            exams = [new_exam() for _ in range(3)]
            with ThreadPoolExecutor(max_workers=3) as pool:
                responses = list(pool.map(lambda e: fake_upload(exam_id=e), exams))
            check(f"gate: three uploads at ocr_max_concurrent={limit} all succeed",
                  all(r.status_code == 201 for r in responses),
                  [r.status_code for r in responses])
            check(f"gate: at most {limit} read(s) ran at once (saw {reader.max_active})",
                  reader.max_active == limit, reader.max_active)
        set_settings(ocr_max_concurrent=1)

        before = batch_count()
        assert scan_service.GATE.acquire(1, 0)          # someone else is reading
        try:
            with Patched((scan_service, "QUEUE_WAIT_SECONDS", 0.3)):
                started = time.perf_counter()
                r = fake_upload()
                waited = time.perf_counter() - started
            check("gate: a sheet that waited too long -> 429 asking to try again",
                  r.status_code == 429 and "Try again" in detail(r), (r.status_code, detail(r)))
            check("gate: ... after waiting about the queue time", 0.25 <= waited < 10, waited)
            with Patched((scan_service.GATE, "max_waiting", 0)):
                started = time.perf_counter()
                r = fake_upload()
            check("gate: a full queue -> 429 at once",
                  r.status_code == 429 and time.perf_counter() - started < 5, r.status_code)
        finally:
            scan_service.GATE.release()
        check("gate: refused uploads create no batch", batch_count() == before)
        check("gate: the gate is free again", scan_service.GATE.snapshot()["active"] == 0,
              scan_service.GATE.snapshot())


@section
def nothing_read_and_row_limit():
    blank = [{"enrollment": "", "name": "", "marks": "", "legibility": "clear", "note": "",
              "confidence": 0.9, "page": 0, "box": [1, 1, 50, 20]}]
    with Patched((ocr_package, "read_sheet", FakeReader(rows=blank))):
        r = fake_upload()
    check("422: no student row read -> 422 with the reader's warnings",
          r.status_code == 422 and "No student rows" in detail(r) and "Fake reader" in detail(r),
          (r.status_code, detail(r)))
    unreadable = [dict(blank[0], legibility="illegible", note="Nothing could be read.")]
    with Patched((ocr_package, "read_sheet", FakeReader(rows=unreadable))):
        r = fake_upload()
    check("rows: a line seen but not read is kept for a person (201)", r.status_code == 201,
          (r.status_code, detail(r)))
    many = [{"enrollment": f"0{i:02d}19051724", "name": f"Student {i}", "marks": "10",
             "legibility": "clear", "note": "", "confidence": 0.9, "page": 0,
             "box": [1, 20 * i + 1, 200, 20 * i + 18]} for i in range(6)]
    set_settings(max_rows_per_batch=5)
    try:
        with Patched((ocr_package, "read_sheet", FakeReader(rows=many))):
            r = fake_upload()
    finally:
        set_settings(max_rows_per_batch=500)
    check("rows: more rows than max_rows_per_batch -> 400",
          r.status_code == 400 and "limit is 5" in detail(r), (r.status_code, detail(r)))
    with Patched((ocr_package, "read_sheet", FakeReader())):
        r = fake_upload(files=[("a.jpg", b"\xff\xd8\xff one"), ("b.jpg", b"\xff\xd8\xff two")])
    body = r.json() if r.status_code == 201 else {}
    check("rows: fake two-page read -> 201, uncertain 1, warnings passed on",
          r.status_code == 201 and body.get("uncertain") == 1
          and body.get("warnings") == ["Fake reader."], (r.status_code, body.get("warnings")))
    if r.status_code == 201:
        rows = rows_of(body["batch"]["id"])
        check("rows: the uncertain row's note ends with a full stop",
              rows[1]["source_note"] == "Second digit unclear.", rows[1]["source_note"])
        check("rows: notes say the sheet had two pages",
              "(2 pages)" in batch_record(body["batch"]["id"])["notes"])


@section
def exam_locked_while_reading():
    exam_id = new_exam()

    def lock_exam():
        db = SessionLocal()
        try:
            db.get(Exam, exam_id).is_locked = True
            db.commit()
        finally:
            db.close()

    before_batches, before_files = batch_count(), upload_files()
    with Patched((ocr_package, "read_sheet", FakeReader(during=lock_exam))):
        r = fake_upload(exam_id=exam_id)
    check("locked meanwhile: the exam locked during the read -> 409",
          r.status_code == 409, (r.status_code, detail(r)))
    check("locked meanwhile: no batch and no stored file",
          batch_count() == before_batches and upload_files() == before_files)


@section
def claude_reader():
    canned = {"rows": [
        {"enrollment": "00119051724", "name": "Bhavya Jain", "marks": "29",
         "legibility": "clear", "note": ""},
        {"enrollment": "00219051724", "name": "Kaushal Kumar", "marks": "26",
         "legibility": "uncertain", "note": "Overwritten"},
        {"enrollment": "", "name": "", "marks": "", "legibility": "clear", "note": ""},
    ], "sheet_title": "IA1 ARO373", "warnings": []}
    calls = []

    def extract(db, filename, content, exam_label, max_marks, roster_hint):
        calls.append((filename, exam_label, max_marks, len(roster_hint)))
        return canned

    def failing(*_args, **_kwargs):
        raise ai_service.AIError("Claude is rate limiting requests. Try again in a minute.")

    def available(_db):
        return {"available": True, "enabled": True, "sdk_installed": True,
                "credentials": True, "model": "claude-test-model", "reason": ""}

    set_settings(scan_engine="claude")
    try:
        with Patched((ai_service, "status", available), (ai_service, "extract_sheet", extract),
                     (ocr_package, "read_sheet", FakeReader())):
            status = client.get("/api/scan/status", headers=ADMIN).json()
            check("claude: status reports the Claude engine when it is available",
                  status.get("engine") == "claude" and status.get("available") is True, status)
            r = fake_upload()
            body = r.json() if r.status_code == 201 else {}
            check("claude: one photo is read by Claude (engine claude, 201)",
                  r.status_code == 201 and body.get("engine") == "claude",
                  (r.status_code, detail(r)))
            if body:
                batch = body["batch"]
                check("claude: an ai_scan batch with the empty row dropped",
                      batch["source_type"] == "ai_scan" and batch["row_count"] == 2
                      and batch["column_map"] == {"source": "ai_scan"}, batch)
                check("claude: the roster and exam were passed to the reader",
                      calls and calls[0][1].startswith("ARO373") and calls[0][3] > 0, calls)
                rows = rows_of(batch["id"])
                check("claude: rows have no page, box or snippet",
                      all(r["source_page"] is None and r["source_confidence"] is None
                          and not r["has_snippet"] for r in rows))
                check("claude: the uncertain row carries the reader's note",
                      body["uncertain"] == 1 and rows[1]["source_note"] == "Overwritten.")
                check("claude: snippet -> 404", snippet(batch["id"], rows[0]["id"])
                      .status_code == 404)
                audit = scan_audit(batch["id"])
                check("claude: audit names the engine and the model",
                      audit and audit["after"].get("engine") == "claude"
                      and audit["after"].get("model") == "claude-test-model", audit)
            r = fake_upload(files=[("a.jpg", b"\xff\xd8\xff 1"), ("b.jpg", b"\xff\xd8\xff 2")])
            body = r.json() if r.status_code == 201 else {}
            check("claude: two files are read by OCR, with a warning saying why",
                  body.get("engine") == "ocr"
                  and any("one file at a time" in w for w in body.get("warnings", [])),
                  (r.status_code, body.get("warnings")))
            r = fake_upload(files=[("sheet.bmp", b"BM fake bitmap")])
            body = r.json() if r.status_code == 201 else {}
            check("claude: a file type Claude does not take is read by OCR",
                  body.get("engine") == "ocr"
                  and any("does not take" in w for w in body.get("warnings", [])),
                  (r.status_code, body.get("warnings")))
        with Patched((ai_service, "status", available), (ai_service, "extract_sheet", failing),
                     (ocr_package, "read_sheet", FakeReader())):
            r = fake_upload()
            body = r.json() if r.status_code == 201 else {}
            check("claude: when Claude fails, OCR reads the sheet and a warning says so",
                  r.status_code == 201 and body.get("engine") == "ocr"
                  and any("failed" in w for w in body.get("warnings", [])),
                  (r.status_code, body.get("warnings")))
    finally:
        set_settings(scan_engine="ocr")


@section
def ocr_not_installed():
    with Patched((scan_service, "missing_ocr_modules", lambda: ["rapidocr", "onnxruntime"])):
        status = client.get("/api/scan/status", headers=ADMIN).json()
        check("missing OCR: status reports available false",
              status.get("available") is False and status.get("engine") == "ocr", status)
        r = fake_upload()
        check("missing OCR: upload -> 503 saying what to install",
              r.status_code == 503 and "requirements.txt" in detail(r),
              (r.status_code, detail(r)))


@section
def additive_migration():
    path = WORK / "old.db"
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE upload_batches (id INTEGER PRIMARY KEY, "
                          "original_filename VARCHAR(255) NOT NULL DEFAULT '')"))
        conn.execute(text("CREATE TABLE batch_rows (id INTEGER PRIMARY KEY, "
                          "batch_id INTEGER NOT NULL, raw_marks VARCHAR(80) NOT NULL "
                          "DEFAULT '')"))
        conn.execute(text("INSERT INTO upload_batches (id, original_filename) "
                          "VALUES (1, 'old.xlsx')"))
        conn.execute(text("INSERT INTO batch_rows (id, batch_id, raw_marks) VALUES (1, 1, '12')"))
    added = run_migrations(engine)
    columns = {t: {c["name"] for c in inspect(engine).get_columns(t)}
               for t in ("upload_batches", "batch_rows")}
    check("migration: upload_batches.source_pages added",
          "source_pages" in columns["upload_batches"] and "upload_batches.source_pages" in added)
    check("migration: batch_rows.source_page / source_box / source_confidence added",
          {"source_page", "source_box", "source_confidence"} <= columns["batch_rows"], added)
    with engine.connect() as conn:
        pages = conn.execute(text("SELECT source_pages FROM upload_batches")).scalar()
        row = conn.execute(text("SELECT source_page, source_box, source_confidence "
                                "FROM batch_rows")).one()
    check("migration: existing batches get '[]', existing rows null",
          pages == "[]" and tuple(row) == (None, None, None), (pages, tuple(row)))
    check("migration: running it again changes nothing",
          not [a for a in run_migrations(engine) if "source_" in a])
    engine.dispose()


if __name__ == "__main__":
    print(f"PAPER SCAN: {RESULTS['pass']} passed, {RESULTS['fail']} failed", flush=True)
    sys.exit(1 if RESULTS["fail"] else 0)
