"""Unit and smoke tests for the Chrome extension. Needs no backend and no portal.

    python extension/test_extension_units.py          # MEV_HEADED=1 to watch

1. Locator engine (shared/locators.js) in a plain Chromium page: every
   candidate form, templating and escaping, heal ordering.
2. Recorder core (shared/recorder-core.js) on fixture pages: stable and
   random-looking ids, the dynamic-id variant of the entry page, label= and
   text= fallbacks, URL templating, profile building.
3. Content script (content/content.js) with a stubbed `chrome`: page
   classification, MutationObserver wait, human-like typing, read-back, and
   the guard that refuses to press Save & Preview / Final Submit or anything
   that reads or acts like a submit (wizard "Submit", same request, last page).
4. Background modules (outbox, settings, run store) in a plain page with a
   stubbed chrome.storage, served through a route (no port): idempotent
   client_event_id, per-backend token and queue, 409 / finished-run handling,
   compare-and-set phases, restore after a browser restart.
5. The packed extension in Chromium: service worker registers, the popup,
   side panel and options pages render without console errors.
6. The run engine end to end against an in-test portal (port 8402, reached
   as localhost:9000 through a host-resolver rule) and in-test backends
   (ports 8401 and 8403):
   pagination through Save & Next, never previewing or submitting, healing
   under dynamic ids, pausing on session expiry and resuming after sign-in,
   offline outbox replay delivered exactly once, and Teach mode; then one
   scenario per review finding EXT-01..EXT-14 (see hardening()).

Prints PASS/FAIL lines and exits non-zero on any failure.
"""
import json
import math
import os
import random
import re
import secrets
import shutil
import string
import sys
import tempfile
import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import sync_playwright

EXT = Path(__file__).resolve().parent
SHARED = EXT / "shared"
HEADED = os.getenv("MEV_HEADED") == "1"
BACKEND_PORT = int(os.getenv("MEV_TEST_BACKEND_PORT", "8401"))
PORTAL_PORT = int(os.getenv("MEV_TEST_PORTAL_PORT", "8402"))
SCRATCH = Path(os.getenv("MEV_TEST_SCRATCH", tempfile.gettempdir()))

FAILURES = []


def ok(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label + (f"  [{detail}]" if detail and not cond else ""), flush=True)
    if not cond:
        FAILURES.append(label)


# ---------------------------------------------------------------------------
# Fixture pages
# ---------------------------------------------------------------------------
CODE = "CS501-IA1"
STUDENTS = [f"{i:03d}13302722" for i in range(1, 31)]


def rand_suffix():
    """Random id suffix in the style of the mock portal's dynamic_ids (k3j9)."""
    letters = string.ascii_lowercase
    return random.choice(letters) + random.choice("23456789") + random.choice(letters) + random.choice("23456789")


def page_shell(body, user="examcell"):
    navbar = (f'<span class="right">Logged in as <b id="session-user">{user}</b> | 14-12-2026 10:00</span>'
              if user else "")
    return (f'<!doctype html><html><head><meta charset="utf-8"><title>Portal</title></head><body>'
            f'<div id="wrapper"><div id="navbar"><a href="/courses">Mark Sheets</a> {navbar}</div>'
            f'<div id="content">{body}</div></div></body></html>')


def entry_body(rows, dynamic=False, page=None, has_next=False, values=None, names=None, indicator=True):
    values = values or {}
    table_id = f"tbl-{secrets.token_hex(4)}" if dynamic else "marks-table"
    out = [f'<h2 class="page-title">Internal Assessment Marks Entry &mdash; {CODE}</h2>',
           f'<form method="post" action="/entry/{CODE}/preview">']
    if page and indicator:
        out.append(f'<span id="page-indicator">Page {page[0]} of {page[1]}</span>')
    out.append(f'<table class="grid" id="{table_id}"><tr><th>Sr.</th><th>Enrollment No.</th>'
               '<th>Seat No.</th><th>Candidate Name</th><th>Marks</th></tr>')
    for i, enr in enumerate(rows, start=1):
        if dynamic:
            name = f"f_{secrets.token_hex(4)}"
            if names is not None:
                names[name] = enr
            attrs, ident = "", f"in-{rand_suffix()}"
        else:
            name, attrs, ident = f"marks_{enr}", f' data-enrollment="{escape(enr)}"', f"marks_{enr}"
        out.append(f'<tr{attrs}><td>{i}</td><td>{escape(enr)}</td><td>S{4100 + i}</td><td>Student {i}</td>'
                   f'<td><input type="text" name="{escape(name)}" id="{escape(ident)}" '
                   f'value="{escape(values.get(enr, ""))}" maxlength="6" autocomplete="off"></td></tr>')
    out.append("</table><div class=\"toolbar\">")
    if has_next:
        nid = f"btn-save-next-{rand_suffix()}" if dynamic else "btn-save-next"
        out.append(f'<input type="submit" id="{nid}" class="btn" value="Save &amp; Next" '
                   f'formaction="/entry/{CODE}/save?page={page[0] if page else 1}">')
    pid = f"btn-preview-{rand_suffix()}" if dynamic else "btn-preview"
    out.append(f'<input type="submit" id="{pid}" class="btn" value="Save &amp; Preview"></div></form>')
    return "".join(out)


def login_body(dynamic=False, expired=False):
    u, p = (f"u-{rand_suffix()}", f"p-{rand_suffix()}") if dynamic else ("username", "password")
    un, pn = (f"f_{secrets.token_hex(4)}", f"f_{secrets.token_hex(4)}") if dynamic else ("username", "password")
    bid = f"btn-login-{rand_suffix()}" if dynamic else "btn-login"
    note = '<div class="portal-error">Your session expired. Please sign in again.</div>' if expired else ""
    return (f'<div class="login-box">{note}<form method="post" action="/login">'
            f'<label for="{u}">User ID</label><input type="text" id="{u}" name="{un}" autocomplete="off">'
            f'<label for="{p}">Password</label><input type="password" id="{p}" name="{pn}" autocomplete="off">'
            f'<input type="submit" id="{bid}" class="btn" value="Sign In"></form></div>')


# ---------------------------------------------------------------------------
# In-test portal and backend (real HTTP servers on the test ports)
# ---------------------------------------------------------------------------
class FakePortal:
    """Just enough of the mock portal's v2 behaviour (spec section 2) to drive the engine.

    A real HTTP server on PORTAL_PORT; Chromium is started with a host-resolver
    rule so that http://localhost:9000 (where the content script is declared)
    reaches it, real redirects and all.
    """

    def __init__(self, port):
        self.port = port
        self.server = None
        self.reset()

    def reset(self, **chaos):
        self.chaos = {"page_size": 12, "dynamic_ids": False, "session_ttl_requests": 0,
                      "interstitial": False, "wizard": False, "indicator": True}
        self.chaos.update(chaos)
        self.logged_in = False
        self.requests = 0
        self.drafts = {}
        self.names = {}
        # Applied to the next matching request, in order: "save" / "entry" answer 503,
        # "drop:save" closes the connection without an answer for a moment (Chrome
        # retries such a request once by itself; both are dropped, so the browser
        # shows its error page), "reject:save" re-renders the page with a long
        # validation error (400), "pass:save" lets one request through.
        self.failures = []
        self.dropping = None    # (kind, until): drop every such request until then
        self.stats = {"saves": 0, "previews": 0, "submits": 0, "sessions_expired": 0, "entry_gets": 0,
                      "errors_injected": 0, "dropped": 0, "rejected": 0, "interstitial_entry": 0}

    def respond(self, method, path, query, form):
        """Returns (status, location or None, html); status None drops the connection."""
        dynamic = self.chaos["dynamic_ids"]
        if path == "/login":
            if method == "POST":
                self.logged_in, self.requests = True, 0
                return 303, "/courses", ""
            return 200, None, page_shell(login_body(dynamic, "expired" in query), user=None)
        if not self.logged_in:
            return 303, "/login", ""
        self.requests += 1
        ttl = self.chaos["session_ttl_requests"]
        if ttl and self.requests > ttl:
            self.logged_in = False
            self.stats["sessions_expired"] += 1
            return 303, "/login?expired=1", ""
        if self.chaos["interstitial"] and path != "/notice":
            # Post-login notice every page redirects to (password change, announcements...).
            if path.startswith("/entry"):
                self.stats["interstitial_entry"] += 1
            return 303, "/notice", ""
        if path == "/notice":
            return 200, None, page_shell('<p class="notice">Please read the examination notice.</p>')
        if path == "/courses":
            return 200, None, page_shell(f'<a href="/entry/{CODE}">Open {CODE}</a>')
        if path == "/sheet":   # a second address for a sheet, by query string (?id=CODE)
            return 303, f"/entry/{query.get('id', [''])[0]}", ""
        match = re.match(r"^/entry/([^/]+)(/save|/preview|/submit)?$", path)
        if not match:
            return 404, None, page_shell("Not found")
        action = match.group(2)
        size = self.chaos["page_size"] or len(STUDENTS)
        pages = math.ceil(len(STUDENTS) / size)
        page = int(query.get("page", ["1"])[0])
        kind = (action or "/entry").strip("/")
        if self.dropping and self.dropping[0] == kind and time.time() < self.dropping[1]:
            self.stats["dropped"] += 1
            return None, None, None
        mode, _, target = (self.failures[0].rpartition(":") if self.failures else ("", "", ""))
        if self.failures and target == kind:
            self.failures.pop(0)
            if mode == "drop":
                self.stats["dropped"] += 1
                self.dropping = (kind, time.time() + 1.5)
                return None, None, None
            if mode == "reject":
                self.stats["rejected"] += 1
                rows = STUDENTS[(page - 1) * size: page * size]
                error = " ".join(f"{enr}: 99 is outside the permitted range 0 to 25." for enr in rows)
                body = entry_body(rows, page=(page, pages), has_next=page < pages, values=self.drafts)
                return 400, None, page_shell(f'<div id="portal-validation-error">{error}</div>' + body)
            if mode != "pass":
                self.stats["errors_injected"] += 1
                return 503, None, page_shell('<div id="portal-server-error">Service Temporarily Unavailable</div>')
        if action == "/save":
            for key, vals in form.items():
                enr = self.names.get(key) or (key[6:] if key.startswith("marks_") else None)
                if enr and vals[0].strip():
                    self.drafts[enr] = vals[0].strip()
            self.stats["saves"] += 1
            return 303, f"/entry/{CODE}?page={min(page + 1, pages)}", ""
        if action == "/preview":
            self.stats["previews"] += 1
            return 200, None, page_shell('<table id="confirm-table"></table>')
        if action == "/submit":
            self.stats["submits"] += 1
            return 200, None, page_shell('<div id="submission-success">Done</div>')
        self.stats["entry_gets"] += 1
        rows = STUDENTS[(page - 1) * size: page * size]
        wizard = self.chaos["wizard"] and page == pages
        body = entry_body(rows, dynamic=dynamic, page=(page, pages) if self.chaos["page_size"] else None,
                          has_next=page < pages or wizard, values=self.drafts, names=self.names,
                          indicator=self.chaos["indicator"])
        if wizard:
            # One "next" button for the whole wizard: on the last page it reads Submit and submits.
            body = re.sub(r'value="Save &amp; Next" formaction="[^"]*"',
                          f'value="Submit" formaction="/entry/{CODE}/submit"', body)
        return 200, None, page_shell(body)

    def start(self):
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve(self, method):
                url = urlparse(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode(), keep_blank_values=True) if length else {}
                status, location, html = portal.respond(method, url.path, parse_qs(url.query), form)
                if status is None:          # connection lost mid-request: no answer at all
                    self.close_connection = True
                    return
                data = html.encode()
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._serve("GET")

            def do_POST(self):
                self._serve("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


class FakeBackend:
    """The extension endpoints of spec 3.3, recording what arrives."""

    def __init__(self, port, profile_spec):
        self.port = port
        self.profile = {"id": 1, "name": "Bundled examination portal", "origin": "http://localhost:9000",
                        "version": 3, "is_active": True, "source": "builtin", "spec": profile_spec}
        self.offline = False
        self.lose_next_response = False
        self.events = {}        # run id -> [event]
        self.seen_ids = set()
        self.duplicates = 0
        self.controls = []      # (run id, kind, body, events delivered before it)
        self.finished = {}
        self.uploaded = []
        self.next_run = 100
        self.closed = {}        # run id -> status: closed from the web app (events/controls answer 409)
        self.open_elsewhere = None   # a run id the next start is refused for (409, already in progress)
        self.first_row_last = False  # batch order: student 1 last (portal order differs from batch order)
        self.rejected = []      # (path, reason) answered 422
        self.auth_seen = []     # Authorization headers received
        self.token = "test-token"
        self.server = None

    def payload(self, run_id):
        rows = [{"batch_row_id": i + 1, "enrollment_no": e, "student_name": f"Student {i + 1}",
                 "value": "AB" if i % 10 == 4 else str(10 + i % 15), "is_absent": i % 10 == 4}
                for i, e in enumerate(STUDENTS)]
        rows.append({"batch_row_id": 99, "enrollment_no": "99913302722", "student_name": "Not on sheet",
                     "value": "12", "is_absent": False})
        if self.first_row_last:
            first = rows.pop(0)
            rows.append(dict(first, value="1234"))   # a long value: typing it takes a while
        return {"batch_id": 1, "portal_code": CODE, "course_code": "CS501", "exam_type": "IA1",
                "max_marks": 25, "run_id": run_id, "rows": rows}

    def route(self, method, path, body):
        if path == "/api/auth/login":
            return 200, {"token": self.token, "user": {"name": "Test Faculty", "role": "faculty", "email": "f@x.edu"}}
        if path == "/api/auth/demo-accounts":
            return 200, [{"label": "Faculty", "email": "f@x.edu", "password": "pw"}]
        if path == "/api/extension/ping":
            return 200, {"success": True, "user": {"name": "Test Faculty", "role": "faculty", "email": "f@x.edu"},
                         "portal_url": "http://localhost:9000", "profile": self.profile, "server_version": "test"}
        if path == "/api/extension/profile":
            return 200, self.profile
        if path == "/api/extension/batches":
            return 200, [{"id": 1, "course_code": "CS501", "exam_type": "IA1", "status": "APPROVED",
                          "counts": {"ready": 28, "absent": 3}}]
        if path == "/api/extension/batches/1/run":
            if self.open_elsewhere:
                return 409, {"detail": f"Run #{self.open_elsewhere} is already in progress."}
            self.next_run += 1
            self.events[self.next_run] = []
            return 201, self.payload(self.next_run)
        if path == "/api/extension/profiles":
            self.uploaded.append(body)
            return 201, {"id": 7, "name": body["name"], "is_active": False, "source": "recorder"}
        match = re.match(r"^/api/runs/(\d+)$", path)
        if match and method == "GET":
            run_id = int(match.group(1))
            if self.offline:
                return 503, {"message": "Backend offline (test)"}
            status = self.closed.get(run_id) or (self.finished.get(run_id) or {}).get("status") or "RUNNING"
            return 200, {"id": run_id, "status": status}
        match = re.match(r"^/api/extension/runs/(\d+)/(events|pause|resume|finish)$", path)
        if match:
            run_id, kind = int(match.group(1)), match.group(2)
            if self.offline:
                return 503, {"message": "Backend offline (test)"}
            if run_id in self.closed and kind != "finish":
                return 409, {"detail": f"Run #{run_id} has already finished."}
            if kind == "pause" and len((body or {}).get("reason", "")) > 500:
                self.rejected.append((path, body["reason"]))
                return 422, {"detail": "reason: String should have at most 500 characters"}
            if kind == "events":
                for event in body.get("events", [body]):
                    if event.get("client_event_id") in self.seen_ids:
                        self.duplicates += 1
                        continue
                    self.seen_ids.add(event.get("client_event_id"))
                    self.events.setdefault(run_id, []).append(event)
                if self.lose_next_response:      # processed, but the reply is lost
                    self.lose_next_response = False
                    return 503, {"message": "Lost response (test)"}
                return 200, {"id": run_id}
            if kind == "finish":
                self.finished[run_id] = body
                return 200, {"id": run_id, "status": body["status"]}
            self.controls.append((run_id, kind, body, len(self.events.get(run_id, []))))
            return 200, {"id": run_id, "status": "PAUSED" if kind == "pause" else "RUNNING"}
        return 404, {"message": f"No route {method} {path}"}

    def start(self):
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.end_headers()

            def do_GET(self):
                backend.auth_seen.append(self.headers.get("Authorization"))
                self._send(*backend.route("GET", urlparse(self.path).path, None))

            def do_POST(self):
                backend.auth_seen.append(self.headers.get("Authorization"))
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"null")
                self._send(*backend.route("POST", urlparse(self.path).path, body))

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self.server.server_address[1]   # port 0: a free port the OS picks
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


