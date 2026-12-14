"""Extension v2 against the real backend (8000) and the real mock portal (9000).

Self-contained: signs in with the demo faculty account, creates, validates,
matches and approves its own batch from docs/sample-data, drives the
extension through the portal's chaos modes, and resets chaos at the end.

    python extension/test_extension_v2.py          # MEV_HEADED=1 to watch

Scenarios
  1. page_size=40: fills across pages with Save & Next, never previews/submits.
  2. dynamic_ids: random ids/names on every load; locators heal and report it.
  3. session_ttl_requests: the portal session expires mid-run; the run pauses
     (backend status PAUSED), and resumes by itself after the person signs in.
  4. Offline outbox: the backend's run endpoints are blocked with
     context.route; events queue up, are replayed when it is back (one reply
     is lost on purpose), and arrive exactly once.
  5. Teach mode: recording swallows clicks, generates a profile and uploads it
     as an inactive "recorder" profile.
Prints PASS/FAIL lines; exits non-zero on any failure.
"""
import math
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

EXT = Path(__file__).resolve().parent
ROOT = EXT.parent
SAMPLE = ROOT / "docs" / "sample-data" / "01_clean_full_class.xlsx"
API = os.getenv("MEV_API", "http://localhost:8000")
PORTAL = os.getenv("MEV_PORTAL", "http://localhost:9000")
SYNC = {"X-Sync-Token": os.getenv("PORTAL_SYNC_TOKEN", "mock-portal-sync")}
HEADED = os.getenv("MEV_HEADED") == "1"
TERMINAL = ("row.fill", "row.already_done", "row.fail")

FAILURES = []


def ok(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""), flush=True)
    if not cond:
        FAILURES.append(label)


def wait_for(fn, timeout=60.0, step=0.3):
    end = time.time() + timeout
    value = fn()
    while not value and time.time() < end:
        time.sleep(step)
        value = fn()
    return value


# ---------------------------------------------------------------- backend
api = httpx.Client(base_url=API, timeout=120)
portal = httpx.Client(base_url=PORTAL, timeout=30, headers=SYNC)

accounts = api.get("/api/auth/demo-accounts").json()
faculty = next(a for a in accounts if "faculty" in a["label"].lower())
admin = next((a for a in accounts if "admin" in a["label"].lower() or "cell" in a["label"].lower()), None)
H = {"Authorization": "Bearer " + api.post("/api/auth/login", json={
    "email": faculty["email"], "password": faculty["password"]}).json()["token"]}

EXAM = api.get("/api/exams", headers=H).json()[-1]
CODE = EXAM["portal_code"]


def approved_batch():
    """Upload the clean class file, validate, match, settle anything pending, approve."""
    batch = api.post("/api/batches", headers=H,
                     files={"file": (SAMPLE.name, SAMPLE.read_bytes(), "application/vnd.ms-excel")},
                     data={"exam_id": str(EXAM["id"])}).json()
    bid = batch["id"]
    api.post(f"/api/batches/{bid}/validate", headers=H)
    api.post(f"/api/batches/{bid}/match", headers=H)
    for _ in range(4):
        rows = api.get(f"/api/batches/{bid}/rows", headers=H).json()
        pending = [r for r in rows if r["final_status"] in ("REVIEW", "INVALID")]
        if not pending:
            break
        for row in pending:
            action = "accept" if row["final_status"] == "REVIEW" and row.get("matched_student_id") else "skip"
            api.post(f"/api/batches/{bid}/rows/{row['id']}/resolve", headers=H, json={"action": action})
    status = api.post(f"/api/batches/{bid}/approve", headers=H, json={"confirmation": "APPROVE"}).json()["status"]
    return bid, status


def chaos(**config):
    response = portal.post("/__dev/chaos", json=config)
    response.raise_for_status()
    return response.json()


def portal_stats():
    return portal.get("/__dev/stats").json()


def run_events(rid):
    return api.get(f"/api/runs/{rid}/events", headers=H).json()


def terminal_rows(rid):
    return [e for e in run_events(rid) if e["action"] in TERMINAL]


# -------------------------------------------------------------- extension
def sw_call(driver, kind, payload=None):
    return driver.evaluate(
        "([t, p]) => new Promise((r) => chrome.runtime.sendMessage({type: t, payload: p || {}}, r))",
        [kind, payload])


def main():
    bid, status = approved_batch()
    ok(f"setup: batch #{bid} approved for {CODE}", status == "APPROVED", status)
    portal.post("/__dev/chaos/reset")
    portal.post("/__dev/stats/reset")
    chaos(page_size=40)

    profile_dir = Path(os.getenv("MEV_TEST_SCRATCH", tempfile.gettempdir())) / f"mev-v2-{os.getpid()}"
    shutil.rmtree(profile_dir, ignore_errors=True)
    with sync_playwright() as p:
        kwargs = {"headless": not HEADED,
                  "args": [f"--disable-extensions-except={EXT}", f"--load-extension={EXT}", "--no-sandbox"]}
        if not HEADED:
            kwargs["channel"] = "chromium"
        ctx = p.chromium.launch_persistent_context(str(profile_dir), **kwargs)
        try:
            scenarios(ctx, bid)
        finally:
            ctx.close()
            portal.post("/__dev/chaos/reset")
            shutil.rmtree(profile_dir, ignore_errors=True)
    print(f"EXT V2 TEST DONE: {len(FAILURES)} failure(s)", flush=True)
    sys.exit(1 if FAILURES else 0)


