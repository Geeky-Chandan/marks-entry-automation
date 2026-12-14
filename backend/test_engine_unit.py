"""Automation engine v2: unit and browser tests (no running stack needed).

    python backend/test_engine_unit.py

Self-contained: uses a throwaway SQLite database and artifact folder in the
system temp directory (override with ENGINE_TEST_DIR), and starts a tiny
fixture portal on 127.0.0.1:8202 (override with ENGINE_TEST_PORT) that
imitates the examination portal: sign-in, paginated entry pages with
Save & Next, drafts, server-side validation (max 20, HTTP 400 re-render),
preview/submit, a records page, a dynamic-ids variant, injected HTTP 503
pages, expired sessions, scripted field behaviour and request hooks.

Every check prints PASS or FAIL; the exit code is 1 if anything failed.
"""
import html
import json
import os
import random
import secrets
import shutil
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# --- isolated environment, set BEFORE the app is imported --------------------
WORK = Path(os.getenv("ENGINE_TEST_DIR") or Path(tempfile.gettempdir()) / "engine-unit-test")
shutil.rmtree(WORK, ignore_errors=True)
WORK.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{(WORK / 'engine.db').as_posix()}"
os.environ["ARTIFACTS_DIR"] = str(WORK / "artifacts")
os.environ.setdefault("SECRET_KEY", "engine-unit-test-secret")
os.environ["AI_ENABLED"] = "false"
PORT = int(os.getenv("ENGINE_TEST_PORT", "8202"))
PORTAL = f"http://127.0.0.1:{PORT}"

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.automation import (diagnostics, locators, profiles, queue, resilience,  # noqa: E402
                            runner, selectors)
from app.automation.errors import (LocatorNotFound, PortalError,  # noqa: E402
                                   PortalValidationError, SessionLostError,
                                   TransientPortalError)
from app.automation.portal_driver import TRACE_MARKER, PortalDriver  # noqa: E402
from app.config import DEFAULT_SETTINGS, SCREENSHOT_DIR  # noqa: E402
from app.constants import BatchStatus, RowStatus, RunMode, RunStatus  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.models import (AuditLog, AutomationEvent, AutomationRun, BatchRow, Course,  # noqa: E402
                        Enrollment, Exam, PortalProfile, Student, UploadBatch, User)
from app.services import ai as ai_service  # noqa: E402
from app.services import settings_store  # noqa: E402

RESULTS = {"pass": 0, "fail": 0}


def check(label: str, condition) -> bool:
    ok = bool(condition)
    RESULTS["pass" if ok else "fail"] += 1
    print(("PASS " if ok else "FAIL ") + label, flush=True)
    return ok


def section(fn):
    """Run a group of checks; an unexpected exception is one FAIL, not a crash."""
    only = os.environ.get("ENGINE_ONLY", "")
    if only and fn.__name__ not in only.split(","):
        return fn            # debugging aid: ENGINE_ONLY=name1,name2 runs just those
    print(f"--- {fn.__name__}", flush=True)
    try:
        fn()
    except Exception:  # noqa: BLE001
        check(f"{fn.__name__} raised\n{traceback.format_exc()}", False)
    return fn


def _raises(fn, kind) -> bool:
    try:
        fn()
    except kind:
        return True
    return False


def utcnow() -> datetime:
    """Naive UTC, matching the application's datetime columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def wait_until(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


# =============================================================================
# Fixture portal
# =============================================================================
class FixturePortal:
    """In-memory state of the fixture portal (one sheet, code S1)."""
    CODE = "S1"
    USER, PASSWORD = "examcell", "portal123"

    def __init__(self):
        self.enrollments = [f"E00{i}" for i in range(1, 8)]
        self.names = {e: f"Student {e[-1]}" for e in self.enrollments}
        self.lock = threading.Lock()
        self.reset()

    def reset(self, page_size: int = 3, dynamic: bool = False):
        self.page_size = page_size
        self.dynamic = dynamic
        self.drafts, self.records = {}, {}
        self.sessions, self.field_map = set(), {}
        self.rules = []       # [(method, path_prefix, "503" | "expire")], consumed in order
        self.requests = []
        self.submits = 0
        self.max_marks = 20
        self.blur_script = ""  # JavaScript run when a marks field loses focus
        # {path: fn(form)} run after a save/preview stored its drafts, or
        # before a submit is handled (e.g. request a cancel, drop a draft).
        self.hooks = {}
        # "ok", "no_banner" (commits, shows no confirmation) or "503" (commits nothing)
        self.submit_mode = "ok"
        self.on_rule = None   # fn(method, path, action) called when a rule fires

    @property
    def page_count(self) -> int:
        if not self.page_size:
            return 1
        return max(1, -(-len(self.enrollments) // self.page_size))

    def page_rows(self, page: int):
        if not self.page_size:
            return list(self.enrollments)
        return self.enrollments[(page - 1) * self.page_size: page * self.page_size]

    def take_rule(self, method: str, path: str):
        with self.lock:
            for index, (m, prefix, action) in enumerate(self.rules):
                if m == method and path.startswith(prefix):
                    del self.rules[index]
                    return action
        return None

    def rid(self, stable: str) -> str:
        return f"x{secrets.token_hex(4)}" if self.dynamic else stable


STATE = FixturePortal()
SESSION_BAR = ('<div class="bar">Logged in as <b id="session-user">examcell</b> '
               '<a href="/logout">Logout</a></div>')
ERROR_PAGE = ('<html><body><h1>503</h1><div id="portal-server-error">Service Temporarily '
              'Unavailable</div></body></html>')


def login_page(error: str = "") -> str:
    p = STATE
    uid, pid, bid = p.rid("username"), p.rid("password"), p.rid("btn-login")
    uname = "username" if not p.dynamic else f"u_{secrets.token_hex(3)}"
    pname = "password" if not p.dynamic else f"p_{secrets.token_hex(3)}"
    err = f'<div class="portal-error">{html.escape(error)}</div>' if error else ""
    return (f"<html><body>{err}<form method='post' action='/login'>"
            f"<label for='{uid}'>User ID</label><input type='text' id='{uid}' name='{uname}'>"
            f"<label for='{pid}'>Password</label>"
            f"<input type='password' id='{pid}' name='{pname}'>"
            f"<input type='submit' id='{bid}' value='Sign In'></form></body></html>")


def entry_page(page: int, posted=None, error: str = "") -> str:
    p = STATE
    rows = []
    onblur = f" onblur=\"{html.escape(p.blur_script)}\"" if p.blur_script else ""
    for index, enr in enumerate(p.page_rows(page), start=1):
        if posted is not None:
            value = posted.get(enr, "")
        else:
            value = p.drafts.get(enr, p.records.get(enr, ""))
        if p.dynamic:
            name = f"f_{secrets.token_hex(4)}"
            p.field_map[name] = enr
            attr = ""
        else:
            name, attr = f"marks_{enr}", f" data-enrollment='{enr}'"
        rows.append(f"<tr{attr}><td>{index}</td><td>{enr}</td><td>{p.names[enr]}</td>"
                    f"<td><input type='text' name='{name}' id='{p.rid('marks_' + enr)}' "
                    f"value='{html.escape(value)}'{onblur}></td></tr>")
    total = p.page_count
    indicator = f"<div id='page-indicator'>Page {page} of {total}</div>" if p.page_size else ""
    problem = f"<div id='portal-validation-error'>{html.escape(error)}</div>" if error else ""
    next_button = (f"<button type='submit' id='{p.rid('btn-save-next')}' "
                   f"formaction='/entry/S1/save?page={page}'>Save &amp; Next</button>"
                   if page < total else "")
    return (f"<html><body>{SESSION_BAR}{indicator}{problem}<form method='post' "
            f"action='/entry/S1/preview?page={page}'>"
            f"<table id='{p.rid('marks-table')}' class='grid'>"
            "<tr><th>Sr</th><th>Enrollment</th><th>Name</th><th>Marks</th></tr>"
            + "".join(rows) + "</table>" + next_button
            + f"<button type='submit' id='{p.rid('btn-preview')}' "
              f"formaction='/entry/S1/preview?page={page}'>Save &amp; Preview</button>"
            "</form></body></html>")


def posted_values(form: dict) -> dict:
    values = {}
    for key, value in form.items():
        enr = key[len("marks_"):] if key.startswith("marks_") else STATE.field_map.get(key)
        if enr:
            values[enr] = value.strip()
    return values


def validation_errors(values: dict) -> list:
    """The portal's server-side check: blank, AB or a number from 0 to max_marks."""
    errors = []
    for enr, value in sorted(values.items()):
        if not value or value.upper() == "AB":
            continue
        try:
            number = float(value)
        except ValueError:
            errors.append(f"{enr}: '{value}' is not a valid entry.")
            continue
        if number < 0 or number > STATE.max_marks:
            errors.append(f"{enr}: {value} is outside the permitted range 0 to "
                          f"{STATE.max_marks}.")
    return errors


def store_drafts(values: dict) -> None:
    """Like the bundled portal: a value is a draft, a blank value deletes the draft."""
    for enr, value in values.items():
        if value:
            STATE.drafts[enr] = value
        else:
            STATE.drafts.pop(enr, None)


class PortalHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def _send(self, status: int, body: str, cookie: str = ""):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, location: str, cookie: str = ""):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def _route(self, method: str):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        form = {}
        if method == "POST":
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            form = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        STATE.requests.append((method, path))
        rule = STATE.take_rule(method, path)
        if rule and STATE.on_rule:
            STATE.on_rule(method, path, rule)
        if rule == "503":
            return self._send(503, ERROR_PAGE)

        if path == "/login":
            if method == "GET":
                return self._send(200, login_page())
            user = next((v for k, v in form.items() if k in ("username",) or k.startswith("u_")), "")
            pw = next((v for k, v in form.items() if k in ("password",) or k.startswith("p_")), "")
            if user != STATE.USER or pw != STATE.PASSWORD:
                return self._send(401, login_page("Invalid User ID or Password."))
            token = secrets.token_hex(8)
            STATE.sessions.add(token)
            return self._redirect("/courses", cookie=f"sid={token}; Path=/")

        cookie = SimpleCookie(self.headers.get("Cookie") or "")
        token = cookie["sid"].value if "sid" in cookie else ""
        if rule == "expire":
            STATE.sessions.clear()
        if token not in STATE.sessions:
            return self._redirect("/login?expired=1")

        page = int((query.get("page") or ["1"])[0])
        if path == "/courses":
            return self._send(200, f"<html><body>{SESSION_BAR}<a href='/entry/S1'>S1</a> "
                                   f"<a href='/entry/S2?x=1'>S2</a></body></html>")
        if path == "/entry/S1" and method == "GET":
            return self._send(200, entry_page(page))
        if path == "/entry/S1/save" and rule == "stay":
            return self._redirect(f"/entry/S1?page={page}")  # saved nothing, did not move
        if path in ("/entry/S1/save", "/entry/S1/preview"):
            values = posted_values(form)
            errors = validation_errors(values)
            if errors:
                return self._send(400, entry_page(page, posted=values, error=" ".join(errors)))
            store_drafts(values)
            if path in STATE.hooks:
                STATE.hooks[path](form)
        if path == "/entry/S1/save":
            return self._redirect(f"/entry/S1?page={page + 1}")
        if path == "/entry/S1/preview":
            rows = "".join(
                f"<tr><td>{e}</td><td>{v}</td></tr><input type='hidden' name='confirm_{e}' "
                f"value='{html.escape(v)}'>" for e, v in sorted(STATE.drafts.items()))
            return self._send(200, f"<html><body>{SESSION_BAR}<form method='post' "
                                   f"action='/entry/S1/submit'><table id='confirm-table'>{rows}"
                                   "</table><input type='submit' id='btn-final-submit' "
                                   "value='Final Submit'></form></body></html>")
        if path == "/entry/S1/submit":
            if path in STATE.hooks:
                STATE.hooks[path](form)
            STATE.submits += 1
            if STATE.submit_mode == "503":
                return self._send(503, ERROR_PAGE)
            for key, value in form.items():
                if key.startswith("confirm_"):
                    STATE.records[key[len("confirm_"):]] = value
            STATE.drafts.clear()
            if STATE.submit_mode == "no_banner":
                return self._send(200, f"<html><body>{SESSION_BAR}<p>Thank you.</p>"
                                       "</body></html>")
            return self._send(200, f"<html><body>{SESSION_BAR}<div id='submission-success'>"
                                   "Marks submitted. <span id='reference-number'>REF-00012345"
                                   "</span></div></body></html>")
        if path == "/records/S1":
            rows = "".join(
                f"<tr data-enrollment='{e}'><td>{i}</td><td>{e}</td><td>{STATE.names.get(e, '')}"
                f"</td><td class='marks'>{html.escape(v)}</td></tr>"
                for i, (e, v) in enumerate(sorted(STATE.records.items()), start=1))
            return self._send(200, f"<html><body>{SESSION_BAR}<table id='records-table'>"
                                   f"{rows}</table></body></html>")
        return self._send(404, f"<html><body>{SESSION_BAR}Not found</body></html>")


def start_fixture() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", PORT), PortalHandler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# =============================================================================
# Pure tests
# =============================================================================
@section
def candidate_parsing():
    split = profiles.split_candidate
    check("plain CSS is the default kind", split("#btn-login") == ("css", "#btn-login"))
    check("css attribute selector with '=' is still CSS",
          split("input[name='a=b']") == ("css", "input[name='a=b']"))
    check("xpath prefix", split("xpath=//tr") == ("xpath", "//tr"))
    check("text prefix keeps the rest verbatim", split("text=Save & Next") == ("text", "Save & Next"))
    check("label and placeholder prefixes",
          split("label=User ID")[0] == "label" and split("placeholder=Roll")[0] == "placeholder")
    check("explicit css= prefix", split("css=#x") == ("css", "#x"))
    err = profiles.candidate_error
    check("unknown prefix rejected", "unknown locator prefix" in (err("role=button") or ""))
    check("unknown template variable rejected", "{student}" in (err("#m_{student}") or ""))
    check("empty candidate rejected", err("  ") is not None and err(None) is not None)
    check("prefix without body rejected", err("xpath=") is not None)
    check("valid candidates accepted",
          all(err(c) is None for c in ("#a", "xpath=//tr[td='{enrollment}']",
                                       "text=Final Submit", "a[href*='/entry/{portal_code}']")))