# ---------------------------------------------------------------------------
# 1-3. Pure DOM tests in a plain page
# ---------------------------------------------------------------------------
def load(page, html, *scripts):
    page.set_content(html)
    for script in scripts:
        page.add_script_tag(path=str(script))


def test_locators(page):
    L = SHARED / "locators.js"
    P = SHARED / "profile.js"
    stable = page_shell(entry_body(STUDENTS[:3], page=(2, 3), has_next=True)
                        + '<input placeholder="Search students">'
                        + '<label>Remarks <input name="remarks"></label>'
                        + '<div id="001x">digit id</div>'
                        + '<button aria-label="Close dialog">x</button>')
    load(page, stable, L, P)
    r = page.evaluate("""() => {
      const L = MarksLocators, B = MarksProfile.BUILTIN_SPEC.elements;
      const res = (c, vars) => { const h = L.resolve(c, {vars, key: 'k'}); return h.element ? {index: h.index, tag: h.element.tagName, id: h.element.id, healed: h.healed} : null; };
      return {
        kinds: ['#a', 'xpath=//a', '//b', 'text=Go', 'label=User', 'placeholder=Find', 'css=.x'].map(c => L.parseCandidate(c).kind),
        css: res(['#marks-table']),
        xpath: res(["xpath=//table[@class='grid']"]),
        text: res(['text=  save   &  NEXT ']),
        textValueOnly: res(['text=Save & Preview']),
        label: res(['label=Remarks']),
        aria: res(['label=Close dialog']),
        placeholder: res(['placeholder=search students']),
        marks: res(B.marks_input, {enrollment: '00213302722'}),
        builtinTable: res(B.entry_table),
        digitId: res(['#{enrollment}'], {enrollment: '001x'}),
        missing: L.resolve(['#m_{enrollment}', '#marks-table'], {vars: {}}).tried[0].error,
        missingWins: res(['#m_{enrollment}', '#marks-table'], {}),
        badCss: L.resolve(['tr[[', '#marks-table'], {}).tried[0].error ? true : false,
        badCssWins: res(['tr[[', '#marks-table']),
        none: res(['#nope', 'text=Nope']),
        any: L.matchAny(['#btn-preview', 'text=Save & Preview', '#btn-save-next']).length,
        tplCss: L.applyTemplate("input[name='marks_{enrollment}']", {enrollment: "O'B"}),
        tplCssDq: L.applyTemplate('input[name="m_{enrollment}"]', {enrollment: 'a"b'}),
        tplIdent: L.applyTemplate('#{enrollment}', {enrollment: '001'}),
        tplIdentMid: L.applyTemplate('#marks_{enrollment}', {enrollment: '00 1'}),
        tplXpath1: L.applyTemplate("xpath=//td[normalize-space()='{enrollment}']", {enrollment: "O'B"}),
        tplXpath2: L.applyTemplate("xpath=//td[normalize-space()='{enrollment}']", {enrollment: "O'B\\"x"}),
        tplText: L.applyTemplate('text=Sheet {portal_code}', {portal_code: 'CS1'}),
        tplPlain: L.applyTemplate('#marks-table', {}),
      };
    }""")
    ok("locators: candidate kinds parsed (css default, xpath=, bare //, text=, label=, placeholder=, css=)",
       r["kinds"] == ["css", "xpath", "xpath", "text", "label", "placeholder", "css"], r["kinds"])
    ok("locators: CSS candidate resolves without heal", r["css"] == {"index": 0, "tag": "TABLE", "id": "marks-table", "healed": False})
    ok("locators: xpath= candidate resolves", r["xpath"] and r["xpath"]["id"] == "marks-table")
    ok("locators: text= matches a submit input's value, case-insensitive, whitespace-collapsed",
       r["text"] and r["text"]["id"] == "btn-save-next")
    ok("locators: text= requires equality (Save & Preview != Save & Next)", r["textValueOnly"]["id"] == "btn-preview")
    ok("locators: label= finds the control nested in a <label>", r["label"] and r["label"]["tag"] == "INPUT")
    ok("locators: label= also matches aria-label", r["aria"] and r["aria"]["tag"] == "BUTTON")
    ok("locators: placeholder= matches case-insensitively", r["placeholder"] and r["placeholder"]["tag"] == "INPUT")
    ok("locators: builtin marks_input template resolves with first candidate",
       r["marks"] == {"index": 0, "tag": "INPUT", "id": "marks_00213302722", "healed": False}, r["marks"])
    ok("locators: id starting with a digit is escaped and resolves", r["digitId"] and r["digitId"]["id"] == "001x")
    ok("locators: candidate missing a template value is skipped", r["missing"] == "missing template value"
       and r["missingWins"]["index"] == 1 and r["missingWins"]["healed"])
    ok("locators: malformed CSS is reported and the next candidate wins", r["badCss"] and r["badCssWins"]["index"] == 1)
    ok("locators: nothing matching returns no element", r["none"] is None)
    ok("locators: matchAny unions every candidate's matches", r["any"] == 2, r["any"])
    ok("locators: CSS string template escapes ' as \\'", r["tplCss"] == "input[name='marks_O\\'B']", r["tplCss"])
    ok("locators: CSS template respects double-quoted strings", r["tplCssDq"] == 'input[name="m_a\\"b"]', r["tplCssDq"])
    ok("locators: CSS identifier template escapes a leading digit", r["tplIdent"] == "#\\30 01", r["tplIdent"])
    ok("locators: CSS identifier template escapes spaces mid-identifier", r["tplIdentMid"] == "#marks_00\\ 1", r["tplIdentMid"])
    ok("locators: XPath template switches quotes when the value has '",
       r["tplXpath1"] == "xpath=//td[normalize-space()=\"O'B\"]", r["tplXpath1"])
    ok("locators: XPath template uses concat() when the value has both quotes",
       r["tplXpath2"] == "xpath=//td[normalize-space()=concat('O', \"'\", 'B\"x')]", r["tplXpath2"])
    ok("locators: text= template substitutes raw", r["tplText"] == "text=Sheet CS1")
    ok("locators: candidates without templates pass through", r["tplPlain"] == "#marks-table")

    # Escaped values must still resolve against a live DOM.
    tricky = "O'B\"7"
    load(page, page_shell(entry_body([tricky, "00113302722"])), L, P)
    r = page.evaluate("""(enr) => {
      const L = MarksLocators;
      const id = (cands) => { const h = L.resolve(cands, {vars: {enrollment: enr}}); return h.element ? h.element.getAttribute('name') : null; };
      return {
        css: id(["tr[data-enrollment='{enrollment}'] input[type='text']"]),
        cssDq: id(['tr[data-enrollment="{enrollment}"] input']),
        xpath: id(["xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']"]),
      };
    }""", tricky)
    want = f"marks_{tricky}"
    ok("locators: CSS-escaped template resolves a value with both quote kinds", r["css"] == want and r["cssDq"] == want, r)
    ok("locators: concat() XPath template resolves a value with both quote kinds", r["xpath"] == want, r)

    # Heal ordering on the dynamic-id variant of the entry page.
    load(page, page_shell(entry_body(STUDENTS[:5], dynamic=True, page=(1, 3), has_next=True)), L, P)
    r = page.evaluate("""() => {
      const L = MarksLocators, B = MarksProfile.BUILTIN_SPEC.elements;
      const pick = (key, vars) => { const h = L.resolve(B[key], {vars, key}); return {index: h.index, heal: L.healRecord(h), tag: h.element && h.element.tagName, value: h.element && h.element.value}; };
      return {
        table: pick('entry_table'), row: pick('entry_row', {enrollment: '00313302722'}),
        marks: pick('marks_input', {enrollment: '00313302722'}), next: pick('next_page'),
        preview: pick('preview_submit'), session: pick('session_marker'),
        page: pick('page_indicator'),
      };
    }""")
    ok("heal: entry_table falls back to table.grid (index 1)", r["table"]["index"] == 1 and r["table"]["tag"] == "TABLE")
    ok("heal: entry_row falls back to the enrollment-cell XPath", r["row"]["index"] == 1 and r["row"]["tag"] == "TR")
    ok("heal: marks_input falls back to the 4th candidate (anchored XPath)", r["marks"]["index"] == 3 and r["marks"]["tag"] == "INPUT")
    ok("heal: report is {element, candidate, index}",
       r["marks"]["heal"] == {"element": "marks_input", "index": 3,
                              "candidate": "xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']"},
       r["marks"]["heal"])
    ok("heal: next_page / preview_submit fall back to text=", r["next"]["index"] == 1 and r["preview"]["index"] == 1
       and r["next"]["value"] == "Save & Next")
    ok("heal: stable ids that survive dynamic_ids need no heal", r["session"]["index"] == 0 and r["page"]["index"] == 0
       and r["session"]["heal"] is None)


