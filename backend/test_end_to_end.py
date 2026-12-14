"""End-to-end regression sweep against a running stack.

Start the mock portal (port 9000) and the backend (port 8000) with a fresh
database, then run:

    python backend/test_end_to_end.py

Every check prints PASS or FAIL. This exercises validation, matching, the
approval gate, the dry run, the live run, the audit trail and settings.
"""
import time
from pathlib import Path

import httpx

SAMPLE = Path(__file__).resolve().parent.parent / "docs" / "sample-data" / "02_messy_showcase.xlsx"

c = httpx.Client(base_url="http://127.0.0.1:8000", timeout=120)
ok = lambda label, cond: print(("PASS " if cond else "FAIL ") + label, flush=True)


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


# --- auth
r = c.post("/api/auth/login", json={"email": "rohit.singh@ggsipu.ac.in", "password": "faculty123"})
ok("login with demo credentials", r.status_code == 200)
H = {"Authorization": "Bearer " + r.json()["token"]}
ok("bad password rejected",
   c.post("/api/auth/login", json={"email": "rohit.singh@ggsipu.ac.in", "password": "x"}).status_code == 401)
ok("unauthenticated request rejected", c.get("/api/batches").status_code == 401)

# --- seed data
exams = c.get("/api/exams", headers=H).json()
ok(f"{len(exams)} exams seeded", len(exams) == 3)
ROSTER = len(c.get("/api/exams/1/roster", headers=H).json())
ok(f"roster has {ROSTER} students", ROSTER == 126)

# --- upload
data = open(SAMPLE, "rb").read()
r = c.post("/api/batches", headers=H,
           files={"file": ("02_messy_showcase.xlsx", data, "application/vnd.ms-excel")},
           data={"exam_id": "1"})
batch = r.json(); BID = batch["id"]
ok(f"upload parsed {batch['row_count']} rows past the title banner",
   batch["row_count"] == 129)
ok("columns auto-detected", batch["column_map"] == {"enrollment": 1, "name": 2, "marks": 3})
ok("file hash recorded", len(batch["file_hash"]) == 64)

# --- validation
counts = c.post(f"/api/batches/{BID}/validate", headers=H).json()["counts"]
# 5 errors: a blank enrollment cell next to a name is a warning now, and that
# row is matched by name (a sheet may carry names, enrollment numbers or both).
ok(f"validation found 5 errors (got {counts['errors']})", counts["errors"] == 5)
ok(f"validation found anomalies (got {counts['anomalies']})", counts["anomalies"] >= 1)

rows = c.get(f"/api/batches/{BID}/rows", headers=H).json()
codes = {r_["raw_enrollment"].strip(): [i["code"] for i in r_["issues"]] for r_ in rows}
ok("marks above max caught", "MARKS_ABOVE_MAX" in codes.get("00419051724", []))
ok("negative marks caught", "MARKS_NEGATIVE" in codes.get("00719051724", []))
ok("blank marks caught", "MARKS_MISSING" in codes.get("00919051724", []))
ok("non-numeric marks caught", "MARKS_FORMAT" in codes.get("01219051724", []))
ok("missing enrollment caught", any("ENROLLMENT_MISSING" in v for v in codes.values()))
ok("exact duplicate row caught", any("DUPLICATE_ROW" in v for v in codes.values()))

# --- illegal transition guard
ok("cannot approve an unmatched batch",
   c.post(f"/api/batches/{BID}/approve", headers=H, json={"confirmation": "APPROVE"}).status_code == 409)

# --- matching
c.post(f"/api/batches/{BID}/match", headers=H)
rows = c.get(f"/api/batches/{BID}/rows", headers=H).json()
by_enr = {r_["raw_enrollment"].strip(): r_ for r_ in rows}
ok("confusable enrollment recovered (O->0)",
   by_enr["OO119051724"]["candidates"][0]["enrollment_no"] == "00119051724")
ok("name mismatch on exact roll number held for review",
   by_enr["02019051724"]["final_status"] == "REVIEW"
   and by_enr["02019051724"]["name_score"] < 62)
ok("off-roster student not auto-matched", by_enr["90000051724"]["matched_student_id"] is None)
ok("initials expanded", by_enr["01619051724"]["name_score"] >= 85)
ok("two rows resolving to one student are caught",
   any("MATCH_DUPLICATE_STUDENT" in [i["code"] for i in r_["issues"]] for r_ in rows))
ok("whitespace/hyphen enrollment normalised", by_enr["030-19051724"]["final_status"] == "READY")
ok("absent marker carried through", by_enr["01419051724"]["final_status"] == "ABSENT")
paras = [r_ for r_ in rows if not r_["raw_enrollment"].strip() and r_["raw_name"] == "Paras Bhatia"]
ok("a name without an enrollment number is matched by name",
   len(paras) == 1 and paras[0]["match_method"] == "NAME_EXACT"
   and paras[0]["final_status"] == "READY")

# --- faculty corrections
for enr, val in [("00419051724","18"),("00719051724","15"),("00919051724","12"),("01219051724","15")]:
    c.patch(f"/api/batches/{BID}/rows/{by_enr[enr]['id']}", headers=H, json={"marks": val})
ok("every record resolved", resolve_everything(c, H, BID))

before = c.get(f"/api/batches/{BID}", headers=H).json()["counts"]
c.post(f"/api/batches/{BID}/validate", headers=H)
c.post(f"/api/batches/{BID}/match", headers=H)
after = c.get(f"/api/batches/{BID}", headers=H).json()["counts"]
ok("skipped rows survive re-validate + re-match", before["skipped"] == after["skipped"] > 0)