@section
def templating_and_escaping():
    render = locators.render_candidate
    check("css single quotes in a value are escaped",
          render("tr[data-enrollment='{enrollment}']", {"enrollment": "O'Neil"})
          == ("css", "tr[data-enrollment='O\\'Neil']"))
    check("css double-quoted string escapes double quotes",
          render('input[name="m_{enrollment}"]', {"enrollment": 'a"b'})[1]
          == 'input[name="m_a\\"b"]')
    check("css identifier escapes punctuation",
          render("#marks_{enrollment}", {"enrollment": "A.1"})[1] == "#marks_A\\.1")
    check("css identifier escapes a leading digit",
          render("#{enrollment}", {"enrollment": "9X"})[1] == "#\\39 X")
    check("xpath value with a single quote uses double quotes",
          render("xpath=//td[.='{enrollment}']", {"enrollment": "O'Neil"})[1]
          == '//td[.="O\'Neil"]')
    check("xpath value with both quotes uses concat()",
          render("xpath=//td[.='{enrollment}']", {"enrollment": "a'b\"c"})[1]
          == "//td[.=concat('a', \"'\", 'b\"c')]")
    check("xpath literal around more text is re-quoted whole",
          render("xpath=//td[contains(., 'Roll {enrollment} x')]", {"enrollment": "1'2"})[1]
          == "//td[contains(., \"Roll 1'2 x\")]")
    check("portal_code is substituted too",
          render("a[href='/entry/{portal_code}']", {"portal_code": "CS-1"})[1]
          == "a[href='/entry/CS-1']")
    check("text candidates substitute verbatim",
          render("text=Save {portal_code}", {"portal_code": "X'1"}) == ("text", "Save X'1"))
    check("xpath_literal plain", locators.xpath_literal("abc") == "'abc'")


@section
def validate_and_normalize():
    validate = profiles.validate_spec
    check("builtin spec is valid", validate(profiles.BUILTIN_SPEC) is None)
    check("builtin spec carries flow.page_param", profiles.BUILTIN_SPEC["flow"]["page_param"] == "page")
    check("non-object rejected", validate([]) is not None)
    check("wrong schema rejected", validate({"schema": 7}) is not None)
    check("element must be a list", "must be a non-empty list" in
          (validate({"elements": {"marks_input": "#x"}}) or ""))
    check("empty list rejected", validate({"elements": {"marks_input": []}}) is not None)
    check("non-string candidate rejected",
          validate({"elements": {"marks_input": ["#x", 3]}}) is not None)
    check("path must start with /", "starting with '/'" in
          (validate({"paths": {"login": "login"}}) or ""))
    check("path template restricted", validate({"paths": {"entry": "/e/{sheet}"}}) is not None)
    check("bad pagination rejected", validate({"flow": {"pagination": "scroll"}}) is not None)
    check("max_pages must be an int (bool rejected)",
          validate({"flow": {"max_pages": True}}) is not None
          and validate({"flow": {"max_pages": 0}}) is not None)
    check("origin must be http(s)", validate({"origin": "ftp://x"}) is not None)
    check("minimal custom spec valid",
          validate({"name": "X", "elements": {"marks_input": ["#m_{enrollment}"],
                                              "my_widget": [".w"]}}) is None)

    source = {"name": "Custom", "elements": {"marks_input": "#m_{enrollment}",
                                             "my_widget": [".w"], "next_page": []},
              "flow": {"absent_value": "A"}}
    snapshot = json.dumps(source, sort_keys=True)
    spec = profiles.normalize_spec(source)
    check("normalize does not mutate its input", json.dumps(source, sort_keys=True) == snapshot)
    check("normalize sets schema 2", spec["schema"] == 2)
    check("normalize coerces a single string to a list",
          spec["elements"]["marks_input"] == ["#m_{enrollment}"])
    check("normalize fills every required element",
          all(spec["elements"].get(k) for k in profiles.REQUIRED_ELEMENTS))
    check("normalize keeps unknown keys", spec["elements"]["my_widget"] == [".w"])
    check("normalize drops empty optional elements", "next_page" not in spec["elements"])
    check("normalize fills required paths",
          all(spec["paths"].get(k) for k in profiles.REQUIRED_PATHS))
    check("normalize merges flow with defaults",
          spec["flow"]["absent_value"] == "A" and spec["flow"]["max_pages"] == 50)
    check("normalize survives garbage", profiles.normalize_spec("nope")["schema"] == 2)


@section
def legacy_mapping():
    legacy = set(selectors.defaults())
    mapped = set(profiles.LEGACY_KEY_MAP)
    check("every v1 selector name is mapped or declared unmapped",
          mapped | set(selectors.UNMAPPED) == legacy)
    check("every mapping target exists in the builtin profile",
          all((t.split(".", 1)[1] in profiles.BUILTIN_SPEC["paths"]) if t.startswith("paths.")
              else t in profiles.BUILTIN_SPEC["elements"]
              for t in profiles.LEGACY_KEY_MAP.values()))
    spec = profiles.normalize_spec(profiles.BUILTIN_SPEC)
    out = profiles.apply_legacy_overrides(spec, {
        "marks_input": "input[name='m_{enrollment}']",   # lower-case key accepted
        "ENTRY_PATH": "/sheet/{portal_code}",
        "UNKNOWN": "#x", "PREVIEW_SUBMIT": 5,
    })
    check("legacy element override is prepended",
          out["elements"]["marks_input"][0] == "input[name='m_{enrollment}']"
          and out["elements"]["marks_input"][1:] == spec["elements"]["marks_input"])
    check("legacy path override replaces the path", out["paths"]["entry"] == "/sheet/{portal_code}")
    check("unknown keys and non-strings ignored",
          out["elements"]["preview_submit"] == spec["elements"]["preview_submit"])
    again = profiles.apply_legacy_overrides(spec, {"MARKS_INPUT": spec["elements"]["marks_input"][1]})
    check("an override equal to an existing candidate is moved, not duplicated",
          len(again["elements"]["marks_input"]) == len(spec["elements"]["marks_input"]))


@section
def retry_policy():
    sleeps, retries = [], []
    policy = resilience.RetryPolicy(4, 100, max_ms=250, rng=random.Random(7), sleep=sleeps.append)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientPortalError("503")
        return "ok"

    result = policy.call(flaky, on_retry=lambda a, e, d: retries.append((a, str(e), d)))
    check("retries until success", result == "ok" and calls["n"] == 3)
    check("on_retry gets the next attempt number", [r[0] for r in retries] == [2, 3])
    check("delays are bounded by the exponential ceiling",
          all(0 <= d <= min(250, 100 * 2 ** i) for i, (_, _, d) in enumerate(retries)))
    check("sleep receives the same delays (seconds)",
          [round(s * 1000) for s in sleeps] == [d for _, _, d in retries if d])

    calls["n"] = 0

    def always():
        calls["n"] += 1
        raise TransientPortalError("still down")

    try:
        policy.call(always)
        check("exhausted retries raise", False)
    except TransientPortalError:
        check("exhausted retries raise the last error", calls["n"] == 4)

    calls["n"] = 0

    def broken():
        calls["n"] += 1
        raise PortalError("validation failed")

    try:
        policy.call(broken)
    except PortalError:
        pass
    check("non-retryable errors pass through on the first attempt", calls["n"] == 1)
    big = resilience.RetryPolicy(10, 1000, max_ms=3000, rng=random.Random(1))
    check("delay never exceeds max_ms", all(big.delay_ms(n) <= 3000 for n in range(1, 30)))
    check("zero base means no delay", resilience.RetryPolicy(3, 0).delay_ms(5) == 0)
    custom = resilience.RetryPolicy(2, 0)
    calls["n"] = 0

    def value_error():
        calls["n"] += 1
        raise ValueError("x")

    try:
        custom.call(value_error, retry_on=(ValueError,))
    except ValueError:
        pass
    check("retry_on is honoured", calls["n"] == 2)


@section
def retry_policy_recovery():
    check("recovery gets at least 3 tries and follows a larger retry setting",
          resilience.recovery_attempts(1) == 3 and resilience.recovery_attempts(3) == 3
          and resilience.recovery_attempts(7) == 7)
    order, calls = [], {"n": 0}

    def flaky():
        calls["n"] += 1
        order.append(f"try{calls['n']}")
        if calls["n"] < 3:
            raise TransientPortalError("503")
        return "ok"

    def recover(exc, next_attempt):
        order.append(f"recover{next_attempt}")
        return False

    result = resilience.RetryPolicy(3, 0).call(
        flaky, on_retry=lambda a, e, d: order.append(f"retry{a}"), recover=recover)
    check("recover runs after on_retry and before each retry, with the attempt about to "
          "be made", result == "ok" and order == ["try1", "retry2", "recover2", "try2",
                                                  "retry3", "recover3", "try3"])

    reloads = {"n": 0}

    def recover_through_two_503s(exc, next_attempt):
        seen = {"n": 0}

        def reload():
            seen["n"] += 1
            reloads["n"] += 1
            if seen["n"] < 3:
                raise TransientPortalError("503 on the reload")
            return False
        return resilience.RetryPolicy(3, 0).call(reload)

    calls["n"] = 0
    result = resilience.RetryPolicy(3, 0).call(flaky, recover=recover_through_two_503s)
    check("failed recovery tries do not use up the action's attempts",
          result == "ok" and calls["n"] == 3 and reloads["n"] == 6)

    def hopeless(exc, next_attempt):
        raise TransientPortalError("the reload keeps failing")

    calls["n"] = 0

    def always():
        calls["n"] += 1
        raise TransientPortalError("down")

    try:
        resilience.RetryPolicy(5, 0).call(always, recover=hopeless)
        check("an exhausted recovery ends the call", False)
    except TransientPortalError as exc:
        check("an exhausted recovery ends the call at once with its error (bounded)",
              calls["n"] == 1 and "reload keeps failing" in str(exc))
    calls["n"] = 0
    result = resilience.RetryPolicy(3, 0).call(always, recover=lambda exc, n: True)
    check("a recovery that finds the work done ends the call without running it again",
          result is None and calls["n"] == 1)


@section
def circuit_breaker():
    breaker = resilience.CircuitBreaker(3)
    breaker.record_failure()
    breaker.record_failure()
    check("closed below threshold", not breaker.is_open and breaker.consecutive_failures == 2)
    breaker.record_success()
    check("success resets", breaker.consecutive_failures == 0)
    for _ in range(3):
        breaker.record_failure()
    check("opens at threshold", breaker.is_open)


@section
def small_helpers():
    check("same_mark numeric", runner.same_mark("15.0", "15") and runner.same_mark(" 7 ", "7"))
    check("same_mark absent marker case-insensitive", runner.same_mark("ab", "AB"))
    check("same_mark differing", not runner.same_mark("", "0") and not runner.same_mark("14", "15"))
    check("p95 nearest rank", runner._percentile(list(range(1, 101)), 95) == 95
          and runner._percentile([5], 95) == 5 and runner._percentile([], 95) == 0)
    s = runner.EngineSettings.from_values({"automation_retry_attempts": "99",
                                           "automation_trace": "false"})
    check("engine settings clamp to the allowed range", s.retry_attempts == 10 and not s.trace)


# =============================================================================
# Database fixtures
# =============================================================================
Base.metadata.create_all(bind=engine)
DB = SessionLocal()
settings_store.ensure_defaults(DB)
settings_store.update(DB, {
    "portal_url": PORTAL, "portal_username": "examcell", "portal_password": "portal123",
    "automation_backoff_ms": "20", "automation_retry_attempts": "4",
    "automation_trace": "true", "automation_video": "false",
    "automation_reconcile": "true", "automation_ai_heal": "false", "ai_enabled": "false",
})
USER = User(name="Test Faculty", email="t@example.edu", password_hash="x", role="exam_cell")
COURSE = Course(code="CS101", name="Testing")
DB.add_all([USER, COURSE])
DB.flush()
EXAM = Exam(course_id=COURSE.id, exam_type="Internal Assessment 1", max_marks=20,
            portal_code="S1")
DB.add(EXAM)
STUDENTS = {}
for enr in STATE.enrollments + ["E099"]:
    student = Student(enrollment_no=enr, name=STATE.names.get(enr, "Off Roster"))
    DB.add(student)
    DB.flush()
    DB.add(Enrollment(student_id=student.id, course_id=COURSE.id))
    STUDENTS[enr] = student
DB.commit()


def make_batch(status=BatchStatus.APPROVED, marks=None) -> UploadBatch:
    batch = UploadBatch(exam_id=EXAM.id, uploaded_by=USER.id, original_filename="t.xlsx",
                        status=status)
    DB.add(batch)
    DB.flush()
    for number, (enr, value) in enumerate((marks or {}).items(), start=1):
        absent = value == "AB"
        DB.add(BatchRow(batch_id=batch.id, row_number=number, raw_enrollment=enr,
                        raw_name=STUDENTS[enr].name, raw_marks=str(value),
                        parsed_marks=None if absent else float(value), is_absent=absent,
                        matched_student_id=STUDENTS[enr].id,
                        final_status=RowStatus.ABSENT if absent else RowStatus.READY))
    DB.commit()
    return batch


def make_run(batch: UploadBatch, mode=RunMode.DRY_RUN, status=RunStatus.QUEUED,
             scope=None, **fields) -> AutomationRun:
    rows = sorted(batch.rows, key=lambda r: r.row_number)
    ids = [r.id for r in rows] if scope is None else list(scope)
    run = AutomationRun(batch_id=batch.id, triggered_by=USER.id, mode=mode, status=status,
                        total_rows=len(ids), scope_row_ids=json.dumps(ids),
                        **fields)
    DB.add(run)
    DB.commit()
    return run