def test_profile_helpers(page):
    load(page, "<p>x</p>", SHARED / "locators.js", SHARED / "profile.js")
    r = page.evaluate("""() => {
      const P = MarksProfile;
      const builtin = P.normalizeProfile(null);
      const partial = P.normalizeProfile({id: 4, name: 'X', version: 2, source: 'recorder', origin: 'https://exam.edu/',
        spec: {paths: {entry: '/marks/{portal_code}/sheet'}, elements: {marks_input: "input.m", foo: ['#bar']}}});
      return {
        builtinKeys: Object.keys(builtin.elements).length, builtinSource: builtin.source,
        partialMarks: partial.elements.marks_input, partialSession: partial.elements.session_marker[0],
        partialNext: partial.elements.next_page || null, unknownKept: partial.elements.foo, origin: partial.origin,
        code1: P.portalCodeFromUrl(builtin, 'http://localhost:9000/entry/CS501-IA1/save?page=2'),
        code2: P.portalCodeFromUrl(partial, 'https://exam.edu/marks/EE%20201/sheet?x=1'),
        code3: P.portalCodeFromUrl(builtin, 'http://localhost:9000/courses'),
        entry: P.entryUrl(partial, 'EE 201'),
        isEntry: P.isEntryPageUrl(builtin, 'http://localhost:9000/entry/CS1?page=3', 'CS1'),
        isPost: P.isEntryPageUrl(builtin, 'http://localhost:9000/entry/CS1/save?page=3', 'CS1'),
        // Sheet identity (EXT-04): URL first, then the optional sheet_code text; never "match" by default.
        sheetMatch: P.checkSheet(builtin, 'http://localhost:9000/entry/CS501-IA1?page=2', '', 'cs501-ia1').verdict,
        sheetOther: P.checkSheet(builtin, 'http://localhost:9000/entry/CS502-IA1', '', 'CS501-IA1'),
        sheetUnknown: P.checkSheet(builtin, 'http://localhost:9000/marks/entry.aspx', '', 'CS501-IA1').verdict,
        sheetByText: P.checkSheet(builtin, 'http://localhost:9000/marks/entry.aspx', 'Marks Entry — CS501-IA1', 'CS501-IA1').verdict,
        sheetTextOther: P.checkSheet(builtin, 'http://localhost:9000/marks/entry.aspx', 'Marks Entry — CS501-IA10', 'CS501-IA1').verdict,
        sheetNoExpected: P.checkSheet(builtin, 'http://localhost:9000/entry/CS501-IA1', '', '').verdict,
        carries: [P.entryCarriesCode(builtin), P.entryCarriesCode({paths: {entry: '/marks/entry.aspx'}}),
                  P.entryCarriesCode({paths: {entry: '/marks/entry.aspx?sheet={portal_code}'}})],
        queryCode: P.portalCodeFromUrl({paths: {entry: '/marks/entry.aspx?sheet={portal_code}'}},
                                       'https://exam.edu/marks/entry.aspx?page=2&sheet=CS502-IA1'),
      };
    }""")
    ok("profile: builtin profile has every element", r["builtinKeys"] == 19 and r["builtinSource"] == "builtin", r)
    ok("profile: server spec wins, string candidates become lists", r["partialMarks"] == ["input.m"])
    ok("profile: missing required key falls back to builtin", r["partialSession"] == "#session-user")
    ok("profile: missing optional key stays absent; unknown keys are kept", r["partialNext"] is None and r["unknownKept"] == ["#bar"])
    ok("profile: portal code read through paths.entry", r["code1"] == "CS501-IA1" and r["code2"] == "EE 201" and r["code3"] == "")
    ok("profile: entry URL built from origin + paths.entry", r["entry"] == "https://exam.edu/marks/EE%20201/sheet" and r["origin"] == "https://exam.edu")
    ok("profile: GET sheet page vs POST result told apart", r["isEntry"] and not r["isPost"])
    ok("sheet check: URL code compared case-insensitively; another sheet is a mismatch",
       r["sheetMatch"] == "match" and r["sheetOther"] == {"verdict": "mismatch", "seen": "CS502-IA1"}, r)
    ok("sheet check: a URL that names no sheet is 'unknown', never a match (EXT-04)",
       r["sheetUnknown"] == "unknown" and r["sheetNoExpected"] == "unknown", r)
    ok("sheet check: optional sheet_code text verifies as a whole word",
       r["sheetByText"] == "match" and r["sheetTextOther"] == "mismatch", r)
    ok("sheet check: entry templates with and without {portal_code}; query templates read back",
       r["carries"] == [True, False, True] and r["queryCode"] == "CS502-IA1", r)


def test_recorder_core(page):
    scripts = (SHARED / "locators.js", SHARED / "profile.js", SHARED / "recorder-core.js")
    load(page, "<p>x</p>", *scripts)
    r = page.evaluate("""() => {
      const R = MarksRecorderCore;
      return {
        stable: ['btn-save-next', 'marks-table', 'session-user', 'marks_{enrollment}', 'username', 'ctl00_Main_txtMarks', 'col2', 'exam-2024'].filter(R.looksRandom),
        random: ['btn-preview-k3j9', 'f_8c1e9a2b', 'ember12345', ':r1:', 'tbl-7f3a9c2e', '3f2504e0-4f89-11d3-9a0c-0305e82c3301', 'in-x8k2q9'].filter(t => !R.looksRandom(t)),
        tpl: R.templatize('marks_00113302722 in CS501-IA1', {enrollment: '00113302722', portalCode: 'CS501-IA1'}),
        path: R.pathTemplate('http://localhost:9000/entry/CS501-IA1/save?page=2', 'CS501-IA1'),
        pathQuery: R.pathTemplate('https://exam.edu/marks/entry.aspx?page=2&sheet=CS501-IA1', 'CS501-IA1'),
        pathEncoded: R.pathTemplate('https://exam.edu/sheet/EE%20201/view', 'EE 201'),
        pathNone: R.pathTemplate('https://exam.edu/marks/entry.aspx', 'CS501-IA1'),
        guessProfile: R.guessPortalCode('http://localhost:9000/entry/CS501-IA1?page=2', MarksProfile.normalizeProfile(null)),
        guessGeneric: R.guessPortalCode('https://exam.edu/portal/sheets/EE201-IA2/marks', null),
        guessQuery: R.guessPortalCode('https://exam.edu/marks.php?sheet=ME301-IA1&page=1', null),
      };
    }""")
    ok("recorder: stable ids are not flagged random", r["stable"] == [], r["stable"])
    ok("recorder: generated ids are flagged random (letter-digit soup, hex runs, long digits, uuid, useId)",
       r["random"] == [], r["random"])
    ok("recorder: enrollment and portal code templated out of values",
       r["tpl"] == "marks_{enrollment} in {portal_code}", r["tpl"])
    ok("recorder: URL path templated", r["path"] == "/entry/{portal_code}", r["path"])
    ok("recorder: a sheet code carried in the query string is kept as ?name={portal_code} (EXT-04)",
       r["pathQuery"] == "/marks/entry.aspx?sheet={portal_code}" and r["pathEncoded"] == "/sheet/{portal_code}"
       and r["pathNone"] == "/marks/entry.aspx", (r["pathQuery"], r["pathEncoded"], r["pathNone"]))
    ok("recorder: portal code guessed from profile, path and query",
       (r["guessProfile"], r["guessGeneric"], r["guessQuery"]) == ("CS501-IA1", "EE201-IA2", "ME301-IA1"), r)

    capture = """([key, selector]) => {
      const el = document.querySelector(selector);
      const c = MarksRecorderCore.captureStep(key, el, {portalCode: 'CS501-IA1'});
      const L = MarksLocators;
      const names = (k) => (c.elements[k] || []).map(x => x.candidate);
      // Do the per-student candidates land on another student's box?
      const other = '00313302722';
      const otherBox = Array.from(document.querySelectorAll('tr')).find(tr => tr.textContent.includes(other));
      const general = (c.elements.marks_input || []).every(x => {
        const h = L.resolve([x.candidate], {vars: {enrollment: other}});
        return h.element && otherBox.contains(h.element);
      });
      return {enrollment: c.enrollment, marks: names('marks_input'), row: names('entry_row'),
              table: names('entry_table'), own: names(key), general};
    }"""
    load(page, page_shell(entry_body(STUDENTS[:5], page=(1, 3), has_next=True)), *scripts)
    s = page.evaluate(capture, ["marks_input", "input[name='marks_00213302722']"])
    ok("recorder: enrollment detected from the row", s["enrollment"] == "00213302722", s["enrollment"])
    ok("recorder: stable id ranked first, then name", s["marks"][:2] == ["#marks_{enrollment}", "input[name='marks_{enrollment}']"], s["marks"])
    ok("recorder: data-* row scope and anchored XPath offered as fallbacks",
       "tr[data-enrollment='{enrollment}'] input[type='text']" in s["marks"]
       and "xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']" in s["marks"], s["marks"])
    ok("recorder: every marks candidate generalises to another student", s["general"])
    ok("recorder: row and table learned from the same click",
       s["row"][:2] == ["tr[data-enrollment='{enrollment}']", "xpath=//tr[td[normalize-space()='{enrollment}']]"]
       and s["table"][0] == "#marks-table", (s["row"], s["table"]))
    n = page.evaluate(capture, ["next_page", "#btn-save-next"])
    ok("recorder: button gets #id then text=", n["own"][:2] == ["#btn-save-next", "text=Save & Next"], n["own"])
    m = page.evaluate(capture, ["session_marker", "#session-user"])
    ok("recorder: session marker gets #id and a text-anchored XPath",
       m["own"][0] == "#session-user"
       and "xpath=//*[text()[contains(normalize-space(.), 'Logged in as')]]/b" in m["own"], m["own"])

    load(page, page_shell(entry_body(STUDENTS[:5], dynamic=True, page=(1, 3), has_next=True)), *scripts)
    d = page.evaluate(capture, ["marks_input", "tr:nth-child(3) input"])
    ok("recorder (dynamic ids): random id/name rejected, anchored XPath first",
       d["marks"] and d["marks"][0] == "xpath=//tr[td[normalize-space()='{enrollment}']]//input[@type='text']"
       and not any(c.startswith("#") or "f_" in c for c in d["marks"]), d["marks"])
    ok("recorder (dynamic ids): candidates still generalise", d["general"] and d["enrollment"] == "00213302722")
    ok("recorder (dynamic ids): table falls back to its stable class", d["table"][0] == "table.grid", d["table"])
    dn = page.evaluate(capture, ["next_page", "input[value='Save & Next']"])
    ok("recorder (dynamic ids): button falls back to text=", dn["own"][0] == "text=Save & Next"
       and not any("k" in c and c.startswith("#") for c in dn["own"]), dn["own"])

    # A generated id that looks like a word: only a second load of the page exposes it.
    load(page, page_shell('<form><input type="submit" id="btn-preview-qhxv" value="Save &amp; Preview">'
                          '<input type="text" id="remarks" name="f_kqzmxbtwpl"></form>'), *scripts)
    second = page.evaluate("""() => {
      const R = MarksRecorderCore;
      const copy = new DOMParser().parseFromString(
        '<form><input type="submit" id="btn-preview-wj2m"><input type="text" id="remarks" name="f_pzrtqmvbxk"></form>', 'text/html');
      const tokens = R.pageTokens(copy);
      const cands = (sel, key, extra) => R.captureStep(key, document.querySelector(sel), Object.assign({portalCode: ''}, extra))
        .elements[key].map(c => c.candidate);
      return {
        naive: cands('#btn-preview-qhxv', 'preview_submit', {}),
        checked: cands('#btn-preview-qhxv', 'preview_submit', {secondLoad: tokens}),
        field: cands('#remarks', 'username_input', {secondLoad: tokens}),
      };
    }""")
    ok("recorder: word-like generated id passes the name heuristics alone",
       second["naive"][0] == "#btn-preview-qhxv", second["naive"])
    ok("recorder: second-load check rejects ids/names that change between loads",
       second["checked"][0] == "text=Save & Preview" and not any("qhxv" in c for c in second["checked"])
       and second["field"][0] == "#remarks" and not any("f_" in c for c in second["field"]), second)

    load(page, page_shell(login_body(dynamic=True), user=None)
         + '<button class="btn primary">Save &amp; Next</button>', *scripts)
    lg = page.evaluate(capture, ["username_input", "input[type='text']"])
    ok("recorder: label= fallback when id and name are generated", lg["own"][0] == "label=User ID", lg["own"])
    bt = page.evaluate(capture, ["next_page", "button.primary"])
    ok("recorder: id-less button gets text= then its class", bt["own"][:2] == ["text=Save & Next", "button.btn.primary"], bt["own"])

    spec = page.evaluate("""() => MarksRecorderCore.buildProfile(
        {origin: 'https://exam.edu', entryPath: '/marks/{portal_code}',
         elements: {marks_input: [{candidate: 'xpath=//x'}, {candidate: '#marks_{enrollment}'}], next_page: ['text=Next']}},
        MarksProfile.BUILTIN_SPEC, {name: 'Recorded'})""")
    ok("recorder: profile keeps recorded candidates first, previous ones after (deduped)",
       spec["elements"]["marks_input"][:2] == ["xpath=//x", "#marks_{enrollment}"]
       and spec["elements"]["marks_input"].count("#marks_{enrollment}") == 1
       and spec["elements"]["next_page"][0] == "text=Next", spec["elements"]["marks_input"])
    ok("recorder: profile carries schema, name, origin and entry path",
       spec["schema"] == 2 and spec["name"] == "Recorded" and spec["origin"] == "https://exam.edu"
       and spec["paths"]["entry"] == "/marks/{portal_code}" and spec["paths"]["login"] == "/login")
    built = page.evaluate("""() => {
      const R = MarksRecorderCore, B = MarksProfile.BUILTIN_SPEC;
      const els = {marks_input: ['#m_{enrollment}']};
      const attempt = (rec) => { try { return {entry: R.buildProfile(rec, B, {name: 'x'}).paths.entry}; }
                                 catch (e) { return {error: e.message}; } };
      return {
        query: attempt({origin: 'https://exam.edu', entryPath: '/marks/entry.aspx?sheet={portal_code}', elements: els}),
        foreign: attempt({origin: 'https://exam.edu', entryPath: '/marks/entry.aspx', elements: els}),
        same: attempt({origin: 'http://localhost:9000', entryPath: '/courses', elements: els}),
      };
    }""")
    ok("recorder: a query-string sheet code becomes paths.entry", built["query"] == {"entry": "/marks/entry.aspx?sheet={portal_code}"}, built)
    ok("recorder: a profile for another portal that cannot tell sheets apart is refused, with a reason (EXT-04)",
       "does not show the sheet code" in built["foreign"].get("error", ""), built["foreign"])
    ok("recorder: re-teaching the same portal keeps its entry path", built["same"] == {"entry": "/entry/{portal_code}"}, built)


