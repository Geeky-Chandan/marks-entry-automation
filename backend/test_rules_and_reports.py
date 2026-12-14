"""Unmatched-record report and configurable validation rules.

Start the mock portal (9000) and the backend (8000), then:

    python backend/test_rules_and_reports.py

Proves the rules are genuinely configurable, not cosmetic: each toggle is
flipped, its effect on a real sheet is measured, and the previous value is
put back (even when a check fails).

Self-sufficient on a fresh database: the seeded exams are found by course
code (branding.json), the 50-mark paper the precision and range checks need
is created through the admin API when it does not exist yet, and its sample
sheet is generated with docs/sample-data/generate_samples.py when missing.
"""
import atexit
import importlib.util
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
D = ROOT / "docs" / "sample-data"
c = httpx.Client(base_url="http://127.0.0.1:8000", timeout=120)
results = {"pass": 0, "fail": 0}


def ok(label, cond):
    results["pass" if cond else "fail"] += 1
    print(("PASS " if cond else "FAIL ") + label, flush=True)
    return cond


def load_samples():
    """docs/sample-data/generate_samples.py as a module."""
    spec = importlib.util.spec_from_file_location("generate_samples", D / "generate_samples.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SAMPLES = load_samples()
BRANDING = json.loads((ROOT / "branding.json").read_text(encoding="utf-8"))

H = {"Authorization": "Bearer " + c.post(
    "/api/auth/login", json={"email": "admin@demo.edu", "password": "admin123"}
).json()["token"]}  # settings and exams are admin-only


# ------------------------------------------------------------------ helpers
def exam_id(course_code, exam_type):
    for exam in c.get("/api/admin/exams", headers=H).json():
        if exam["course"]["code"] == course_code and exam["exam_type"] == exam_type:
            return exam["id"], exam["max_marks"]
    return None, None


def seeded_exam(index):
    """Id of the index-th exam of branding.json (the sample files target these)."""
    exam = BRANDING["exams"][index]
    found, _ = exam_id(exam["course"], exam["exam_type"])
    if found is None:
        sys.exit(f"Seeded exam {exam['course']} {exam['exam_type']} is missing; "
                 "start the backend with demo data (SEED_DEMO_DATA=true).")
    return found


CREATED = {"exam": None, "batches": []}


def clean_up():
    """Remove what this run added for the 50-mark paper, so the stack is left as
    it was found: later suites (the extension ones) pick an exam from the
    list, and the mock portal has no sheet for this one."""
    for bid in CREATED["batches"]:
        c.delete(f"/api/batches/{bid}", headers=H)
    if CREATED["exam"] is not None:
        r = c.delete(f"/api/admin/exams/{CREATED['exam']}", headers=H)
        print(f"   removed the 50-mark exam it created ({r.status_code})", flush=True)


atexit.register(clean_up)


def fifty_mark_exam():
    """Id of the 50-mark paper, created through the admin API if needed (and
    removed again at exit)."""
    spec = SAMPLES.FIFTY_MARK_EXAM
    found, max_marks = exam_id(spec["course"], spec["exam_type"])
    if found is None:
        course = next((co for co in c.get("/api/admin/courses", headers=H).json()
                       if co["code"] == spec["course"]), None)
        if course is None:
            sys.exit(f"Course {spec['course']} is missing; it carries the 50-mark paper.")
        r = c.post("/api/admin/exams", headers=H, json={
            "course_id": course["id"], "exam_type": spec["exam_type"],
            "max_marks": spec["max_marks"]})
        ok(f"setup: 50-mark exam created through the admin API ({r.status_code})",
           r.status_code == 201 and r.json()["max_marks"] == spec["max_marks"])
        found, max_marks = r.json()["id"], r.json()["max_marks"]
        CREATED["exam"] = found
    if max_marks != spec["max_marks"]:
        sys.exit(f"Exam {spec['course']} {spec['exam_type']} has max {max_marks}, "
                 f"expected {spec['max_marks']}.")
    return found


def sample(name):
    """Path of a sample sheet; the 50-mark paper is generated when missing."""
    path = D / name
    if not path.exists() and name == SAMPLES.FIFTY_MARK_FILE:
        SAMPLES.fifty_mark_paper()
        print(f"   generated {name}", flush=True)
    return path


def upload(name, exam):
    data = sample(name).read_bytes()
    r = c.post("/api/batches", headers=H,
               files={"file": (name, data, "application/octet-stream")},
               data={"exam_id": str(exam)})
    if r.status_code != 201:
        sys.exit(f"Upload of {name} failed: {r.status_code} {r.text[:300]}")
    bid = r.json()["id"]
    if exam == CREATED["exam"]:
        CREATED["batches"].append(bid)
    v = c.post(f"/api/batches/{bid}/validate", headers=H).json()["counts"]
    m = c.post(f"/api/batches/{bid}/match", headers=H).json()["counts"]
    return bid, v, m


def issue_codes(row):
    return [i["code"] for i in row["issues"]]


@contextmanager
def setting(key, value):
    """Set one setting for the duration of the block, then restore it."""
    previous = c.get("/api/settings", headers=H).json()["values"][key]
    r = c.put("/api/settings", headers=H, json={"values": {key: value}})
    if r.status_code != 200:
        sys.exit(f"Setting {key}={value!r} was refused: {r.status_code} {r.text[:200]}")
    try:
        yield
    finally:
        c.put("/api/settings", headers=H, json={"values": {key: previous}})


MESSY = "02_messy_showcase.xlsx"
CLEAN = "01_clean_full_class.xlsx"
ABSENTEES = "05_absentees_mixed_notation.xlsx"
EXAM_A = seeded_exam(0)       # ARO373 IA1: 01, 02 (DATASET_INDEX.md)
EXAM_B = seeded_exam(1)       # ARI315 IA1: 05
EXAM_50 = fifty_mark_exam()


def settings_audit_ids():
    return {log["id"] for log in c.get("/api/audit", headers=H, params={
        "action": "SETTINGS_UPDATED", "limit": 1000}).json()}


audit_before = max(settings_audit_ids(), default=0)

# ---------- baseline
bid, v, m = upload(MESSY, EXAM_A)
print(f"   baseline: {v['errors']} errors, {v['warnings']} warnings, "
      f"{v['anomalies']} anomalies, {m['review']} review", flush=True)
BASE_ERR, BASE_ANOM, BASE_TOTAL = v["errors"], v["anomalies"], v["total"]

# ---------- unmatched report
r = c.get(f"/api/batches/{bid}/unmatched-report.csv", headers=H)
body = r.text
ok("unmatched report downloads", r.status_code == 200
   and "attachment" in r.headers.get("content-disposition", ""))
ok("has reason + candidates + action columns",
   all(h in body for h in ("reason_code", "other_candidates", "action_needed")))
ok("lists matching problems",
   any(code in body for code in ("MATCH_NAME_MISMATCH", "MATCH_AMBIGUOUS",
                                 "MATCH_DUPLICATE_STUDENT", "MATCH_FUZZY")))
ok("carries a summary block", "SUMMARY" in body and "needing a decision" in body)
ok("requires auth", c.get(f"/api/batches/{bid}/unmatched-report.csv").status_code == 401)
data_rows = [line for line in body.split("SUMMARY")[0].strip().splitlines()[1:] if line.strip()]
ok(f"report is narrower than the full sheet ({len(data_rows)} rows of {BASE_TOTAL})",
   0 < len(data_rows) < BASE_TOTAL)

# ---------- rule: anomaly detection off
with setting("enable_anomaly_detection", "false"):
    _, v2, _ = upload(MESSY, EXAM_A)
ok(f"anomaly detection can be switched off ({BASE_ANOM} -> {v2['anomalies']})",
   BASE_ANOM > 0 and v2["anomalies"] == 0)

# ---------- rule: z-score threshold
with setting("outlier_zscore", "1.0"):
    _, v3, _ = upload(MESSY, EXAM_A)
ok(f"lowering the z-score flags more outliers ({BASE_ANOM} -> {v3['anomalies']})",
   v3["anomalies"] > BASE_ANOM)

# ---------- rule: absence switched off
with setting("allow_absent", "false"):
    bid4, v4, _ = upload(MESSY, EXAM_A)
ok(f"disallowing absence turns AB into an error ({BASE_ERR} -> {v4['errors']})",
   v4["errors"] > BASE_ERR)
rows = c.get(f"/api/batches/{bid4}/rows", headers=H).json()
ok("ABSENT_NOT_ALLOWED is raised",
   any("ABSENT_NOT_ALLOWED" in issue_codes(row) for row in rows))

# ---------- rule: the range follows the exam (50-mark paper)
bid5, v5, _ = upload(SAMPLES.FIFTY_MARK_FILE, EXAM_50)
rows = c.get(f"/api/batches/{bid5}/rows", headers=H).json()
over_forty = [row for row in rows if (row["parsed_marks"] or 0) > 40]
ok(f"marks from 41 to 50 are valid on a 50-mark paper ({len(over_forty)} rows)",
   over_forty and not any("MARKS_ABOVE_MAX" in issue_codes(row) for row in rows))
ok("half marks are accepted by default",
   not any("MARKS_PRECISION" in issue_codes(row) for row in rows))

# ---------- rule: half marks disallowed
with setting("allow_half_marks", "false"):
    bid6, _, _ = upload(SAMPLES.FIFTY_MARK_FILE, EXAM_50)
rows = c.get(f"/api/batches/{bid6}/rows", headers=H).json()
half = [row for row in rows if "MARKS_PRECISION" in issue_codes(row)]
ok(f"disallowing half marks flags .5 values ({len(half)} rows)",
   len(half) > 0 and all((row["parsed_marks"] or 0) % 1 == 0.5 for row in half))
ok("the message names the new policy",
   any("whole numbers" in i["message"]
       for row in half for i in row["issues"] if i["code"] == "MARKS_PRECISION"))

# ---------- rule: custom absent token
with setting("absent_tokens", "AB, XX, ABSENT"):
    _, v7, _ = upload(ABSENTEES, EXAM_B)
ok(f"a narrower absent-token list rejects other notations ({v7['errors']} errors)",
   v7["errors"] > 0)

# ---------- rule: enrollment pattern
with setting("enrollment_pattern", "^[0-9]{11}$"):
    _, v8, _ = upload(MESSY, EXAM_A)
ok(f"a digits-only enrollment pattern rejects letter forms ({v8['errors']} errors)",
   v8["errors"] > BASE_ERR)

# ---------- bad regex must not break the upload
_, clean, _ = upload(CLEAN, EXAM_A)
with setting("enrollment_pattern", "^[unclosed"):
    _, v9, _ = upload(CLEAN, EXAM_A)
ok(f"an invalid regex falls back instead of crashing ({v9['total']} of {clean['total']} rows)",
   v9["total"] == clean["total"] > 0 and v9["errors"] == clean["errors"])

# ---------- back to baseline
_, v10, _ = upload(MESSY, EXAM_A)
ok(f"restoring defaults restores the baseline ({v10['errors']} errors, "
   f"{v10['anomalies']} anomalies)",
   v10["errors"] == BASE_ERR and v10["anomalies"] == BASE_ANOM)

# Seven rules, each switched and switched back.
new_entries = [i for i in settings_audit_ids() if i > audit_before]
ok(f"every rule change is audited ({len(new_entries)} new entries)", len(new_entries) >= 14)

print("RULES TEST DONE", flush=True)
print(f"RULES AND REPORTS: {results['pass']} passed, {results['fail']} failed", flush=True)
sys.exit(1 if results["fail"] else 0)