def events_of(run_id: int):
    DB.expire_all()
    return (DB.query(AutomationEvent).filter(AutomationEvent.run_id == run_id)
            .order_by(AutomationEvent.sequence).all())


@section
def profile_store():
    active = profiles.ensure_builtin(DB)
    check("builtin profile seeded and active",
          active.source == "builtin" and active.is_active and DB.query(PortalProfile).count() == 1)
    check("ensure_builtin is idempotent",
          profiles.ensure_builtin(DB).id == active.id and DB.query(PortalProfile).count() == 1)
    active.is_active = False
    DB.commit()
    check("a missing active profile is re-activated", profiles.get_active(DB).id == active.id)

    settings_store.update(DB, {"portal_selectors": json.dumps({"MARKS_INPUT": "#legacy_{enrollment}"})})
    spec = profiles.effective_spec(DB)
    check("effective spec prepends the legacy setting",
          spec["elements"]["marks_input"][0] == "#legacy_{enrollment}")
    settings_store.update(DB, {"portal_selectors": "not json"})
    check("an invalid legacy setting is ignored",
          profiles.effective_spec(DB)["elements"]["marks_input"][0] == "input[name='marks_{enrollment}']")
    settings_store.update(DB, {"portal_selectors": "{}"})

    before = active.updated_at
    profiles.record_heals(DB, active.id, {"marks_input": {"#a": 2}})
    profiles.record_heals(DB, active.id, {"marks_input": {"#a": 1, "#b": 1}, "next_page": {"text=N": 1}})
    DB.refresh(active)
    stats = json.loads(active.heal_stats)
    check("heal stats merge counts",
          stats == {"marks_input": {"#a": 3, "#b": 1}, "next_page": {"text=N": 1}})
    check("heal stats do not bump updated_at", active.updated_at == before)
    out = profiles.profile_to_dict(active)
    check("profile_to_dict has the ProfileOut fields",
          set(out) == {"id", "name", "origin", "version", "is_active", "source", "notes",
                       "spec", "heal_stats", "created_at", "updated_at"})
    check("profile_to_dict returns objects and ISO datetimes",
          isinstance(out["spec"], dict) and isinstance(out["heal_stats"], dict)
          and datetime.fromisoformat(out["created_at"]) is not None)
    DB.execute(PortalProfile.__table__.update().values(heal_stats="{}"))
    DB.commit()
    check("builtin profile follows the Settings portal URL",
          profiles.portal_base_url(active, {"portal_url": PORTAL + "/"}) == PORTAL)
    other = PortalProfile(name="Other", origin="https://exam.example.org", source="recorder")
    check("a recorded profile uses its own origin",
          profiles.portal_base_url(other, {"portal_url": PORTAL}) == "https://exam.example.org")


# =============================================================================
# Browser tests
# =============================================================================
SERVER = start_fixture()


@section
def resolver_on_static_pages():
    heals = []
    driver = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC).start()
    try:
        page = driver.page
        page.set_content(
            "<table><tr data-enrollment=\"O'Neil\"><td>O'Neil</td>"
            "<td><input type='text' value='9'></td></tr></table>"
            "<label for='pw'>Password:</label><input id='pw' type='password'>"
            "<input placeholder='Roll number'>"
            "<button>  save   &amp;  NEXT </button><input type='submit' value='Final Submit'>"
            "<a href='#'>Records</a>")
        elements = {
            "row_css": ["tr[data-enrollment='{enrollment}']"],
            "row_xpath": ["xpath=//tr[td[normalize-space()='{enrollment}']]"],
            "input": ["#nope_{enrollment}", "xpath=//tr[td[.='{enrollment}']]//input"],
            "password": ["#password", "label=Password"],
            "roll": ["placeholder=roll number"],
            "next": ["text=Save & Next"],
            "final": ["text=final submit"],
            "link": ["text=Records"],
            "broken": ["xpath=//[", "#also-missing"],
            "ai_only": ["#missing"],
        }
        resolver = locators.LocatorResolver(
            page, elements, on_heal=lambda *a: heals.append(a),
            ai_healer=lambda key, snippet, _vars: ["#bogus", "input[placeholder='Roll number']"]
            if "Roll number" in snippet else [], ai_keys={"ai_only"})
        check("css with a quoted value matches", resolver.exists("row_css", enrollment="O'Neil"))
        check("xpath with a quoted value matches", resolver.exists("row_xpath", enrollment="O'Neil"))
        field = resolver.resolve("input", enrollment="O'Neil")
        check("fallback candidate resolves the input", field.input_value() == "9")
        check("last_match reports the fallback", resolver.last_match("input")[1] == 1)
        check("heal callback fired with element, candidate, index, source",
              heals and heals[0] == ("input", "xpath=//tr[td[.='{enrollment}']]//input", 1, "profile"))
        resolver.resolve("input", enrollment="O'Neil")
        check("heal reported once per element per page load", len(heals) == 1)
        check("label= matches a label with a trailing colon", resolver.exists("password"))
        check("placeholder= is case-insensitive", resolver.exists("roll"))
        check("text= matches a button, collapsing whitespace and case", resolver.exists("next"))
        check("text= matches an input[type=submit] by value", resolver.exists("final"))
        check("text= matches a link", resolver.exists("link"))
        check("exists() never raises on an invalid selector", resolver.exists("broken") is False)
        check("exists() of an unknown key is False", resolver.exists("no_such_key") is False)
        plain = locators.LocatorResolver(page, elements)
        try:
            plain.resolve("broken", wait_ms=0)
            check("resolve raises LocatorNotFound", False)
        except LocatorNotFound as exc:
            check("LocatorNotFound lists every candidate tried",
                  "xpath=//[" in str(exc) and "#also-missing" in str(exc)
                  and isinstance(exc, PortalError))
        ai_field = resolver.resolve("ai_only", wait_ms=0)
        check("AI healer suggestion is verified and used",
              ai_field.get_attribute("placeholder") == "Roll number")
        check("AI heal reported with source 'ai'",
              heals[-1] == ("ai_only", "input[placeholder='Roll number']", 1, "ai"))
        page.set_content("<p>reloaded</p><input placeholder='Roll number'>")
        resolver.resolve("ai_only", wait_ms=0)
        check("AI candidate is remembered for the rest of the run",
              resolver.last_match("ai_only")[0] == "input[placeholder='Roll number']")
        calls = {"n": 0}

        def failing_healer(key, snippet, _vars):
            calls["n"] += 1
            raise RuntimeError("AI is down")

        quiet = locators.LocatorResolver(page, {"x": ["#x"]}, ai_healer=failing_healer,
                                         ai_keys={"x"})
        notes = []
        for _ in range(2):
            try:
                quiet.resolve("x", wait_ms=0)
            except LocatorNotFound as exc:
                notes.append(str(exc))
        check("a failing AI healer never breaks resolution and is asked once",
              calls["n"] == 1 and len(notes) == 2 and "AI healer unavailable" in notes[0])
    finally:
        driver.stop()


@section
def driver_pagination_and_recovery():
    STATE.reset(page_size=3)
    trace = WORK / "driver-trace" / "trace.zip"
    driver = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC, action_timeout_ms=5000,
                          type_delay_ms=5, trace_path=trace)
    with driver:
        driver.login("examcell", "portal123")
        check("sign in establishes the session", not driver.is_session_lost())
        check("course list is read through the entry path prefix",
              driver.list_sheet_codes() == ["S1", "S2"])
        driver.open_entry_page("S1")
        check("page indicator parsed", driver.page_info() == (1, 3)
              and driver.current_page_number() == 1)
        check("rows of page 1 present, others not",
              driver.has_row("E001") and driver.has_row("E003") and not driver.has_row("E004"))
        driver.fill_marks("E001", "17")
        check("typed value reads back (press_sequentially)", driver.read_marks("E001") == "17")
        check("next page available on page 1", driver.has_next_page())
        driver.save_and_next()
        check("save & next moves to page 2", driver.page_number == 2
              and driver.has_row("E004") and STATE.drafts.get("E001") == "17")
        driver.save_and_next()
        check("last page has no next button", driver.page_number == 3 and not driver.has_next_page())
        driver.open_entry_page("S1", 1)
        check("direct page navigation shows the saved draft", driver.read_marks("E001") == "17")

        STATE.rules.append(("GET", "/entry/S1", "503"))
        try:
            driver.open_entry_page("S1", 2)
            check("HTTP 503 raises TransientPortalError", False)
        except TransientPortalError as exc:
            check("HTTP 503 raises TransientPortalError", "503" in str(exc))
        check("check_transient flags the error page", _raises(driver.check_transient,
                                                                TransientPortalError))
        driver.open_entry_page("S1", 2)
        check("the same navigation works on retry", driver.page_number == 2)

        STATE.sessions.clear()
        try:
            driver.open_entry_page("S1", 2)
            check("expired session raises SessionLostError", False)
        except SessionLostError:
            check("expired session raises SessionLostError", driver.is_session_lost())
        driver.relogin("examcell", "portal123")
        check("relogin returns to the same page",
              not driver.is_session_lost() and driver.page_number == 2 and driver.has_row("E004"))

        STATE.rules.append(("POST", "/entry/S1/save", "503"))
        try:
            driver.save_and_next()
            check("failed save raises TransientPortalError", False)
        except TransientPortalError:
            check("failed save raises TransientPortalError", driver.page_number == 2)

        driver.reopen_current_page()
        driver.submit_for_preview()
        check("confirmation page read back per enrollment",
              driver.read_confirmed("E001") == "17" and driver.read_confirmed("E005") is None
              and driver.confirmation_count() == 1)
        reference = driver.final_submit()
        check("preview and final submit return the reference", reference == "REF-00012345")
        check("after Final Submit the entry sheet is no longer a recovery target",
              driver.portal_code is None)
        before = len(STATE.requests)
        driver.reopen_current_page()
        check("reopen after Final Submit does not navigate back to the entry sheet",
              len(STATE.requests) == before)
        driver.open_records("S1")
        check("records read back", driver.read_recorded("E001") == "17"
              and driver.read_recorded("E005") is None)
    check("trace.zip written on stop", driver.trace_saved == trace and trace.is_file())
    with zipfile.ZipFile(trace) as archive:
        names = archive.namelist()
        blob = b"".join(archive.read(n) for n in names)
    check("trace holds no password: recording paused for both sign-ins",
          b"portal123" not in blob and b"examcell" in blob)
    check("trace chunks merged for the viewer (one .trace per chunk, marker entry)",
          {"trace.trace", "1-trace.trace", "1-trace.network", TRACE_MARKER} <= set(names)
          and not list(trace.parent.glob("trace.part*.zip")))

    bad = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC, action_timeout_ms=5000)
    with bad:
        try:
            bad.login("examcell", "wrong")
            check("rejected sign-in raises PortalError", False)
        except PortalError as exc:
            check("rejected sign-in reports the portal message", "Invalid User ID" in str(exc))
    bad.stop()
    check("stop() is idempotent and never raises", bad.page is None)


@section
def driver_dynamic_ids_heal():
    STATE.reset(page_size=3, dynamic=True)
    heals = []
    video_dir = WORK / "video-test"
    driver = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC, action_timeout_ms=5000,
                          on_heal=lambda *a: heals.append(a), video_dir=video_dir)
    with driver:
        driver.login("examcell", "portal123")
        healed = {h[0]: h for h in heals}
        check("dynamic login: username found by label (index 2)",
              healed.get("username_input", (None, None, None))[2] == 2)
        check("dynamic login: password and submit healed",
              "password_input" in healed and "login_submit" in healed)
        heals.clear()
        driver.open_entry_page("S1")
        check("dynamic entry table found via class fallback",
              any(h[0] == "entry_table" for h in heals))
        driver.fill_marks("E001", "11")
        driver.fill_marks("E002", "12")
        check("dynamic inputs filled via the xpath fallback",
              driver.read_marks("E001") == "11" and driver.read_marks("E002") == "12")
        check("marks_input heal reported once for the page",
              sum(1 for h in heals if h[0] == "marks_input") == 1
              and [h for h in heals if h[0] == "marks_input"][0][2] == 3)
        driver.save_and_next()
        check("dynamic Save & Next found by text", driver.page_number == 2
              and STATE.drafts.get("E002") == "12")
        check("heals are reported again after a new page load",
              sum(1 for h in heals if h[0] == "marks_input") == 1
              and sum(1 for h in heals if h[0] == "next_page") == 1)
        driver.fill_marks("E004", "14")
        check("second page heal reported", sum(1 for h in heals if h[0] == "marks_input") == 2)
    check("video.webm written on stop", driver.video_saved is not None
          and (video_dir / "video.webm").is_file())