CHROME_STUB = """
window.chrome = {runtime: {onMessage: {addListener(fn) { window.__mev = fn; }}, sendMessage() { return Promise.resolve(); }}};
window.mev = (msg) => new Promise((resolve) => { if (!window.__mev(msg, {}, resolve)) {} });
"""


def test_content_script(page, builtin):
    def setup(html):
        page.set_content(html)
        page.add_script_tag(content=CHROME_STUB)
        page.add_script_tag(path=str(SHARED / "locators.js"))
        page.add_script_tag(path=str(EXT / "content" / "content.js"))

    profile = {"elements": builtin["elements"], "flow": builtin["flow"], "paths": builtin["paths"]}
    setup(page_shell(entry_body(STUDENTS[:3], page=(2, 3), has_next=True)))
    page.evaluate("""() => document.querySelector('form').addEventListener('submit', (e) => {
        window.__submitted = (window.__submitted || []).concat(e.submitter ? e.submitter.id : '?'); e.preventDefault(); })""")
    info = page.evaluate("(p) => mev({type: 'INSPECT_PAGE', profile: p, waitMs: 0})", profile)
    ok("content: entry page classified with page indicator and next button",
       info["kind"] == "entry" and info["page"] == {"page": 2, "of": 3} and info["hasNext"] and info["rowCount"] == 3, info)

    events = page.evaluate("""async (p) => {
      const input = document.getElementById('marks_00113302722'); const seen = [];
      ['focus', 'keydown', 'input', 'keyup', 'change', 'blur'].forEach(t => input.addEventListener(t, () => seen.push(t)));
      const res = await mev({type: 'FILL_ROW', profile: p, enrollment: '00113302722', value: '18', typingDelayMs: 0});
      return {res, seen, value: input.value};
    }""", profile)
    seq = events["seen"]
    ok("content: fill fires focus, per-key keydown/input/keyup, change, blur",
       seq[0] == "focus" and seq.count("keydown") == 2 and seq.count("keyup") == 2 and seq[-2:] == ["change", "blur"], seq)
    ok("content: fill verifies the read-back", events["res"]["ok"] and events["res"]["readBack"] == "18" and events["value"] == "18")

    slow = page.evaluate("""async (p) => { const t = performance.now();
      const r = await mev({type: 'FILL_ROW', profile: p, enrollment: '00213302722', value: '21', typingDelayMs: 60});
      return {ok: r.ok, ms: performance.now() - t}; }""", profile)
    ok("content: typing delay types like a person", slow["ok"] and slow["ms"] >= 110, slow)

    blocked = page.evaluate("""async (p) => {
      const input = document.getElementById('marks_00313302722');
      input.addEventListener('keydown', (e) => { if (!/[0-9]/.test(e.key)) e.preventDefault(); });
      return mev({type: 'FILL_ROW', profile: p, enrollment: '00313302722', value: 'AB'}); }""", profile)
    ok("content: a page that rejects keystrokes is reported, not assumed filled",
       not blocked["ok"] and "Portal shows" in blocked["message"], blocked)
    missing = page.evaluate("(p) => mev({type: 'FILL_ROW', profile: p, enrollment: '77713302722', value: '5'})", profile)
    ok("content: missing student reported", not missing["ok"] and "No input on the portal" in missing["message"])

    guarded = dict(profile, elements=dict(profile["elements"], next_page=["#btn-preview"]))
    refused = page.evaluate("(p) => mev({type: 'CLICK_NEXT', profile: p})", guarded)
    page.wait_for_timeout(150)
    ok("content: NEVER presses Save & Preview even if the profile points next_page at it",
       refused.get("refused") is True and not page.evaluate("window.__submitted || null"), refused)
    final = dict(profile, elements=dict(profile["elements"], next_page=["text=Final Submit"]))
    page.evaluate("""() => { const b = document.createElement('button'); b.id = 'fs'; b.textContent = 'Final Submit';
        document.querySelector('form').appendChild(b); }""")
    refused = page.evaluate("(p) => mev({type: 'CLICK_NEXT', profile: p})", final)
    page.wait_for_timeout(150)
    ok("content: NEVER presses Final Submit", refused.get("refused") is True and not page.evaluate("window.__submitted || null"))
    clicked = page.evaluate("(p) => mev({type: 'CLICK_NEXT', profile: p})", profile)
    page.wait_for_timeout(150)
    ok("content: Save & Next is pressed (reply first, then click)",
       clicked["ok"] and page.evaluate("window.__submitted") == ["btn-save-next"])

    # EXT-03: the guard looks at what the button is and does, not only at the profile's submit locators.
    def guard_case(page_no, of, button_html, next_page):
        setup(page_shell(entry_body(STUDENTS[:2], page=(page_no, of))))
        page.evaluate("""(html) => { window.__submitted = []; const f = document.querySelector('form');
            f.insertAdjacentHTML('beforeend', html);
            f.addEventListener('submit', (e) => {
              window.__submitted = (window.__submitted || []).concat(e.submitter ? e.submitter.id : '?'); e.preventDefault(); }); }""",
                      button_html)
        prof = dict(profile, elements=dict(profile["elements"], next_page=next_page))
        info = page.evaluate("(p) => mev({type: 'INSPECT_PAGE', profile: p, waitMs: 0, portalCode: 'CS501-IA1'})", prof)
        reply = page.evaluate("(p) => mev({type: 'CLICK_NEXT', profile: p, portalCode: 'CS501-IA1'})", prof)
        page.wait_for_timeout(150)
        return info, reply, page.evaluate("window.__submitted || []")

    pinned = ["#btnNext", "text=Save & Next"]
    info, reply, sent = guard_case(3, 3, f'<input type="submit" id="btnNext" value="Submit" formaction="/entry/{CODE}/submit">', pinned)
    ok("guard: a wizard 'next' button that reads Submit on the last page is never pressed (EXT-03)",
       not info["hasNext"] and "submit" in info["nextRefused"] and reply.get("refused") and sent == [], (info, reply, sent))
    info, reply, sent = guard_case(2, 3, f'<input type="submit" id="btnNext" value="Submit" formaction="/entry/{CODE}/save?page=2">', ["#btnNext"])
    ok("guard: a next_page that reads like a commit (Submit) is refused even without a text pin",
       not info["hasNext"] and reply.get("refused") and sent == [], (info["nextRefused"], reply))
    info, reply, sent = guard_case(2, 3, '<button id="alias">Continue</button>', ["#alias"])
    ok("guard: a button that sends the same request as Save & Preview is refused",
       not info["hasNext"] and "same request" in info["nextRefused"] and reply.get("refused") and sent == [], info["nextRefused"])
    info, reply, sent = guard_case(3, 3, f'<input type="submit" id="btnNext" value="Save &amp; Next" formaction="/entry/{CODE}/save?page=3">', pinned)
    ok("guard: nothing is pressed on the last page by the page indicator",
       not info["hasNext"] and "last page" in info["nextRefused"] and reply.get("refused") and sent == [], info["nextRefused"])
    info, reply, sent = guard_case(2, 3, f'<input type="submit" id="btnNext" value="Save &amp; Next" formaction="/entry/{CODE}/save?page=2">', pinned)
    ok("guard: a genuine Save & Next on page 2 of 3 is still pressed",
       info["hasNext"] and info["nextRefused"] == "" and reply.get("ok") and sent == ["btnNext"], (info["nextRefused"], reply, sent))

    setup(page_shell(entry_body(STUDENTS[:3], page=(1, 3), has_next=True)))
    facts = page.evaluate("""async (p) => {
      const info = await mev({type: 'INSPECT_PAGE', profile: p, waitMs: 0});
      await mev({type: 'FILL_ROW', profile: p, enrollment: '00113302722', value: '9'});
      const scan = await mev({type: 'SCAN_ROWS', profile: p, rows: [{enrollment: '00113302722'}, {enrollment: '00213302722'}]});
      return {sheet: info.sheetText, nav: info.navigationType, typed: scan.rows.map(r => r.typedHere)};
    }""", dict(profile, elements=dict(profile["elements"], sheet_code=["h2.page-title"])))
    ok("content: INSPECT reports the optional sheet_code text and how the page was reached",
       CODE in facts["sheet"] and facts["nav"] == "navigate", facts)
    ok("content: SCAN_ROWS tells values the extension typed into this page from saved ones",
       facts["typed"] == [True, False], facts["typed"])

    setup(page_shell(login_body(), user=None))
    ok("content: sign-in page classified as login",
       page.evaluate("(p) => mev({type: 'INSPECT_PAGE', profile: p, waitMs: 0})", profile)["kind"] == "login")
    setup(page_shell(entry_body(STUDENTS[:2]), user=None))
    ok("content: entry table without the session marker means the session expired",
       page.evaluate("(p) => mev({type: 'INSPECT_PAGE', profile: p, waitMs: 0})", profile)["kind"] == "login")

    setup(page_shell("<table class='grid'><tr><th>Sheet</th></tr><tr><td><a href='/entry/CS501-IA1'>CS501-IA1</a></td></tr></table>"))
    listing = page.evaluate("(p) => mev({type: 'INSPECT_PAGE', profile: p, waitMs: 0})", profile)
    ok("content: a read-only table matching a loose entry_table fallback is not a mark sheet",
       listing["kind"] == "other" and listing["signedIn"], listing["kind"])

    setup(page_shell("<div id='app'>Loading…</div>"))
    late = page.evaluate("""async ([p, html]) => {
      setTimeout(() => { document.getElementById('app').innerHTML = html; }, 300);
      const t = performance.now(); const r = await mev({type: 'INSPECT_PAGE', profile: p, waitMs: 3000});
      return {kind: r.kind, ms: performance.now() - t}; }""", [profile, entry_body(STUDENTS[:2])])
    ok("content: waits for a late-rendered entry table (MutationObserver), not the full timeout",
       late["kind"] == "entry" and 250 <= late["ms"] < 2000, late)

    setup(page_shell(entry_body(STUDENTS[:4], dynamic=True, page=(1, 3), has_next=True)))
    scan = page.evaluate("""(p) => mev({type: 'SCAN_ROWS', profile: p, portalCode: 'CS501-IA1',
        rows: [{enrollment: '00113302722'}, {enrollment: '00413302722'}, {enrollment: '09913302722'}]})""", profile)
    found = [r["found"] for r in scan["rows"]]
    heal = next((h for h in scan["heals"] if h["element"] == "marks_input"), None)
    ok("content: scan under dynamic ids finds rows through the fallback", found == [True, True, False], found)
    ok("content: heals aggregated per element with a count", heal and heal["index"] == 3 and heal["count"] == 2, scan["heals"])


