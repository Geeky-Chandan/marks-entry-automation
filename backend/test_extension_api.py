"""Chrome extension backend contract, exercised exactly as the service worker does.

Run test_recovery_and_reports.py first, then:

    python backend/test_extension_api.py
"""
from pathlib import Path

import httpx
c = httpx.Client(base_url="http://127.0.0.1:8000", timeout=180)
ok = lambda l, cond: print(("PASS " if cond else "FAIL ") + l, flush=True)
BID = int(Path(__file__).with_name(".last_batch").read_text())
H = {"Authorization": "Bearer " + c.post("/api/auth/login",
     json={"email":"rohit.singh@ggsipu.ac.in","password":"faculty123"}).json()["token"]}

# ---------- P2 extension backend contract
ok("P2 ping requires auth", c.get("/api/extension/ping").status_code == 401)
ping = c.get("/api/extension/ping", headers=H).json()
ok("P2 ping returns user + portal url",
   ping["success"] and ping["user"]["name"] and ping["portal_url"].startswith("http"))

batches = c.get("/api/extension/batches", headers=H).json()
ok(f"P2 only approved batches are offered ({len(batches)})",
   all(b["status"] in ("APPROVED","DRY_RUN_PASSED","SUBMITTING","PARTIALLY_FAILED")
       for b in batches) and len(batches) >= 1)

payload = c.post(f"/api/extension/batches/{BID}/run", headers=H,
                 json={"portal_url": "http://localhost:9000/entry/"})
ok("P2 run opens", payload.status_code == 201)
payload = payload.json()
RID = payload["run_id"]
EXAM = c.get("/api/exams", headers=H).json()[0]
EXPECTED_CODE = EXAM["portal_code"]
ok(f"P2 payload carries portal code + marks ({payload['portal_code']})",
   payload["portal_code"] == EXPECTED_CODE and len(payload["rows"]) > 0)
row0 = payload["rows"][0]
ok("P2 each row has enrollment, name and value",
   row0["enrollment_no"] and row0["student_name"] and row0["value"])
ok("P2 concurrent run is refused",
   c.post(f"/api/extension/batches/{BID}/run", headers=H, json={}).status_code == 409)

# Content script reporting each fill
for r in payload["rows"][:5]:
    c.post(f"/api/extension/runs/{RID}/events", headers=H, json={
        "batch_row_id": r["batch_row_id"], "action": "row.fill", "status": "SUCCESS",
        "message": f"{r['enrollment_no']} set to {r['value']}."})
bad = payload["rows"][5]
c.post(f"/api/extension/runs/{RID}/events", headers=H, json={
    "batch_row_id": bad["batch_row_id"], "action": "row.fail", "status": "FAILED",
    "message": "No input on the portal for that enrollment."})
run = c.get(f"/api/runs/{RID}", headers=H).json()
ok(f"P2 progress tracked ({run['success_count']} ok / {run['failure_count']} failed)",
   run["success_count"] == 5 and run["failure_count"] == 1)
ok("P2 checkpoint advances with the extension", run["checkpoint_index"] == 6)

events = c.get(f"/api/runs/{RID}/events", headers=H).json()
ok("P2 extension events land in the same table as Playwright", len(events) >= 7)

fin = c.post(f"/api/extension/runs/{RID}/finish", headers=H,
             json={"status":"PARTIAL","portal_reference":"","error_message":""}).json()
ok("P2 run closes", fin["status"] == "PARTIAL")
ok("P2 extension mode recorded", fin["mode"] == "extension")

logs = c.get("/api/audit", headers=H, params={"search":"extension"}).json()
ok("P2 extension run is in the audit trail", len(logs) >= 2)

# ---------- P3 retry-failed
# The server-side engine must never take over an extension run: it would treat
# it as a live run and submit without the faculty member touching the portal.
r = c.post(f"/api/runs/{RID}/retry-failed", headers=H)
ok("P3 Playwright refuses to retry an extension run", r.status_code == 409)
ok("P3 the refusal explains what to do instead",
   "extension" in r.json()["message"].lower())
ok("P3 resume is refused for extension runs too",
   c.post(f"/api/runs/{RID}/resume", headers=H).status_code == 409)

# ---------- guard: unapproved batch cannot be handed to the extension
data = (Path(__file__).resolve().parent.parent / "docs" / "sample-data"
        / "01_clean_full_class.xlsx").read_bytes()
nb = c.post("/api/batches", headers=H,
            files={"file": ("01_clean_full_class.xlsx", data, "application/vnd.ms-excel")},
            data={"exam_id":"3"}).json()["id"]
ok("P2 extension refuses an unapproved batch",
   c.post(f"/api/extension/batches/{nb}/run", headers=H, json={}).status_code == 409)
print("SWEEP-B DONE", flush=True)
