"""Regression sweep for security, recovery, reports and recommendations.

Start the mock portal (9000) and the backend (8000) on a fresh database, then:

    python backend/test_recovery_and_reports.py

Writes the batch id it created to .last_batch so the extension test can reuse it.
"""
import time, httpx
from pathlib import Path

SAMPLE = (Path(__file__).resolve().parent.parent / "docs" / "sample-data"
          / "02_messy_showcase.xlsx")
c = httpx.Client(base_url="http://127.0.0.1:8000", timeout=180)
ok = lambda l, cond: print(("PASS " if cond else "FAIL ") + l, flush=True)


def resolve_everything(client, headers, batch_id, max_passes=6):
    """Resolve the batch the way a faculty member would.

    Accepting a suggestion can create a new problem - binding an off-roster row
    to a lookalike makes two rows point at one student - so this loops until it
    settles rather than doing a single pass.
    """
    for _ in range(max_passes):
        rows = client.get(f"/api/batches/{batch_id}/rows", headers=headers).json()
        pending = [r for r in rows if r["final_status"] in ("REVIEW", "INVALID")]
        if not pending:
            return True

        # One row per student wins; the rest are skipped.
        claimed = {r["matched_student_id"] for r in rows
                   if r["final_status"] in ("READY", "ABSENT") and r["matched_student_id"]}
        acted = False
        for row in pending:
            codes = [i["code"] for i in row["issues"]]
            rid = row["id"]
            if "MATCH_DUPLICATE_STUDENT" in codes and row["matched_student_id"] in claimed:
                action = "skip"
            elif "MATCH_NOT_FOUND" in codes or row["match_score"] < 72:
                action = "skip"
            elif row["final_status"] == "INVALID":
                action = "skip"
            elif row["candidates"] or row["matched_student_id"]:
                action = "accept"
                if row["matched_student_id"]:
                    claimed.add(row["matched_student_id"])
            else:
                action = "skip"
            client.post(f"/api/batches/{batch_id}/rows/{rid}/resolve",
                        headers=headers, json={"action": action})
            acted = True
        if not acted:
            break
    rows = client.get(f"/api/batches/{batch_id}/rows", headers=headers).json()
    return not any(r["final_status"] in ("REVIEW", "INVALID") for r in rows)


H = {"Authorization": "Bearer " + c.post("/api/auth/login",
     json={"email":"rohit.singh@ggsipu.ac.in","password":"faculty123"}).json()["token"]}

# ---------- P1 security
ok("P1 artifact rejects anonymous access",
   c.get("/api/runs/1/artifacts/001-login.png").status_code == 401)
ok("P1 artifact rejects path traversal",
   c.get("/api/runs/1/artifacts/....//....//marks.db", headers=H).status_code in (400, 404))
ok("P1 artifact rejects non-png",
   c.get("/api/runs/1/artifacts/evil.sh", headers=H).status_code == 400)

# ---------- P6 error envelope
r = c.get("/api/batches/99999", headers=H); j = r.json()
ok("P6 404 uses the envelope",
   r.status_code == 404 and j["success"] is False and j["error_code"] == "NOT_FOUND")
r = c.post("/api/auth/login", json={"email": "x"}); j = r.json()
ok("P6 422 uses the envelope", j["error_code"] == "VALIDATION_ERROR" and "problems" in j)
ok("P6 envelope keeps `detail` for old clients", "detail" in j)

# ---------- pipeline
data = SAMPLE.read_bytes()
BID = c.post("/api/batches", headers=H,
             files={"file": ("02_messy_showcase.xlsx", data, "application/vnd.ms-excel")},
             data={"exam_id": "1"}).json()["id"]
c.post(f"/api/batches/{BID}/validate", headers=H)

# ---------- P4 validation report
r = c.get(f"/api/batches/{BID}/validation-report.csv", headers=H)
body = r.text
ok("P4 validation report downloads", r.status_code == 200
   and "attachment" in r.headers.get("content-disposition", ""))
ok("P4 report has row number, issue type and description",
   "sheet_row" in body and "issue_type" in body and "issue_description" in body)