# ---------------------------------------------------------------------------
# Background modules (outbox, settings, run store) with a stubbed chrome.storage
# ---------------------------------------------------------------------------
CHROME_STORAGE_STUB = """() => {
  const area = () => {
    const data = {};
    return {
      data,
      get: async (keys) => {
        const list = keys == null ? Object.keys(data) : Array.isArray(keys) ? keys : typeof keys === 'string' ? [keys] : Object.keys(keys);
        const out = {};
        list.forEach((k) => { if (k in data) out[k] = structuredClone(data[k]); });
        return out;
      },
      set: async (items) => { Object.entries(items).forEach(([k, v]) => { data[k] = structuredClone(v); }); },
      remove: async (keys) => { (Array.isArray(keys) ? keys : [keys]).forEach((k) => delete data[k]); },
      setAccessLevel: async () => {},
    };
  };
  globalThis.chrome = { storage: { local: area(), session: area() }, runtime: { id: 'test' } };
}"""


def test_background_modules(browser):
    """The worker's ES modules in a plain page: served from a routed origin, the
    backend answered by the route too (two "backends", /a and /b), no ports opened."""
    page = browser.new_page()
    hits, replies = [], {}

    def handle(route, request):
        url = urlparse(request.url)
        if url.path.startswith(("/a/", "/b/")):
            body = request.post_data
            backend, path = url.path[1], url.path[2:]
            hits.append((backend, path, request.all_headers().get("authorization"), json.loads(body) if body else None))
            status, payload = replies.get((backend, path), (200, {"id": 1, "status": "RUNNING"}))
            return route.fulfill(status=status, content_type="application/json", body=json.dumps(payload))
        file = EXT / url.path.lstrip("/")
        if url.path != "/" and file.is_file():
            return route.fulfill(status=200, content_type="text/javascript", body=file.read_text(encoding="utf-8"))
        return route.fulfill(status=200, content_type="text/html", body="<!doctype html><title>modules</title>")

    page.route("http://localhost:8409/**", handle)
    page.goto("http://localhost:8409/")
    page.evaluate(CHROME_STORAGE_STUB)
    a, b = "http://localhost:8409/a", "http://localhost:8409/b"

    # EXT-13: the token belongs to the backend that issued it.
    r = page.evaluate("""async ([a, b]) => {
      const S = await import('/background/settings.js');
      const L = chrome.storage.local.data, out = {};
      await S.saveSettings({apiBase: a});
      await S.setAuth({token: 'tok-a', user: {name: 'A'}});
      out.signedIn = (await S.getAuth()).token;
      out.boundTo = L.tokenApiBase;
      await S.saveSettings({typingDelayMs: 5});
      out.keptOnOtherChange = (await S.getAuth()).token;
      await chrome.storage.local.set({apiBase: b});           // address changed behind its back
      out.otherBase = (await S.getAuth()).token;
      await chrome.storage.local.set({apiBase: a});
      await S.saveSettings({apiBase: b + '/'});
      out.afterSwitch = (await S.getAuth()).token;
      out.tokenStored = 'token' in L;
      await S.saveSettings({apiBase: a});
      await S.setAuth({token: 'tok-a', user: {name: 'A'}});
      return out;
    }""", [a, b])
    ok("settings: the token is stored with the backend that issued it (EXT-13)",
       r["signedIn"] == "tok-a" and r["boundTo"] == a and r["keptOnOtherChange"] == "tok-a", r)
    ok("settings: another backend address never gets the token; switching signs out",
       r["otherBase"] is None and r["afterSwitch"] is None and not r["tokenStored"], r)

    # EXT-11: a caller's client_event_id is kept and queued once.
    replies[("a", "/api/extension/runs/5/events")] = (503, {"message": "down"})
    r = page.evaluate("""async () => {
      const O = await import('/background/outbox.js');
      globalThis.__closed = [];
      O.setRunClosedHandler(async (runId, info) => { __closed.push([runId, info.status]); });
      const first = await O.enqueueEvent(5, {action: 'row.fill', batch_row_id: 1, client_event_id: 'row-1-outcome'});
      const again = await O.enqueueEvent(5, {action: 'row.fill', batch_row_id: 1, client_event_id: 'row-1-outcome'});
      const fresh = await O.enqueueEvent(5, {action: 'portal.page'});
      const ids = chrome.storage.local.data.outbox.map((op) => op.id);
      return {first: first.client_event_id, again: again.client_event_id, fresh: fresh.client_event_id, ids,
              stats: await O.stats()};
    }""")
    ok("outbox: a caller-supplied client_event_id is kept, not replaced (EXT-11)",
       r["first"] == "row-1-outcome" and r["again"] == "row-1-outcome" and len(r["fresh"]) == 36, r)
    ok("outbox: the same client_event_id is queued only once",
       r["ids"].count("row-1-outcome") == 1 and len(r["ids"]) == 2 and r["stats"]["pending"] == 2, r["ids"])

    # EXT-13: items wait for the backend they were queued for.
    r = page.evaluate("""async ([a, b]) => {
      const S = await import('/background/settings.js');
      const O = await import('/background/outbox.js');
      await S.saveSettings({apiBase: b});
      await S.setAuth({token: 'tok-b', user: {name: 'B'}});
      const onB = await O.flushNow();
      await S.saveSettings({apiBase: a});
      await S.setAuth({token: 'tok-a', user: {name: 'A'}});
      return {onB, backOnA: await O.stats()};
    }""", [a, b])
    ok("outbox: events queued for one backend are never posted to another (EXT-13)",
       r["onB"]["pending"] == 0 and r["onB"]["otherBackend"] == 2 and r["backOnA"]["pending"] == 2
       and not any(h[0] == "b" for h in hits), (r, [h[:2] for h in hits if h[0] == "b"]))
    ok("api: requests carry only the token of the backend they go to",
       all(h[2] == "Bearer tok-a" for h in hits if h[0] == "a"), {h[2] for h in hits})

    # EXT-05: a 409 or a finished status means the run was closed elsewhere; nothing is lost silently.
    replies[("a", "/api/extension/runs/5/events")] = (409, {"detail": "Run #5 has already finished."})
    replies[("a", "/api/extension/runs/6/events")] = (200, {"id": 6, "status": "CANCELLED"})
    replies[("a", "/api/extension/runs/7/pause")] = (422, {"detail": "reason: String should have at most 500 characters"})
    r = page.evaluate("""async () => {
      const O = await import('/background/outbox.js');
      await O.enqueueEvent(6, {action: 'portal.page'});
      await O.enqueueControl(7, 'pause', {reason: 'x'.repeat(600)});
      let stats = await O.flushNow();
      for (let i = 0; i < 30 && stats.pending; i += 1) {   // a timer-started flush may be in flight
        await new Promise((r) => setTimeout(r, 100));
        stats = await O.flushNow();
      }
      return {closed: __closed, stats};
    }""")
    ok("outbox: a 409 tells the run controller the run was closed elsewhere (EXT-05)",
       [5, None] in r["closed"] and [6, "CANCELLED"] in r["closed"], r["closed"])
    ok("outbox: refused items are kept as rejected with their reason, not dropped silently (EXT-05/EXT-12)",
       r["stats"]["pending"] == 0 and r["stats"]["dropped"] == 3
       and sorted(x["status"] for x in r["stats"]["rejected"]) == [409, 409, 422]
       and "closed on the backend" in r["stats"]["rejected"][0]["reason"], r["stats"])

    # EXT-10 / EXT-01: the run survives a restart (restored as paused) and phase changes are compare-and-set.
    r = page.evaluate("""async (a) => {
      const R1 = await import('/background/run-store.js?worker=1');
      const run = R1.createRun({
        payload: {run_id: 42, batch_id: 1, course_code: 'CS501', exam_type: 'IA1',
                  rows: [{batch_row_id: 1, enrollment_no: 'E1', student_name: 'S1', value: '5'},
                         {batch_row_id: 2, enrollment_no: 'E2', student_name: 'S2', value: '6'}]},
        tab: {id: 9}, portalCode: 'CS501-IA1', profile: {id: 1, name: 'p', version: 1}, apiBase: a});
      run.rows[0].status = 'typed'; run.rows[0].doc = 'doc-1'; run.rows[0].pendingEvent = {action: 'row.fill'};
      run.rows[1].status = 'saved'; run.docId = 'doc-1'; run.trustedDoc = 'doc-1';
      run.navigation = {fromDoc: 'doc-1', purpose: 'next', at: Date.now()};
      await R1.replaceRun(run);
      const paused = (await R1.transition(42, ['filling', 'navigating'], (r) => { r.phase = 'paused'; })).phase;
      const stale = await R1.transition(42, ['filling'], (r) => { r.phase = 'navigating'; });
      const other = await R1.transition(43, ['paused'], (r) => { r.phase = 'filling'; });
      await R1.transition(42, ['paused'], (r) => { r.phase = 'filling'; });
      const sameSession = (await (await import('/background/run-store.js?worker=2')).loadRun()).phase;
      delete chrome.storage.session.data.runSession;          // browser restarted
      const restored = await (await import('/background/run-store.js?worker=3')).loadRun();
      return {paused, stale, other, sameSession, restored,
              stored: chrome.storage.local.data.run.phase, marker: chrome.storage.session.data.runSession};
    }""", a)
    restored = r["restored"]
    ok("run store: phase changes are compare-and-set; a stale writer cannot undo a pause (EXT-01)",
       r["paused"] == "paused" and r["stale"] is None and r["other"] is None, r)
    ok("run store: a worker restart in the same browser session keeps the run as it was",
       r["sameSession"] == "filling", r["sameSession"])
    ok("run store: after a browser restart the run is restored, paused, and must be reported (EXT-10)",
       restored["phase"] == "paused" and restored["pause"]["kind"] == "restart" and restored["pause"]["notifyBackend"]
       and r["stored"] == "paused" and r["marker"] == {"runId": 42}, restored["pause"])
    ok("run store: what a restart invalidates is cleared: typed rows, tab, page, navigation",
       [row["status"] for row in restored["rows"]] == ["pending", "saved"] and restored["rows"][0]["pendingEvent"] is None
       and restored["tabId"] is None and restored["navigation"] is None and restored["trustedDoc"] is None
       and restored["rewalkNeeded"], restored["rows"])
    page.close()


