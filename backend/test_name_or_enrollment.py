"""Names only, enrollment numbers only, or both: validation and matching.

    python backend/test_name_or_enrollment.py

Self-contained: no running stack. It imports the FastAPI app against a
throwaway SQLite database (system temp directory, or NAME_TEST_DIR), seeded
with the demo roster (branding.json, 126 students), builds mark sheets in
memory with openpyxl and sends them through the real endpoints with
Starlette's TestClient: upload, validate, match, resolve, summary, approve.

A teacher may write only names, only enrollment numbers, or both. Covers:
the column rule (marks plus enrollment and/or name) and its message; no
"missing" noise for a column the sheet does not have; IDENTITY_MISSING when a
row has neither; NAME_EXACT for an exact, unique, full name (case, spacing,
dots, word order, titles and the short forms Kr / Md / Mohd); review for
initials ('R. Khanna'), partial names, misspellings, unknown names and names
that fit two students ('Harshit R.' = Harshit Rana or Harshit Rawat), where
"accept" is refused because there is no single suggestion; duplicate names;
two rows resolving to one student (held at matching, refused at approval);
rows read from paper with low certainty (held even when marked absent); and
the "perfect reading" of paper samples 02, 03 and 07
(docs/sample-data/paper/expected.json): 0 wrong students, every row either
accepted on the right student or held for review.

Every check prints PASS or FAIL; the exit code is 1 if anything failed.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import traceback
from pathlib import Path

# --- isolated environment, set BEFORE the app is imported --------------------
WORK = Path(os.getenv("NAME_TEST_DIR") or Path(tempfile.gettempdir()) / "name-or-enrollment-test")
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{(WORK / 'names.db').as_posix()}"
os.environ["ARTIFACTS_DIR"] = str(WORK / "artifacts")
os.environ["SECRET_KEY"] = "name-or-enrollment-test-secret"
os.environ["AI_ENABLED"] = "false"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["APP_ENV"] = "development"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from app import main  # noqa: E402
from app.constants import BatchStatus, RowStatus  # noqa: E402
from app.database import SessionLocal  # noqa: E402
from app.models import BatchRow, UploadBatch, User  # noqa: E402
from app.services import parser  # noqa: E402
from app.services.name_utils import exact_name_keys  # noqa: E402

client = TestClient(main.app)     # no `with`: no lifespan, so no worker pool
RESULTS = {"pass": 0, "fail": 0}
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
EXPECTED = json.loads((ROOT / "docs" / "sample-data" / "paper" / "expected.json")
                      .read_text(encoding="utf-8"))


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


H = login("rohit.singh@ggsipu.ac.in", "faculty123")
EXAM = next(e for e in client.get("/api/exams", headers=H).json()
            if e["course"]["code"] == EXPECTED["course"] and e["exam_type"] == EXPECTED["exam"])
EXAM_ID = EXAM["id"]
ROSTER = client.get(f"/api/exams/{EXAM_ID}/roster", headers=H).json()
BY_NAME = {s["name"]: s for s in ROSTER}
BY_ENROLLMENT = {s["enrollment_no"]: s for s in ROSTER}


def sheet(headers, rows, title=None):
    """An .xlsx file in memory: an optional title line, the header row, the rows."""
    book = Workbook()
    ws = book.active
    if title:
        ws.append([title])
        ws.append([])
    ws.append(list(headers))
    for row in rows:
        ws.append(list(row))
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def upload(headers, rows, name="sheet.xlsx", column_map=None):
    data = {"exam_id": str(EXAM_ID)}
    if column_map is not None:
        data["column_map"] = json.dumps(column_map)
    return client.post("/api/batches", headers=H, data=data,
                       files={"file": (name, sheet(headers, rows), XLSX)})


def get_rows(batch_id):
    rows = client.get(f"/api/batches/{batch_id}/rows", headers=H).json()
    return sorted(rows, key=lambda r: r["row_number"])


def run_pipeline(headers, rows, name="sheet.xlsx", column_map=None):
    """Upload, validate, match. Returns (batch id, rows in sheet order, validation counts)."""
    r = upload(headers, rows, name, column_map)
    assert r.status_code == 201, f"upload {r.status_code}: {r.text[:300]}"
    batch_id = r.json()["id"]
    v = client.post(f"/api/batches/{batch_id}/validate", headers=H)
    assert v.status_code == 200, v.text
    m = client.post(f"/api/batches/{batch_id}/match", headers=H)
    assert m.status_code == 200, m.text
    return batch_id, get_rows(batch_id), v.json()["counts"]


def codes(row):
    return [i["code"] for i in row["issues"]]


def resolve(batch_id, row, action, student_id=None):
    payload = {"action": action}
    if student_id is not None:
        payload["student_id"] = student_id
    return client.post(f"/api/batches/{batch_id}/rows/{row['id']}/resolve",
                       headers=H, json=payload)


def student(name):
    return BY_NAME[name]


def auto(row):
    """Accepted without a person: on its way to the portal unless someone steps in."""
    return row["final_status"] in (RowStatus.READY, RowStatus.ABSENT)


# ------------------------------------------------------------------- checks
@section
def name_rules():
    same = [("Rudra Sharma", "  RUDRA   sharma "), ("Rudra Sharma", "Sharma Rudra"),
            ("Rudra Sharma", "Rudra-Sharma."), ("Rudra Sharma", "Mr. Rudra Sharma"),
            ("Rahul Kumar", "Rahul Kr."), ("Rahul Kumar", "Rahul Kr"),
            ("Anjita Kumari", "Anjita Kr."), ("Md Arman", "Mohd. Arman"),
            ("Mohd Asim", "Md. Asim"), ("Mohd Shehjan", "Mohammed Shehjan"),
            ("Mohd Shehjan", "Mohammad Shehjan"), ("Mohd Shehjan", "Muhammad Shehjan")]
    for roster_name, written in same:
        check(f"exact name: {written!r} is {roster_name!r}",
              exact_name_keys(roster_name) & exact_name_keys(written))
    different = [("Rishabh Khanna", "R. Khanna"), ("Harshit Rana", "Harshit R."),
                 ("Akash Verma", "Aakash Verma"), ("Harshit Rana", "Harshith Rana"),
                 ("Rishabh Khanna", "Rishabh"), ("Harshvardhan Rawat", "Harsh Vardhan Rawat"),
                 ("Rahul Kumar", "Rahul Kumari")]
    for roster_name, written in different:
        check(f"not exact: {written!r} vs {roster_name!r}",
              not (exact_name_keys(roster_name) & exact_name_keys(written)))
    check("'Kr.' is read both ways (Kumar, Kumari)",
          exact_name_keys("Rahul Kr.") == {"kumar rahul", "kumari rahul"})

    check("columns: marks + name is usable", parser.columns_usable({"name": 0, "marks": 1}))
    check("columns: marks + enrollment is usable",
          parser.columns_usable({"enrollment": 0, "marks": 1}))
    check("columns: name + enrollment without marks is not",
          not parser.columns_usable({"enrollment": 0, "name": 1}))
    check("columns: marks alone is not", not parser.columns_usable({"marks": 1}))
    message = parser.column_problem({"marks": 1}, ["S.No", "Marks"])
    check("column message states the rule",
          "a marks column plus at least one of an enrollment number column or a student "
          "name column" in (message or ""), message)


@section
def column_rule():
    r = upload(["S.No", "Marks"], [[1, 20], [2, 25]])
    body = r.json()
    text = body.get("message") or body.get("detail") or ""
    check(f"marks only: refused (400) ({r.status_code})", r.status_code == 400)
    check("marks only: the message says what a sheet needs",
          "marks column plus at least one of an enrollment number column or a student name "
          "column" in text and "Could not identify an enrollment number column or a student "
          "name column." in text, text)
    r = upload(["Enrollment No", "Student Name", "Remarks"],
               [["00119051724", "Bhavya Jain", "ok"]])
    text = r.json().get("message") or r.json().get("detail") or ""
    check(f"no marks column: refused (400) ({r.status_code})",
          r.status_code == 400 and "Could not identify a marks column." in text, text)
    r = upload(["Enrollment No", "Remarks", "Marks Obtained (40)"],
               [["00119051724", "ok", 29]])
    check("a Remarks column before the marks is not taken for the marks",
          r.status_code == 201 and r.json()["column_map"].get("marks") == 2,
          r.json().get("column_map") or r.text[:200])
    r = upload(["S.No", "Student Name", "Marks"], [[1, "Bhavya Jain", 29]])
    check(f"names and marks: accepted ({r.status_code})", r.status_code == 201, r.text[:200])
    check("names and marks: no enrollment column is mapped",
          r.status_code == 201 and "enrollment" not in r.json()["column_map"],
          r.json().get("column_map"))
    r = upload(["Enrollment No", "Marks"], [["00119051724", 29]])
    check(f"enrollment and marks: accepted ({r.status_code})", r.status_code == 201,
          r.text[:200])

    # "Roll No." holding class serial numbers: the faculty leaves it unmapped.
    rows = [[1, "Bhavya Jain", 29], [2, "Kaushal Kumar", 26]]
    batch_id, got, counts = run_pipeline(["Roll No.", "Student Name", "Marks"], rows,
                                         column_map={"name": 1, "marks": 2})
    batch = client.get(f"/api/batches/{batch_id}", headers=H).json()
    check("an explicit mapping without the enrollment column is kept",
          batch["column_map"] == {"name": 1, "marks": 2}, batch["column_map"])
    check("serial numbers are not read as enrollment numbers",
          all(row["raw_enrollment"] == "" for row in got) and counts["errors"] == 0, counts)
    check("those rows are matched by name",
          [row["matched_enrollment"] for row in got]
          == [student("Bhavya Jain")["enrollment_no"], student("Kaushal Kumar")["enrollment_no"]])
    # Without a mapping the same sheet still guesses "Roll No." as before.
    r = upload(["Roll No.", "Student Name", "Marks"], rows)
    check("with no mapping sent, the columns are still guessed",
          r.status_code == 201 and r.json()["column_map"] == {"enrollment": 0, "name": 1,
                                                              "marks": 2},
          r.json().get("column_map"))


@section
def names_only():
    names = ["Bhavya Jain", "Kaushal Kumar", "Utpal", "Jayant Banati", "Mahi Shukla",
             "Rahul Kumar", "Md Arman", "Mohd Asim", "Arun Singh Negi"]
    written = ["BHAVYA JAIN", "Kaushal Kr.", "Utpal", "Banati Jayant", "Ms. Mahi Shukla",
               "Rahul Kr", "Mohd. Arman", "Md Asim", "Arun Singh-Negi"]
    batch_id, got, counts = run_pipeline(["S.No", "Name of Student", "Marks"],
                                         [[i + 1, w, 20 + i] for i, w in enumerate(written)])
    check(f"names only: no validation errors ({counts['errors']})", counts["errors"] == 0)
    check("names only: no enrollment-missing noise without an enrollment column",
          not any("ENROLLMENT_MISSING" in codes(r) for r in got))
    check("names only: no identity errors", not any("IDENTITY_MISSING" in codes(r) for r in got))
    for row, name in zip(got, names):
        want = student(name)["enrollment_no"]
        check(f"names only: {row['raw_name']!r} accepted as {name} by NAME_EXACT",
              row["final_status"] == RowStatus.READY and row["match_method"] == "NAME_EXACT"
              and row["matched_enrollment"] == want,
              f"{row['final_status']} {row['match_method']} {row['matched_enrollment']}")
    rec = got[1]["recommendation"]
    check("short form explained in the recommendation",
          any("Kr read as Kumar" in s for s in rec["signals"]), rec["signals"])
    check("recommendation for an exact name says accept",
          rec["action"] == "accept" and rec["student_id"] == student("Kaushal Kumar")["id"])
    summary = client.get(f"/api/batches/{batch_id}/summary", headers=H).json()
    missing = {s["enrollment_no"] for s in summary["missing_from_file"]}
    named = {student(n)["enrollment_no"] for n in names}
    check("a partial names-only sheet reports the roster students it leaves out",
          summary["roster_total"] == len(ROSTER)
          and len(missing) == len(ROSTER) - len(names) and not (missing & named)
          and any("do not appear" in p for p in summary["blocking_issues"]),
          (summary["roster_total"], len(missing)))
    check("the coverage gap alone does not block approval", summary["can_approve"],
          summary["blocking_issues"])


@section
def enrollment_only():
    picks = ROSTER[:6]
    batch_id, got, counts = run_pipeline(["Enrollment No", "Marks"],
                                         [[s["enrollment_no"], 10 + i]
                                          for i, s in enumerate(picks)])
    check(f"enrollment only: no errors or warnings ({counts})",
          counts["errors"] == 0 and counts["warnings"] == 0)
    check("enrollment only: no name-missing noise without a name column",
          not any("NAME_MISSING" in codes(r) for r in got))
    check("enrollment only: every row accepted by exact enrollment",
          all(r["final_status"] == RowStatus.READY and r["match_method"] == "EXACT"
              and r["matched_enrollment"] == s["enrollment_no"] for r, s in zip(got, picks)))


@section
def mixed_and_blank():
    rows = [
        ["00119051724", "Bhavya Jain", 29],
        ["", "Kaushal Kumar", 26],           # name only: matched by name
        ["00319051724", "", 17],             # enrollment only on a sheet with names
        ["", "", 30],                        # neither: cannot be matched
        ["-", "Jayant Banati", 34],          # a dash is how a blank is often written
    ]
    batch_id, got, counts = run_pipeline(["Enrollment No", "Student Name", "Marks"], rows)
    by_mark = {r["raw_marks"]: r for r in got}
    kaushal, utpal, nobody, jayant = by_mark["26"], by_mark["17"], by_mark["30"], by_mark["34"]

    enrollment_issue = next((i for i in kaushal["issues"] if i["code"] == "ENROLLMENT_MISSING"),
                            None)
    check("blank enrollment with a name: a warning, not an error",
          enrollment_issue is not None and enrollment_issue["severity"] == "warning"
          and kaushal["validation_status"] == "WARNING", kaushal["issues"])
    check("blank enrollment with a name: matched by name",
          kaushal["final_status"] == RowStatus.READY and kaushal["match_method"] == "NAME_EXACT"
          and kaushal["matched_enrollment"] == student("Kaushal Kumar")["enrollment_no"])
    check("blank name on a sheet with a name column: NAME_MISSING kept",
          "NAME_MISSING" in codes(utpal) and utpal["final_status"] == RowStatus.READY)
    identity = [i for i in nobody["issues"] if i["code"] == "IDENTITY_MISSING"]
    check("both blank: IDENTITY_MISSING error, row invalid",
          identity and identity[0]["severity"] == "error"
          and nobody["final_status"] == RowStatus.INVALID, nobody["issues"])
    check("both blank: no separate enrollment/name noise",
          codes(nobody) == ["IDENTITY_MISSING"], codes(nobody))
    check("both blank: the message says what to do",
          identity and "Neither an enrollment number nor a name" in identity[0]["message"])
    check("a dash in the enrollment cell counts as blank (matched by name)",
          jayant["matched_enrollment"] == student("Jayant Banati")["enrollment_no"]
          and "ENROLLMENT_FORMAT" not in codes(jayant), codes(jayant))
    check(f"mixed sheet: exactly one error row ({counts['errors']})", counts["errors"] == 1)


@section
def review_cases():
    rows = [["R. Khanna", 18], ["Harshit R.", 28], ["Vaibhav", 18], ["Rishabh", 20],
            ["Harshith Rana", 14], ["Suresh Patil", 11], ["Harshit", 22]]
    batch_id, got, _ = run_pipeline(["Name", "Marks"], rows)
    by = {r["raw_name"]: r for r in got}
    check("no name-only review case is accepted automatically",
          not any(auto(r) for r in got), [(r["raw_name"], r["final_status"]) for r in got])
    check("no review case is bound to a student before a person decides",
          all(r["matched_student_id"] is None for r in got))

    khanna = by["R. Khanna"]
    rishabh = student("Rishabh Khanna")
    check("'R. Khanna': held for review with Rishabh Khanna as the top suggestion",
          khanna["final_status"] == RowStatus.REVIEW
          and khanna["recommendation"]["student_id"] == rishabh["id"]
          and khanna["candidates"][0]["student_id"] == rishabh["id"])
    check("'R. Khanna': confidence stays below the 92% bulk-accept line",
          khanna["match_score"] < 92, khanna["match_score"])
    check("'R. Khanna': the reason names the initial",
          any("initial" in c for c in khanna["recommendation"]["cautions"]))

    harshit = by["Harshit R."]
    ids = [c["student_id"] for c in harshit["candidates"]]
    rana, rawat = student("Harshit Rana"), student("Harshit Rawat")
    check("'Harshit R.': both Harshit Rana and Harshit Rawat are offered",
          rana["id"] in ids and rawat["id"] in ids, harshit["candidates"])
    check("'Harshit R.': no single suggestion, flagged ambiguous",
          harshit["recommendation"]["student_id"] is None
          and "MATCH_NAME_AMBIGUOUS" in codes(harshit))
    check("'Harshit R.': confidence reflects the tie (below 72%)",
          harshit["match_score"] < 72, harshit["match_score"])
    check("'Harshit R.': both students are listed to choose from",
          {a["student_id"] for a in harshit["recommendation"]["alternatives"]}
          >= {rana["id"], rawat["id"]})
    r = resolve(batch_id, harshit, "accept")
    check(f"'Harshit R.': 'accept' is refused, there is nothing single to accept "
          f"({r.status_code})", r.status_code == 409, r.text[:200])
    r = resolve(batch_id, harshit, "assign", rawat["id"])
    check("'Harshit R.': a person can choose Harshit Rawat",
          r.status_code == 200 and r.json()["matched_enrollment"] == rawat["enrollment_no"]
          and r.json()["final_status"] == RowStatus.READY, r.text[:200])

    vaibhav = by["Vaibhav"]
    check("'Vaibhav' (also part of Vaibhav Singh): held, exact student suggested",
          vaibhav["final_status"] == RowStatus.REVIEW
          and vaibhav["recommendation"]["student_id"] == student("Vaibhav")["id"]
          and student("Vaibhav Singh")["id"] in [c["student_id"] for c in vaibhav["candidates"]])
    check("'Rishabh' (part of a name): held, Rishabh Khanna suggested",
          by["Rishabh"]["final_status"] == RowStatus.REVIEW
          and by["Rishabh"]["recommendation"]["student_id"] == rishabh["id"])
    check("'Harshith Rana' (spelling): held, Harshit Rana suggested",
          by["Harshith Rana"]["final_status"] == RowStatus.REVIEW
          and by["Harshith Rana"]["recommendation"]["student_id"] == rana["id"])
    check("a name that is not exact stays below the 92% bulk-accept line, however similar",
          all(r["match_score"] < 92 for r in got if r["matched_student_id"] is None)
          and by["Harshith Rana"]["name_score"] >= 92,
          [(r["raw_name"], r["match_score"], r["name_score"]) for r in got])
    unknown = by["Suresh Patil"]
    check("'Suresh Patil' (not on the roster): held, no suggestion, flagged unknown",
          unknown["final_status"] == RowStatus.REVIEW
          and unknown["recommendation"]["student_id"] is None
          and "MATCH_NAME_UNKNOWN" in codes(unknown))
    check("'Harshit' (three students): no single suggestion",
          by["Harshit"]["recommendation"]["student_id"] is None
          and "MATCH_NAME_AMBIGUOUS" in codes(by["Harshit"]))
    r = resolve(batch_id, khanna, "accept")
    check("'R. Khanna': accepting the suggestion binds Rishabh Khanna",
          r.status_code == 200 and r.json()["matched_enrollment"] == rishabh["enrollment_no"]
          and r.json()["match_method"] == "MANUAL", r.text[:200])

    # Correcting the name on the row makes it an exact name.
    edited = client.patch(f"/api/batches/{batch_id}/rows/{by['Rishabh']['id']}", headers=H,
                          json={"name": "Rishabh Khanna"})
    after = {r["id"]: r for r in get_rows(batch_id)}
    check("editing the name re-matches the row",
          edited.status_code == 200, edited.text[:200])
    fixed = after[by["Rishabh"]["id"]]
    check("the corrected name meets the student already chosen on another row: both held",
          fixed["matched_enrollment"] == rishabh["enrollment_no"]
          and fixed["final_status"] == RowStatus.REVIEW
          and "MATCH_DUPLICATE_STUDENT" in codes(fixed)
          and after[khanna["id"]]["final_status"] == RowStatus.REVIEW, codes(fixed))


@section
def accept_never_guesses():
    batch_id, got, _ = run_pipeline(["Name", "Marks"], [["Harshit R.", 28], ["Vansh", 30]])
    harshit = got[0]
    # The mark is corrected to something out of range: the record turns invalid
    # and still carries the two students it was offered earlier.
    client.patch(f"/api/batches/{batch_id}/rows/{harshit['id']}", headers=H,
                 json={"marks": "45"})
    invalid = get_rows(batch_id)[0]
    check("an out-of-range mark makes the name-only record invalid",
          invalid["final_status"] == RowStatus.INVALID, invalid["final_status"])
    r = resolve(batch_id, invalid, "accept")
    after = get_rows(batch_id)[0]
    check(f"'accept' on it is refused rather than picking a candidate ({r.status_code})",
          r.status_code in (400, 409) and after["matched_student_id"] is None, r.text[:200])
    vansh = got[1]
    r = resolve(batch_id, vansh, "accept")
    check("'accept' on an exact name keeps its student",
          r.status_code == 200 and r.json()["matched_enrollment"]
          == student("Vansh")["enrollment_no"], r.text[:200])


@section
def shared_names():
    """Two students with the same name on the roster: never decided by the name."""
    db = SessionLocal()
    try:
        from app.models import Enrollment, Exam, Student
        exam = db.get(Exam, EXAM_ID)
        twin = Student(enrollment_no="99919051724", name="Rahul Kumar",
                       normalized_name="kumar rahul", semester=5, section="C")
        db.add(twin)
        db.flush()
        db.add(Enrollment(student_id=twin.id, course_id=exam.course_id))
        db.commit()
        twin_id = twin.id
    finally:
        db.close()
    try:
        batch_id, got, _ = run_pipeline(["Name", "Marks"], [["Rahul Kumar", 24],
                                                            ["Rahul Kr.", 30]])
        first, second = got
        check("a name two roster students share is not accepted",
              not auto(first) and first["matched_student_id"] is None, first["final_status"])
        check("both students are offered, no single suggestion",
              {c["student_id"] for c in first["candidates"]}
              >= {student("Rahul Kumar")["id"], twin_id}
              and first["recommendation"]["student_id"] is None
              and "MATCH_NAME_AMBIGUOUS" in codes(first))
        check("the later row is flagged as the same name written twice",
              "DUPLICATE_NAME" in codes(second) and "DUPLICATE_NAME" not in codes(first),
              codes(second))
        r1 = resolve(batch_id, first, "assign", student("Rahul Kumar")["id"])
        r2 = resolve(batch_id, second, "assign", twin_id)
        summary = client.get(f"/api/batches/{batch_id}/summary", headers=H).json()
        check("a person can bind each row to a different Rahul Kumar",
              r1.status_code == 200 and r2.status_code == 200 and summary["can_approve"],
              summary["blocking_issues"])
    finally:
        db = SessionLocal()
        try:
            from app.models import Enrollment, Student
            db.query(BatchRow).filter(BatchRow.matched_student_id == twin_id).update(
                {"matched_student_id": None}, synchronize_session=False)
            db.query(Enrollment).filter(Enrollment.student_id == twin_id).delete()
            db.query(Student).filter(Student.id == twin_id).delete()
            db.commit()
        finally:
            db.close()


@section
def duplicate_names():
    rows = [["Vansh", 28], ["Mahi Shukla", 36], ["Vansh", 23], ["Rahul Kumar", 24],
            ["Rahul Kr.", 25]]
    batch_id, got, _ = run_pipeline(["Name", "Marks"], rows)
    vansh1, mahi, vansh2, rahul1, rahul2 = got
    check("the same name twice: the later row is flagged DUPLICATE_NAME",
          "DUPLICATE_NAME" in codes(vansh2) and "DUPLICATE_NAME" not in codes(vansh1))
    check("DUPLICATE_NAME points at the earlier row",
          f"row {vansh1['row_number']}" in next(i["message"] for i in vansh2["issues"]
                                                  if i["code"] == "DUPLICATE_NAME"))
    check("a short form of the same name counts as the same name",
          "DUPLICATE_NAME" in codes(rahul2), codes(rahul2))
    check("both rows for one student are held, neither goes through",
          not auto(vansh1) and not auto(vansh2) and not auto(rahul1) and not auto(rahul2),
          [r["final_status"] for r in got])
    check("both are flagged as resolving to one student",
          all("MATCH_DUPLICATE_STUDENT" in codes(r) for r in (vansh1, vansh2, rahul1, rahul2)))
    check("the recommendation no longer says accept",
          vansh1["recommendation"]["action"] != "accept")
    check("an unrelated row is unaffected", mahi["final_status"] == RowStatus.READY)


@section
def two_rows_one_student():
    rows = [["", "Bhavya Jain", 22], ["00119051724", "Bhavya Jain", 29],
            ["00219051724", "Kaushal Kumar", 26]]
    batch_id, got, _ = run_pipeline(["Enrollment No", "Student Name", "Marks"], rows)
    by_name_row, by_number_row, other = got
    bhavya = student("Bhavya Jain")
    check("a name row and a number row for one student: both bound, both held",
          by_name_row["matched_student_id"] == bhavya["id"]
          and by_number_row["matched_student_id"] == bhavya["id"]
          and by_name_row["final_status"] == RowStatus.REVIEW
          and by_number_row["final_status"] == RowStatus.REVIEW)
    check("both carry MATCH_DUPLICATE_STUDENT",
          "MATCH_DUPLICATE_STUDENT" in codes(by_name_row)
          and "MATCH_DUPLICATE_STUDENT" in codes(by_number_row))
    check("the number row keeps its exact enrollment match",
          by_number_row["match_method"] == "EXACT")

    # A person accepts both anyway: approval must refuse.
    resolve(batch_id, by_name_row, "accept")
    resolve(batch_id, by_number_row, "accept")
    summary = client.get(f"/api/batches/{batch_id}/summary", headers=H).json()
    blocking = " ".join(summary["blocking_issues"])
    check("two accepted rows for one student block approval",
          not summary["can_approve"] and "bound to" in blocking
          and bhavya["enrollment_no"] in blocking, summary["blocking_issues"])
    r = client.post(f"/api/batches/{batch_id}/approve", headers=H,
                    json={"confirmation": "APPROVE"})
    check(f"approve is refused while two rows share a student ({r.status_code})",
          r.status_code == 409 and "bound to" in r.text, r.text[:200])
    resolve(batch_id, by_name_row, "skip")
    summary = client.get(f"/api/batches/{batch_id}/summary", headers=H).json()
    check("skipping one row clears the block", summary["can_approve"],
          summary["blocking_issues"])
    r = client.post(f"/api/batches/{batch_id}/approve", headers=H,
                    json={"confirmation": "APPROVE"})
    check(f"then the batch is approved ({r.status_code})",
          r.status_code == 200 and r.json()["status"] == BatchStatus.APPROVED, r.text[:200])
    final = {r["id"]: r for r in get_rows(batch_id)}
    check("the number row is the one that will be submitted",
          final[by_number_row["id"]]["final_status"] == RowStatus.READY
          and final[by_name_row["id"]]["final_status"] == RowStatus.SKIPPED
          and final[other["id"]]["final_status"] == RowStatus.READY)


def scan_batch(rows):
    """A batch made the way the paper-sheet reader makes one (no column map)."""
    db = SessionLocal()
    try:
        faculty = db.query(User).filter(User.email == "rohit.singh@ggsipu.ac.in").one()
        batch = UploadBatch(exam_id=EXAM_ID, uploaded_by=faculty.id,
                            original_filename="sheet.jpg", status=BatchStatus.UPLOADED,
                            column_map=json.dumps({"source": "ocr_scan"}),
                            source_type="ocr_scan", row_count=len(rows))
        db.add(batch)
        db.flush()
        for number, (enrollment, name, marks, note) in enumerate(rows, start=1):
            db.add(BatchRow(batch_id=batch.id, row_number=number, raw_enrollment=enrollment,
                            raw_name=name, raw_marks=marks, source_note=note,
                            final_status=RowStatus.PENDING))
        db.commit()
        return batch.id
    finally:
        db.close()


@section
def paper_rows_read_with_doubt():
    batch_id = scan_batch([
        ("", "Mahi Shukla", "36", ""),
        ("", "Ojas Sharma", "26", "The marks are smudged."),
        ("", "Paras Gupta", "AB", "The reader marked this row uncertain."),
        ("", "Trisha Verma", "AB", ""),
        ("", "", "21", "No enrollment or name could be read on this line."),
    ])
    client.post(f"/api/batches/{batch_id}/validate", headers=H)
    client.post(f"/api/batches/{batch_id}/match", headers=H)
    mahi, ojas, paras, trisha, unread = get_rows(batch_id)
    check("scan without enrollment numbers: no enrollment-missing noise",
          not any("ENROLLMENT_MISSING" in codes(r) for r in (mahi, ojas, paras, trisha)))
    check("clear exact name from a scan: accepted",
          mahi["final_status"] == RowStatus.READY and mahi["match_method"] == "NAME_EXACT")
    check("uncertain reading: held for review even with an exact name",
          ojas["final_status"] == RowStatus.REVIEW and "AI_UNCERTAIN" in codes(ojas)
          and ojas["matched_enrollment"] == student("Ojas Sharma")["enrollment_no"])
    check("uncertain reading: the recommendation says why",
          ojas["recommendation"]["action"] == "review"
          and any("low certainty" in c for c in ojas["recommendation"]["cautions"]))
    check("uncertain 'AB': held, never marked absent unseen",
          paras["final_status"] == RowStatus.REVIEW, paras["final_status"])
    check("clear 'AB' on an exact name: absent", trisha["final_status"] == RowStatus.ABSENT)
    check("a line with nothing readable: IDENTITY_MISSING",
          unread["final_status"] == RowStatus.INVALID and "IDENTITY_MISSING" in codes(unread))


def perfect_reading(file_name):
    """What is actually written on a paper sample, typed into a spreadsheet."""
    info = EXPECTED["files"][file_name]
    columns = info["columns"]
    header = {"enrollment": "Enrollment No", "name": "Student Name", "marks": "Marks"}
    rows = []
    for entry in info["rows"]:
        values = {"enrollment": entry["enrollment"],
                  "name": entry.get("written_name", entry["name"]),
                  "marks": entry["written"]}
        rows.append([values[c] for c in columns])
    batch_id, got, counts = run_pipeline([header[c] for c in columns], rows,
                                         name=f"{Path(file_name).stem}.xlsx")
    wrong = [f"row {i + 1} -> {row['matched_name']}" for i, (row, entry)
             in enumerate(zip(got, info["rows"]))
             if row["matched_student_id"] is not None
             and row["matched_enrollment"] != entry["enrollment"]]
    unsafe = [f"row {i + 1} {row['final_status']}" for i, (row, entry)
              in enumerate(zip(got, info["rows"]))
              if not (auto(row) and row["matched_enrollment"] == entry["enrollment"])
              and row["final_status"] != RowStatus.REVIEW]
    marks_wrong = [i + 1 for i, (row, entry) in enumerate(zip(got, info["rows"]))
                   if auto(row) and row["parsed_marks"] != entry["expected_marks"]]
    accepted = sum(1 for row in got if auto(row))
    held = sum(1 for row in got if row["final_status"] == RowStatus.REVIEW)
    print(f"   {file_name}: {len(got)} rows, {accepted} accepted, {held} held for review, "
          f"{len(wrong)} wrong", flush=True)
    check(f"{file_name}: every written row became a record ({len(got)})",
          len(got) == len(info["rows"]))
    check(f"{file_name}: 0 wrong students", not wrong, wrong)
    check(f"{file_name}: every row accepted correctly or held for review", not unsafe, unsafe)
    check(f"{file_name}: accepted rows carry the written marks", not marks_wrong, marks_wrong)
    check(f"{file_name}: no validation errors ({counts['errors']})", counts["errors"] == 0)
    return batch_id, got, info


@section
def paper_sample_02_names_only():
    batch_id, got, info = perfect_reading("02_names_only_scan.jpg")
    for row, entry in zip(got, info["rows"]):
        case = entry["case"]
        if case in ("full_name", "short_form"):
            check(f"02 {entry['written_name']!r}: accepted by name",
                  auto(row) and row["match_method"] == "NAME_EXACT",
                  f"{row['final_status']} {row['match_method']}")
        elif case == "initial_and_surname":
            check(f"02 {entry['written_name']!r}: top suggestion {entry['name']}",
                  row["final_status"] == RowStatus.REVIEW
                  and row["recommendation"]["student_id"]
                  == BY_ENROLLMENT[entry["enrollment"]]["id"])
        elif case == "ambiguous_name":
            check(f"02 {entry['written_name']!r}: held, never auto-matched",
                  row["final_status"] == RowStatus.REVIEW and row["matched_student_id"] is None
                  and row["recommendation"]["student_id"] is None)
    check("02: no enrollment-missing noise", not any("ENROLLMENT_MISSING" in codes(r)
                                                     for r in got))

    # The faculty settles the two held rows; the batch then goes through.
    by = {r["raw_name"]: r for r in got}
    resolve(batch_id, by["R. Khanna"], "accept")
    truth = next(e for e in info["rows"] if e["case"] == "ambiguous_name")
    resolve(batch_id, by["Harshit R."], "assign", BY_ENROLLMENT[truth["enrollment"]]["id"])
    summary = client.get(f"/api/batches/{batch_id}/summary", headers=H).json()
    check("02: approvable once the two held rows are decided", summary["can_approve"],
          summary["blocking_issues"])
    r = client.post(f"/api/batches/{batch_id}/approve", headers=H,
                    json={"confirmation": "APPROVE"})
    check(f"02: approved ({r.status_code})", r.status_code == 200, r.text[:200])
    final = get_rows(batch_id)
    check("02: every record will be submitted under the right enrollment number",
          [r["matched_enrollment"] for r in final] == [e["enrollment"] for e in info["rows"]])


@section
def paper_sample_03_enrollment_only():
    _, got, _ = perfect_reading("03_enrollment_only_phone_photo.jpg")
    check("03: every row accepted by exact enrollment",
          all(auto(r) and r["match_method"] == "EXACT" for r in got))
    check("03: no name-missing noise", not any("NAME_MISSING" in codes(r) for r in got))


@section
def paper_sample_07_typed_names():
    _, got, _ = perfect_reading("07_typed_list_screenshot.png")
    check("07: every row accepted by exact name",
          all(auto(r) and r["match_method"] == "NAME_EXACT" for r in got),
          [(r["raw_name"], r["final_status"], r["match_method"]) for r in got
           if not auto(r)])
    check("07: no enrollment-missing noise",
          not any("ENROLLMENT_MISSING" in codes(r) for r in got))


@section
def rematch_is_stable():
    rows = [["Mahi Shukla", 36], ["R. Khanna", 18], ["Kundan Kr.", 28]]
    batch_id, first, _ = run_pipeline(["Name", "Marks"], rows)
    resolve(batch_id, first[1], "accept")
    client.post(f"/api/batches/{batch_id}/validate", headers=H)
    client.post(f"/api/batches/{batch_id}/match", headers=H)
    again = get_rows(batch_id)
    check("re-validating and re-matching keeps exact names accepted",
          again[0]["final_status"] == RowStatus.READY and again[2]["final_status"]
          == RowStatus.READY)
    check("re-matching keeps the faculty decision on the initials row",
          again[1]["match_method"] == "MANUAL"
          and again[1]["matched_enrollment"] == student("Rishabh Khanna")["enrollment_no"]
          and again[1]["final_status"] == RowStatus.READY)
    report = client.get(f"/api/batches/{batch_id}/validation-report.csv", headers=H)
    check("validation report downloads for a names-only batch", report.status_code == 200)


print(f"NAME OR ENROLLMENT: {RESULTS['pass']} passed, {RESULTS['fail']} failed", flush=True)
sys.exit(1 if RESULTS["fail"] else 0)