# =============================================================================
# Runner (full engine runs against the fixture)
# =============================================================================
@section
def runner_live_run_with_chaos():
    STATE.reset(page_size=3, dynamic=True)
    STATE.records["E003"] = "15"     # already on the portal: verified, not retyped
    # First save attempt hits a 503, the retry finds the session expired.
    STATE.rules += [("POST", "/entry/S1/save", "503"), ("POST", "/entry/S1/save", "expire")]
    marks = {"E001": "12", "E002": "AB", "E003": "15", "E004": "9", "E005": "18.5",
             "E006": "0", "E007": "20", "E099": "10"}
    batch = make_batch(status=BatchStatus.SUBMITTING, marks=marks)
    run = make_run(batch, mode=RunMode.LIVE)
    profile_id = profiles.get_active(DB).id
    settings_store.update(DB, {"automation_video": "true"})
    started = time.monotonic()
    runner.execute_run(run.id)
    settings_store.update(DB, {"automation_video": "false"})
    DB.expire_all()
    run = DB.get(AutomationRun, run.id)
    events = events_of(run.id)
    actions = [e.action for e in events]
    print(f"     run took {time.monotonic() - started:.1f}s, status {run.status}: "
          f"{run.error_message[:300]}", flush=True)
    check("live run with a record missing from the sheet ends PARTIAL, not COMPLETED",
          run.status == RunStatus.PARTIAL and run.failure_count == 0
          and run.portal_reference == "REF-00012345")
    check("counts: 7 ok, 1 already done, 1 skipped",
          (run.success_count, run.already_done_count, run.skipped_count) == (7, 1, 1))
    check("three portal pages walked", run.page_count == 3)
    check("portal.page events carry {page, of}",
          [json.loads(e.meta)["page"] for e in events if e.action == "portal.page"] == [1, 2, 3]
          and all(json.loads(e.meta)["of"] == 3 for e in events if e.action == "portal.page"))
    check("503 logged as portal.transient_error and retried",
          "portal.transient_error" in actions and run.retry_count >= 2)
    check("expired session recovered once", run.relogin_count == 1 and "portal.relogin" in actions)
    redo = [e for e in events if e.action == "row.retry"]
    check("unsaved rows of the page re-entered after recovery",
          len(redo) >= 2 and all(json.loads(e.meta)["attempt"] >= 2 for e in redo))
    check("drafts survived: portal recorded every value",
          STATE.records == {"E001": "12", "E002": "AB", "E003": "15", "E004": "9",
                            "E005": "18.5", "E006": "0", "E007": "20"})
    check("final submit clicked exactly once", STATE.submits == 1)
    healed = [json.loads(e.meta) for e in events if e.action == "locator.healed"]
    check("heals logged with element/candidate/index/source",
          healed and all({"element", "candidate", "index", "source"} <= set(h) for h in healed)
          and run.heal_count == len(healed))
    check("row events carry duration_ms",
          all(e.duration_ms > 0 for e in events if e.action in ("row.fill", "row.already_done")))
    check("run telemetry recorded",
          run.duration_ms > 0 and run.avg_row_ms > 0 and run.p95_row_ms >= run.avg_row_ms)
    check("profile and channel stamped on the run",
          run.profile_id == profile_id and run.profile_name and run.channel == "engine")
    check("heartbeat and worker id set", run.heartbeat_at is not None and run.worker_id)
    run_dir = SCREENSHOT_DIR / f"run-{run.id}"
    check("trace.zip saved in the run folder",
          run.trace_file == "trace.zip" and (run_dir / "trace.zip").is_file())
    with zipfile.ZipFile(run_dir / "trace.zip") as archive:
        names = archive.namelist()
        blob = b"".join(archive.read(n) for n in names)
    check("run trace never holds the portal password, even across the relogin",
          b"portal123" not in blob and TRACE_MARKER in names)
    check("run trace merges the chunks recorded before and after the relogin",
          "trace.trace" in names and "1-trace.trace" in names
          and not list(run_dir.glob("trace.part*.zip")))
    check("video.webm saved in the run folder",
          run.video_file == "video.webm" and (run_dir / "video.webm").is_file())
    rec = json.loads(run.reconciliation)
    check("reconciliation matched every submitted record",
          rec["checked"] == 7 and rec["matched"] == 7 and rec["mismatched"] == []
          and rec["missing"] == [] and "at" in rec)
    check("run.reconcile event and RUN_RECONCILED audit",
          "run.reconcile" in actions
          and DB.query(AuditLog).filter(AuditLog.action == "RUN_RECONCILED").count() == 1)
    DB.refresh(batch)
    check("batch is PARTIALLY_FAILED: one submittable record never reached the portal",
          batch.status == BatchStatus.PARTIALLY_FAILED)
    rows = {r.raw_enrollment: r for r in batch.rows}
    check("submitted rows confirmed", rows["E001"].final_status == RowStatus.SUBMITTED
          and rows["E001"].portal_confirmed)
    check("row not on the portal is skipped, not marked submitted",
          rows["E099"].final_status == RowStatus.READY and not rows["E099"].portal_confirmed
          and rows["E099"].portal_message == "Not present on the portal sheet."
          and any(e.action == "row.skip" and e.batch_row_id == rows["E099"].id for e in events))
    order = json.loads(run.scope_row_ids)
    check("scope kept in processing order with the missing row last",
          order[-1] == rows["E099"].id and sorted(order) == sorted(r.id for r in batch.rows)
          and run.checkpoint_index == len(order))
    check("event vocabulary is the spec's",
          set(actions) <= {"run.start", "browser.launch", "portal.login", "portal.relogin",
                           "portal.open_entry", "portal.page", "row.fill", "row.already_done",
                           "row.skip", "row.fail", "row.retry", "locator.healed",
                           "portal.transient_error", "portal.preview", "portal.submit",
                           "run.reconcile", "run.finish"}
          and actions[0] == "run.start" and actions[-1] == "run.finish")
    check("sequence numbers are contiguous",
          [e.sequence for e in events] == list(range(1, len(events) + 1)))
    summary = {e.action: e for e in events if e.action in ("run.start", "run.finish")}
    check("summary events carry no whole-run duration (it is on the run row)",
          summary["run.finish"].duration_ms == 0 and summary["run.start"].duration_ms == 0
          and json.loads(summary["run.finish"].meta)["run_duration_ms"] == run.duration_ms)
    submits = [e for e in events if e.action == "portal.submit"]
    check("click marker committed before the Final Submit result",
          [json.loads(e.meta)["stage"] for e in submits] == ["click", "done"]
          and submits[0].sequence < submits[1].sequence
          and len(json.loads(submits[0].meta)["row_ids"]) == 7)
    preview = next(e for e in events if e.action == "portal.preview")
    check("confirmation page checked against the approved marks before submitting",
          preview.status == "SUCCESS" and json.loads(preview.meta)["listed"] == 7
          and json.loads(preview.meta)["approved"] == 7
          and json.loads(preview.meta)["unknown"] == 0)
    DB.refresh(profiles.get_active(DB))
    stats = json.loads(profiles.get_active(DB).heal_stats)
    check("profile heal_stats updated from the run", stats.get("marks_input"))
    check("heals through the profile's own fallbacks record no AI provenance",
          "_ai_suggestions" not in stats)

    STATE.records["E004"] = "8"
    STATE.records.pop("E006")
    result = runner.reconcile_run(run.id, user_id=USER.id)
    check("reconcile_run reports a changed and a missing record",
          result["matched"] == 5 and result["mismatched"] == [
              {"enrollment": "E004", "expected": "9", "found": "8"}]
          and result["missing"] == ["E006"])
    DB.expire_all()
    check("reconcile_run stored the result and flagged rows",
          json.loads(DB.get(AutomationRun, run.id).reconciliation)["matched"] == 5
          and not DB.get(BatchRow, rows["E004"].id).portal_confirmed)
    flagged = [DB.get(BatchRow, rows[e].id) for e in ("E004", "E006")]
    run = DB.get(AutomationRun, run.id)
    check("reconcile mismatches become FAILED rows with row.fail events (retryable)",
          all(r.final_status == RowStatus.FAILED for r in flagged)
          and run.failure_count == 2 and run.status == RunStatus.PARTIAL
          and sorted(e.batch_row_id for e in events_of(run.id) if e.action == "row.fail"
                     and json.loads(e.meta or "{}").get("stage") == "reconcile")
          == sorted(r.id for r in flagged))
    check("reconcile mismatches keep the batch PARTIALLY_FAILED",
          DB.get(UploadBatch, batch.id).status == BatchStatus.PARTIALLY_FAILED)
    STATE.records.update({"E004": "9", "E006": "0"})
    again = runner.reconcile_run(run.id, user_id=USER.id)
    DB.expire_all()
    check("a later reconcile that finds the values confirms the flagged rows again",
          again["checked"] == 7 and again["matched"] == 7
          and all(DB.get(BatchRow, r.id).final_status == RowStatus.SUBMITTED
                  and DB.get(BatchRow, r.id).portal_confirmed for r in flagged))
    check("reconcile_run refuses a dry run",
          _raises(lambda: runner.reconcile_run(make_run(batch, status=RunStatus.COMPLETED).id),
                  PortalError))


@section
def runner_dry_run_and_idempotency():
    STATE.reset(page_size=0)
    batch = make_batch(marks={"E001": "5", "E002": "6", "E003": "7"})
    run = make_run(batch)
    runner.execute_run(run.id)
    DB.expire_all()
    run = DB.get(AutomationRun, run.id)
    actions = [e.action for e in events_of(run.id)]
    check("single-page dry run completed", run.status == RunStatus.COMPLETED and run.page_count == 1)
    check("dry run stops before final submit",
          "run.dry_stop" in actions and "portal.submit" not in actions and STATE.submits == 0)
    DB.refresh(batch)
    check("batch advanced to DRY_RUN_PASSED", batch.status == BatchStatus.DRY_RUN_PASSED)
    STATE.records.update(STATE.drafts)   # as if the sheet had been submitted earlier
    again = make_run(batch)
    runner.execute_run(again.id)
    DB.expire_all()
    again = DB.get(AutomationRun, again.id)
    check("second run verifies instead of retyping",
          again.already_done_count == 3 and again.success_count == 3)
    before = len(events_of(again.id))
    runner.execute_run(again.id)
    DB.expire_all()
    check("finished runs are not executed again",
          DB.get(AutomationRun, again.id).status == RunStatus.COMPLETED
          and len(events_of(again.id)) == before)


@section
def runner_circuit_breaker_and_cancel():
    STATE.reset(page_size=3)
    broken = PortalProfile(name="Broken inputs", source="manual", is_active=True,
                           spec=json.dumps({"elements": {"marks_input": ["input.nope"]}}))
    builtin = profiles.get_active(DB)
    builtin.is_active = False
    DB.add(broken)
    DB.commit()
    settings_store.update(DB, {"automation_circuit_breaker": "2",
                               "automation_retry_attempts": "1"})
    try:
        batch = make_batch(marks={"E001": "1", "E002": "2", "E003": "3", "E004": "4"})
        run = make_run(batch)
        runner.execute_run(run.id)
        DB.expire_all()
        run = DB.get(AutomationRun, run.id)
        events = events_of(run.id)
        check("circuit breaker stops the run as FAILED",
              run.status == RunStatus.FAILED and "circuit breaker" in run.error_message)
        check("run.circuit_open event logged",
              any(e.action == "run.circuit_open" for e in events))
        check("remaining rows untouched for a resume",
              run.checkpoint_index == 2 and run.failure_count == 2
              and len(json.loads(run.scope_row_ids)) - run.checkpoint_index == 2
              and all(r.portal_message == "" for r in batch.rows
                      if r.raw_enrollment in ("E003", "E004")))
        check("no preview after the circuit opened",
              not any(e.action == "portal.preview" for e in events))
        check("run used the active custom profile", run.profile_name == "Broken inputs")
    finally:
        broken.is_active = False
        builtin.is_active = True
        DB.commit()
        settings_store.update(DB, {"automation_circuit_breaker": "5",
                                   "automation_retry_attempts": "4"})

    one_page = json.loads(json.dumps(profiles.BUILTIN_SPEC))
    one_page["flow"]["max_pages"] = 1
    limited = PortalProfile(name="One page only", source="manual", is_active=True,
                            spec=json.dumps(one_page))
    builtin.is_active = False
    DB.add(limited)
    DB.commit()
    try:
        batch = make_batch(marks={"E001": "1", "E005": "5"})
        run = make_run(batch)
        runner.execute_run(run.id)
        DB.expire_all()
        run = DB.get(AutomationRun, run.id)
        events = events_of(run.id)
        unreached = next(r for r in batch.rows if r.raw_enrollment == "E005")
        check("flow.max_pages stops the walk; rows beyond it FAIL (not reached), not skip",
              run.page_count == 1 and run.skipped_count == 0 and run.success_count == 1
              and run.failure_count == 1 and run.status == RunStatus.PARTIAL
              and unreached.final_status == RowStatus.FAILED
              and "Not reached" in unreached.portal_message
              and any(e.action == "portal.page" and e.status == "WARNING" for e in events)
              and any(e.action == "row.fail" and e.batch_row_id == unreached.id
                      for e in events))
    finally:
        limited.is_active = False
        builtin.is_active = True
        DB.commit()

    batch = make_batch(marks={"E001": "1", "E002": "2"})
    run = make_run(batch, cancel_requested=True)
    runner.execute_run(run.id)
    DB.expire_all()
    run = DB.get(AutomationRun, run.id)
    check("cancel before the first record stops the run",
          run.status == RunStatus.CANCELLED and run.checkpoint_index == 0
          and any(e.action == "run.cancelled" for e in events_of(run.id)))


@section
def diagnostics_report():
    STATE.reset(page_size=3, dynamic=True)
    report = diagnostics.test_profile(DB, profiles.get_active(DB))
    elements = report["elements"]
    check("profile test passes on the dynamic portal", report["ok"] is True)
    check("steps reported", [s["name"] for s in report["steps"]]
          == ["Launch browser", "Sign in", "Open marks sheet"])
    check("healed elements report their fallback index",
          elements["marks_input"]["ok"] and elements["marks_input"]["index"] == 3)
    check("next page found on page 1", elements["next_page"]["ok"] is True)
    check("later-only elements are not checked (ok = null)",
          all(elements[k]["ok"] is None for k in ("final_submit", "confirm_table",
                                                   "success_banner", "records_row",
                                                   "error_page", "login_error")))
    check("duration reported", report["duration_ms"] > 0)
    STATE.reset(page_size=0)
    single = diagnostics.test_profile(DB, profiles.get_active(DB))
    check("single-page sheet: next_page/page_indicator are notes, not failures",
          single["ok"] and single["elements"]["next_page"]["ok"] is None
          and single["elements"]["page_indicator"]["ok"] is None)
    settings_store.update(DB, {"portal_password": "wrong"})
    failed = diagnostics.test_profile(DB, profiles.get_active(DB))
    settings_store.update(DB, {"portal_password": "portal123"})
    check("a failed sign-in fails the test with the reason",
          failed["ok"] is False and "rejected" in failed["steps"][-1]["detail"])


# =============================================================================
# Engine fixes: checkpoint, confirmation check, restore, cancel, submit outcome
# =============================================================================
def set_cancel(run_id: int) -> None:
    db = SessionLocal()
    try:
        db.query(AutomationRun).filter(AutomationRun.id == run_id).update(
            {"cancel_requested": True})
        db.commit()
    finally:
        db.close()


