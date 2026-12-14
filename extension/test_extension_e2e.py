"""Load the real MV3 extension into Chromium and drive the full popup flow.

Needs an approved batch. Run the backend suites first, then:

    python extension/test_extension_e2e.py      # xvfb-run -a ... on a headless box

11 checks: service worker registration, popup render, sign-in, portal tab
detection, batch listing, progress streaming, real portal fill, the no-submit
guarantee, and reference capture.
"""
from playwright.sync_api import sync_playwright
import shutil, tempfile, time, httpx

from pathlib import Path

EXT = str(Path(__file__).resolve().parent)
# A fresh browser profile per run: a kept one would carry the last run's
# extension sign-in (still valid against a new database with the same
# SECRET_KEY), so the popup would open signed in and the sign-in checks fail.
PROFILE_DIR = tempfile.mkdtemp(prefix="mev-e2e-profile-")
c = httpx.Client(base_url="http://127.0.0.1:8000", timeout=60)
H = {"Authorization": "Bearer " + c.post("/api/auth/login",
     json={"email":"rohit.singh@ggsipu.ac.in","password":"faculty123"}).json()["token"]}
ok = lambda l, cond: print(("PASS " if cond else "FAIL ") + l, flush=True)
# The first exam's sheet, whatever the configured dataset calls it.
EXAM = c.get("/api/exams", headers=H).json()[0]
CODE, COURSE = EXAM["portal_code"], EXAM["course"]["code"]

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        PROFILE_DIR, headless=False,
        args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}",
              "--no-sandbox"],
    )
    # Find the service worker -> proves MV3 background registered
    sw = None
    for _ in range(30):
        workers = ctx.service_workers
        if workers:
            sw = workers[0]; break
        time.sleep(0.5)
    ok("MV3 service worker registered", sw is not None)
    ext_id = sw.url.split("/")[2] if sw else ""
    print("   extension id:", ext_id, flush=True)

    # Sign in to the portal in a normal tab
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("http://localhost:9000/login", wait_until="domcontentloaded")
    page.fill("#username", "examcell"); page.fill("#password", "portal123")
    page.click("#btn-login"); page.wait_for_load_state("domcontentloaded")
    page.goto(f"http://localhost:9000/entry/{CODE}", wait_until="domcontentloaded")
    ok("portal entry page open", page.locator("#marks-table").count() == 1)

    # Content script should have injected and answer INSPECT_PAGE
    popup = ctx.new_page()
    popup.goto(f"chrome-extension://{ext_id}/popup/popup.html")
    popup.wait_for_timeout(1500)
    ok("popup renders", popup.locator("h1").inner_text().strip() == "Marks Entry Assistant")

    popup.click("#use-demo")
    # Demo credentials are fetched from the server, so wait for them to land.
    for _ in range(50):
        if popup.locator("#email").input_value():
            break
        popup.wait_for_timeout(200)
    popup.click("#sign-in")
    popup.wait_for_timeout(3000)
    signed = popup.locator("#view-main").is_visible()
    ok("popup signs in through the service worker", signed)
    if not signed:
        print("   error text:", popup.locator("#error").inner_text(), flush=True)

    tab_status = popup.locator("#tab-status").inner_text()
    print("   tab status:", tab_status, flush=True)
    ok("content script reports the portal page",
       CODE in tab_status and "student rows" in tab_status)

    options = popup.locator("#batch option").all_inner_texts()
    print("   batches:", options, flush=True)
    ok("approved batch listed in popup", any(COURSE in o for o in options))
    # Other suites may have approved batches for other courses; pick the one
    # that belongs to the sheet open in the portal tab.
    popup.select_option("#batch", label=next(o for o in options if COURSE in o))

    popup.click("#fill")
    popup.wait_for_timeout(9000)
    logs = popup.locator("#log li").all_inner_texts()
    print("   log tail:", logs[-3:], flush=True)
    ok("popup streamed fill progress", len(logs) > 5)
    if len(logs) <= 5:
        print("   popup error:", popup.locator("#error").inner_text(), flush=True)

    filled = page.evaluate(
        "() => Array.from(document.querySelectorAll('#marks-table input'))"
        ".filter(i => i.value.trim() !== '').length")
    print("   fields filled on portal:", filled, flush=True)
    ok("content script actually filled the portal", filled >= 25)

    ok("post-fill panel shown", popup.locator("#post-fill").is_visible())
    page.screenshot(path="extension-filled.png", full_page=True)
    popup.screenshot(path="extension-popup.png")

    # The human submits - the extension must not have done it
    ok("extension did NOT submit",
       page.locator("#submission-success").count() == 0)
    page.click("#btn-preview"); page.wait_for_load_state("domcontentloaded")
    page.click("#btn-final-submit"); page.wait_for_load_state("domcontentloaded")
    ref = page.locator("#reference-number").inner_text().strip()
    print("   portal reference after human submit:", ref, flush=True)

    popup.click("#read-ref"); popup.wait_for_timeout(1200)
    read = popup.locator("#reference").input_value()
    ok("popup reads the reference off the page", read == ref)
    popup.click("#finish"); popup.wait_for_timeout(2500)
    popup.screenshot(path="extension-done.png")
    ctx.close()

shutil.rmtree(PROFILE_DIR, ignore_errors=True)
print("EXT TEST DONE", flush=True)