ok("P4 report lists actual issues",
   "MARKS_ABOVE_MAX" in body and "DUPLICATE_ROW" in body and "ENROLLMENT_MISSING" in body)
ok("P4 report carries a summary block", "SUMMARY" in body and "source file sha256" in body)
ok("P4 report requires auth",
   c.get(f"/api/batches/{BID}/validation-report.csv").status_code == 401)

c.post(f"/api/batches/{BID}/match", headers=H)

# ---------- P7 recommendations
rows = c.get(f"/api/batches/{BID}/rows", headers=H).json()
by = {r_["raw_enrollment"].strip(): r_ for r_ in rows}
ok("P7 every matched row carries a recommendation",
   all(r_.get("recommendation") for r_ in rows if r_["final_status"] != "SKIPPED"))
rec = by["02019051724"]["recommendation"]
ok("P7 recommendation has a headline and confidence",
   bool(rec["headline"]) and rec["confidence"] > 0)
ok("P7 recommendation explains why it fired", len(rec["signals"]) > 0)
ok("P7 name-mismatch row explains why it is NOT automatic",
   any("roster says" in x for x in rec["cautions"]) and rec["action"] == "review")
conf = by["OO119051724"]["recommendation"]
ok("P7 confusable-character reasoning is explicit",
   any("mistyped" in s for s in conf["signals"]))
ok("P7 advisory states AI cannot submit",
   "approves" in rec["advisory"] or "suggestion" in rec["advisory"])

# ---------- resolve, approve
fixes = {"00419051724":"18","00719051724":"15","00919051724":"12","01219051724":"15"}
for enr, val in fixes.items():
    c.patch(f"/api/batches/{BID}/rows/{by[enr]['id']}", headers=H, json={"marks": val})
ok("every record resolved", resolve_everything(c, H, BID))
ok("batch approved",
   c.post(f"/api/batches/{BID}/approve", headers=H,
          json={"confirmation":"APPROVE"}).json()["status"] == "APPROVED")

def wait(rid):
    for _ in range(300):
        time.sleep(1)
        st = c.get(f"/api/runs/{rid}", headers=H).json()
        if st["status"] not in ("QUEUED", "RUNNING"): return st
    return st

# ---------- P3 checkpoint + cancel + resume
run = c.post(f"/api/batches/{BID}/runs", headers=H, json={"mode":"dry_run"}).json()
ok("P3 run records its scope", run["total_rows"] > 0)
# Cancel deterministically once a few records are in, not after a fixed sleep.
for _ in range(120):
    time.sleep(0.4)
    live = c.get(f"/api/runs/{run['id']}", headers=H).json()
    if live["processed_rows"] >= 5 or live["status"] not in ("QUEUED", "RUNNING"):
        break
c.post(f"/api/runs/{run['id']}/cancel", headers=H)
cancelled = wait(run["id"])
ok(f"P3 run cancelled at checkpoint {cancelled['checkpoint_index']}",
   cancelled["status"] == "CANCELLED" and cancelled["checkpoint_index"] > 0)
ok("P3 cancelled run is resumable", cancelled["can_resume"] is True)
ok("P3 remaining rows reported",
   cancelled["remaining_rows"] == cancelled["total_rows"] - cancelled["checkpoint_index"])

r = c.post(f"/api/runs/{run['id']}/resume", headers=H)
ok("P3 resume creates a child run", r.status_code == 201)
child = r.json()
ok("P3 resume does NOT restart the batch",
   child["total_rows"] == cancelled["remaining_rows"] < cancelled["total_rows"])
ok("P3 child links to its parent", child["resumed_from_run_id"] == run["id"])
done = wait(child["id"])
ok(f"P3 resumed run completed ({done['success_count']} records)",
   done["status"] == "COMPLETED")
ok("P3 clean run cannot be resumed again",
   c.post(f"/api/runs/{done['id']}/resume", headers=H).status_code == 409)
ok("P3 retry rejects a run with no failures",
   c.post(f"/api/runs/{done['id']}/retry-failed", headers=H).status_code == 409)
print("SWEEP-A DONE", flush=True)
Path(__file__).with_name(".last_batch").write_text(str(BID))