def cancel_after_rows(count: int):
    """Request cancel once `count` records were processed. Returns undo()."""
    original = runner.RunExecution._process_row
    seen = {"n": 0}

    def patched(self, row):
        original(self, row)
        seen["n"] += 1
        if seen["n"] == count:
            set_cancel(self.run.id)

    runner.RunExecution._process_row = patched
    return lambda: setattr(runner.RunExecution, "_process_row", original)


def run_once(batch: UploadBatch, mode=RunMode.DRY_RUN, **fields) -> AutomationRun:
    run = make_run(batch, mode=mode, **fields)
    runner.execute_run(run.id)
    DB.expire_all()
    return DB.get(AutomationRun, run.id)


def rows_of(batch: UploadBatch) -> dict:
    DB.expire_all()
    return {r.raw_enrollment: r for r in DB.get(UploadBatch, batch.id).rows}


def batch_status(batch: UploadBatch) -> str:
    DB.expire_all()
    return DB.get(UploadBatch, batch.id).status


def meta(event) -> dict:
    return json.loads(event.meta or "{}")


@section
def checkpoint_counts_only_saved_rows():
    # ENG-01: single page; the values typed before a cancel are saved once first.
    STATE.reset(page_size=0)
    batch = make_batch(marks={"E001": "4", "E002": "5", "E003": "6", "E004": "7"})
    undo = cancel_after_rows(2)
    try:
        run = run_once(batch)
    finally:
        undo()
    events = events_of(run.id)
    check("cancel saves the typed values once; the checkpoint then covers them",
          run.status == RunStatus.CANCELLED and run.processed_rows == 2
          and run.checkpoint_index == 2 and STATE.drafts == {"E001": "4", "E002": "5"}
          and any(e.action == "portal.page" and meta(e).get("saved") == 2 for e in events))
    check("the save on cancel is neither a preview event nor a submit",
          not any(e.action in ("portal.preview", "portal.submit") for e in events)
          and STATE.submits == 0)

    STATE.reset(page_size=0)
    STATE.rules.append(("POST", "/entry/S1/preview", "503"))
    batch = make_batch(marks={"E001": "4", "E002": "5", "E003": "6"})
    undo = cancel_after_rows(2)
    try:
        run = run_once(batch)
    finally:
        undo()
    ordered = [r.id for r in sorted(batch.rows, key=lambda r: r.row_number)]
    check("values typed but never saved are not counted in the checkpoint",
          run.status == RunStatus.CANCELLED and run.processed_rows == 2
          and run.checkpoint_index == 0 and STATE.drafts == {})
    check("so a resume (scope[checkpoint:]) enters them again",
          json.loads(run.scope_row_ids)[run.checkpoint_index:] == ordered)

    # Paginated: the checkpoint moves when a page is saved, not per record.
    STATE.reset(page_size=3)
    STATE.hooks["/entry/S1/save"] = \
        lambda form: STATE.rules.append(("POST", "/entry/S1/save", "503"))
    batch = make_batch(marks={"E001": "4", "E002": "5", "E004": "6", "E007": "7"})
    undo = cancel_after_rows(3)
    try:
        run = run_once(batch)
    finally:
        undo()
    check("paginated: checkpoint stops at the last saved page (2), not at 3 processed",
          run.status == RunStatus.CANCELLED and run.processed_rows == 3
          and run.checkpoint_index == 2 and STATE.drafts == {"E001": "4", "E002": "5"})


@section
def confirmation_check_guards_final_submit():
    # ENG-02: a rejected batch's draft is still on the sheet.
    STATE.reset(page_size=0)
    make_batch(status=BatchStatus.REJECTED, marks={"E006": "11.5"})
    STATE.drafts["E006"] = "11.5"
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "4"})
    make_run(batch, status=RunStatus.COMPLETED)  # its clean dry run
    run = run_once(batch, mode=RunMode.LIVE)
    preview = next(e for e in events_of(run.id) if e.action == "portal.preview")
    check("an unapproved draft on the confirmation page blocks Final Submit",
          run.status == RunStatus.FAILED and STATE.submits == 0
          and "E006" in run.error_message and preview.status == "FAILED"
          and meta(preview)["problems"])
    check("nothing is marked submitted and the batch leaves SUBMITTING",
          all(r.final_status == RowStatus.READY for r in rows_of(batch).values())
          and batch_status(batch) == BatchStatus.DRY_RUN_PASSED)

    # A draft of another approved batch for the same sheet may go with it.
    STATE.reset(page_size=0)
    other = make_batch(status=BatchStatus.DRY_RUN_PASSED, marks={"E005": "7.5"})
    STATE.drafts["E005"] = "7.5"
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "4"})
    make_run(batch, status=RunStatus.COMPLETED)
    run = run_once(batch, mode=RunMode.LIVE)
    check("approved drafts of another batch for the sheet are committed with it",
          run.status == RunStatus.COMPLETED and STATE.submits == 1
          and STATE.records.get("E005") == "7.5")
    other_row = rows_of(other)["E005"]
    check("...and recorded as submitted for their own batch",
          other_row.final_status == RowStatus.SUBMITTED and other_row.portal_confirmed
          and batch_status(other) == BatchStatus.COMPLETED
          and batch_status(batch) == BatchStatus.COMPLETED)

    # A value of this run is missing from the confirmation page.
    STATE.reset(page_size=0)
    STATE.hooks["/entry/S1/preview"] = lambda form: STATE.drafts.pop("E002", None)
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "4"})
    make_run(batch, status=RunStatus.COMPLETED)
    run = run_once(batch, mode=RunMode.LIVE)
    check("a value missing from the confirmation page blocks Final Submit",
          run.status == RunStatus.FAILED and STATE.submits == 0
          and "E002 is missing" in run.error_message)

    # A dry run reports the same problems and does not pass.
    STATE.reset(page_size=0)
    STATE.drafts["E007"] = "13.5"
    batch = make_batch(marks={"E001": "3"})
    run = run_once(batch)
    check("a dry run with an unknown record on the confirmation page FAILS, no pass",
          run.status == RunStatus.FAILED and "E007" in run.error_message
          and batch_status(batch) == BatchStatus.APPROVED)

    # Marks already on record (entered by hand, or by a batch this database
    # no longer has) are re-saved with the page; committing them again
    # changes nothing, so they do not block Final Submit.
    STATE.reset(page_size=0)
    STATE.records["E007"] = "13"
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3"})
    make_run(batch, status=RunStatus.COMPLETED)
    settings_store.update(DB, {"automation_video": "true"})
    try:
        run = run_once(batch, mode=RunMode.LIVE)
    finally:
        settings_store.update(DB, {"automation_video": "false"})
    preview = next(e for e in events_of(run.id) if e.action == "portal.preview")
    folder = SCREENSHOT_DIR / f"run-{run.id}"
    check("a listed value equal to the portal's own record does not block Final Submit",
          run.status == RunStatus.COMPLETED and STATE.submits == 1
          and meta(preview)["on_record"] == 1 and STATE.records["E007"] == "13"
          and STATE.records["E001"] == "3")
    check("the records are read in a second tab that leaves no extra video behind",
          sorted(f.name for f in folder.glob("*.webm")) == ["video.webm"]
          and run.video_file == "video.webm")

    STATE.reset(page_size=0)
    STATE.records["E007"] = "13"
    STATE.drafts["E007"] = "14"
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3"})
    make_run(batch, status=RunStatus.COMPLETED)
    run = run_once(batch, mode=RunMode.LIVE)
    check("a draft that differs from the portal's record still blocks Final Submit",
          run.status == RunStatus.FAILED and STATE.submits == 0
          and "E007 shows '14'" in run.error_message and "on record: '13'" in run.error_message)


@section
def failed_records_are_restored_and_block_submit():
    # ENG-03 / ENG-10: the portal rounds 12.5 to 13 when the field loses focus.
    STATE.reset(page_size=0)
    STATE.blur_script = ("if (/^\\d+\\.\\d+$/.test(this.value)) "
                         "this.value = String(Math.round(Number(this.value)))")
    settings_store.update(DB, {"automation_retry_attempts": "2"})
    try:
        batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "12.5", "E002": "7"})
        run = run_once(batch, mode=RunMode.LIVE)
        rows = rows_of(batch)
        check("a value the portal changes fails the record",
              rows["E001"].final_status == RowStatus.FAILED
              and "'13'" in rows["E001"].portal_message)
        check("its field is put back, so the changed value is never saved",
              "E001" not in STATE.drafts and STATE.drafts.get("E002") == "7")
        check("a live run with a failed record stops at the confirmation page",
              run.status == RunStatus.PARTIAL and STATE.submits == 0
              and "not clicked" in run.error_message)
        check("...and gives the batch back (no longer SUBMITTING)",
              batch_status(batch) == BatchStatus.APPROVED)

        STATE.reset(page_size=0)
        STATE.blur_script = ("this.value = this.value === '' ? '0' : "
                             "String(Math.round(Number(this.value)))")
        batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "12.5", "E002": "7"})
        run = run_once(batch, mode=RunMode.LIVE)
        events = events_of(run.id)
        check("if the field cannot be put back, the run stops before saving anything",
              run.status == RunStatus.FAILED and "could not be put back" in run.error_message
              and STATE.drafts == {} and STATE.submits == 0
              and not any(e.action == "portal.preview" for e in events)
              and not any(p == "/entry/S1/preview" for _, p in STATE.requests))
    finally:
        settings_store.update(DB, {"automation_retry_attempts": "4"})


@section
def cancel_is_honoured_up_to_final_submit():
    # ENG-04: cancel while the last record is entered.
    STATE.reset(page_size=0)
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "4"})
    make_run(batch, status=RunStatus.COMPLETED)
    undo = cancel_after_rows(2)
    try:
        run = run_once(batch, mode=RunMode.LIVE)
    finally:
        undo()
    check("cancel during the last record: no preview and no Final Submit",
          run.status == RunStatus.CANCELLED and STATE.submits == 0
          and run.checkpoint_index == 2
          and not any(e.action == "portal.preview" for e in events_of(run.id)))
    check("a cancelled live run gives the batch back",
          batch_status(batch) == BatchStatus.DRY_RUN_PASSED)

    # Cancel while the confirmation page loads: checked right before the click.
    STATE.reset(page_size=0)
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3"})
    run = make_run(batch, mode=RunMode.LIVE)
    STATE.hooks["/entry/S1/preview"] = lambda form: set_cancel(run.id)
    runner.execute_run(run.id)
    DB.expire_all()
    run = DB.get(AutomationRun, run.id)
    check("cancel after the preview stops right before Final Submit",
          run.status == RunStatus.CANCELLED and STATE.submits == 0
          and any(e.action == "portal.preview" for e in events_of(run.id)))

    # Cancel stops a retry loop instead of waiting out every attempt.
    STATE.reset(page_size=0)
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3"})
    run = make_run(batch, mode=RunMode.LIVE)
    STATE.rules += [("POST", "/entry/S1/preview", "503")] * 3
    STATE.on_rule = lambda method, path, action: set_cancel(run.id)
    runner.execute_run(run.id)
    DB.expire_all()
    run = DB.get(AutomationRun, run.id)
    previews = sum(1 for m, p in STATE.requests if p == "/entry/S1/preview")
    check("cancel during retries stops them (1 preview attempt, not 4)",
          run.status == RunStatus.CANCELLED and STATE.submits == 0 and previews == 1)
    check("values that could not be saved are not counted (a resume enters them again)",
          run.checkpoint_index == 0 and any(
              e.action == "portal.page" and e.status == "WARNING" and "A resume" in e.message
              for e in events_of(run.id)))


@section
def final_submit_outcome_unknown():
    # ENG-05: the portal commits but shows no confirmation.
    STATE.reset(page_size=0)
    STATE.submit_mode = "no_banner"
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "AB"})
    run = run_once(batch, mode=RunMode.LIVE)
    stages = [meta(e)["stage"] for e in events_of(run.id) if e.action == "portal.submit"]
    check("a failure after the click is recorded as 'outcome unknown', not a plain failure",
          stages == ["click", "unknown"] and STATE.submits == 1)
    check("reading the records back settles it: committed, so COMPLETED",
          run.status == RunStatus.COMPLETED and run.error_message == ""
          and all(r.final_status == RowStatus.SUBMITTED and r.portal_confirmed
                  for r in rows_of(batch).values())
          and batch_status(batch) == BatchStatus.COMPLETED)
    reconcile = [e for e in events_of(run.id) if e.action == "run.reconcile"]
    check("the read-back event times only the read-back, not the whole run",
          len(reconcile) == 1 and reconcile[0].duration_ms < run.duration_ms)

    STATE.reset(page_size=0)
    STATE.submit_mode = "503"
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "4"})
    run = run_once(batch, mode=RunMode.LIVE)
    rows = rows_of(batch)
    check("...not committed: the records are FAILED, so they can be retried",
          run.status == RunStatus.PARTIAL and run.failure_count == 2 and STATE.submits == 1
          and all(r.final_status == RowStatus.FAILED for r in rows.values()))
    check("...and the batch is not left SUBMITTING",
          batch_status(batch) == BatchStatus.APPROVED)

    # A worker that died after the click.
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E003": "5"})
    make_run(batch, status=RunStatus.COMPLETED)
    run = make_run(batch, mode=RunMode.LIVE, status=RunStatus.RUNNING,
                   heartbeat_at=utcnow() - timedelta(minutes=5), worker_id="dead-host:1:1")
    row_id = batch.rows[0].id
    DB.add(AutomationEvent(run_id=run.id, sequence=1, action="portal.submit", status="INFO",
                           message="Clicking Final Submit.",
                           meta=json.dumps({"stage": "click", "row_ids": [row_id],
                                            "other_row_ids": []})))
    DB.commit()
    check("recovery interrupts the run", run.id in queue.recover_interrupted(DB))
    DB.expire_all()
    row = DB.get(BatchRow, row_id)
    check("rows of a clicked Final Submit become SUBMITTED but unconfirmed",
          row.final_status == RowStatus.SUBMITTED and not row.portal_confirmed)
    check("and the batch is PARTIALLY_FAILED, never back to DRY_RUN_PASSED",
          batch_status(batch) == BatchStatus.PARTIALLY_FAILED)