s = c.get(f"/api/batches/{BID}/summary", headers=H).json()
ok("batch is approvable once resolved", s["can_approve"])
# Row 20 (Paras Bhatia) has no enrollment number. It used to be an error and was
# skipped, leaving him "missing from the file"; it is matched by name now, so this
# sheet covers the whole roster. test_name_or_enrollment.py checks the gap report
# with a partial sheet.
ok(f"every roster student is in the file, row 20 matched by name "
   f"({len(s['missing_from_file'])} missing)",
   s["roster_total"] == ROSTER and len(s["missing_from_file"]) == 0)

# --- approval gate
ok("wrong confirmation word rejected",
   c.post(f"/api/batches/{BID}/approve", headers=H, json={"confirmation": "yes"}).status_code == 400)
ok("approval succeeds",
   c.post(f"/api/batches/{BID}/approve", headers=H, json={"confirmation": "APPROVE"}).json()["status"] == "APPROVED")
ok("approved batch is locked against edits",
   c.patch(f"/api/batches/{BID}/rows/{by_enr['00219051724']['id']}", headers=H,
           json={"marks": "5"}).status_code == 409)
ok("live run blocked before a clean dry run",
   c.post(f"/api/batches/{BID}/runs", headers=H, json={"mode": "live"}).status_code == 409)

def wait(run_id):
    for _ in range(240):
        time.sleep(1)
        st = c.get(f"/api/runs/{run_id}", headers=H).json()
        if st["status"] not in ("QUEUED", "RUNNING"):
            return st
    return st

# --- dry run
dry = wait(c.post(f"/api/batches/{BID}/runs", headers=H, json={"mode": "dry_run"}).json()["id"])
ok(f"dry run completed ({dry['success_count']} filled, {dry['failure_count']} failed)",
   dry["status"] == "COMPLETED" and dry["failure_count"] == 0)
ok("dry run submitted nothing", dry["portal_reference"] == "")
ok("batch advanced to DRY_RUN_PASSED",
   c.get(f"/api/batches/{BID}", headers=H).json()["status"] == "DRY_RUN_PASSED")
events = c.get(f"/api/runs/{dry['id']}/events", headers=H).json()
ok("dry run stopped before final submit",
   any(e["action"] == "run.dry_stop" for e in events)
   and not any(e["action"] == "portal.submit" for e in events))
shots = [e["screenshot"] for e in events if e["screenshot"]]
typed = sum(1 for e in events if e["action"] == "row.fill")
verified = sum(1 for e in events if e["action"] == "row.already_done")
# Rows already carrying the right value on the portal are verified and skipped
# rather than retyped, so the screenshot count depends on portal state. What
# must always hold is that every record was accounted for one way or the other.
ok(f"every record handled ({typed} typed, {verified} already correct)",
   typed + verified == dry["total_rows"])
ok(f"{len(shots)} screenshots captured", len(shots) >= 3)
ok("screenshot artifact served",
   c.get(f"/api/runs/{dry['id']}/artifacts/{shots[0]}", headers=H).status_code == 200)

# --- live run
live = wait(c.post(f"/api/batches/{BID}/runs", headers=H, json={"mode": "live"}).json()["id"])
ok(f"live run completed ({live['success_count']} submitted)",
   live["status"] == "COMPLETED" and live["failure_count"] == 0)
ok(f"portal returned reference {live['portal_reference']}",
   live["portal_reference"].startswith("REF-"))
final = c.get(f"/api/batches/{BID}", headers=H).json()
ok("batch reached COMPLETED", final["status"] == "COMPLETED")
# Derived from the run, not hardcoded, so the dataset can grow without
# breaking the suite.
ok(f"{final['counts']['submitted']} records marked submitted",
   final["counts"]["submitted"] == live["success_count"] > 0)

# --- report and audit
rep = c.get(f"/api/batches/{BID}/report", headers=H).json()
ok(f"report has every row ({len(rep['rows'])})", len(rep["rows"]) == final["row_count"])
ok("report lists both runs", len(rep["runs"]) == 2)
ME = c.get("/api/auth/me", headers=H).json()
ok(f"report names the approver ({rep['approver']})", rep["approver"] == ME["name"])
logs = c.get("/api/audit", headers=H).json()
actions = {l["action"] for l in logs}
need = {"USER_LOGIN","BATCH_CREATED","BATCH_VALIDATED","BATCH_MATCHED","ROW_EDITED",
        "ROW_RESOLVED","BATCH_APPROVED","AUTOMATION_RUN_STARTED","AUTOMATION_RUN_FINISHED"}
ok(f"audit covers all {len(need)} action types", need <= actions)
ok("audit entries carry before/after state",
   any(l["before_state"] and l["after_state"] for l in logs))
ok("audit CSV export works",
   c.get("/api/audit/export.csv", headers=H).status_code == 200)

# --- settings
sett = c.get("/api/settings", headers=H).json()["values"]
ok("portal password masked in responses", sett["portal_password"] == "********")
A = {"Authorization": "Bearer " + c.post("/api/auth/login",
     json={"email": "admin@demo.edu", "password": "admin123"}).json()["token"]}
ok("faculty cannot change settings",
   c.put("/api/settings", headers=H, json={"values": {"auto_accept_threshold": "90"}}).status_code == 403)
c.put("/api/settings", headers=A, json={"values": {"auto_accept_threshold": "90"}})
ok("settings update persisted",
   c.get("/api/settings", headers=H).json()["values"]["auto_accept_threshold"] == "90")
ok("settings change audited",
   any(l["action"] == "SETTINGS_UPDATED" for l in c.get("/api/audit", headers=H).json()))
c.put("/api/settings", headers=A, json={"values": {"auto_accept_threshold": "92"}})
print("SWEEP COMPLETE", flush=True)
