"""Mock University Examination Portal (v2).

A deliberately legacy, server-rendered, session-based web application with no
public API. The marks entry system can only interact with it the way a human
would: through a browser. The Playwright engine and the Chrome extension both
drive this app.

Default behaviour is the v1 portal: one entry page per sheet, stable element
ids, a two-step preview / final-submit flow. Everything that makes a real
government portal hard to automate is switched on through **chaos mode**
(see docs/PORTAL_PROFILE_SPEC.md section 2 and mock-portal/README.md):
pagination with server-side drafts, random latency, injected 503s, sessions
that expire after N requests, per-render random ids/names and CSRF tokens.

Run with:  uvicorn app:app --port 9000

Environment:
    PORTAL_DB          sqlite file (default mock-portal/portal.db)
    PORTAL_CHAOS       JSON chaos config applied at start-up
    PORTAL_SYNC_TOKEN  token for the /__dev/* endpoints (default mock-portal-sync)
    PORTAL_USERNAME / PORTAL_PASSWORD   the single portal account
"""
import asyncio
import json
import math
import os
import random
import secrets
import sqlite3
import string
import threading
from collections import OrderedDict
from contextlib import asynccontextmanager, closing
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("PORTAL_DB") or BASE_DIR / "portal.db")
SYNC_TOKEN = os.getenv("PORTAL_SYNC_TOKEN", "mock-portal-sync")
SESSION_COOKIE = "PORTALSESSID"

PORTAL_USERS = {
    os.getenv("PORTAL_USERNAME", "examcell"): os.getenv("PORTAL_PASSWORD", "portal123"),
}


