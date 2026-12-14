"""Record the product demo video, scene by scene.

Needs a running stack on the extension's ports (backend :8000, mock portal
:9000) prepared with scripts/demo/prepare_demo.py. Writes one .webm per scene
plus scenes.json (scene order and speed-up ranges) to --out; then run
scripts/demo/build_video.py to cut the final mp4, chapters and GIF.
"""
import argparse
import json
import shutil
import time
import traceback
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "extension"
PAPER = ROOT / "docs" / "sample-data" / "paper"
APP = "http://localhost:8000"
PORTAL = "http://localhost:9000"
SYNC = {"X-Sync-Token": "mock-portal-sync"}
W, H = 1600, 900

ap = argparse.ArgumentParser()
ap.add_argument("--out", required=True)
ap.add_argument("--only", default="", help="comma-separated scene names")
args = ap.parse_args()
OUT = Path(args.out)
OUT.mkdir(parents=True, exist_ok=True)
ONLY = {s for s in args.only.split(",") if s}

api = httpx.Client(base_url=APP, timeout=120)
TOKEN = api.post("/api/auth/login", json={"email": "admin@demo.edu", "password": "admin123"}).json()["token"]
AUTH = {"Authorization": "Bearer " + TOKEN}

# Fake cursor, click ripple and caption bar (Playwright videos have no cursor).
OVERLAY = r"""
(() => {
  if (window.__demoOverlay) return; window.__demoOverlay = true;
  const css = `
  #__cur{position:fixed;left:0;top:0;width:22px;height:22px;z-index:2147483647;pointer-events:none;
    transform:translate(-3px,-2px);transition:left .05s linear, top .05s linear}
  .__rip{position:fixed;width:38px;height:38px;margin:-19px 0 0 -19px;border-radius:50%;z-index:2147483646;
    pointer-events:none;border:3px solid rgba(220,38,38,.85);animation:__r .55s ease-out forwards}
  @keyframes __r{from{transform:scale(.3);opacity:1}to{transform:scale(1.6);opacity:0}}
  #__cap{position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:2147483645;pointer-events:none;
    background:rgba(15,23,42,.88);color:#fff;font:600 19px/1.35 system-ui,Segoe UI,sans-serif;padding:10px 22px;
    border-radius:12px;box-shadow:0 6px 24px rgba(0,0,0,.25);max-width:80%;text-align:center;display:none}`;
  const add = () => {
    const s = document.createElement('style'); s.textContent = css; document.head.appendChild(s);
    const c = document.createElement('div'); c.id = '__cur';
    c.innerHTML = '<svg width="22" height="22" viewBox="0 0 24 24"><path d="M3 2l7 19 2.6-7.6L20 11z" fill="#111" stroke="#fff" stroke-width="1.6"/></svg>';
    document.body.appendChild(c);
    const cap = document.createElement('div'); cap.id = '__cap'; document.body.appendChild(cap);
    const saved = sessionStorage.getItem('__cap'); if (saved) { cap.textContent = saved; cap.style.display = 'block'; }
    const pos = sessionStorage.getItem('__pos'); if (pos) { const [x, y] = JSON.parse(pos); c.style.left = x + 'px'; c.style.top = y + 'px'; }
    addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px';
      sessionStorage.setItem('__pos', JSON.stringify([e.clientX, e.clientY])); }, true);
    addEventListener('mousedown', e => { const r = document.createElement('div'); r.className = '__rip';
      r.style.left = e.clientX + 'px'; r.style.top = e.clientY + 'px'; document.body.appendChild(r);
      setTimeout(() => r.remove(), 700); }, true);
  };
  if (document.body) add(); else addEventListener('DOMContentLoaded', add);
  window.__setCap = (t) => { sessionStorage.setItem('__cap', t || ''); const cap = document.getElementById('__cap');
    if (cap) { cap.textContent = t || ''; cap.style.display = t ? 'block' : 'none'; } };
})();
"""


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