def scenarios(ctx, bid):
    sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
    ext_id = sw.url.split("/")[2]
    driver = ctx.new_page()
    driver.goto(f"chrome-extension://{ext_id}/options/options.html")
    sw_call(driver, "SAVE_SETTINGS", {"apiBase": API, "typingDelayMs": 0, "autoResume": True})
    signed = sw_call(driver, "SIGN_IN", {"email": faculty["email"], "password": faculty["password"]})
    status = sw_call(driver, "STATUS")["data"]
    ok("sign in through the worker; ping carries the active profile",
       signed["success"] and status["profile"]["id"] is not None, status.get("profile"))

    tab = ctx.new_page()

    def portal_login():
        tab.goto(f"{PORTAL}/login")
        tab.get_by_label("User ID").fill("examcell")
        tab.get_by_label("Password").fill("portal123")
        tab.get_by_role("button", name="Sign In").click()
        tab.wait_for_load_state("domcontentloaded")

    def run_state():
        return sw_call(driver, "RUN_STATE")["data"]["run"] or {}

    def until_phase(*phases, timeout=120):
        return wait_for(lambda: run_state().get("phase") in phases, timeout)

    def start():
        res = sw_call(driver, "FILL_TAB", {"batchId": bid})
        if not res["success"]:
            print("   FILL_TAB error:", res["error"], flush=True)
        return res["data"] if res["success"] else None

    def close_run(rid):
        sw_call(driver, "OUTBOX_FLUSH")
        res = sw_call(driver, "CANCEL_RUN")
        return res["success"] and api.get(f"/api/runs/{rid}", headers=H).json()["status"] == "CANCELLED"

    before = portal_stats()

    # 1. Pagination ---------------------------------------------------------
    portal_login()
    tab.goto(f"{PORTAL}/entry/{CODE}")
    started = start()
    until_phase("filled")
    run = run_state()
    rid = started and started["runId"]
    ok("pagination: run filled the whole sheet", run.get("phase") == "filled"
       and run["counts"]["pending"] == 0 and run["counts"]["typed"] + run["counts"]["saved"] > 0, run.get("counts"))
    ok("pagination: walked several pages", run.get("pagesVisited", 0) >= 2
       and (run.get("page") or {}).get("of") == math.ceil(len(api.get(f"/api/exams/{EXAM['id']}/roster", headers=H).json()) / 40),
       (run.get("pagesVisited"), run.get("page")))
    stats = portal_stats()
    ok("pagination: Save & Next saved drafts", stats["saves"] - before["saves"] >= run.get("pagesVisited", 0) - 1)
    ok("pagination: never pressed Save & Preview or Final Submit",
       stats["previews"] == before["previews"] and stats["submits"] == before["submits"])
    sw_call(driver, "OUTBOX_FLUSH")
    wait_for(lambda: len(terminal_rows(rid)) >= started["total"], 30)
    rows = terminal_rows(rid)
    ok("pagination: exactly one row event per student reached the backend",
       len(rows) == started["total"] and len({e["batch_row_id"] for e in rows}) == started["total"], len(rows))
    ok("pagination: portal.page events with {page, of}",
       any(e["action"] == "portal.page" and (e.get("meta") or {}).get("of") for e in run_events(rid)))
    ok("pagination: run closed", close_run(rid))

    # 2. Dynamic ids --------------------------------------------------------
    chaos(dynamic_ids=True)
    tab.goto(f"{PORTAL}/entry/{CODE}")
    started = start()
    until_phase("filled")
    run = run_state()
    rid = started and started["runId"]
    ok("dynamic ids: sheet filled through fallback locators",
       run.get("phase") == "filled" and run["counts"]["pending"] == 0, run.get("counts"))
    ok("dynamic ids: heals counted", run["counters"]["heals"] >= 2, run.get("counters"))
    sw_call(driver, "OUTBOX_FLUSH")
    healed = wait_for(lambda: [e for e in run_events(rid) if e["action"] == "locator.healed"], 20)
    ok("dynamic ids: locator.healed events carry {element, candidate, index}",
       healed and {"element", "candidate", "index"} <= set(healed[0].get("meta") or {}), healed[:1])
    backend_run = api.get(f"/api/runs/{rid}", headers=H).json()
    ok("dynamic ids: backend counted the heals", backend_run.get("heal_count", 0) >= 1, backend_run.get("heal_count"))
    ok("dynamic ids: run closed", close_run(rid))

    # 3. Session expiry -----------------------------------------------------
    r0 = portal_stats()["requests"]
    tab.goto(f"{PORTAL}/entry/{CODE}")
    per_page = max(1, portal_stats()["requests"] - r0)
    chaos(session_ttl_requests=per_page * 3)
    portal_login()
    tab.goto(f"{PORTAL}/entry/{CODE}")
    started = start()
    rid = started and started["runId"]
    until_phase("paused")
    run = run_state()
    ok("session expiry: run paused with kind 'session'",
       run.get("phase") == "paused" and (run.get("pause") or {}).get("kind") == "session", run.get("pause"))
    sw_call(driver, "OUTBOX_FLUSH")
    ok("session expiry: backend run is PAUSED",
       wait_for(lambda: api.get(f"/api/runs/{rid}", headers=H).json()["status"] == "PAUSED", 20))
    chaos(session_ttl_requests=0)
    tab.get_by_label("User ID").fill("examcell")
    tab.get_by_label("Password").fill("portal123")
    tab.get_by_role("button", name="Sign In").click()
    until_phase("filled")
    run = run_state()
    ok("session expiry: resumed by itself after sign-in and finished",
       run.get("phase") == "filled" and run["counts"]["pending"] == 0, run.get("counts"))
    sw_call(driver, "OUTBOX_FLUSH")
    ok("session expiry: backend run back to RUNNING",
       wait_for(lambda: api.get(f"/api/runs/{rid}", headers=H).json()["status"] == "RUNNING", 20))
    ok("session expiry: run closed", close_run(rid))
    chaos(dynamic_ids=False)

    # 4. Offline outbox ------------------------------------------------------
    blocked = f"{API}/api/extension/runs/**"
    ctx.route(blocked, lambda route: route.abort())
    tab.goto(f"{PORTAL}/entry/{CODE}")
    started = start()
    rid = started and started["runId"]
    until_phase("filled")
    queued = sw_call(driver, "OUTBOX_STATS")["data"]
    ok("offline: events wait in the outbox while the backend is unreachable",
       queued["pending"] >= started["total"] and not terminal_rows(rid), queued)
    ctx.unroute(blocked)
    lost = {"done": False}

    def lose_first_reply(route):
        # The backend processes the first batch, but the reply never arrives.
        if not lost["done"] and route.request.url.endswith("/events"):
            lost["done"] = True
            route.fetch()
            route.abort()
        else:
            route.continue_()

    def drained():
        sw_call(driver, "OUTBOX_FLUSH")      # "send now": skip the remaining backoff
        return sw_call(driver, "OUTBOX_STATS")["data"]["pending"] == 0

    ctx.route(blocked, lose_first_reply)
    wait_for(drained, 60, 1.0)
    ctx.unroute(blocked)
    rows = terminal_rows(rid)
    ok("offline: replayed after the outage, every student exactly once (lost reply de-duplicated)",
       lost["done"] and len(rows) == started["total"] and len({e["batch_row_id"] for e in rows}) == started["total"],
       (lost["done"], len(rows), started["total"]))
    ok("offline: run closed", close_run(rid))

    # 5. Teach mode ----------------------------------------------------------
    tab.goto(f"{PORTAL}/entry/{CODE}")
    snap = portal_stats()
    url = tab.url
    tab_id = driver.evaluate(f"async () => (await chrome.tabs.query({{url: '{PORTAL}/*'}}))[0].id")
    rec = sw_call(driver, "RECORDER_START", {"tabId": tab_id})
    ok("teach: overlay starts", rec["success"] and tab.locator("#mev-recorder").count() == 1, rec)
    tab.locator("table.grid tr:nth-child(2) input[type='text']").click()
    tab.get_by_role("button", name="Save & Next").click()
    tab.get_by_role("button", name="Save & Preview").click()
    tab.locator("#session-user").click()
    done = wait_for(lambda: (sw_call(driver, "RECORDER_STATE")["data"]["recording"] or {}).get("status") == "done", 15)
    after = portal_stats()
    ok("teach: four steps recorded without saving, previewing or navigating",
       done and tab.url == url and after["saves"] == snap["saves"] and after["previews"] == snap["previews"])
    spec = sw_call(driver, "RECORDER_BUILD", {"name": "v2 test recording"})["data"]["spec"]
    ok("teach: profile JSON has recorded marks_input candidates",
       spec["elements"]["marks_input"] and spec["paths"]["entry"].endswith("{portal_code}"), spec["elements"].get("marks_input"))
    uploaded = sw_call(driver, "UPLOAD_PROFILE", {"name": "v2 test recording", "notes": "test_extension_v2", "spec": spec})
    profile = uploaded.get("data") or {}
    ok("teach: uploaded as an inactive recorder profile",
       uploaded["success"] and profile.get("is_active") is False and profile.get("source") == "recorder", uploaded)
    if admin and profile.get("id"):
        token = api.post("/api/auth/login", json={"email": admin["email"], "password": admin["password"]}).json()["token"]
        api.delete(f"/api/portal/profiles/{profile['id']}", headers={"Authorization": f"Bearer {token}"})

    final = portal_stats()
    ok("overall: the extension never pressed Save & Preview or Final Submit",
       final["previews"] == before["previews"] and final["submits"] == before["submits"], (before, final))


if __name__ == "__main__":
    main()