# ---------------------------------------------------------------------------
# Branding, courses and roster all come from branding.json at the project root.
# ---------------------------------------------------------------------------
def _load_branding() -> Dict[str, Any]:
    fallback = {
        "institution": {
            "name": "GURU GOBIND SINGH INDRAPRASTHA UNIVERSITY",
            "short_name": "GGSIPU EDC",
            "campus": "East Delhi Campus",
            "portal_title": "Controller of Examinations",
            "logo": "logo.png",
        },
        "enrollment": {"format": "{index:03d}13302722"},
        "courses": [], "exams": [], "students": [],
    }
    try:
        data = json.loads((BASE_DIR.parent / "branding.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    merged = dict(fallback)
    merged.update({k: v for k, v in data.items() if not k.startswith("_")})
    institution = dict(fallback["institution"])
    institution.update(data.get("institution", {}))
    merged["institution"] = institution
    return merged


BRANDING = _load_branding()
INSTITUTION = BRANDING["institution"]
ENROLLMENT_FORMAT = BRANDING.get("enrollment", {}).get("format", "{index:03d}13302722")
ENROLLMENT_NUMBERS = BRANDING.get("enrollment", {}).get("numbers", [])


def enrollment_for(index: int) -> str:
    """Mirrors backend/app/branding.py:enrollment_for - keep both in sync."""
    if 1 <= index <= len(ENROLLMENT_NUMBERS):
        return ENROLLMENT_NUMBERS[index - 1]
    try:
        return ENROLLMENT_FORMAT.format(index=index)
    except (KeyError, IndexError, ValueError):
        return f"{index:03d}13302722"


STUDENT_NAMES = BRANDING.get("students", [])

_COURSE_TITLES = {c["code"]: c["name"] for c in BRANDING.get("courses", [])}
SHEETS = [
    {
        "code": f"{e['course']}-" + ("IA1" if e["exam_type"].endswith("1") else "IA2"),
        "course": e["course"],
        "title": _COURSE_TITLES.get(e["course"], e["course"]),
        "exam": e["exam_type"],
        "max_marks": e["max_marks"],
    }
    for e in BRANDING.get("exams", [])
]


# ---------------------------------------------------------------------------
# Chaos mode
# ---------------------------------------------------------------------------
CHAOS_DEFAULTS: Dict[str, Any] = {
    "page_size": 0,
    "latency_ms": [0, 0],
    "error_rate": 0.0,
    "session_ttl_requests": 0,
    "dynamic_ids": False,
    "csrf": False,
    "seed": None,
}
STAT_KEYS = ("requests", "errors_injected", "sessions_expired", "saves", "previews", "submits")


def _non_negative_int(key: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{key} must be a non-negative integer")
    return value


def validate_chaos_patch(patch: Any) -> Dict[str, Any]:
    """Validate and normalise a partial chaos config. Raises ValueError."""
    if not isinstance(patch, dict):
        raise ValueError("chaos config must be a JSON object")
    unknown = sorted(set(patch) - set(CHAOS_DEFAULTS))
    if unknown:
        raise ValueError(f"unknown chaos field(s): {', '.join(unknown)}")
    clean: Dict[str, Any] = {}
    for key, value in patch.items():
        if key in ("page_size", "session_ttl_requests"):
            clean[key] = _non_negative_int(key, value)
        elif key == "latency_ms":
            # A bare number means a fixed delay.
            pair = [value, value] if isinstance(value, (int, float)) else value
            if (not isinstance(pair, list) or len(pair) != 2
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0
                           for v in pair)
                    or pair[0] > pair[1]):
                raise ValueError("latency_ms must be [min, max] with 0 <= min <= max")
            clean[key] = [int(pair[0]), int(pair[1])]
        elif key == "error_rate":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise ValueError("error_rate must be a number between 0 and 1")
            clean[key] = float(value)
        elif key in ("dynamic_ids", "csrf"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
            clean[key] = value
        elif key == "seed":
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
                raise ValueError("seed must be an integer or null")
            clean[key] = value
    return clean


class ChaosController:
    """Holds the chaos config, its seeded random generator and the counters.

    Route handlers run on a thread pool, so every read-modify-write goes
    through one lock.
    """

    _TOKEN_ALPHABET = string.ascii_lowercase + string.digits

    def __init__(self, initial: Optional[Dict[str, Any]] = None) -> None:
        self._lock = threading.Lock()
        self.config: Dict[str, Any] = deepcopy(CHAOS_DEFAULTS)
        self.rng = random.Random()
        self.stats: Dict[str, int] = dict.fromkeys(STAT_KEYS, 0)
        if initial:
            self.update(initial)

    def get(self, key: str) -> Any:
        return self.config[key]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return deepcopy(self.config)

    def update(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        clean = validate_chaos_patch(patch)
        with self._lock:
            self.config.update(clean)
            if "seed" in clean:
                self.rng = random.Random(clean["seed"])
            return deepcopy(self.config)

    def reset(self) -> Dict[str, Any]:
        with self._lock:
            self.config = deepcopy(CHAOS_DEFAULTS)
            self.rng = random.Random()
            return deepcopy(self.config)

    def count(self, stat: str) -> None:
        with self._lock:
            self.stats[stat] += 1

    def stats_snapshot(self) -> Dict[str, int]:
        with self._lock:
            return dict(self.stats)

    def reset_stats(self) -> Dict[str, int]:
        with self._lock:
            self.stats = dict.fromkeys(STAT_KEYS, 0)
            return dict(self.stats)

    def latency_seconds(self) -> float:
        low, high = self.config["latency_ms"]
        if high <= 0:
            return 0.0
        with self._lock:
            return self.rng.randint(low, high) / 1000.0

    def should_fail(self) -> bool:
        """Roll for an injected server error; counts the ones that fire."""
        rate = self.config["error_rate"]
        if rate <= 0:
            return False
        with self._lock:
            failed = self.rng.random() < rate
            if failed:
                self.stats["errors_injected"] += 1
        return failed

    def token(self, length: int) -> str:
        """A random lowercase token from the seeded generator (dynamic ids)."""
        with self._lock:
            return "".join(self.rng.choices(self._TOKEN_ALPHABET, k=length))


def _chaos_from_env() -> Dict[str, Any]:
    raw = os.getenv("PORTAL_CHAOS", "").strip()
    if not raw:
        return {}
    try:
        return validate_chaos_patch(json.loads(raw))
    except ValueError as exc:  # json.JSONDecodeError is a ValueError
        raise RuntimeError(f"PORTAL_CHAOS is invalid: {exc}") from exc


CHAOS = ChaosController(_chaos_from_env())


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
MAX_DYNAMIC_FIELDS = 5000   # per session; oldest names are forgotten first
MAX_LOGIN_FORMS = 256       # rendered-but-unsubmitted dynamic login forms


@dataclass
class PortalSession:
    """One signed-in browser. `field_names` maps the random `f_<token>` input
    names handed out under dynamic_ids back to enrollment numbers."""
    username: str
    csrf_token: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    requests: int = 0
    field_names: "OrderedDict[str, str]" = field(default_factory=OrderedDict)

    def remember_field(self, name: str, enrollment: str) -> None:
        self.field_names[name] = enrollment
        while len(self.field_names) > MAX_DYNAMIC_FIELDS:
            self.field_names.popitem(last=False)


SESSIONS: Dict[str, PortalSession] = {}
SESSIONS_LOCK = threading.Lock()

# Dynamic login forms are rendered before a session exists, so their random
# field names are keyed by a hidden one-time `form_key` instead.
LOGIN_FORMS: "OrderedDict[str, Tuple[str, str]]" = OrderedDict()


def login_redirect(expired: bool = False) -> RedirectResponse:
    response = RedirectResponse("/login?expired=1" if expired else "/login", status_code=303)
    if expired:
        response.delete_cookie(SESSION_COOKIE)
    return response


def peek_session(request: Request) -> Optional[PortalSession]:
    """The caller's session without counting a request against its TTL."""
    return SESSIONS.get(request.cookies.get(SESSION_COOKIE, ""))


def authenticate(request: Request) -> Union[PortalSession, RedirectResponse]:
    """Resolve the session for an authenticated page.

    Each call counts one request against `session_ttl_requests`; once the
    budget is spent the session is dropped and the browser is sent to
    /login?expired=1.
    """
    token = request.cookies.get(SESSION_COOKIE, "")
    ttl = CHAOS.get("session_ttl_requests")
    with SESSIONS_LOCK:
        session = SESSIONS.get(token)
        if session is None:
            return login_redirect()
        if ttl and session.requests >= ttl:
            del SESSIONS[token]
            expired = True
        else:
            session.requests += 1
            expired = False
    if expired:
        CHAOS.count("sessions_expired")
        return login_redirect(expired=True)
    return session


def csrf_rejection(request: Request, session: PortalSession, form) -> Optional[Response]:
    """403 page when CSRF protection is on and the form lacks the session token."""
    if not CHAOS.get("csrf"):
        return None
    if secrets.compare_digest(str(form.get("csrf_token", "")), session.csrf_token):
        return None
    return error_page(request, "Security token missing or invalid. Reload the page and retry.",
                      status_code=403)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS portal_students (
                enrollment_no TEXT PRIMARY KEY,
                name          TEXT NOT NULL,
                seat_no       TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS portal_sheets (
                code       TEXT PRIMARY KEY,
                course     TEXT NOT NULL,
                title      TEXT NOT NULL,
                exam       TEXT NOT NULL,
                max_marks  INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS portal_sheet_students (
                sheet_code    TEXT NOT NULL,
                enrollment_no TEXT NOT NULL,
                PRIMARY KEY (sheet_code, enrollment_no)
            );
            CREATE TABLE IF NOT EXISTS portal_marks (
                sheet_code    TEXT NOT NULL,
                enrollment_no TEXT NOT NULL,
                marks         TEXT NOT NULL,
                reference     TEXT NOT NULL,
                submitted_at  TEXT NOT NULL,
                PRIMARY KEY (sheet_code, enrollment_no)
            );
            CREATE TABLE IF NOT EXISTS portal_drafts (
                sheet_code    TEXT NOT NULL,
                enrollment_no TEXT NOT NULL,
                marks         TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                PRIMARY KEY (sheet_code, enrollment_no)
            );
            """
        )
        # Additive: an existing portal.db gains any new candidates on restart.
        for index, name in enumerate(STUDENT_NAMES, start=1):
            conn.execute(
                "INSERT OR IGNORE INTO portal_students VALUES (?, ?, ?)",
                (enrollment_for(index), name, f"S{4100 + index}"),
            )
        for sheet in SHEETS:
            conn.execute(
                "INSERT OR IGNORE INTO portal_sheets VALUES (?, ?, ?, ?, ?)",
                (sheet["code"], sheet["course"], sheet["title"], sheet["exam"],
                 sheet["max_marks"]),
            )
        conn.commit()


def all_sheets() -> List[Dict]:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT * FROM portal_sheets ORDER BY code").fetchall()
    return [dict(r) for r in rows]


def roster(sheet_code: str = "") -> List[sqlite3.Row]:
    """Candidates for one sheet. A sheet without an explicit candidate list
    (the branding.json seed) shows every registered student."""
    with closing(connect()) as conn:
        if sheet_code:
            scoped = conn.execute(
                "SELECT s.* FROM portal_students s JOIN portal_sheet_students x "
                "ON x.enrollment_no = s.enrollment_no WHERE x.sheet_code = ? "
                "ORDER BY s.enrollment_no", (sheet_code,)).fetchall()
            if scoped:
                return scoped
        return conn.execute(
            "SELECT * FROM portal_students ORDER BY enrollment_no").fetchall()


def sheet_for(code: str) -> Optional[Dict]:
    return next((s for s in all_sheets() if s["code"].lower() == code.lower()), None)


def saved_marks(sheet_code: str) -> Dict[str, str]:
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT enrollment_no, marks FROM portal_marks WHERE sheet_code = ?",
            (sheet_code,),
        ).fetchall()
    return {r["enrollment_no"]: r["marks"] for r in rows}


def draft_marks(sheet_code: str) -> Dict[str, str]:
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT enrollment_no, marks FROM portal_drafts WHERE sheet_code = ?",
            (sheet_code,),
        ).fetchall()
    return {r["enrollment_no"]: r["marks"] for r in rows}


def store_drafts(sheet_code: str, values: Dict[str, str]) -> None:
    """Upsert one page's values as drafts. A blank value removes the draft."""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with closing(connect()) as conn:
        for enrollment, marks in values.items():
            if marks == "":
                conn.execute(
                    "DELETE FROM portal_drafts WHERE sheet_code = ? AND enrollment_no = ?",
                    (sheet_code, enrollment))
            else:
                conn.execute(
                    "INSERT INTO portal_drafts VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(sheet_code, enrollment_no) DO UPDATE SET "
                    "marks = excluded.marks, updated_at = excluded.updated_at",
                    (sheet_code, enrollment, marks, stamp))
        conn.commit()


def sheet_status(sheet_code: str) -> str:
    with closing(connect()) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM portal_marks WHERE sheet_code = ?",
            (sheet_code,),
        ).fetchone()
    return f"{row['c']} entries on record" if row["c"] else "Not submitted"


# ---------------------------------------------------------------------------
# Marks entry helpers
# ---------------------------------------------------------------------------
def paginate(students: List[sqlite3.Row], page: int) -> Tuple[int, int, int, List[sqlite3.Row]]:
    """Clamp `page` and return (page, pages, offset, rows on that page)."""
    size = CHAOS.get("page_size")
    if size <= 0:
        return 1, 1, 0, list(students)
    pages = max(1, math.ceil(len(students) / size))
    page = min(max(page, 1), pages)
    offset = (page - 1) * size
    return page, pages, offset, list(students[offset:offset + size])


def posted_values(form, session: PortalSession) -> Dict[str, str]:
    """Map posted marks fields to {enrollment: raw value}.

    Accepts both the stable `marks_<enrollment>` names and the random
    `f_<token>` names handed out to this session under dynamic_ids.
    """
    values: Dict[str, str] = {}
    for key, value in form.multi_items():
        if key.startswith("marks_"):
            values[key[len("marks_"):]] = str(value).strip()
        elif key in session.field_names:
            values[session.field_names[key]] = str(value).strip()
    return values


def normalise_marks(raw: str, max_marks: int) -> Tuple[Optional[str], Optional[str]]:
    """Return (normalised value, error). Blank stays blank; AB means absent."""
    if raw == "":
        return "", None
    if raw.upper() == "AB":
        return "AB", None
    try:
        value = float(raw)
    except ValueError:
        return None, f"'{raw}' is not a valid entry."
    if not math.isfinite(value) or value < 0 or value > max_marks:
        return None, f"{raw} is outside the permitted range 0 to {max_marks}."
    return (str(int(value)) if value.is_integer() else f"{value:g}"), None


def validate_page(rows: List[sqlite3.Row], posted: Dict[str, str], max_marks: int
                  ) -> Tuple[Dict[str, str], List[str]]:
    """Validate one page. Rows whose field was not posted count as blank."""
    clean: Dict[str, str] = {}
    errors: List[str] = []
    for student in rows:
        enrollment = student["enrollment_no"]
        value, error = normalise_marks(posted.get(enrollment, ""), max_marks)
        if error:
            errors.append(f"{enrollment}: {error}")
        else:
            clean[enrollment] = value
    return clean, errors


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def base_context(request: Request, session: PortalSession) -> Dict:
    return {
        "request": request,
        "username": session.username,
        "today": datetime.now().strftime("%d-%m-%Y %H:%M"),
        "inst": INSTITUTION,
        "csrf_token": session.csrf_token if CHAOS.get("csrf") else None,
    }


def error_page(request: Request, message: str, status_code: int) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "error.html", {"message": message, "inst": INSTITUTION},
        status_code=status_code)


def sheet_not_found(request: Request, code: str) -> HTMLResponse:
    return error_page(request, f"No mark sheet found for code '{code}'.", status_code=404)


def unavailable_page(request: Request) -> HTMLResponse:
    """The injected transient failure: HTTP 503 with #portal-server-error."""
    return templates.TemplateResponse(
        request, "unavailable.html",
        {"inst": INSTITUTION, "retry_url": str(request.url.path)}, status_code=503)


def dynamic_id(base: str) -> str:
    return f"{base}-{CHAOS.token(4)}"


def render_login(request: Request, error: Optional[str] = None, status_code: int = 200
                 ) -> HTMLResponse:
    fields = {"username_id": "username", "username_name": "username",
              "password_id": "password", "password_name": "password",
              "login_id": "btn-login", "form_key": None}
    if CHAOS.get("dynamic_ids"):
        fields.update(
            username_id=dynamic_id("username"), username_name=f"f_{CHAOS.token(10)}",
            password_id=dynamic_id("password"), password_name=f"f_{CHAOS.token(10)}",
            login_id=dynamic_id("btn-login"), form_key=secrets.token_urlsafe(12))
        with SESSIONS_LOCK:
            LOGIN_FORMS[fields["form_key"]] = (fields["username_name"], fields["password_name"])
            while len(LOGIN_FORMS) > MAX_LOGIN_FORMS:
                LOGIN_FORMS.popitem(last=False)
    context = {"error": error, "inst": INSTITUTION, "f": fields,
               "expired": request.query_params.get("expired") == "1"}
    return templates.TemplateResponse(request, "login.html", context, status_code=status_code)


def render_entry(request: Request, session: PortalSession, sheet: Dict, page: int, *,
                 posted: Optional[Dict[str, str]] = None, error: Optional[str] = None,
                 status_code: int = 200) -> HTMLResponse:
    """Render one entry page. `posted` (raw values of a rejected submission)
    overrides what the inputs show; otherwise an input shows its draft, else
    its recorded mark."""
    students = roster(sheet["code"])
    page, pages, offset, rows = paginate(students, page)
    recorded = saved_marks(sheet["code"])
    drafts = draft_marks(sheet["code"])
    dynamic = CHAOS.get("dynamic_ids")
    paged = CHAOS.get("page_size") > 0

    row_context = []
    for index, student in enumerate(rows, start=offset + 1):
        enrollment = student["enrollment_no"]
        if dynamic:
            name, input_id = f"f_{CHAOS.token(10)}", dynamic_id("m")
            with SESSIONS_LOCK:
                session.remember_field(name, enrollment)
        else:
            name = input_id = f"marks_{enrollment}"
        if posted is not None:
            value = posted.get(enrollment, "")
        else:
            value = drafts.get(enrollment, recorded.get(enrollment, ""))
        if enrollment in drafts:
            status = "Draft saved"
        elif enrollment in recorded:
            status = "On record"
        else:
            status = None
        row_context.append({"sr": index, "student": student, "name": name,
                            "input_id": input_id, "value": value, "status": status})

    code = sheet["code"]
    context = base_context(request, session)
    context.update({
        "sheet": sheet,
        "rows": row_context,
        "error": error,
        "dynamic": dynamic,
        "paged": paged,
        "page": page,
        "pages": pages,
        "table_id": dynamic_id("marks-table") if dynamic else "marks-table",
        "preview_id": dynamic_id("btn-preview") if dynamic else "btn-preview",
        "next_id": dynamic_id("btn-save-next") if dynamic else "btn-save-next",
        "preview_action": f"/entry/{code}/preview?page={page}" if paged else f"/entry/{code}/preview",
        "save_action": f"/entry/{code}/save?page={page}",
    })
    return templates.TemplateResponse(request, "entry.html", context, status_code=status_code)


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="University Examination Portal (Mock)", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

_UNTHROTTLED_PREFIXES = ("/__dev/", "/static/")


@app.middleware("http")
async def chaos_latency(request: Request, call_next):
    """Count portal requests and apply the configured random latency."""
    if not request.url.path.startswith(_UNTHROTTLED_PREFIXES):
        CHAOS.count("requests")
        delay = CHAOS.latency_seconds()
        if delay:
            await asyncio.sleep(delay)
    return await call_next(request)


# ---------------------------------------------------------------------------
# Development-only endpoints. A real university portal is administered by the
# university; these let the bundled mock mirror the marks entry system's
# roster and let tests and benchmarks switch failure modes on and off.
# All are guarded by the X-Sync-Token header.
# ---------------------------------------------------------------------------
def require_dev_token(request: Request) -> None:
    supplied = request.headers.get("X-Sync-Token")
    if not supplied:
        raise HTTPException(401, "X-Sync-Token header required.")
    if not secrets.compare_digest(supplied, SYNC_TOKEN):
        raise HTTPException(403, "Invalid sync token.")


async def json_body(request: Request) -> Any:
    try:
        return await request.json()
    except ValueError:
        raise HTTPException(400, "Request body must be JSON.")


@app.post("/__dev/sync")
async def dev_sync(request: Request):
    require_dev_token(request)
    payload = await json_body(request)
    sheets = payload.get("sheets", [])
    students = payload.get("students", [])
    with closing(connect()) as conn:
        for st in students:
            conn.execute(
                "INSERT INTO portal_students (enrollment_no, name, seat_no) VALUES (?, ?, ?) "
                "ON CONFLICT(enrollment_no) DO UPDATE SET name = excluded.name",
                (st["enrollment_no"], st["name"], st.get("seat_no") or
                 "S" + st["enrollment_no"][-5:]),
            )
        for sh in sheets:
            conn.execute(
                "INSERT INTO portal_sheets VALUES (?, ?, ?, ?, ?) ON CONFLICT(code) DO UPDATE SET "
                "course = excluded.course, title = excluded.title, exam = excluded.exam, "
                "max_marks = excluded.max_marks",
                (sh["code"], sh["course"], sh["title"], sh["exam"], int(sh["max_marks"])),
            )
            if "enrollments" in sh:
                conn.execute("DELETE FROM portal_sheet_students WHERE sheet_code = ?",
                             (sh["code"],))
                conn.executemany(
                    "INSERT OR IGNORE INTO portal_sheet_students VALUES (?, ?)",
                    [(sh["code"], e) for e in sh["enrollments"]],
                )
        conn.commit()
    return JSONResponse({"sheets": len(sheets), "students": len(students)})


@app.get("/__dev/chaos")
def dev_chaos_get(request: Request):
    require_dev_token(request)
    return CHAOS.snapshot()


@app.post("/__dev/chaos")
async def dev_chaos_set(request: Request):
    require_dev_token(request)
    try:
        return CHAOS.update(await json_body(request))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/__dev/chaos/reset")
def dev_chaos_reset(request: Request):
    require_dev_token(request)
    return CHAOS.reset()


@app.get("/__dev/stats")
def dev_stats(request: Request):
    require_dev_token(request)
    return CHAOS.stats_snapshot()


@app.post("/__dev/stats/reset")
def dev_stats_reset(request: Request):
    require_dev_token(request)
    return CHAOS.reset_stats()


# ---------------------------------------------------------------------------
# Portal pages
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return RedirectResponse("/courses" if peek_session(request) else "/login", status_code=303)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return render_login(request)


@app.post("/login", response_class=HTMLResponse)
async def login_submit(request: Request):
    form = await request.form()
    user_field, pass_field = "username", "password"
    form_key = str(form.get("form_key", ""))
    if form_key:
        with SESSIONS_LOCK:
            user_field, pass_field = LOGIN_FORMS.pop(form_key, (user_field, pass_field))
    username = str(form.get(user_field, "")).strip()
    password = str(form.get(pass_field, ""))
    if not username or PORTAL_USERS.get(username) != password:
        return render_login(request, error="Invalid User ID or Password. Please retry.",
                            status_code=401)
    token = secrets.token_urlsafe(21)
    with SESSIONS_LOCK:
        SESSIONS[token] = PortalSession(username=username)
    response = RedirectResponse("/courses", status_code=303)
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax")
    return response


@app.get("/logout")
def logout(request: Request):
    with SESSIONS_LOCK:
        SESSIONS.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response


@app.get("/courses", response_class=HTMLResponse)
def courses(request: Request):
    session = authenticate(request)
    if isinstance(session, Response):
        return session
    context = base_context(request, session)
    context["sheets"] = [dict(s, status=sheet_status(s["code"])) for s in all_sheets()]
    return templates.TemplateResponse(request, "courses.html", context)


@app.get("/entry/{sheet_code}", response_class=HTMLResponse)
def entry_page(request: Request, sheet_code: str, page: int = 1):
    session = authenticate(request)
    if isinstance(session, Response):
        return session
    if CHAOS.should_fail():
        return unavailable_page(request)
    sheet = sheet_for(sheet_code)
    if sheet is None:
        return sheet_not_found(request, sheet_code)
    return render_entry(request, session, sheet, page)


async def _accept_page(request: Request, sheet_code: str, page: int):
    """Shared front half of save and preview.

    Authenticates, checks CSRF, rolls for an injected error, validates the
    posted page and stores it as drafts. Returns either a finished response
    (redirect, error page, validation re-render) or the tuple
    (session, sheet, clamped page, posted values).
    """
    session = authenticate(request)
    if isinstance(session, Response):
        return session
    form = await request.form()
    rejection = csrf_rejection(request, session, form)
    if rejection is not None:
        return rejection
    if CHAOS.should_fail():
        return unavailable_page(request)
    sheet = sheet_for(sheet_code)
    if sheet is None:
        return sheet_not_found(request, sheet_code)

    page, _pages, _offset, rows = paginate(roster(sheet["code"]), page)
    posted = posted_values(form, session)
    clean, errors = validate_page(rows, posted, sheet["max_marks"])
    if errors:
        return render_entry(request, session, sheet, page, posted=posted,
                            error=" ".join(errors), status_code=400)
    store_drafts(sheet["code"], clean)
    return session, sheet, page, posted


@app.post("/entry/{sheet_code}/save")
async def save_page(request: Request, sheet_code: str, page: int = 1):
    """Save & Next: store this page's drafts and move to the next page."""
    accepted = await _accept_page(request, sheet_code, page)
    if isinstance(accepted, Response):
        return accepted
    _session, sheet, page, _posted = accepted
    CHAOS.count("saves")
    next_page = paginate(roster(sheet["code"]), page + 1)[0]   # clamped to the last page
    return RedirectResponse(f"/entry/{sheet['code']}?page={next_page}", status_code=303)


@app.post("/entry/{sheet_code}/preview", response_class=HTMLResponse)
async def preview(request: Request, sheet_code: str, page: int = 1):
    """Save & Preview: store this page, then confirm every draft of the sheet."""
    accepted = await _accept_page(request, sheet_code, page)
    if isinstance(accepted, Response):
        return accepted
    session, sheet, page, posted = accepted

    drafts = draft_marks(sheet["code"])
    entries = [{"enrollment_no": s["enrollment_no"], "name": s["name"],
                "marks": drafts[s["enrollment_no"]]}
               for s in roster(sheet["code"]) if s["enrollment_no"] in drafts]
    if not entries:
        return render_entry(request, session, sheet, page, posted=posted,
                            error="No marks were entered on this sheet.", status_code=400)
    CHAOS.count("previews")
    context = base_context(request, session)
    context.update({"sheet": sheet, "entries": entries})
    return templates.TemplateResponse(request, "confirm.html", context)


@app.post("/entry/{sheet_code}/submit", response_class=HTMLResponse)
async def submit(request: Request, sheet_code: str):
    """Final Submit: commit the confirmed values and clear the sheet's drafts.

    The `confirm_<enrollment>` fields rendered on the confirmation page are
    what the operator verified, so they are authoritative; a submission
    without them commits the sheet's current drafts.
    """
    session = authenticate(request)
    if isinstance(session, Response):
        return session
    form = await request.form()
    rejection = csrf_rejection(request, session, form)
    if rejection is not None:
        return rejection
    sheet = sheet_for(sheet_code)
    if sheet is None:
        return sheet_not_found(request, sheet_code)

    confirmed = {key[len("confirm_"):]: str(value)
                 for key, value in form.multi_items() if key.startswith("confirm_")}
    if not confirmed:
        confirmed = draft_marks(sheet["code"])

    reference = "REF-" + "".join(random.choices(string.digits, k=8))
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with closing(connect()) as conn:
        conn.executemany(
            "INSERT INTO portal_marks (sheet_code, enrollment_no, marks, reference, "
            "submitted_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(sheet_code, enrollment_no) DO UPDATE SET "
            "marks = excluded.marks, reference = excluded.reference, "
            "submitted_at = excluded.submitted_at",
            [(sheet["code"], enrollment, marks, reference, stamp)
             for enrollment, marks in confirmed.items()],
        )
        conn.execute("DELETE FROM portal_drafts WHERE sheet_code = ?", (sheet["code"],))
        conn.commit()
    CHAOS.count("submits")

    context = base_context(request, session)
    context.update({"sheet": sheet, "reference": reference,
                    "count": len(confirmed), "stamp": stamp})
    return templates.TemplateResponse(request, "success.html", context)


@app.get("/records/{sheet_code}", response_class=HTMLResponse)
def records(request: Request, sheet_code: str):
    session = authenticate(request)
    if isinstance(session, Response):
        return session
    sheet = sheet_for(sheet_code)
    if sheet is None:
        return sheet_not_found(request, sheet_code)
    with closing(connect()) as conn:
        rows = conn.execute(
            "SELECT m.enrollment_no, s.name, m.marks, m.reference, m.submitted_at "
            "FROM portal_marks m JOIN portal_students s "
            "ON s.enrollment_no = m.enrollment_no "
            "WHERE m.sheet_code = ? ORDER BY m.enrollment_no",
            (sheet["code"],),
        ).fetchall()
    context = base_context(request, session)
    context.update({"sheet": sheet, "rows": rows})
    return templates.TemplateResponse(request, "records.html", context)