class Scene:
    """One page = one video file. speed() marks fast-forward ranges."""

    def __init__(self, ctx, name, title):
        self.name, self.title = name, title
        self.page = ctx.new_page()
        self.t0 = time.time()
        self.marks = [(0.0, 1.0)]

    def t(self):
        return round(time.time() - self.t0, 2)

    def speed(self, factor):
        self.marks.append((self.t(), factor))

    def cap(self, text):
        try:
            self.page.evaluate("t => window.__setCap && window.__setCap(t)", text)
        except Exception:
            pass

    def wait(self, s):
        self.page.wait_for_timeout(int(s * 1000))

    def goto(self, url, settle=1.8):
        self.page.goto(url, wait_until="domcontentloaded")
        self.wait(settle)

    def move(self, loc, steps=18):
        loc.scroll_into_view_if_needed()
        box = loc.bounding_box()
        if box:
            self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, steps=steps)
        return loc

    def click(self, loc, pause=0.6):
        self.move(loc)
        self.wait(0.25)
        loc.click()
        self.wait(pause)

    def scroll(self, total=1400, step=140, pause=0.07):
        for _ in range(max(1, total // step)):
            self.page.mouse.wheel(0, step)
            self.wait(pause)

    def top(self):
        self.page.evaluate("window.scrollTo({top:0,behavior:'smooth'})")
        self.wait(0.8)

    def close(self, scenes):
        self.marks.append((self.t(), None))
        video = self.page.video
        self.page.close()
        path = video.path() if video else None
        if path:
            dest = OUT / f"{len(scenes):02d}_{self.name}.webm"
            shutil.move(path, dest)
            scenes.append({"name": self.name, "title": self.title, "file": dest.name,
                           "marks": self.marks})
            log(f"   saved {dest.name} ({self.marks[-1][0]:.0f} s)")


def wait_run(run_id, limit=900):
    start = time.time()
    while time.time() - start < limit:
        run = api.get(f"/api/runs/{run_id}", headers=AUTH).json()
        if run["status"] not in ("QUEUED", "RUNNING", "PAUSED"):
            return run
        time.sleep(1)
    return api.get(f"/api/runs/{run_id}", headers=AUTH).json()


def chaos(**cfg):
    httpx.post(PORTAL + "/__dev/chaos", headers=SYNC, json=cfg).raise_for_status()


def chaos_off():
    httpx.post(PORTAL + "/__dev/chaos/reset", headers=SYNC)


def pick_exam(page):
    sel = page.locator("select").first
    labels = sel.locator("option").all_inner_texts()
    label = next(l for l in labels if "ARO373" in l and ("Internal Assessment 1" in l or "IA1" in l))
    sel.select_option(label=label)


def batch_id_from(page):
    page.wait_for_url("**/batch/*/**", timeout=300000)
    return int(page.url.split("/batch/")[1].split("/")[0])


def want(name):
    return not ONLY or name in ONLY


scenes = []
state = {"clean": 1, "messy_scan": 2, "dry": 3}

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    web = browser.new_context(viewport={"width": W, "height": H}, record_video_dir=str(OUT / "raw"),
                              record_video_size={"width": W, "height": H}, device_scale_factor=1)
    web.add_init_script(OVERLAY)
    if not want("tour"):  # the tour scene signs in; otherwise sign in off camera
        lp = web.new_page()
        lp.goto(APP + "/#/login")
        lp.get_by_role("button", name="Exam cell admin").click()
        lp.get_by_role("button", name="Sign in", exact=True).click()
        lp.wait_for_url("**/dashboard")
        lp.close()
    try:
        if want("tour"):
            # 1. Landing page and sign-in -------------------------------------------------
            s = Scene(web, "landing", "Landing page and sign in")
            s.goto(APP + "/#/", 2.5)
            s.cap("Marks Entry Automation: from a mark sheet to the university portal, safely")
            s.wait(2.5)
            s.scroll(2600, 130, 0.09)
            s.wait(1)
            s.goto(APP + "/#/login", 1.5)
            s.cap("Role-based sign in: faculty, head of department, exam cell admin")
            s.click(s.page.get_by_role("button", name="Exam cell admin"))
            s.click(s.page.get_by_role("button", name="Sign in", exact=True))
            s.page.wait_for_url("**/dashboard")
            s.wait(1.2)
            s.cap("Dashboard: every batch, its stage and the latest runs")
            s.wait(3)
            s.scroll(900)
            s.wait(1.5)
            s.close(scenes)

            # 2. Master data ---------------------------------------------------------------
            s = Scene(web, "master", "Master data")
            s.goto(APP + "/#/master-data")
            s.cap("Master data: students, courses, exams and users")
            s.wait(2)
            for tab in ("Courses", "Exams", "Users"):
                loc = s.page.get_by_role("button", name=tab, exact=True)
                if loc.count() == 0:
                    loc = s.page.get_by_role("tab", name=tab)
                if loc.count():
                    s.click(loc.first, 1.6)
            s.close(scenes)

            # 3. Spreadsheet upload -> validation -> matching --------------------------------
            s = Scene(web, "spreadsheet", "Spreadsheet upload, validation, matching")
            s.goto(APP + "/#/upload")
            s.cap("Upload a messy Excel sheet: headers and columns are detected automatically")
            pick_exam(s.page)
            s.page.locator("input[type=file]").first.set_input_files(str(ROOT / "docs/sample-data/02_messy_showcase.xlsx"))
            s.wait(2.5)
            s.scroll(700)
            s.wait(1.5)
            s.click(s.page.get_by_role("button", name="Upload and validate"))
            bid = batch_id_from(s.page)
            state["messy_sheet"] = bid
            s.wait(2)
            s.cap("Validation: blanks, bad formats, duplicates, out-of-range marks, statistical anomalies")
            s.wait(2)
            s.scroll(1200, 120, 0.1)
            s.wait(1)
            s.top()
            for f in ("Errors", "Anomalies"):
                loc = s.page.get_by_role("button", name=f, exact=True)
                if loc.count():
                    s.click(loc.first, 1.4)
            api.post(f"/api/batches/{bid}/match", headers=AUTH)
            s.goto(f"{APP}/#/batch/{bid}/matching", 2)
            s.cap("Matching: exact, fuzzy and name-based, with a recommendation for every doubtful row")
            s.wait(2.5)
            s.scroll(1000, 120, 0.1)
            s.wait(1.5)
            rev = s.page.get_by_role("button", name="Review")
            if rev.count():
                s.click(rev.first, 2.5)
                s.page.keyboard.press("Escape")
                s.wait(0.8)
            s.close(scenes)

            # 4. Paper sheets via offline OCR -----------------------------------------------
            s = Scene(web, "paper", "Paper mark sheets (offline OCR)")
            s.goto(APP + "/#/upload")
            s.cap("Paper sheet: two phone photos of one handwritten class list")
            s.click(s.page.get_by_role("button", name="Paper sheet"))
            pick_exam(s.page)
            s.page.locator("input[type=file]").first.set_input_files(
                [str(PAPER / "04_two_photos_page1.jpg"), str(PAPER / "04_two_photos_page2.jpg")])
            s.wait(2.5)
            btns = s.page.locator("button:visible").filter(has_text="Read")
            if btns.count() == 0:
                btns = s.page.locator("button:visible").filter(has_text="Upload")
            s.cap("Read offline on the server: OpenCV flattens each photo, PaddleOCR models read the table")
            s.click(btns.last)
            s.speed(8)
            bid = batch_id_from(s.page)
            s.speed(1)
            state["paper04"] = bid
            s.wait(1.5)
            s.cap("40 rows from 2 photos, every enrollment number and mark read exactly")
            s.wait(2)
            s.scroll(1500, 150, 0.08)
            s.wait(1)
            s.goto(f"{APP}/#/batch/{state['messy_scan']}/validation", 2)
            s.cap("A messy sheet: struck-out values, AB, 17.5, a scrawl, 45 out of 40")
            s.wait(3.5)
            s.cap("Unsure readings are held for review, with the handwriting shown next to the value")
            s.scroll(700, 100, 0.12)
            s.wait(2.5)
            s.top()
            s.goto(f"{APP}/#/batch/{state['messy_scan']}/matching", 2)
            s.cap("Students matched by enrollment number or by name; doubtful ones go to a person")
            s.wait(3)
            s.scroll(800, 100, 0.1)
            s.wait(1.5)
            s.close(scenes)

        if want("dryrun"):
            # 5. Approve + dry run against the chaos portal --------------------------------
            s = Scene(web, "dryrun", "Approval and dry run against a hostile portal")
            s.goto(f"{APP}/#/batch/{state['clean']}/verify", 2)
            s.cap("Verification: a final summary, then approval with a typed confirmation")
            s.wait(2)
            s.scroll(600)
            s.top()
            if s.page.locator("button:visible").filter(has_text="Approve batch").count():
                s.click(s.page.get_by_role("button", name="Approve batch").first)
                s.page.locator("#confirm").press_sequentially("APPROVE", delay=90)
                s.click(s.page.get_by_role("button", name="Approve batch").last, 1.5)
                s.goto(f"{APP}/#/batch/{state['clean']}/verify", 2)
            chaos(page_size=25, latency_ms=[50, 250], error_rate=0.06, session_ttl_requests=14,
                  dynamic_ids=True, csrf=True, seed=11)
            s.cap("Dry run against a chaos portal: random 503s, expiring sessions, element ids that change every load")
            s.wait(1.5)
            s.click(s.page.locator("button:visible").filter(has_text="Start dry run").first, 0.5)
            s.page.wait_for_url("**/run/*", timeout=30000)
            dry_id = int(s.page.url.rstrip("/").split("/")[-1])
            s.wait(3)
            s.cap("Live progress over SSE: retries, self-healed locators and re-logins counted as they happen")
            s.speed(4)
            dry = wait_run(dry_id)
            s.wait(2)
            s.speed(1)
            log(f"   dry run {dry_id}: {dry['status']} heals={dry['heal_count']} retries={dry['retry_count']} relogins={dry['relogin_count']}")
            s.cap(f"Dry run complete: {dry['processed_rows']} rows, {dry['retry_count']} retries, "
                  f"{dry['heal_count']} heals, {dry['relogin_count']} re-logins, nothing submitted")
            s.wait(3.5)
            s.scroll(1600, 130, 0.1)
            s.wait(1.5)
            s.close(scenes)
            state["dry"] = dry_id

    except Exception:
        log("WEB SCENES ERROR:\n" + traceback.format_exc())

    # 6. Chrome extension (side by side: portal | popup) -------------------------------
    if want("extension"):
        chaos_off()
        prof = OUT / "ext-profile"
        shutil.rmtree(prof, ignore_errors=True)
        t_launch = time.time()
        ext = p.chromium.launch_persistent_context(
            str(prof), headless=False, viewport={"width": 800, "height": 900},
            record_video_dir=str(OUT / "raw-ext"), record_video_size={"width": 800, "height": 900},
            args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}", "--no-sandbox",
                  "--window-position=-2400,0"])
        ext.add_init_script(OVERLAY)
        try:
            sw = None
            for _ in range(40):
                if ext.service_workers:
                    sw = ext.service_workers[0]
                    break
                time.sleep(0.5)
            ext_id = sw.url.split("/")[2]
            t0 = time.time()
            portal = ext.pages[0] if ext.pages else ext.new_page()
            portal.goto(PORTAL + "/login")
            portal.evaluate("t => window.__setCap && window.__setCap(t)", "The university portal (no API)")
            portal.fill("#username", "examcell")
            portal.fill("#password", "portal123")
            portal.click("#btn-login")
            portal.wait_for_load_state("domcontentloaded")
            portal.goto(PORTAL + "/entry/ARO373-IA1", wait_until="domcontentloaded")
            portal.evaluate("t => window.__setCap && window.__setCap(t)", "Portal marks page, empty")
            pop = ext.new_page()
            t_pop = time.time()
            pop.goto(f"chrome-extension://{ext_id}/popup/popup.html")
            pop.wait_for_timeout(1500)
            pop.fill("#email", "admin@demo.edu")
            pop.fill("#password", "admin123")
            pop.wait_for_timeout(800)
            pop.click("#sign-in")
            pop.wait_for_timeout(3000)
            opts = pop.locator("#batch option").all_inner_texts()
            pick = next((o for o in opts if "ARO373" in o), None)
            if pick:
                pop.select_option("#batch", label=pick)
            pop.wait_for_timeout(1500)
            box = pop.locator("#fill").bounding_box()
            if box:
                pop.mouse.move(box["x"] + 30, box["y"] + 15, steps=15)
            pop.click("#fill")
            portal.evaluate("t => window.__setCap && window.__setCap(t)",
                            "Chrome extension fills the open portal page; the teacher still presses Submit")
            for _ in range(60):
                filled = portal.evaluate("() => Array.from(document.querySelectorAll('#marks-table input')).filter(i => i.value.trim()).length")
                if pop.locator("#post-fill").is_visible():
                    break
                pop.wait_for_timeout(1000)
            portal.mouse.wheel(0, 800)
            pop.wait_for_timeout(1500)
            portal.mouse.wheel(0, 1600)
            pop.wait_for_timeout(2500)
            log(f"   extension filled {filled} fields")
            # The demo leaves submitting to the engine's live run, so close this
            # extension run as cancelled (a teacher would review and press Submit).
            try:
                pop.on("dialog", lambda d: d.accept())
                pop.click("#abandon", timeout=5000)
                pop.wait_for_timeout(1500)
            except Exception:
                pass
            t_end = time.time() - t_pop
            vids = [(portal.video, "portal"), (pop.video, "popup")]
            portal.close()
            pop.close()
            files = []
            for v, tag in vids:
                dest = OUT / f"ext_{tag}.webm"
                shutil.move(v.path(), dest)
                files.append(dest.name)
            scenes.append({"name": "extension", "title": "Chrome extension", "files": files,
                           "offset": round(t_pop - t_launch, 2),
                           "marks": [(0.0, 1.0), (round(t_end, 2), None)]})
        except Exception:
            log("EXTENSION ERROR:\n" + traceback.format_exc())
        ext.close()

    try:
        # 7. Live run + reconciliation --------------------------------------------------
        if want("live"):
            s = Scene(web, "live", "Live submission and reconciliation")
            s.goto(f"{APP}/#/batch/{state['clean']}/run/{state.get('dry', 1)}", 2)
            s.cap("Live submission: the engine types, checks the confirmation page, submits, then reads the portal back")
            s.wait(2)
            s.click(s.page.locator("button:visible").filter(has_text="Run live submission").first, 0.5)
            s.page.wait_for_url("**/run/*", timeout=30000)
            live_id = int(s.page.url.rstrip("/").split("/")[-1])
            s.wait(2)
            s.speed(4)
            live = wait_run(live_id)
            s.wait(2)
            s.speed(1)
            rec = live.get("reconciliation") or {}
            log(f"   live run {live_id}: {live['status']} ref={live.get('portal_reference')} rec={rec}")
            s.cap(f"Submitted ({live.get('portal_reference')}); every record read back from the portal and compared")
            s.wait(3)
            s.scroll(2200, 130, 0.1)
            s.wait(2)
            s.close(scenes)
            state["live"] = live_id
            r = api.get(f"/api/runs/{live_id}/video", headers=AUTH)
            if r.status_code == 200 and len(r.content) > 10000:
                (OUT / "engine_video.webm").write_bytes(r.content)
                scenes.append({"name": "engine", "title": "The engine's own recording of the portal",
                               "file": "engine_video.webm", "marks": [(0.0, 2.0), (99999, None)], "engine": True})
            else:
                log(f"   no engine video ({r.status_code})")

        # 8. Console, profiles, reports, audit, settings ------------------------------
        if want("ops"):
            s = Scene(web, "ops", "Automation console, portal profiles, reports, audit, settings")
            s.goto(APP + "/#/automation", 2)
            s.cap("Automation console: job queue, workers, every run with its numbers")
            s.wait(2.5)
            s.scroll(1200, 120, 0.1)
            s.wait(1)
            s.goto(APP + "/#/portal-profiles", 2)
            s.cap("Portal profiles: ordered locator candidates per field, the self-healing source of truth")
            s.wait(2.5)
            s.scroll(1400, 120, 0.1)
            s.wait(1)
            s.goto(f"{APP}/#/batch/{state['clean']}/report", 2)
            s.cap("Batch report: what was entered, by whom, with the portal reference")
            s.wait(2.5)
            s.scroll(1400, 130, 0.1)
            s.wait(1)
            s.goto(APP + "/#/audit", 2)
            s.cap("Audit log: every upload, approval, run and change")
            s.wait(2.5)
            s.scroll(800)
            s.goto(APP + "/#/settings", 2)
            s.cap("Settings: retries, backoff, circuit breaker, trace and video, workers")
            s.wait(2.5)
            s.scroll(1400, 120, 0.1)
            s.wait(1)
            s.close(scenes)

        # 9. The portal itself ---------------------------------------------------------
        if want("portal"):
            s = Scene(web, "portal", "The university portal")
            s.goto(PORTAL + "/login", 1.5)
            s.cap("The mock university portal the engine and the extension fill")
            s.page.fill("#username", "examcell")
            s.page.fill("#password", "portal123")
            s.click(s.page.locator("#btn-login"), 1.5)
            s.wait(1.5)
            s.scroll(600)
            s.goto(PORTAL + "/records/ARO373-IA1", 2)
            s.cap("Portal records: the 126 marks the engine submitted")
            s.wait(2)
            s.scroll(2400, 140, 0.08)
            s.wait(1)
            chaos(error_rate=1.0, seed=3)
            s.goto(PORTAL + "/courses", 1.5)
            s.cap("Chaos mode: the portal can fail on purpose, so recovery is tested every run")
            s.wait(3)
            chaos_off()
            s.close(scenes)
    except Exception:
        log("LATE SCENES ERROR:\n" + traceback.format_exc())

    web.close()
    browser.close()

chaos_off()
(OUT / "scenes.json").write_text(json.dumps({"scenes": scenes, "state": state}, indent=1))
log(f"DONE: {len(scenes)} scenes")