@section
def portal_validation_rejections():
    # ENG-09: Save & Next rejected (25 > 20) re-renders the same page with HTTP 400.
    STATE.reset(page_size=3)
    batch = make_batch(marks={"E001": "4", "E002": "25", "E004": "6"})
    run = run_once(batch)
    rows, events = rows_of(batch), events_of(run.id)
    check("a rejected Save & Next fails the record the portal names",
          rows["E002"].final_status == RowStatus.FAILED
          and "rejected" in rows["E002"].portal_message
          and any(e.action == "row.fail" and meta(e).get("stage") == "validation"
                  for e in events))
    check("the page is saved again without it and the walk moves on (no 50-page loop)",
          run.page_count == 2 and STATE.drafts == {"E001": "4", "E004": "6"}
          and run.success_count == 2 and run.failure_count == 1
          and not any(e.action == "row.skip" for e in events))
    check("the dry run is PARTIAL and does not pass the batch",
          run.status == RunStatus.PARTIAL and batch_status(batch) == BatchStatus.APPROVED)

    STATE.reset(page_size=0)
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "4", "E002": "21"})
    run = run_once(batch, mode=RunMode.LIVE)
    check("a rejected Save & Preview fails the record; the live run does not submit",
          run.status == RunStatus.PARTIAL and STATE.submits == 0
          and rows_of(batch)["E002"].final_status == RowStatus.FAILED
          and STATE.drafts == {"E001": "4"} and run.failure_count == 1
          and batch_status(batch) == BatchStatus.APPROVED)

    STATE.reset(page_size=0)
    STATE.records["E003"] = "30"     # a value already on the portal it now refuses
    batch = make_batch(marks={"E001": "4"})
    run = run_once(batch)
    previews = sum(1 for m, p in STATE.requests if p == "/entry/S1/preview")
    check("a rejection naming no record of the run fails the run once (no loop)",
          run.status == RunStatus.FAILED and "E003" in run.error_message and previews == 1)

    STATE.reset(page_size=3)
    driver = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC, action_timeout_ms=5000)
    with driver:
        driver.login("examcell", "portal123")
        driver.open_entry_page("S1")
        STATE.rules.append(("POST", "/entry/S1/save", "stay"))
        try:
            driver.save_and_next()
            moved = True
        except PortalError as exc:
            moved = "did not move on" in str(exc)
        check("Save & Next that stays on the same page raises instead of passing",
              moved is True and driver.page_number == 1)
        driver.fill_marks("E001", "99")
        try:
            driver.save_and_next()
            check("validation rejection raises PortalValidationError", False)
        except PortalValidationError as exc:
            check("validation rejection raises PortalValidationError with the message",
                  "E001" in exc.message and driver.page_number == 1)


@section
def batch_state_follows_all_rows():
    STATE.reset(page_size=0)
    # ENG-11: a follow-up run completes its own scope; a parent failure remains.
    batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "3", "E002": "4"})
    rows = rows_of(batch)
    rows["E001"].final_status = RowStatus.FAILED
    DB.commit()
    make_run(batch, status=RunStatus.COMPLETED)
    run = run_once(batch, mode=RunMode.LIVE, scope=[rows["E002"].id])
    check("a follow-up run that completes its scope does not complete the batch",
          run.status == RunStatus.COMPLETED
          and batch_status(batch) == BatchStatus.PARTIALLY_FAILED)

    batch = make_batch(marks={"E001": "3", "E002": "4"})
    first = sorted(batch.rows, key=lambda r: r.row_number)[0]
    run = run_once(batch, scope=[first.id])
    check("a dry run over part of the batch does not set DRY_RUN_PASSED",
          run.status == RunStatus.COMPLETED and batch_status(batch) == BatchStatus.APPROVED)

    # ENG-16: a record that failed earlier and is entered now is not FAILED.
    STATE.reset(page_size=0)
    batch = make_batch(marks={"E001": "3", "E002": "4"})
    rows = rows_of(batch)
    rows["E002"].final_status = RowStatus.FAILED
    DB.commit()
    run = run_once(batch)
    check("a previously FAILED record entered successfully is READY again",
          run.status == RunStatus.COMPLETED
          and rows_of(batch)["E002"].final_status == RowStatus.READY
          and batch_status(batch) == BatchStatus.DRY_RUN_PASSED)
    summary = {e.action: e for e in events_of(run.id)
               if e.action in ("run.start", "run.dry_stop", "run.finish")}
    check("dry-run summary events carry no whole-run duration",
          len(summary) == 3 and all(e.duration_ms == 0 for e in summary.values())
          and meta(summary["run.finish"])["run_duration_ms"] == run.duration_ms > 0)

    # ENG-12: nothing of the scope is on the sheet.
    batch = make_batch(marks={"E099": "3"})
    run = run_once(batch)
    check("a run whose records are all missing from the sheet FAILS",
          run.status == RunStatus.FAILED and "None of the 1 record" in run.error_message)

    # ENG-12: drifted entry_row candidates do not make every record look absent.
    drifted = PortalProfile(name="Drifted rows", source="manual", is_active=True,
                            spec=json.dumps({"elements": {
                                "entry_row": ["tr.gone[data-x='{enrollment}']"]}}))
    builtin = profiles.get_active(DB)
    builtin.is_active = False
    DB.add(drifted)
    DB.commit()
    try:
        STATE.reset(page_size=0)
        batch = make_batch(marks={"E001": "3", "E002": "4"})
        run = run_once(batch)
        check("rows are still found through their marks field when entry_row drifted",
              run.status == RunStatus.COMPLETED and run.success_count == 2
              and run.skipped_count == 0)
    finally:
        drifted.is_active = False
        builtin.is_active = True
        DB.commit()


@section
def ai_healing_is_fenced():
    driver = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC).start()
    try:
        page = driver.page
        page.set_content(
            "<table>"
            "<tr data-enrollment='E1'><td>E1</td><td><input class='m' data-e='E1'></td></tr>"
            "<tr data-enrollment='E2'><td>E2</td><td><input class='m' data-e='E2'></td></tr>"
            "<tr data-enrollment='E3'><td>E3</td><td>debarred</td></tr>"
            "</table><input id='stray' data-e='E3'>"
            "<button id='go'>Lock &amp; Submit</button>")
        elements = {"entry_row": ["tr[data-enrollment='{enrollment}']"],
                    "marks_input": ["#nope_{enrollment}"],
                    "preview_submit": ["#nope-preview"], "final_submit": ["#nope-final"],
                    "next_page": ["#nope-next"], "login_submit": ["#nope-login"]}
        asked = []

        def healer(answers):
            def heal(key, html_text, variables):
                asked.append((key, dict(variables)))
                return list(answers)
            return heal

        def attempt(resolver, key, **variables):
            try:
                return resolver.resolve(key, wait_ms=0, **variables), ""
            except LocatorNotFound as exc:
                return None, str(exc)

        resolver = locators.LocatorResolver(page, dict(elements), ai_healer=healer(["#go"]))
        results = [attempt(resolver, k)[0] for k in
                   ("preview_submit", "final_submit", "next_page", "login_submit")]
        check("AI is never asked for buttons that save or submit (preview/final/next/login)",
              asked == [] and results == [None] * 4)

        resolver = locators.LocatorResolver(page, dict(elements),
                                            ai_healer=healer(["table input.m"]))
        found, error = attempt(resolver, "marks_input", enrollment="E1")
        check("the AI is told which record failed",
              asked == [("marks_input", {"enrollment": "E1"})])
        check("an AI locator without {enrollment} is rejected for a per-record field",
              found is None and "does not use {enrollment}" in error)

        resolver = locators.LocatorResolver(page, dict(elements), ai_healer=healer(
            ["input.m[data-e='{enrollment}'], input#stray"]))
        found, error = attempt(resolver, "marks_input", enrollment="E1")
        check("an AI locator matching more than one element is rejected",
              found is None and "matches 2 elements" in error)

        resolver = locators.LocatorResolver(page, dict(elements), ai_healer=healer(
            ["input[data-e='{enrollment}']"]))
        found, error = attempt(resolver, "marks_input", enrollment="E3")
        check("an AI locator outside the record's row is rejected",
              found is None and "outside this record's entry_row" in error)

        asked.clear()
        resolver = locators.LocatorResolver(page, dict(elements), ai_healer=healer(
            ["input[data-e='{enrollment}']"]))
        first, _ = attempt(resolver, "marks_input", enrollment="E1")
        second, _ = attempt(resolver, "marks_input", enrollment="E2")
        third, error = attempt(resolver, "marks_input", enrollment="E3")
        check("a valid AI locator is used and re-checked for every record",
              first is not None and first.get_attribute("data-e") == "E1"
              and second is not None and second.get_attribute("data-e") == "E2"
              and third is None and "outside" in error)
        check("the AI is asked at most once per element per run", len(asked) == 1)

        asked.clear()
        resolver = locators.LocatorResolver(page, {
            "entry_row": ["tr[data-enrollment='{enrollment}']"],
            "marks_input": ["tr[data-enrollment='{enrollment}'] input.m"]},
            ai_healer=healer(["#stray"]))
        ok_row, _ = attempt(resolver, "marks_input", enrollment="E1")
        missing, error = attempt(resolver, "marks_input", enrollment="E3")
        check("a field the profile finds for other records is not sent to AI when one "
              "record lacks it", ok_row is not None and missing is None and asked == []
              and "missing for this record only" in error)
    finally:
        driver.stop()


@section
def ai_requests_are_bounded():
    # ENG-17 / mandated 2: one bounded attempt, the record named, template restored.
    calls = {}
    original_call = ai_service._call

    def fake_call(db, **kwargs):
        calls.update(kwargs)

        class Answer:
            candidates = ["tr[data-enrollment='E001'] input", "#m_E001", "bad {x}"]
        return Answer()

    ai_service._call = fake_call
    try:
        got = ai_service.suggest_locator(DB, "marks_input", "Marks of {enrollment}",
                                         "<html></html>", enrollment="E001")
    finally:
        ai_service._call = original_call
    check("the locator request is one attempt bounded at 20 s",
          calls.get("timeout") == 20.0 and calls.get("max_retries") == 0)
    check("the prompt names the record and suggestions come back templated",
          "E001" in calls["content"][0]["text"]
          and got == ["tr[data-enrollment='{enrollment}'] input", "#m_{enrollment}"])

    original_status = ai_service.status
    saved_key = os.environ.get("ANTHROPIC_API_KEY")
    os.environ["ANTHROPIC_API_KEY"] = "test-key-not-used"
    ai_service.status = lambda db: {"available": True, "model": "claude-opus-5-5",
                                    "reason": ""}
    try:
        client, _model = ai_service._client_and_model(DB, timeout=20.0, max_retries=0)
        check("the client is built with that timeout and no retries",
              client.timeout == 20.0 and client.max_retries == 0)
    finally:
        ai_service.status = original_status
        if saved_key is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = saved_key

    batch = make_batch(marks={"E001": "1"})
    run = make_run(batch)
    execution = runner.RunExecution(DB, run)
    execution.settings = runner.EngineSettings.from_values({"automation_ai_heal": "true"})
    original_suggest, deadline = ai_service.suggest_locator, runner.AI_HEAL_DEADLINE_SECONDS
    asked = []

    def slow(db, key, description, html_text, enrollment=""):
        asked.append(enrollment)
        time.sleep(3)
        return ["#late"]

    ai_service.status = lambda db: {"available": True}
    ai_service.suggest_locator = slow
    runner.AI_HEAL_DEADLINE_SECONDS = 0.3
    try:
        heal = execution._ai_healer()
        started = time.monotonic()
        try:
            heal("marks_input", "<html></html>", {"enrollment": "E001"})
            bounded = False
        except PortalError as exc:
            bounded = "no answer within" in str(exc)
        check("a slow AI answer is abandoned at the run's deadline",
              bounded and time.monotonic() - started < 2 and asked == ["E001"])
        try:
            heal("marks_input", "<html></html>", {"enrollment": "E002"})
            again = False
        except PortalError as exc:
            again = "already asked" in str(exc)
        check("the run asks the AI at most once per element, whichever record needs it",
              again and asked == ["E001"])
        DB.expire_all()
        DB.get(AutomationRun, run.id).cancel_requested = False
        DB.commit()
        set_cancel(run.id)
        try:
            heal("records_marks", "<html></html>", {"enrollment": "E002"})
            stopped = False
        except PortalError:
            stopped = True
        check("the AI is not asked once cancel was requested", stopped and asked == ["E001"])
    finally:
        ai_service.status = original_status
        ai_service.suggest_locator = original_suggest
        runner.AI_HEAL_DEADLINE_SECONDS = deadline
        DB.expire_all()
        DB.get(AutomationRun, run.id).status = RunStatus.CANCELLED
        DB.commit()