# ---------------------------------------------------------------------------
# 4-5. The real extension in Chromium
# ---------------------------------------------------------------------------
def launch(p, profile_dir):
    # localhost:9000 (the portal the content script is declared for) is served
    # by the in-test portal; the real mock portal, if running, is not touched.
    args = [f"--disable-extensions-except={EXT}", f"--load-extension={EXT}", "--no-sandbox",
            f"--host-resolver-rules=MAP localhost:9000 127.0.0.1:{PORTAL_PORT}"]
    kwargs = {"headless": not HEADED, "args": args}
    if not HEADED:
        kwargs["channel"] = "chromium"   # new headless mode, which loads extensions
    return p.chromium.launch_persistent_context(str(profile_dir), **kwargs)


def watch_errors(page, bucket):
    page.on("console", lambda m: bucket.append(f"{m.type}: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: bucket.append(f"pageerror: {e}"))


def sw_call(driver, kind, payload=None):
    return driver.evaluate(
        "([t, p]) => new Promise((r) => chrome.runtime.sendMessage({type: t, payload: p || {}}, r))",
        [kind, payload])


def wait_for(fn, timeout=30.0, step=0.25):
    end = time.time() + timeout
    value = fn()
    while not value and time.time() < end:
        time.sleep(step)
        value = fn()
    return value


def test_extension(p, builtin):
    profile_dir = SCRATCH / f"mev-units-{os.getpid()}"
    shutil.rmtree(profile_dir, ignore_errors=True)
    ctx = launch(p, profile_dir)
    backend = FakeBackend(BACKEND_PORT, builtin)
    portal = FakePortal(PORTAL_PORT)
    try:
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker", timeout=15000)
        ok("smoke: MV3 service worker registered", sw is not None)
        ext_id = sw.url.split("/")[2]
        ok("smoke: module graph loaded in the worker (shared/profile.js, recorder-core.js)",
           sw.evaluate("typeof globalThis.MarksProfile === 'object' && typeof globalThis.MarksRecorderCore === 'object'"))

        for name, path, heading in [("popup", "popup/popup.html", "Marks Entry Assistant"),
                                    ("side panel", "sidepanel/sidepanel.html", "Marks Entry Assistant"),
                                    ("options", "options/options.html", "Marks Entry Assistant · Options")]:
            errors = []
            page = ctx.new_page()
            watch_errors(page, errors)
            page.goto(f"chrome-extension://{ext_id}/{path}")
            page.wait_for_timeout(1200)
            text = page.locator("h1").inner_text().strip()
            ok(f"smoke: {name} renders without console errors", text == heading and not errors, (text, errors))
            if name == "popup":
                ok("smoke: popup keeps the e2e ids and adds the side panel launcher",
                   all(page.locator(s).count() == 1 for s in
                       ["#use-demo", "#sign-in", "#view-main", "#tab-status", "#batch", "#fill", "#log",
                        "#post-fill", "#read-ref", "#finish", "#reference", "#open-panel"]))
            if name == "options":
                shortcut = page.locator("#shortcut").inner_text()
                ok("smoke: options page lists the keyboard command", "Fill the current portal page" in shortcut, shortcut)
                driver = page
            else:
                page.close()

        # ------------------------------------------------- engine, simulated
        backend.start()
        portal.start()
        res = sw_call(driver, "SAVE_SETTINGS", {"apiBase": f"http://127.0.0.1:{BACKEND_PORT}", "typingDelayMs": 0})
        ok("engine: settings saved through the worker", res["success"], res)
        bad = sw_call(driver, "SAVE_SETTINGS", {"typingDelayMs": 5000})
        ok("engine: invalid settings rejected", not bad["success"] and "between 0" in bad["error"])
        res = sw_call(driver, "SIGN_IN", {"email": "f@x.edu", "password": "pw"})
        status = sw_call(driver, "STATUS")["data"]
        ok("engine: sign in, ping caches the server profile",
           res["success"] and status["profile"]["version"] == 3 and status["profile"]["source"] == "builtin", status)

        tab = ctx.new_page()
        tab.goto("http://localhost:9000/login")
        tab.fill("#username", "examcell")
        tab.fill("#password", "portal123")
        tab.click("#btn-login")
        tab.goto(f"http://localhost:9000/entry/{CODE}?page=2")
        insp = sw_call(driver, "INSPECT_TAB")["data"]
        ok("engine: INSPECT_TAB sees the sheet", insp.get("ready") and insp.get("portalCode") == CODE, insp)

        def run_state():
            return sw_call(driver, "RUN_STATE")["data"]["run"]

        def until_phase(*phases, timeout=60):
            return wait_for(lambda: (run_state() or {}).get("phase") in phases, timeout)

        started = sw_call(driver, "FILL_TAB", {"batchId": 1})
        ok("engine: run starts", started["success"] and started["data"]["total"] == 31, started)
        until_phase("filled")
        run = run_state()
        rid = run["runId"]
        ok("engine: started on page 2, went back to page 1, then walked all 3 pages",
           run["phase"] == "filled" and run["page"] == {"page": 3, "of": 3}, run)
        ok("engine: Save & Next saved the first two pages as drafts",
           portal.stats["saves"] == 2 and len(portal.drafts) == 24, (portal.stats, len(portal.drafts)))
        ok("engine: never pressed Save & Preview or Final Submit",
           portal.stats["previews"] == 0 and portal.stats["submits"] == 0)
        on_page = tab.evaluate("() => Array.from(document.querySelectorAll('#marks-table input')).filter(i => i.value).length")
        ok("engine: last page typed and left for the person to review", on_page == 6, on_page)
        ok("engine: student missing from every page reported as failed",
           run["counts"]["failed"] == 1 and run["counts"]["typed"] + run["counts"]["saved"] == 30, run["counts"])
        sw_call(driver, "OUTBOX_FLUSH")
        wait_for(lambda: len(backend.events.get(rid, [])) >= 35, 15)
        evs = backend.events.get(rid, [])
        terminal = [e for e in evs if e["action"] in ("row.fill", "row.already_done", "row.fail")]
        ok("engine: exactly one terminal event per student, delivered in batches",
           len(terminal) == 31 and len({e["batch_row_id"] for e in terminal}) == 31, len(terminal))
        ok("engine: portal.page events carry {page, of}",
           [e["meta"] for e in evs if e["action"] == "portal.page"][-3:] ==
           [{"page": 1, "of": 3}, {"page": 2, "of": 3}, {"page": 3, "of": 3}])
        fill = next(e for e in terminal if e["action"] == "row.fill")
        ok("engine: events carry client_event_id, duration_ms and attempt",
           len(fill["client_event_id"]) == 36 and isinstance(fill["duration_ms"], int) and fill["attempt"] == 1, fill)
        ok("engine: badge shows the outcome", sw.evaluate("chrome.action.getBadgeText({})") == "!")
        fin = sw_call(driver, "FINISH_RUN", {"runId": rid, "status": "COMPLETED", "portalReference": "REF-1"})
        ok("engine: run recorded as complete", fin["success"] and backend.finished[rid]["portal_reference"] == "REF-1", fin)

        # Transient portal errors: a failed save (POST) and a failed sheet load (GET).
        portal.reset(page_size=12)
        portal.logged_in = True
        tab.goto(f"http://localhost:9000/entry/{CODE}")
        portal.failures = ["save", "entry"]
        started = sw_call(driver, "FILL_TAB", {"batchId": 1})
        rid = started["data"]["runId"]
        until_phase("filled", timeout=60)
        run = run_state()
        sw_call(driver, "OUTBOX_FLUSH")
        wait_for(lambda: sw_call(driver, "OUTBOX_STATS")["data"]["pending"] == 0, 30)
        evs = backend.events.get(rid, [])
        terminal = [e for e in evs if e["action"] in ("row.fill", "row.already_done", "row.fail")]
        ok("resilience: 503 on save and on the sheet are retried; the sheet still completes",
           run["phase"] == "filled" and portal.stats["errors_injected"] == 2 and len(portal.drafts) == 24
           and portal.stats["previews"] == 0, (run["phase"], portal.stats, len(portal.drafts)))
        ok("resilience: portal.transient_error reported, still one terminal event per student",
           sum(e["action"] == "portal.transient_error" for e in evs) == 2
           and len(terminal) == 31 and len({e["batch_row_id"] for e in terminal}) == 31, len(terminal))
        sw_call(driver, "CANCEL_RUN")

        # Dynamic ids + session expiry + backend outage, all at once.
        portal.reset(page_size=12, dynamic_ids=True, session_ttl_requests=4)
        tab.goto("http://localhost:9000/login")
        tab.get_by_label("User ID").fill("examcell")
        tab.get_by_label("Password").fill("portal123")
        tab.get_by_role("button", name="Sign In").click()
        tab.wait_for_url("**/courses")
        tab.goto(f"http://localhost:9000/entry/{CODE}")
        backend.offline = True
        started = sw_call(driver, "FILL_TAB", {"batchId": 1})
        ok("engine (chaos): run starts under dynamic ids", started["success"], started)
        until_phase("paused")
        run = run_state()
        rid = run["runId"]
        ok("engine (chaos): session expiry pauses the run with a reason",
           run["phase"] == "paused" and run["pause"]["kind"] == "session" and portal.stats["sessions_expired"] == 1, run["pause"])
        ok("engine (chaos): nothing delivered while the backend is down", not backend.events.get(rid))
        queued = sw_call(driver, "OUTBOX_STATS")["data"]
        ok("engine (chaos): events wait in the durable outbox", queued["pending"] > 10 and queued["lastError"], queued)

        portal.chaos["session_ttl_requests"] = 0
        tab.get_by_label("User ID").fill("examcell")
        tab.get_by_label("Password").fill("portal123")
        tab.get_by_role("button", name="Sign In").click()
        until_phase("filled", timeout=60)
        run = run_state()
        ok("engine (chaos): signing in again resumes automatically and finishes the sheet",
           run["phase"] == "filled" and run["counts"]["typed"] + run["counts"]["saved"] == 30, run["counts"])
        ok("engine (chaos): drafts of every earlier page saved, still no preview/submit",
           len(portal.drafts) == 24 and portal.stats["previews"] == 0 and portal.stats["submits"] == 0,
           (len(portal.drafts), portal.stats))
        ok("engine (chaos): heals counted under dynamic ids", run["counters"]["heals"] >= 3, run["counters"])

        backend.offline = False
        backend.lose_next_response = True
        sw_call(driver, "OUTBOX_FLUSH")
        wait_for(lambda: sw_call(driver, "OUTBOX_STATS")["data"]["pending"] == 0, 30)
        evs = backend.events.get(rid, [])
        terminal = [e for e in evs if e["action"] in ("row.fill", "row.already_done", "row.fail")]
        ok("engine (chaos): outbox replayed after the outage, each student exactly once",
           len(terminal) == 31 and len({e["batch_row_id"] for e in terminal}) == 31, len(terminal))
        ok("engine (chaos): a replay after a lost response is de-duplicated by client_event_id",
           backend.duplicates > 0 and len({e["client_event_id"] for e in evs}) == len(evs), backend.duplicates)
        ok("engine (chaos): signing in to the portal again is reported as portal.relogin (EXT-14)",
           sum(e["action"] == "portal.relogin" for e in evs) == 1, [e["action"] for e in evs if e["action"].startswith("portal.")])
        healed = [e for e in evs if e["action"] == "locator.healed"]
        ok("engine (chaos): locator.healed events carry {element, candidate, index}",
           healed and {"element", "candidate", "index"} <= set(healed[0]["meta"]), healed[:1])
        kinds = [(k, n) for (r, k, _b, n) in backend.controls if r == rid]
        ok("engine (chaos): pause then resume reached the backend, after the events before them",
           [k for k, _ in kinds] == ["pause", "resume"] and kinds[0][1] > 0, kinds)
        sw_call(driver, "CANCEL_RUN")
        ok("engine: cancel closes the run", backend.finished.get(rid, {}).get("status") == "CANCELLED")

        # Durability: a portal reload mid-page and a killed service worker mid-run.
        portal.reset(page_size=12)
        tab.goto("http://localhost:9000/login")
        tab.fill("#username", "examcell")
        tab.fill("#password", "portal123")
        tab.click("#btn-login")
        tab.wait_for_url("**/courses")
        tab.goto(f"http://localhost:9000/entry/{CODE}")
        sw_call(driver, "SAVE_SETTINGS", {"typingDelayMs": 40})
        started = sw_call(driver, "FILL_TAB", {"batchId": 1})
        rid = started["data"]["runId"]
        wait_for(lambda: ((run_state() or {}).get("page") or {}).get("page") == 2
                 and run_state()["counts"]["typed"] >= 4, 30, 0.05)
        tab.reload()   # typed-but-unsaved values on page 2 are lost
        sw.evaluate("globalThis.__mevMarker = 'before'")
        wait_for(lambda: ((run_state() or {}).get("page") or {}).get("page") == 2
                 and run_state()["counts"]["typed"] >= 3, 30, 0.05)
        cdp = ctx.browser.new_browser_cdp_session()
        worker = next(t for t in cdp.send("Target.getTargets")["targetInfos"]
                      if t["type"] == "service_worker" and ext_id in t["url"])
        phase_at_kill = run_state()["phase"]
        cdp.send("Target.closeTarget", {"targetId": worker["targetId"]})   # kill the worker mid-run
        until_phase("filled", timeout=90)
        restarted = ctx.service_workers[-1].evaluate("globalThis.__mevMarker || 'restarted'") == "restarted"
        ok("durability: the service worker really was stopped mid-run",
           restarted and phase_at_kill in ("filling", "navigating"), phase_at_kill)
        run = run_state()
        sw_call(driver, "OUTBOX_FLUSH")
        wait_for(lambda: sw_call(driver, "OUTBOX_STATS")["data"]["pending"] == 0, 30)
        terminal = [e for e in backend.events.get(rid, []) if e["action"] in ("row.fill", "row.already_done", "row.fail")]
        ok("durability: reload and worker restart mid-run still fill every student",
           run["phase"] == "filled" and run["counts"]["typed"] + run["counts"]["saved"] == 30
           and len(portal.drafts) == 24, (run["counts"], len(portal.drafts)))
        ok("durability: still exactly one terminal event per student",
           len(terminal) == 31 and len({e["batch_row_id"] for e in terminal}) == 31, len(terminal))
        ok("durability: the reload was noticed and the sheet re-walked from page 1",
           any("reloaded" in line["text"] for line in sw_call(driver, "RUN_STATE")["data"]["run"]["log"]))
        sw_call(driver, "SAVE_SETTINGS", {"typingDelayMs": 0})
        sw_call(driver, "CANCEL_RUN")

        hardening(ctx, driver, tab, backend, portal, ext_id, builtin, run_state, until_phase)
        portal.reset(page_size=12)
        portal.logged_in = True

        # Teach mode on the dynamic-id page: clicks are swallowed, nothing is saved.
        portal.chaos["dynamic_ids"] = True
        tab.goto(f"http://localhost:9000/entry/{CODE}")
        url_before = tab.url
        saves_before = portal.stats["saves"]
        tab_id = driver.evaluate("async () => (await chrome.tabs.query({url: 'http://localhost:9000/*'}))[0].id")
        res = sw_call(driver, "RECORDER_START", {"tabId": tab_id})
        ok("teach: recorder overlay starts in the portal tab",
           res["success"] and tab.locator("#mev-recorder").count() == 1, res)
        tab.locator("#content table.grid tr:nth-child(3) input").click()
        tab.get_by_role("button", name="Save & Next").click()
        tab.get_by_role("button", name="Save & Preview").click()
        tab.locator("#session-user").click()

        def recording():
            return sw_call(driver, "RECORDER_STATE")["data"]["recording"] or {}

        rec = wait_for(lambda: recording().get("status") == "done", 10) and recording()
        ok("teach: all four steps captured",
           rec and [s["state"] for s in rec["steps"]] == ["captured"] * 4, rec and rec["steps"])
        ok("teach: clicks were intercepted (no navigation, no save, no preview)",
           tab.url == url_before and portal.stats["saves"] == saves_before and portal.stats["previews"] == 0)
        ok("teach: overlay removed when done", tab.locator("#mev-recorder").count() == 0)
        built = sw_call(driver, "RECORDER_BUILD", {"name": "Recorded portal"})["data"]["spec"]
        ok("teach: profile JSON generated with anchored XPath for the marks box",
           built["elements"]["marks_input"][0].startswith("xpath=//tr[td[normalize-space()='{enrollment}']]")
           and built["paths"]["entry"] == "/entry/{portal_code}" and built["name"] == "Recorded portal",
           built["elements"]["marks_input"][:2])
        up = sw_call(driver, "UPLOAD_PROFILE", {"name": "Recorded portal", "notes": "unit test", "spec": built})
        ok("teach: profile uploaded as an inactive recorder profile",
           up["success"] and up["data"]["is_active"] is False and backend.uploaded[-1]["origin"] == "http://localhost:9000", up)
    finally:
        ctx.close()
        backend.stop()
        portal.stop()
        shutil.rmtree(profile_dir, ignore_errors=True)


TERMINAL = ("row.fill", "row.already_done", "row.fail")
SECOND_BACKEND_PORT = int(os.getenv("MEV_TEST_BACKEND2_PORT", "8403"))  # 0: any free port


def hardening(ctx, driver, tab, backend, portal, ext_id, builtin, run_state, until_phase):
    """One scenario per review finding (EXT-01..EXT-14) against the real extension."""
    tab_id = driver.evaluate("async () => (await chrome.tabs.query({url: 'http://localhost:9000/*'}))[0].id")

    def call(kind, payload=None):
        return sw_call(driver, kind, payload)

    def open_sheet(path=f"/entry/{CODE}", **chaos):
        portal.reset(page_size=12, **chaos)
        portal.logged_in = True
        tab.goto(f"http://localhost:9000{path}")

    def set_timings(**values):
        driver.evaluate("(t) => chrome.storage.local.set({debugTimings: t})", values)

    def log_text():
        return " | ".join(line["text"] for line in (run_state() or {}).get("log", []))

    def full_state():
        return call("RUN_STATE")["data"]["run"] or {}

    def delivered(rid):
        call("OUTBOX_FLUSH")
        wait_for(lambda: call("OUTBOX_STATS")["data"]["pending"] == 0, 30)
        return backend.events.get(rid, [])

    def once_each(evs):
        terminal = [e for e in evs if e["action"] in TERMINAL]
        return len(terminal) == 31 and len({e["batch_row_id"] for e in terminal}) == 31

    def close_run():
        run = run_state()
        if run and run["phase"] in ("filling", "navigating", "paused", "filled"):
            call("CANCEL_RUN")
        call("SAVE_SETTINGS", {"typingDelayMs": 0})

    def on_page(n, typed=1):
        def check():
            run = run_state() or {}
            return (run.get("page") or {}).get("page") == n and run.get("counts", {}).get("typed", 0) >= typed
        return check

    def full_log():
        return " | ".join(line["text"] for line in full_state().get("log", []))

    # ---- EXT-09: a portal page (content-script world) cannot read storage or drive the worker.
    probe = driver.evaluate("""async (tabId) => {
      const [result] = await chrome.scripting.executeScript({
        target: {tabId}, world: 'ISOLATED',
        func: async () => {
          const out = {};
          try { await chrome.storage.local.get(null); out.storage = 'readable'; }
          catch (e) { out.storage = String((e && e.message) || e); }
          const send = (type, payload) => new Promise((r) => chrome.runtime.sendMessage({type, payload}, r));
          out.save = await send('SAVE_SETTINGS', {apiBase: 'http://attacker.invalid'});
          out.status = await send('STATUS', {});
          out.capture = await send('RECORDER_CAPTURE', {step: 0});
          return out;
        },
      });
      return result.result;
    }""", tab_id)
    ok("security: a content script cannot read chrome.storage.local (token, run, outbox) (EXT-09)",
       probe["storage"] != "readable" and "not allowed" in probe["storage"], probe["storage"])
    ok("security: worker requests from a web page context are refused (EXT-09)",
       not probe["save"]["success"] and "extension's own pages" in probe["save"]["error"]
       and not probe["status"]["success"], (probe["save"], probe["status"]))
    ok("security: Teach mode reports are accepted only from the tab being recorded",
       not probe["capture"]["success"] and "not recording in this tab" in probe["capture"]["error"], probe["capture"])
    ok("security: the refused request changed nothing",
       call("GET_SETTINGS")["data"]["apiBase"] == f"http://127.0.0.1:{BACKEND_PORT}")

    # ---- EXT-04: a sheet the URL cannot name is never assumed to be the right one.
    plain_profile = backend.profile
    by_query = dict(builtin, paths=dict(builtin["paths"], entry="/sheet?id={portal_code}"))
    backend.profile = dict(plain_profile, version=4, spec=by_query)
    call("REFRESH_PROFILE")
    open_sheet()
    runs_before = backend.next_run
    res = call("FILL_TAB", {"batchId": 1})
    ok("sheet: a tab whose sheet cannot be verified does not start, and asks for confirmation (EXT-04)",
       not res["success"] and res.get("code") == "SHEET_UNVERIFIED" and backend.next_run == runs_before, res)
    call("SAVE_SETTINGS", {"typingDelayMs": 40})
    res = call("FILL_TAB", {"batchId": 1, "confirmSheet": True})
    ok("sheet: confirmed by the person, the run starts", res["success"], res)
    rid = res["data"]["runId"] if res["success"] else None
    reached = wait_for(on_page(2, 2), 40, 0.05)
    ok("sheet: pages reached by the run's own Save & Next are trusted", reached, run_state())
    tab.reload()   # a new document nobody verified
    until_phase("paused", 30)
    run = run_state()
    ok("sheet: after a reload the unverifiable page is not filled; the run pauses (kind sheet)",
       run["phase"] == "paused" and run["pause"]["kind"] == "sheet", run["pause"])
    res = call("RESUME_RUN")
    ok("sheet: Resume on an unverifiable page needs confirmation",
       not res["success"] and res.get("code") == "SHEET_UNVERIFIED", res)
    res = call("RESUME_RUN", {"confirmSheet": True})
    until_phase("filled", 60)
    run = run_state()
    evs = delivered(rid)
    ok("sheet: once confirmed it finishes (re-walk through the profile's ?id= address)",
       res["success"] and run["phase"] == "filled" and len(portal.drafts) == 24 and once_each(evs)
       and portal.stats["previews"] == 0 and portal.stats["submits"] == 0, (run["phase"], len(portal.drafts)))
    close_run()
    backend.profile = dict(plain_profile, version=5,
                           spec=dict(by_query, elements=dict(builtin["elements"], sheet_code=["h2.page-title"])))
    call("REFRESH_PROFILE")
    open_sheet()
    res = call("FILL_TAB", {"batchId": 1})
    ok("sheet: a profile sheet_code element verifies the sheet from the page itself",
       res["success"] and "confirmed by you" not in log_text(), res)
    close_run()
    backend.profile = plain_profile
    call("REFRESH_PROFILE")

    # ---- EXT-01 + EXT-08: Pause while the last row of a page is typed wins; nothing is saved or reported.
    backend.first_row_last = True     # student 1 is last in batch order but on page 1: typed last there
    open_sheet()
    call("SAVE_SETTINGS", {"typingDelayMs": 150})
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    started = wait_for(lambda: tab.evaluate(f"() => (document.getElementById('marks_{STUDENTS[0]}') || {{}}).value || ''"),
                       60, 0.02)
    paused = call("PAUSE_RUN")
    time.sleep(2.5)
    run = run_state()
    ok("pause: Pause during the last row of a page wins; Save & Next is not pressed (EXT-01)",
       started and paused["success"] and run["phase"] == "paused" and run["pause"]["kind"] == "user"
       and portal.stats["saves"] == 0, (run["phase"], run["pause"], portal.stats["saves"]))
    evs = delivered(rid)
    ok("pause: typed but unsaved rows are not reported as filled (EXT-08)",
       not [e for e in evs if e["action"] == "row.fill"], [e["action"] for e in evs])
    res = call("RESUME_RUN")
    until_phase("filled", 60)
    run = run_state()
    evs = delivered(rid)
    ok("pause: Resume saves the page and finishes, each student reported once",
       res["success"] and run["phase"] == "filled" and portal.stats["saves"] == 2 and len(portal.drafts) == 24
       and portal.drafts.get(STUDENTS[0]) == "1234" and once_each(evs), (run["phase"], portal.stats, len(portal.drafts)))
    backend.first_row_last = False
    close_run()

    # ---- EXT-02: a save that never reached the portal is not counted as saved.
    open_sheet()
    portal.failures = ["pass:save", "drop:save"]
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    dropped = wait_for(lambda: portal.stats["dropped"] >= 1, 40)
    time.sleep(2)   # the browser now shows its error page; nothing was saved
    tab.goto(f"http://localhost:9000/entry/{CODE}")   # the person opens the sheet again
    until_phase("filled", 60)
    run = run_state()
    evs = delivered(rid)
    ok("evidence: rows of a page whose save was lost are re-typed and saved (EXT-02)",
       dropped and run["phase"] == "filled" and len(portal.drafts) == 24 and portal.stats["saves"] == 3
       and once_each(evs), (run["phase"], len(portal.drafts), portal.stats))
    ok("evidence: the run says why it re-checked them", "Expected page 3" in full_log(), log_text()[-400:])
    close_run()

    # ---- EXT-06: a navigation that ends on the browser's error page times out and is retried.
    set_timings(navigationTimeoutMs=3000, returnCooldownMs=0)
    open_sheet()
    portal.failures = ["drop:save"]
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    until_phase("filled", 60)
    run = run_state()
    evs = delivered(rid)
    ok("navigation: a save lost to a network error page is retried from page 1, not waited on forever (EXT-06)",
       run["phase"] == "filled" and portal.stats["dropped"] >= 1 and len(portal.drafts) == 24 and once_each(evs),
       (run["phase"], portal.stats, len(portal.drafts)))
    ok("navigation: the timeout is logged and reported as portal.transient_error",
       "opening the sheet again from page 1" in full_log()
       and any(e["action"] == "portal.transient_error" for e in evs), log_text()[-300:])
    close_run()
    set_timings(returnCooldownMs=0)   # default navigation timeout again; redirects after re-login without a wait

    # ---- EXT-12: a long portal message still pauses the run on the backend.
    open_sheet()
    portal.failures = ["reject:save"]
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    until_phase("paused", 40)
    run = run_state()
    evs = delivered(rid)
    pauses = [b for (r, k, b, _n) in backend.controls if r == rid and k == "pause"]
    detail = [e for e in evs if e["action"] == "run.pause_detail"]
    ok("pause reason: a rejection message over 500 characters is clipped for /pause and accepted (EXT-12)",
       run["pause"]["kind"] == "portal" and len(run["pause"]["reason"]) > 500 and len(pauses) == 1
       and len(pauses[0]["reason"]) <= 500 and not backend.rejected, (len(run["pause"]["reason"]), pauses, backend.rejected))
    ok("pause reason: the full text travels as a run.pause_detail event",
       len(detail) == 1 and detail[0]["message"] == run["pause"]["reason"], detail)
    res = call("RESUME_RUN")
    until_phase("filled", 60)
    ok("pause reason: after Resume the sheet is filled", res["success"] and len(portal.drafts) == 24, res)
    close_run()

    # ---- EXT-05: a run closed in the web app stops the extension; it is never re-closed as COMPLETED.
    open_sheet()
    call("SAVE_SETTINGS", {"typingDelayMs": 60})
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    wait_for(on_page(1, 2), 30, 0.05)
    backend.closed[rid] = "CANCELLED"
    stopped = until_phase("finished", 30)
    time.sleep(1.5)
    run = run_state()
    ok("closed elsewhere: cancelling the run in the web app stops filling before the next save (EXT-05)",
       stopped and run["closedRemotely"] and run["finalStatus"] == "CANCELLED" and portal.stats["saves"] == 0,
       (run["phase"], run.get("finalStatus"), portal.stats["saves"]))
    fin = call("FINISH_RUN", {"runId": rid, "status": "COMPLETED"})
    ok("closed elsewhere: it cannot be recorded as COMPLETED afterwards",
       not fin["success"] and "already closed" in fin["error"] and rid not in backend.finished, fin)
    fin = call("FINISH_RUN", {"runId": rid, "status": "CANCELLED"})
    ok("closed elsewhere: cancelling it again only confirms (no request)", fin["success"] and rid not in backend.finished, fin)
    call("SAVE_SETTINGS", {"typingDelayMs": 0})
    backend.open_elsewhere = 555
    res = call("FILL_TAB", {"batchId": 1})
    backend.open_elsewhere = None
    ok("closed elsewhere: a run left open on the server is named, so it can be closed (409 not swallowed)",
       not res["success"] and res.get("code") == "RUN_OPEN_ELSEWHERE" and (res.get("details") or {}).get("runId") == 555, res)
    fin = call("FINISH_RUN", {"runId": 555, "status": "CANCELLED"})
    ok("closed elsewhere: ... and closing it from the extension works",
       fin["success"] and backend.finished.get(555, {}).get("status") == "CANCELLED", fin)

    # ---- EXT-07 + EXT-14: after a re-login, an interstitial is not fought forever; relogin is reported.
    open_sheet(session_ttl_requests=3)
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    until_phase("paused", 40)
    session_pause = (run_state()["pause"] or {}).get("kind")
    portal.chaos.update(session_ttl_requests=0, interstitial=True)
    tab.fill("#username", "examcell")
    tab.fill("#password", "portal123")
    tab.click("#btn-login")
    gave_up = wait_for(lambda: "yourself" in log_text(), 30)
    time.sleep(2)
    ok("re-login: a portal page that keeps redirecting away from the sheet is tried twice, then left to the person (EXT-07)",
       session_pause == "session" and gave_up and portal.stats["interstitial_entry"] == 2
       and run_state()["phase"] == "paused", (session_pause, portal.stats["interstitial_entry"], log_text()[-300:]))
    portal.chaos["interstitial"] = False
    tab.goto(f"http://localhost:9000/entry/{CODE}")   # the person opens the sheet
    until_phase("filled", 60)
    evs = delivered(rid)
    ok("re-login: opening the sheet resumes; portal.relogin reported once (EXT-14)",
       run_state()["phase"] == "filled" and sum(e["action"] == "portal.relogin" for e in evs) == 1 and once_each(evs),
       [e["action"] for e in evs if e["action"].startswith("portal.")])
    close_run()

    # ---- EXT-10: the browser restarts mid-run: the run is restored paused, reported, and resumable.
    open_sheet()
    call("SAVE_SETTINGS", {"typingDelayMs": 40})
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    wait_for(on_page(2, 3), 40, 0.05)
    driver.evaluate("chrome.storage.session.clear()")   # what a browser restart does to session storage
    cdp = ctx.browser.new_browser_cdp_session()
    worker = next(t for t in cdp.send("Target.getTargets")["targetInfos"]
                  if t["type"] == "service_worker" and ext_id in t["url"])
    cdp.send("Target.closeTarget", {"targetId": worker["targetId"]})
    restored = wait_for(lambda: ((run_state() or {}).get("pause") or {}).get("kind") == "restart", 30)
    run = run_state()
    call("OUTBOX_FLUSH")
    reported = wait_for(lambda: any(r == rid and k == "pause" and "restarted" in b["reason"]
                                    for (r, k, b, _n) in backend.controls), 20)
    ok("restart: the run survives a browser restart, restored as paused (EXT-10)",
       restored and run["phase"] == "paused" and run["runId"] == rid, run.get("pause"))
    ok("restart: the restored pause is reported to the backend", reported, [c[:2] for c in backend.controls[-3:]])
    res = call("RESUME_RUN")
    until_phase("filled", 60)
    evs = delivered(rid)
    ok("restart: Resume finishes the sheet; rows typed before the restart are re-checked, each reported once",
       res["success"] and run_state()["phase"] == "filled" and len(portal.drafts) == 24 and once_each(evs),
       (res, len(portal.drafts)))
    close_run()

    # ---- EXT-03: a wizard whose "next" button reads Submit on the last page (no page numbers to go by).
    open_sheet(wizard=True, indicator=False)
    rid = call("FILL_TAB", {"batchId": 1})["data"]["runId"]
    until_phase("filled", 60)
    run = run_state()
    evs = delivered(rid)
    ok("never submit: the wizard's Submit button on the last page is not pressed (EXT-03)",
       portal.stats["submits"] == 0 and portal.stats["previews"] == 0 and run["phase"] == "filled"
       and len(portal.drafts) == 24 and once_each(evs), (run["phase"], portal.stats))
    close_run()

    # ---- EXT-13: the backend cannot be switched under an open run; switching signs out.
    other = FakeBackend(SECOND_BACKEND_PORT, builtin)
    other.token = "second-token"
    other.start()
    try:
        here, there = f"http://127.0.0.1:{BACKEND_PORT}", f"http://127.0.0.1:{other.port}"
        open_sheet()
        call("SAVE_SETTINGS", {"typingDelayMs": 40})
        call("FILL_TAB", {"batchId": 1})
        wait_for(on_page(1, 1), 30, 0.05)
        call("PAUSE_RUN")
        refused = call("SAVE_SETTINGS", {"apiBase": there})
        refused2 = call("SET_API_BASE", {"apiBase": there})
        ok("backend switch: refused while a run is open (EXT-13)",
           not refused["success"] and "still open" in refused["error"] and not refused2["success"]
           and call("GET_SETTINGS")["data"]["apiBase"] == here, refused)
        close_run()
        switched = call("SAVE_SETTINGS", {"apiBase": there})
        status = call("STATUS")["data"]
        batches = call("LIST_BATCHES")
        ok("backend switch: the old token is dropped and never sent to the new backend",
           switched["success"] and status["signedIn"] is False and not batches["success"]
           and not any(h and "test-token" in h for h in other.auth_seen), (status, other.auth_seen))
        res = call("SIGN_IN", {"email": "f@x.edu", "password": "pw"})
        ok("backend switch: signing in to the new backend works", res["success"] and call("STATUS")["data"]["signedIn"])
        call("SAVE_SETTINGS", {"apiBase": here})
        back = call("STATUS")["data"]
        ok("backend switch: switching back needs a new sign-in; the other token stays with its backend",
           back["signedIn"] is False and not any(h and "second-token" in h for h in backend.auth_seen), back)
        res = call("SIGN_IN", {"email": "f@x.edu", "password": "pw"})
        ok("backend switch: signed in again on the original backend", res["success"] and call("STATUS")["data"]["signedIn"])
    finally:
        other.stop()
        driver.evaluate("chrome.storage.local.remove('debugTimings')")
        call("SAVE_SETTINGS", {"typingDelayMs": 0})


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not HEADED)
        page = browser.new_page()
        test_locators(page)
        test_profile_helpers(page)
        test_recorder_core(page)
        load(page, "<p>x</p>", SHARED / "profile.js")
        builtin = page.evaluate("MarksProfile.BUILTIN_SPEC")
        test_content_script(page, builtin)
        test_background_modules(browser)
        browser.close()
        test_extension(p, builtin)
    print(f"EXT UNIT TESTS DONE: {len(FAILURES)} failure(s)", flush=True)
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