@section
def artifact_retention():
    check("automation_artifact_keep_runs: default 30, allowed 1-10000",
          DEFAULT_SETTINGS["automation_artifact_keep_runs"] == "30"
          and settings_store.NUMERIC_KEYS["automation_artifact_keep_runs"] == (1, 10000))
    check("engine settings read and clamp it",
          runner.EngineSettings.from_values({}).keep_runs == 30
          and runner.EngineSettings.from_values(
              {"automation_artifact_keep_runs": "0"}).keep_runs == 1
          and runner.EngineSettings.from_values(
              {"automation_artifact_keep_runs": "7"}).keep_runs == 7)

    batch = make_batch(marks={"E001": "1"})

    def with_files(run, marker=True):
        folder = SCREENSHOT_DIR / f"run-{run.id}"
        folder.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(folder / "trace.zip", "w") as archive:
            archive.writestr("trace.trace", "{}")
            if marker:
                archive.writestr(TRACE_MARKER, "{}")
        (folder / "video.webm").write_bytes(b"video")
        (folder / "001-login.png").write_bytes(b"png")
        return folder

    active = make_run(batch, status=RunStatus.RUNNING, heartbeat_at=utcnow(),
                      worker_id="busy-host:1:1", trace_file="trace.zip",
                      video_file="video.webm")
    with_files(active)
    made = [make_run(batch, status=RunStatus.COMPLETED, trace_file="trace.zip",
                     video_file="video.webm") for _ in range(4)]
    folders = [with_files(r, marker=(i != 3)) for i, r in enumerate(made)]
    pruned = runner.prune_artifacts(DB, 2)
    DB.expire_all()
    fresh = {r.id: DB.get(AutomationRun, r.id) for r in made + [active]}
    check("runs outside the newest N lose trace.zip and video.webm, keep screenshots",
          all(not (f / "trace.zip").exists() and not (f / "video.webm").exists()
              and (f / "001-login.png").exists() for f in folders[:2]))
    check("their run rows no longer point at the deleted files",
          all(fresh[r.id].trace_file == "" and fresh[r.id].video_file == "" for r in made[:2]))
    check("the newest N keep their artifacts",
          (folders[2] / "trace.zip").exists() and (folders[2] / "video.webm").exists()
          and fresh[made[2].id].trace_file == "trace.zip")
    check("a trace from before credential-free tracing is deleted at any age",
          not (folders[3] / "trace.zip").exists() and (folders[3] / "video.webm").exists()
          and fresh[made[3].id].trace_file == "" and fresh[made[3].id].video_file != "")
    check("an active run's artifacts are never touched",
          (SCREENSHOT_DIR / f"run-{active.id}" / "trace.zip").exists()
          and active.id not in pruned and made[0].id in pruned)
    fresh[active.id].status = RunStatus.COMPLETED
    DB.commit()

    settings_store.update(DB, {"automation_artifact_keep_runs": "1"})
    try:
        STATE.reset(page_size=0)
        run = run_once(make_batch(marks={"E001": "2"}))
        check("every run prunes with the setting: only the newest run keeps its trace",
              (SCREENSHOT_DIR / f"run-{run.id}" / "trace.zip").exists()
              and not (folders[2] / "trace.zip").exists())
    finally:
        settings_store.update(DB, {"automation_artifact_keep_runs": "30"})


@section
def heal_stats_never_lose_increments():
    profile = profiles.get_active(DB)
    table = PortalProfile.__table__
    DB.execute(table.update().where(table.c.id == profile.id).values(heal_stats="{}"))
    DB.commit()
    first, second = SessionLocal(), SessionLocal()
    try:
        first.get(PortalProfile, profile.id).heal_stats    # both sessions cache the row
        second.get(PortalProfile, profile.id).heal_stats
        profiles.record_heals(first, profile.id, {"marks_input": {"#a": 1}})
        profiles.record_heals(second, profile.id, {"marks_input": {"#a": 1}})
    finally:
        first.close()
        second.close()
    DB.expire_all()
    stats = json.loads(DB.get(PortalProfile, profile.id).heal_stats)
    check("a session holding a stale copy of the profile keeps the other run's counts",
          stats["marks_input"]["#a"] == 2)

    def worker():
        db = SessionLocal()
        try:
            for _ in range(15):
                profiles.record_heals(db, profile.id, {"marks_input": {"#b": 1},
                                                       "next_page": {"text=N": 2}})
        finally:
            db.close()

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    DB.expire_all()
    stats = json.loads(DB.get(PortalProfile, profile.id).heal_stats)
    check("runs finishing together in one process keep every increment",
          stats["marks_input"]["#b"] == 90 and stats["next_page"]["text=N"] == 180
          and stats["marks_input"]["#a"] == 2)
    DB.execute(table.update().where(table.c.id == profile.id).values(heal_stats="{}"))
    DB.commit()


# =============================================================================
# Recovery budget, interrupted saves, re-login count, AI provenance
# =============================================================================
SEVEN = {"E001": "1", "E002": "2", "E003": "3", "E004": "4", "E005": "5", "E006": "6",
         "E007": "7"}


def after_first_save(*rules):
    """Queue portal faults that start once page 1 was saved (drafts stored).

    The rules then hit the redirected load of page 2 and what follows, not
    the sign-in or the first opening of the sheet.
    """
    def hook(_form):
        STATE.hooks.pop("/entry/S1/save", None)
        STATE.rules.extend(rules)
    STATE.hooks["/entry/S1/save"] = hook


def requests_to(method: str, path: str) -> int:
    return sum(1 for m, p in STATE.requests if (m, p) == (method, path))


def with_retry_attempts(attempts: int, body):
    settings_store.update(DB, {"automation_retry_attempts": str(attempts)})
    try:
        return body()
    finally:
        settings_store.update(DB, {"automation_retry_attempts": "4"})


@section
def driver_finishes_an_accepted_save():
    STATE.reset(page_size=3)
    driver = PortalDriver(PORTAL, spec=profiles.BUILTIN_SPEC, action_timeout_ms=5000)
    with driver:
        driver.login("examcell", "portal123")
        driver.open_entry_page("S1")
        driver.fill_marks("E001", "17")
        STATE.rules.append(("GET", "/entry/S1", "503"))   # the page after the save
        check("a save whose next page answers 503 raises TransientPortalError",
              _raises(driver.save_and_next, TransientPortalError))
        check("...and is remembered as accepted: the portal stored the page and redirected",
              driver.has_accepted_save and STATE.drafts == {"E001": "17"}
              and driver.page_number == 1)
        saves = requests_to("POST", "/entry/S1/save")
        check("finishing it loads the next page without posting the page again",
              driver.complete_interrupted_save() is True and driver.page_number == 2
              and driver.has_row("E004") and requests_to("POST", "/entry/S1/save") == saves
              and not driver.has_accepted_save)

        STATE.rules.append(("GET", "/entry/S1", "expire"))
        check("a session lost on the next page also keeps the accepted save",
              _raises(driver.save_and_next, SessionLostError) and driver.has_accepted_save)
        check("finishing it needs a session: SessionLostError, the save stays pending",
              _raises(driver.complete_interrupted_save, SessionLostError)
              and driver.has_accepted_save)
        driver.login("examcell", "portal123")
        check("after signing in it lands on page 3", driver.complete_interrupted_save()
              and driver.page_number == 3 and requests_to("POST", "/entry/S1/save") == saves + 1)

        driver.open_entry_page("S1", 1)
        STATE.rules.append(("POST", "/entry/S1/save", "503"))
        check("a save whose post itself fails is not taken as accepted",
              _raises(driver.save_and_next, TransientPortalError)
              and not driver.has_accepted_save and driver.complete_interrupted_save() is False)
        driver.open_entry_page("S1", 1)
        STATE.rules.append(("POST", "/entry/S1/save", "expire"))
        check("a post redirected to the sign-in page is not taken as accepted",
              _raises(driver.save_and_next, SessionLostError) and not driver.has_accepted_save)
        driver.login("examcell", "portal123")
        driver.open_entry_page("S1", 1)
        STATE.rules += [("POST", "/entry/S1/save", "stay"), ("GET", "/entry/S1", "503")]
        _raises(driver.save_and_next, TransientPortalError)
        check("a redirect back to the same page is not taken as a save: finishing returns "
              "False and the caller saves again",
              driver.complete_interrupted_save() is False and driver.page_number == 1
              and not driver.has_accepted_save)


@section
def recovery_has_its_own_budget():
    # Benchmark S3B: page 1 saved, then its next page and two reloads answer 503.
    # The old engine spent its 2nd (last) attempt on a reload and failed the run.
    STATE.reset(page_size=3)
    after_first_save(*[("GET", "/entry/S1", "503")] * 3)
    run = with_retry_attempts(2, lambda: run_once(make_batch(marks=SEVEN)))
    events = events_of(run.id)
    transient = [meta(e) for e in events if e.action == "portal.transient_error"]
    check("three 503s in a row after a save with only 2 attempts: the run completes",
          run.status == RunStatus.COMPLETED and run.success_count == 7
          and STATE.drafts == SEVEN and STATE.rules == [])
    check("the reloads were recovery tries, not attempts of the step",
          len(transient) == 3 and [t.get("recovery_try") for t in transient] == [None, 2, 3]
          and all(t["step"] == "save the page and open the next one" for t in transient)
          and run.retry_count == 3)
    check("the recovery budget is on run.start", meta(events[0])["recovery_attempts"] == 3)
    check("the saved page was not saved again (one post per page boundary)",
          requests_to("POST", "/entry/S1/save") == 2)
    page2 = [e for e in events if e.action == "portal.page" and meta(e)["page"] == 2]
    check("nothing was typed twice and page 2 says why page 1 was not saved again",
          not any(e.action == "row.retry" for e in events) and len(page2) == 1
          and meta(page2[0]).get("resumed_after_error") is True
          and "was not saved again" in page2[0].message)
    check("the checkpoint covers every record", run.checkpoint_index == 7)

    # Benchmark S3B rep 2: Save & Preview fails, the reload fails, the next
    # preview fails too; 3 attempts are enough when reloads do not use them up.
    STATE.reset(page_size=0)
    STATE.rules.append(("POST", "/entry/S1/preview", "503"))
    fired = {"n": 0}

    def more_faults(method, path, action):
        fired["n"] += 1
        if fired["n"] == 1:
            STATE.rules += [("GET", "/entry/S1", "503"), ("POST", "/entry/S1/preview", "503")]

    STATE.on_rule = more_faults
    run = with_retry_attempts(3, lambda: run_once(make_batch(marks={
        "E001": "4", "E002": "5", "E003": "6"})))
    events = events_of(run.id)
    transient = [meta(e) for e in events if e.action == "portal.transient_error"]
    check("preview 503, reload 503, preview 503 with 3 attempts: the run completes",
          run.status == RunStatus.COMPLETED and requests_to("POST", "/entry/S1/preview") == 3
          and STATE.drafts == {"E001": "4", "E002": "5", "E003": "6"})
    check("one recovery try was logged as such; the reloads re-typed the unsaved values",
          sum(1 for t in transient if t.get("recovery_try")) == 1 and len(transient) == 3
          and sum(1 for e in events if e.action == "row.retry") == 6)

    # Still bounded: a portal that never serves the next page again.
    STATE.reset(page_size=3)
    after_first_save(*[("GET", "/entry/S1", "503")] * 10)
    run = with_retry_attempts(2, lambda: run_once(make_batch(marks=SEVEN)))
    loads = sum(1 for m, p in STATE.requests if (m, p) == ("GET", "/entry/S1"))
    check("an endless run of 503s still ends the run FAILED, naming the step and tries",
          run.status == RunStatus.FAILED
          and "could not be brought back to the sheet in 3 tries" in run.error_message
          and "save the page and open the next one" in run.error_message.lower())
    check("...after 1 load + 3 recovery loads, with the page posted once",
          loads == 1 + 1 + 3 and requests_to("POST", "/entry/S1/save") == 1
          and len(STATE.rules) == 6)
    check("...and the checkpoint stays before the unconfirmed page (a resume verifies it)",
          run.checkpoint_index == 0 and STATE.drafts == {"E001": "1", "E002": "2", "E003": "3"})

    # A cancel during recovery stops it.
    STATE.reset(page_size=3)
    after_first_save(*[("GET", "/entry/S1", "503")] * 10)
    batch = make_batch(marks=SEVEN)
    run = make_run(batch)
    fired = {"n": 0}

    def cancel_on_second(method, path, action):
        fired["n"] += 1
        if fired["n"] == 2:
            set_cancel(run.id)

    STATE.on_rule = cancel_on_second
    with_retry_attempts(2, lambda: runner.execute_run(run.id))
    DB.expire_all()
    run = DB.get(AutomationRun, run.id)
    check("a cancel requested during recovery stops its tries",
          run.status == RunStatus.CANCELLED and fired["n"] == 2)


@section
def every_sign_in_is_a_counted_relogin():
    # The next page expires the session, the page after the sign-in expires it
    # again, then answers 503. The old engine counted none of these sign-ins
    # (the reload after each failed, before the counter moved).
    STATE.reset(page_size=3)
    after_first_save(("GET", "/entry/S1", "expire"), ("GET", "/entry/S1", "expire"),
                     ("GET", "/entry/S1", "503"))
    run = with_retry_attempts(2, lambda: run_once(make_batch(marks=SEVEN)))
    events = events_of(run.id)
    relogins = [e for e in events if e.action == "portal.relogin"]
    sign_ins = requests_to("POST", "/login")
    check("two expiries and a 503 around one save: the run completes",
          run.status == RunStatus.COMPLETED and STATE.drafts == SEVEN)
    check("every sign-in after the first is a portal.relogin and counted",
          sign_ins == 3 and run.relogin_count == 2 and len(relogins) == 2)
    check("relogin events name the step and carry the page",
          all(meta(e)["step"] == "save the page and open the next one"
              and meta(e)["page"] == 1 for e in relogins))
    check("the accepted save was finished after signing in, not posted again",
          requests_to("POST", "/entry/S1/save") == 2
          and not any(e.action == "row.retry" for e in events))

    # The save itself finds the session gone (redirected to the sign-in page,
    # nothing stored); the reload after signing in answers 503.
    STATE.reset(page_size=3)
    STATE.rules.append(("POST", "/entry/S1/save", "expire"))
    STATE.on_rule = lambda method, path, action: (
        STATE.rules.append(("GET", "/entry/S1", "503")) if action == "expire" else None)
    run = with_retry_attempts(2, lambda: run_once(make_batch(marks=SEVEN)))
    events = events_of(run.id)
    check("a sign-in followed by a failed reload is still counted",
          run.status == RunStatus.COMPLETED and run.relogin_count == 1
          and requests_to("POST", "/login") == 2
          and sum(1 for e in events if e.action == "portal.relogin") == 1)
    check("a save redirected to the sign-in page is posted again, with its values "
          "typed again after the reload", STATE.drafts == SEVEN
          and requests_to("POST", "/entry/S1/save") == 3
          and sum(1 for e in events if e.action == "row.retry") == 3)


@section
def ai_locator_provenance_is_recorded():
    table = PortalProfile.__table__
    builtin = profiles.get_active(DB)
    DB.execute(table.update().where(table.c.id == builtin.id).values(heal_stats=json.dumps(
        {"marks_input": {"#a": 1}, "_ai_suggestions": "an older shape"})))
    DB.commit()

    def stats_of(profile_id):
        DB.expire_all()
        return json.loads(DB.get(PortalProfile, profile_id).heal_stats)

    profiles.record_heals(DB, builtin.id, {}, ai_suggestions={
        "marks_input": [{"candidate": "#x", "at": "2026-12-14T09:00:00", "run_id": 5}]})
    stats = stats_of(builtin.id)
    check("record_heals stores AI provenance as {element: [{candidate, at, run_id}]}",
          stats["_ai_suggestions"] == {"marks_input": [
              {"candidate": "#x", "at": "2026-12-14T09:00:00", "run_id": 5}]}
          and stats["marks_input"] == {"#a": 1})
    profiles.record_heals(DB, builtin.id, {"marks_input": {"#x": 2}}, ai_suggestions={
        "marks_input": [{"candidate": "#x", "at": "2026-12-14T10:00:00", "run_id": 6}]})
    stats = stats_of(builtin.id)
    check("a candidate suggested again stays one entry, with the newer run and time",
          stats["_ai_suggestions"]["marks_input"] == [
              {"candidate": "#x", "at": "2026-12-14T10:00:00", "run_id": 6}]
          and stats["marks_input"] == {"#a": 1, "#x": 2})
    profiles.record_heals(DB, builtin.id, {}, ai_suggestions={"username_input": [
        {"candidate": f"#c{i}", "at": "2026-12-14T11:00:00", "run_id": i} for i in range(12)]})
    stats = stats_of(builtin.id)
    check("at most 10 suggestions are kept per element, the newest",
          [e["candidate"] for e in stats["_ai_suggestions"]["username_input"]]
          == [f"#c{i}" for i in range(2, 12)])
    DB.execute(table.update().values(heal_stats="{}"))
    DB.commit()

    # A run whose profile no longer finds the marks fields; the AI does.
    drifted = PortalProfile(name="Drifted marks inputs", source="manual", is_active=True,
                            spec=json.dumps({"elements": {
                                "marks_input": ["input.drifted-{enrollment}"]}}))
    builtin.is_active = False
    DB.add(drifted)
    DB.commit()
    suggestion = "input[id='marks_{enrollment}']"
    original_status, original_suggest = ai_service.status, ai_service.suggest_locator
    asked = []

    def suggest(db, key, description, html_text, enrollment=""):
        asked.append(key)
        return [suggestion] if key == "marks_input" else []

    ai_service.status = lambda db: {"available": True, "model": "test", "reason": ""}
    ai_service.suggest_locator = suggest
    settings_store.update(DB, {"automation_ai_heal": "true"})
    try:
        STATE.reset(page_size=0)
        started = utcnow().replace(microsecond=0)
        first = run_once(make_batch(marks={"E001": "3", "E002": "4"}))
        stats = stats_of(drifted.id)
        entries = (stats.get("_ai_suggestions") or {}).get("marks_input") or []
        check("a run that used an AI-found locator completes with it",
              first.status == RunStatus.COMPLETED and asked == ["marks_input"]
              and STATE.drafts == {"E001": "3", "E002": "4"})
        check("its provenance is on the profile as the web app reads it "
              "(AiLocatorSuggestion: candidate, at, run_id)",
              len(entries) == 1 and set(entries[0]) == {"candidate", "at", "run_id"}
              and entries[0]["candidate"] == suggestion and entries[0]["run_id"] == first.id)
        at = datetime.fromisoformat(entries[0]["at"])
        check("'at' is naive UTC ISO, the time the run first used it",
              at.tzinfo is None and started <= at <= utcnow())
        check("its hits are counted under the element like any candidate",
              stats["marks_input"].get(suggestion, 0) >= 1)
        check("the API's profile view carries it",
              profiles.profile_to_dict(DB.get(PortalProfile, drifted.id))["heal_stats"]
              ["_ai_suggestions"]["marks_input"][0]["run_id"] == first.id)
        STATE.reset(page_size=0)
        second = run_once(make_batch(marks={"E003": "5"}))
        entries = stats_of(drifted.id)["_ai_suggestions"]["marks_input"]
        check("a later run using the same suggestion updates its entry",
              second.status == RunStatus.COMPLETED and len(entries) == 1
              and entries[0]["run_id"] == second.id)
    finally:
        ai_service.status, ai_service.suggest_locator = original_status, original_suggest
        settings_store.update(DB, {"automation_ai_heal": "false"})
        drifted.is_active = False
        builtin.is_active = True
        DB.commit()


# =============================================================================
# Queue
# =============================================================================
@section
def queue_claims_and_recovery():
    claimed = []

    def stub(run_id):
        claimed.append(run_id)
        db = SessionLocal()
        db.query(AutomationRun).filter(AutomationRun.id == run_id).update(
            {"status": RunStatus.COMPLETED})
        db.commit()
        db.close()

    # --- recovery first (start_workers would also do it)
    stale_batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E001": "1"})
    make_run(stale_batch, status=RunStatus.COMPLETED)        # a clean dry run existed
    stale = make_run(stale_batch, mode=RunMode.LIVE, status=RunStatus.RUNNING,
                     heartbeat_at=utcnow() - timedelta(minutes=5), worker_id="old:1")
    fresh = make_run(make_batch(marks={"E002": "2"}), status=RunStatus.RUNNING,
                     heartbeat_at=utcnow(), worker_id="live:2")
    extension = make_run(make_batch(marks={"E003": "3"}), mode=RunMode.EXTENSION,
                         status=RunStatus.RUNNING)
    recovered = queue.recover_interrupted(DB)
    DB.expire_all()
    check("stale RUNNING run interrupted", recovered == [stale.id]
          and DB.get(AutomationRun, stale.id).status == RunStatus.INTERRUPTED)
    check("fresh and extension runs untouched",
          DB.get(AutomationRun, fresh.id).status == RunStatus.RUNNING
          and DB.get(AutomationRun, extension.id).status == RunStatus.RUNNING)
    check("batch left SUBMITTING returns to its pre-run state",
          DB.get(UploadBatch, stale_batch.id).status == BatchStatus.DRY_RUN_PASSED)
    check("run.interrupted event and RUN_INTERRUPTED audit",
          any(e.action == "run.interrupted" for e in events_of(stale.id))
          and DB.query(AuditLog).filter(AuditLog.action == "RUN_INTERRUPTED",
                                        AuditLog.entity_id == str(stale.id)).count() == 1)
    check("recovery is idempotent", queue.recover_interrupted(DB) == [])
    for r in (fresh, extension):
        DB.get(AutomationRun, r.id).status = RunStatus.COMPLETED
    DB.commit()

    # --- claim ordering
    settings_store.update(DB, {"automation_max_workers": "1"})
    original = queue.runner.execute_run
    queue.runner.execute_run = stub
    try:
        low = make_run(make_batch(marks={"E001": "1"}), priority=0)
        high_a = make_run(make_batch(marks={"E001": "1"}), priority=5)
        high_b = make_run(make_batch(marks={"E001": "1"}), priority=5)
        later = make_run(make_batch(marks={"E001": "1"}), priority=9,
                         scheduled_for=utcnow() + timedelta(hours=1))
        ext = make_run(make_batch(marks={"E001": "1"}), mode=RunMode.EXTENSION, priority=99)
        check("stats before start", queue.stats() == {"max": 1, "busy": 0, "queued": 4})
        queue.start_workers()
        queue.start_workers()       # idempotent
        queue.notify()
        wait_until(lambda: len(claimed) >= 3)
        time.sleep(1.5)             # a full poll interval: the scheduled run must stay queued
        check("claims follow priority DESC, id ASC", claimed == [high_a.id, high_b.id, low.id])
        DB.expire_all()
        check("future scheduled run not claimed",
              DB.get(AutomationRun, later.id).status == RunStatus.QUEUED
              and DB.get(AutomationRun, later.id).worker_id == "")
        check("extension runs are never claimed",
              DB.get(AutomationRun, ext.id).worker_id == "" and ext.id not in claimed)
        check("claimed runs carry a worker id and heartbeat",
              DB.get(AutomationRun, low.id).worker_id and DB.get(AutomationRun, low.id).heartbeat_at)
        DB.get(AutomationRun, later.id).scheduled_for = utcnow() - timedelta(seconds=1)
        DB.commit()
        queue.notify()
        check("run is claimed once it is due", wait_until(lambda: later.id in claimed))
        check("each run claimed exactly once", len(claimed) == len(set(claimed)) == 4)
        check("queue reports idle", wait_until(lambda: queue.stats()["busy"] == 0)
              and not queue.is_running(later.id) and not runner.is_running(later.id))
        loser = make_run(make_batch(marks={"E001": "1"}))
        db = SessionLocal()
        try:
            first = queue._claim(db, loser.id)
            second = queue._claim(db, loser.id)
        finally:
            db.close()
        check("a run can be claimed only once", first and second is None)
        DB.get(AutomationRun, loser.id).status = RunStatus.COMPLETED
        DB.get(AutomationRun, ext.id).status = RunStatus.COMPLETED
        DB.commit()
    finally:
        queue.stop_workers()
        queue.runner.execute_run = original
        settings_store.update(DB, {"automation_max_workers": "2"})


@section
def queue_sheet_lock_orphans_and_periodic_recovery():
    # ENG-13: one engine run per portal sheet.
    course = Course(code="CS202", name="Other sheet")
    DB.add(course)
    DB.flush()
    other_exam = Exam(course_id=course.id, exam_type="Internal Assessment 1", max_marks=20,
                      portal_code="")        # sheet code falls back to the course code
    DB.add(other_exam)
    DB.commit()

    def batch_elsewhere() -> UploadBatch:
        batch = UploadBatch(exam_id=other_exam.id, uploaded_by=USER.id,
                            original_filename="t.xlsx", status=BatchStatus.APPROVED)
        DB.add(batch)
        DB.commit()
        return batch

    running = make_run(make_batch(marks={"E001": "1"}), status=RunStatus.RUNNING,
                       heartbeat_at=utcnow(), worker_id="busy-host:1:1")
    waiting = make_run(make_batch(marks={"E002": "2"}))
    elsewhere = make_run(batch_elsewhere())
    db = SessionLocal()
    try:
        blocked = queue._claim(db, waiting.id, "S1")
        free = queue._claim(db, elsewhere.id, "CS202")
        db.query(AutomationRun).filter(AutomationRun.id == running.id).update(
            {"status": RunStatus.COMPLETED})
        db.commit()
        unblocked = queue._claim(db, waiting.id, "S1")
    finally:
        db.close()
    check("a run on a sheet another engine run is working on is not claimed", blocked is None)
    check("a run on another sheet is claimed meanwhile", free is not None)
    check("the run is claimed once the sheet is free", unblocked is not None)
    for r in (waiting, elsewhere):
        DB.get(AutomationRun, r.id).status = RunStatus.COMPLETED
    DB.commit()

    gate = threading.Event()
    claimed = []

    def blocking(run_id):
        claimed.append(run_id)
        gate.wait(15)
        db = SessionLocal()
        db.query(AutomationRun).filter(AutomationRun.id == run_id).update(
            {"status": RunStatus.COMPLETED})
        db.commit()
        db.close()

    original = queue.runner.execute_run
    settings_store.update(DB, {"automation_max_workers": "2"})
    queue.runner.execute_run = blocking
    try:
        first = make_run(make_batch(marks={"E001": "1"}))
        second = make_run(make_batch(marks={"E002": "2"}))
        third = make_run(batch_elsewhere())
        queue.start_workers()
        queue.notify()
        wait_until(lambda: len(claimed) >= 2)
        time.sleep(1.5)
        check("the dispatcher runs one run per sheet; the free worker goes to another sheet",
              sorted(claimed) == sorted([first.id, third.id]))
        gate.set()
        check("the next run on the sheet starts once the sheet is free",
              wait_until(lambda: second.id in claimed))
        wait_until(lambda: queue.stats()["busy"] == 0)

        # ENG-15: a worker that returns without an outcome leaves nothing claimed.
        def silent(run_id):
            claimed.append(run_id)

        queue.runner.execute_run = silent
        orphan_batch = make_batch(status=BatchStatus.SUBMITTING, marks={"E003": "3"})
        orphan = make_run(orphan_batch, mode=RunMode.LIVE)
        queue.notify()

        def interrupted(run_id):
            DB.expire_all()
            return DB.get(AutomationRun, run_id).status == RunStatus.INTERRUPTED

        check("a run whose worker returned without an outcome is interrupted at once",
              wait_until(lambda: interrupted(orphan.id))
              and "failed before it could record" in DB.get(AutomationRun,
                                                           orphan.id).error_message
              and batch_status(orphan_batch) == BatchStatus.APPROVED)
        stale_copy = SessionLocal()
        try:
            loaded = stale_copy.get(AutomationRun, orphan.id)
            loaded.status = RunStatus.RUNNING   # what a racing recovery pass saw earlier
            check("interrupting a run twice is refused (conditional update)",
                  queue._interrupt(stale_copy, loaded) is False)
        finally:
            stale_copy.close()

        # Mandated 3: recovery runs periodically from the dispatcher.
        queue.RECOVERY_SECONDS = 0.3
        stale = make_run(make_batch(marks={"E004": "4"}), status=RunStatus.RUNNING,
                         heartbeat_at=utcnow() - timedelta(minutes=5),
                         worker_id="gone-host:1:9")
        check("the dispatcher recovers stale runs periodically, not only at start-up",
              wait_until(lambda: interrupted(stale.id), timeout=6))
    finally:
        gate.set()
        queue.stop_workers()
        queue.runner.execute_run = original
        queue.RECOVERY_SECONDS = 30.0
        settings_store.update(DB, {"automation_max_workers": "2"})


# =============================================================================
DB.close()
SERVER.shutdown()
print(f"\n{RESULTS['pass']} passed, {RESULTS['fail']} failed", flush=True)
sys.exit(1 if RESULTS["fail"] else 0)
