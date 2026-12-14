"""Benchmark the Playwright automation engine against the chaos-mode mock portal.

Drives the real stack through its public API only: signs in, prepares
approved batches from docs/sample-data/01_clean_full_class.xlsx (126
students, uploaded unmodified), switches the mock portal's chaos mode on
through POST /__dev/chaos with a fixed seed, queues engine runs and polls
them to completion. Every figure comes from the run rows, the metrics and
events endpoints, and the portal's /__dev/stats counters. After each run an
independent oracle signs in to the portal with plain HTTP and compares the
drafts (dry run) or the recorded marks (live run) with the spreadsheet, so
"0 wrong marks" does not rest on the engine's own report.

By default the script starts its own fresh stack (mock portal on 9000,
backend on 8000, databases and artifacts under --workdir) and stops both by
PID when it finishes. The crash-recovery scenario needs that: it kills the
backend process tree mid-run and starts it again.

    python backend/bench_automation.py --workdir <empty scratch dir> \\
        --out <scratch dir>/results.json

    --only S1,S3      run a subset (S1 S1T S2 S3 S3B S3BX S4 S4B S5 S8 S8X
                      S6 S7)
    --reps 3          repetitions for the repeated scenarios (S1 S1T S3 S3B
                      S3BX S5 S8 S8X) and for each S6 worker count
    --external        use a stack that is already running (S7 is skipped)
    --render FILE     print the tables of an earlier results.json and exit;
                      add --write to store the re-rendered tables in it
    --compare BEFORE  with --render: also print before/after tables for the
                      scenarios S3B S3BX S8 S8X and for re-login counting,
                      against an earlier results.json with the same seeds

Scenario parameters are in SCENARIOS below. Each single-batch scenario
uses a portal sheet of its own (a new exam on course ARO373, pushed to the
portal with /api/portal/sync-mock), so every dry run types all 126 values
into an empty sheet instead of finding them already there. The live run
that follows a clean dry run finds those values as drafts, verifies them
in place, clicks Final Submit and reconciles against the records page.

S3B, S4B and S8 are additions to the brief: the portal only counts and
fails page loads and form posts, and a 126-row run makes 5 of them on one
page (about 15 at 25 rows per page), so the brief's 40- and 60-request
session TTLs never expire a session and a 10% error rate rarely fires. The
additions use 10-row pages and an 8-request TTL so every fault really
happens. S3BX and S8X repeat S3B and S8 with a retry budget of 5 attempts
instead of 3, with the same seeds, to test whether a bigger budget alone
prevents the FAILED runs.
"""
import argparse
import html
import json
import math
import os
import platform
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import openpyxl

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
PORTAL_DIR = ROOT / "mock-portal"
SAMPLE = ROOT / "docs" / "sample-data" / "01_clean_full_class.xlsx"

API_PORT, PORTAL_PORT = 8000, 9000
API = f"http://127.0.0.1:{API_PORT}"
PORTAL = f"http://127.0.0.1:{PORTAL_PORT}"
SYNC_HEADERS = {"X-Sync-Token": "mock-portal-sync"}
PORTAL_LOGIN = ("examcell", "portal123")
FACULTY = ("rohit.singh@ggsipu.ac.in", "faculty123")
ADMIN = ("admin@demo.edu", "admin123")
COURSE_CODE = "ARO373"
MAX_MARKS = 40
SEED = 20261214
RESCUE_SEED_OFFSET = 1000   # a resumed FAILED run uses seed + this
ACTIVE = ("QUEUED", "RUNNING", "PAUSED")
RUN_TIMEOUT_S = 900
LOAD_INTERVAL_S = 2.0   # machine-load sample period (LoadMonitor)

# Engine settings for every scenario. Tracing is off for throughput; S1T
# turns it on. AI healing is off so a heal is always a profile fallback and
# no page content leaves the machine.
BASE_SETTINGS = {
    "automation_trace": "false",
    "automation_video": "false",
    "automation_ai_heal": "false",
    "automation_reconcile": "true",
    "automation_retry_attempts": "3",
    "automation_backoff_ms": "400",
    "automation_circuit_breaker": "5",
    "automation_action_timeout_ms": "15000",
    "automation_type_delay_ms": "0",
    "automation_max_workers": "2",
    "require_dry_run": "true",
}

HOSTILE = {"dynamic_ids": True, "csrf": True, "page_size": 25, "error_rate": 0.05,
           "latency_ms": [20, 120], "session_ttl_requests": 60}

# key -> definition. "repeat": run --reps times (median reported), else once.
SCENARIOS: Dict[str, Dict[str, Any]] = {
    "S1": {"title": "Baseline, no chaos", "chaos": {}, "repeat": True},
    "S1T": {"title": "Baseline with Playwright tracing on", "chaos": {}, "repeat": True,
            "settings": {"automation_trace": "true"}},
    "S2": {"title": "Paginated, 25 rows per page", "chaos": {"page_size": 25}},
    "S3": {"title": "Flaky network: 50-250 ms latency, 10% injected 503s",
           "chaos": {"latency_ms": [50, 250], "error_rate": 0.10}, "repeat": True},
    "S3B": {"title": "Flaky network on a paged sheet (10 rows per page) so 503s fire",
            "chaos": {"page_size": 10, "latency_ms": [50, 250], "error_rate": 0.10},
            "repeat": True, "extra": True},
    "S3BX": {"title": "S3B with automation_retry_attempts 5 instead of the default 3",
             "chaos": {"page_size": 10, "latency_ms": [50, 250], "error_rate": 0.10},
             "settings": {"automation_retry_attempts": "5"}, "repeat": True, "extra": True},
    "S4": {"title": "Session expiry after 40 portal requests",
           "chaos": {"session_ttl_requests": 40}},
    "S4B": {"title": "Session expiry that fires: 10 rows per page, expiry after 8 requests",
            "chaos": {"page_size": 10, "session_ttl_requests": 8}, "extra": True},
    "S5": {"title": "Hostile portal: dynamic ids + CSRF + 25 rows per page + 5% 503s + "
                    "20-120 ms latency + expiry after 60 requests",
           "chaos": dict(HOSTILE), "repeat": True},
    "S8": {"title": "Hostile portal, tightened so every fault fires: dynamic ids + CSRF + "
                    "10 rows per page + 10% 503s + 20-120 ms latency + expiry after 8 requests",
           "chaos": {"dynamic_ids": True, "csrf": True, "page_size": 10, "error_rate": 0.10,
                     "latency_ms": [20, 120], "session_ttl_requests": 8},
           "repeat": True, "extra": True},
    "S8X": {"title": "S8 with automation_retry_attempts 5 instead of the default 3",
            "chaos": {"dynamic_ids": True, "csrf": True, "page_size": 10, "error_rate": 0.10,
                      "latency_ms": [20, 120], "session_ttl_requests": 8},
            "settings": {"automation_retry_attempts": "5"}, "repeat": True, "extra": True},
}
SINGLE_ORDER = ["S1", "S1T", "S3", "S5", "S8", "S8X", "S3B", "S3BX", "S2", "S4", "S4B"]
POOL_SIZES = (1, 2, 4)
POOL_BATCHES = 4
# Crash-recovery variants: (rows per portal page, 0 = one page; kill after this row).
CRASH_VARIANTS = ((25, 63), (0, 63))


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


# ------------------------------------------------------------ machine load
class LoadMonitor(threading.Thread):
    """Samples machine CPU every LOAD_INTERVAL_S while the bench runs.

    Each sample splits the CPU time used since the last one into the bench's
    own process tree (this script, the backend, the portal, the Playwright
    driver, Chromium) and everything else on the machine ("foreign"), as a
    percentage of all logical CPUs. A timing measured while foreign load was
    high says more about the machine than about the engine, so every run
    record carries the foreign load of its own time window.

    Needs psutil; without it the bench runs as before and reports the load as
    not measured.
    """

    def __init__(self) -> None:
        super().__init__(name="bench-load-monitor", daemon=True)
        # (utc, machine busy %, bench tree %, foreign %)
        self.samples: List[Tuple[datetime, float, float, float]] = []
        # (utc, the foreign processes that used most CPU since the previous entry)
        self.who: List[Tuple[datetime, str]] = []
        self.error: Optional[str] = None
        self._stop_event = threading.Event()

    def run(self) -> None:
        try:
            import psutil
        except ImportError:
            self.error = "psutil is not installed"
            return
        me = psutil.Process()
        prev_own: Dict[int, float] = {}
        prev_total = psutil.cpu_times()
        prev_who: Dict[int, Tuple[str, float]] = {}
        who_at = 0.0
        first = True
        while not self._stop_event.wait(LOAD_INTERVAL_S):
            try:
                # Cheap every sample: the machine's busy time and the bench
                # tree's CPU time; foreign = busy - own. (A bench process that
                # exited between two samples is missed and counts as foreign.)
                cur_own: Dict[int, float] = {}
                for proc in [me] + me.children(recursive=True):
                    try:
                        times = proc.cpu_times()
                        cur_own[proc.pid] = times.user + times.system
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                total = psutil.cpu_times()
                elapsed = (sum(total) - sum(prev_total)) or 1e-9   # CPU-seconds, all CPUs
                busy = elapsed - (total.idle - prev_total.idle)
                own = sum(max(0.0, secs - prev_own.get(pid, 0.0))
                          for pid, secs in cur_own.items())
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                if not first:
                    self.samples.append((now, round(100 * busy / elapsed, 1),
                                         round(100 * own / elapsed, 1),
                                         round(100 * max(0.0, busy - own) / elapsed, 1)))
                first = False
                prev_own, prev_total = cur_own, total
                # Every 30 s: which processes outside the bench used the CPU
                # (a full process scan takes about a second on Windows).
                if time.monotonic() - who_at >= 30:
                    who_at, prev_who = time.monotonic(), self._who(psutil, set(cur_own),
                                                                   prev_who, now)
            except Exception as exc:  # noqa: BLE001 - never stop the bench for this
                self.error = f"sampling failed: {exc}"

    def _who(self, psutil: Any, own: set, before: Dict[int, Tuple[str, float]],
             now: datetime) -> Dict[int, Tuple[str, float]]:
        snapshot: Dict[int, Tuple[str, float]] = {}
        for proc in psutil.process_iter(["name"]):
            if proc.pid in own or proc.pid in (0, 4):
                continue
            try:
                times = proc.cpu_times()
                snapshot[proc.pid] = (proc.info["name"] or "?", times.user + times.system)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        if before and self.who:
            since = self.who[-1][0]
            span = (now - since).total_seconds() * (psutil.cpu_count() or 1)
            used: Dict[str, float] = {}
            for pid, (name, secs) in snapshot.items():
                if pid in before and before[pid][0] == name:
                    used[name] = used.get(name, 0.0) + max(0.0, secs - before[pid][1])
                    continue
                try:   # started since the last scan: all of its CPU time is new
                    created = datetime.fromtimestamp(psutil.Process(pid).create_time(),
                                                     timezone.utc).replace(tzinfo=None)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
                if created >= since:
                    used[name] = used.get(name, 0.0) + secs
            top = sorted(used.items(), key=lambda kv: -kv[1])[:3]
            self.who.append((now, " ".join(f"{n} {100 * s / (span or 1):.1f} %"
                                           for n, s in top if s > 0)))
        else:
            self.who.append((now, ""))
        return snapshot

    def stop(self) -> None:
        self._stop_event.set()

    def window(self, start: Any, end: Any) -> Optional[Dict[str, Any]]:
        """Foreign and own CPU over [start, end] (naive UTC, server timestamps)."""
        if not start or not end:
            return None
        lo, hi = _ts(start), _ts(end)
        picked = [s for s in self.samples if lo <= s[0] <= hi + timedelta(
            seconds=LOAD_INTERVAL_S)]
        if not picked:
            return {"samples": 0}
        foreign = [s[3] for s in picked]
        who = [w for t, w in self.who if lo <= t <= hi + timedelta(seconds=30) and w]
        return {"samples": len(picked),
                "foreign_mean": round(statistics.mean(foreign), 1),
                "foreign_max": max(foreign),
                "own_mean": round(statistics.mean(s[2] for s in picked), 1),
                "top_foreign": who}

    def overall(self) -> Dict[str, Any]:
        if not self.samples:
            return {"samples": 0, "error": self.error}
        foreign = [s[3] for s in self.samples]
        return {"samples": len(self.samples), "interval_s": LOAD_INTERVAL_S,
                "foreign_mean": round(statistics.mean(foreign), 1),
                "foreign_max": max(foreign),
                "share_over_10pct": round(sum(f > 10 for f in foreign) / len(foreign), 3),
                "error": self.error}


# ------------------------------------------------------------------- stack
def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_http(url: str, timeout: float = 90.0) -> float:
    """Seconds until `url` answers 200 (raises on timeout)."""
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return time.monotonic() - started
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError(f"{url} did not answer within {timeout:.0f} s")


def kill_tree(pid: int) -> None:
    """Hard-kill a process and its children (Chromium, the Playwright driver)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import signal
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


class Stack:
    """The mock portal and the backend, started fresh and stopped by PID."""

    def __init__(self, workdir: Path, managed: bool):
        self.workdir = workdir
        self.managed = managed
        self.procs: Dict[str, subprocess.Popen] = {}
        self.logs: Dict[str, Path] = {}
        self.backend_starts = 0

    def _spawn(self, name: str, cwd: Path, args: List[str], env: Dict[str, str]) -> None:
        path = self.workdir / f"{name}.log"
        self.logs[name] = path
        handle = open(path, "a", encoding="utf-8")
        handle.write(f"\n===== {name} start {datetime.now().isoformat()} =====\n")
        handle.flush()
        kwargs: Dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        full_env = dict(os.environ, PYTHONIOENCODING="utf-8", **env)
        self.procs[name] = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", *args], cwd=str(cwd), env=full_env,
            stdout=handle, stderr=subprocess.STDOUT, **kwargs)

    def start(self) -> None:
        if not self.managed:
            wait_http(f"{API}/api/health", 5)
            wait_http(f"{PORTAL}/login", 5)
            return
        for port in (API_PORT, PORTAL_PORT):
            if port_open(port):
                raise RuntimeError(f"Port {port} is already in use; stop that server or "
                                   "use --external.")
        self.workdir.mkdir(parents=True, exist_ok=True)
        for leftover in ("marks.db", "marks.db-wal", "marks.db-shm",
                         "portal.db", "portal.db-wal", "portal.db-shm"):
            (self.workdir / leftover).unlink(missing_ok=True)
        self._spawn("portal", PORTAL_DIR,
                    ["app:app", "--host", "127.0.0.1", "--port", str(PORTAL_PORT)],
                    {"PORTAL_DB": str(self.workdir / "portal.db")})
        wait_http(f"{PORTAL}/login")
        log(f"mock portal up (pid {self.procs['portal'].pid})")
        self.start_backend()

    def start_backend(self) -> float:
        """Start the backend; returns seconds until /api/health answered."""
        self._spawn("backend", BACKEND_DIR,
                    ["app.main:app", "--host", "127.0.0.1", "--port", str(API_PORT),
                     "--timeout-graceful-shutdown", "5"],
                    {"DATABASE_URL": f"sqlite:///{(self.workdir / 'marks.db').as_posix()}",
                     "ARTIFACTS_DIR": str(self.workdir / "artifacts"),
                     "PORTAL_URL": PORTAL})
        self.backend_starts += 1
        ready = wait_http(f"{API}/api/health", 120)
        log(f"backend up (pid {self.procs['backend'].pid}) in {ready:.1f} s")
        return ready

    def kill_backend(self) -> None:
        proc = self.procs.pop("backend")
        kill_tree(proc.pid)
        proc.wait(timeout=30)

    def stop(self) -> None:
        for name in ("backend", "portal"):
            proc = self.procs.pop(name, None)
            if proc is not None and proc.poll() is None:
                kill_tree(proc.pid)
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    pass
                log(f"stopped {name} (pid {proc.pid})")


# --------------------------------------------------------------- API client
class Api:
    def __init__(self) -> None:
        self.http = httpx.Client(base_url=API, timeout=120)
        self.portal = httpx.Client(base_url=PORTAL, timeout=30, headers=SYNC_HEADERS)
        self.faculty: Dict[str, str] = {}
        self.admin: Dict[str, str] = {}

    def login(self) -> None:
        for attr, (email, password) in (("faculty", FACULTY), ("admin", ADMIN)):
            response = self.http.post("/api/auth/login",
                                      json={"email": email, "password": password})
            response.raise_for_status()
            setattr(self, attr, {"Authorization": f"Bearer {response.json()['token']}"})

    def get(self, path: str, **kw) -> Any:
        response = self.http.get(path, headers=kw.pop("headers", self.faculty), **kw)
        response.raise_for_status()
        return response.json()

    def post(self, path: str, headers=None, **kw) -> httpx.Response:
        return self.http.post(path, headers=headers or self.faculty, **kw)

    def settings(self, values: Dict[str, str]) -> None:
        response = self.http.put("/api/settings", headers=self.admin, json={"values": values})
        if response.status_code != 200:
            raise RuntimeError(f"settings update failed: {response.status_code} "
                               f"{response.text[:300]}")

    # -- mock portal dev endpoints
    def chaos(self, config: Dict[str, Any], seed: int = SEED) -> Dict[str, Any]:
        """Reset chaos, then apply `config` with a fixed seed (a fresh RNG per run)."""
        self.portal.post("/__dev/chaos/reset").raise_for_status()
        response = self.portal.post("/__dev/chaos", json={**config, "seed": seed})
        response.raise_for_status()
        return response.json()

    def chaos_reset(self) -> None:
        self.portal.post("/__dev/chaos/reset").raise_for_status()

    def stats_reset(self) -> None:
        self.portal.post("/__dev/stats/reset").raise_for_status()

    def stats(self) -> Dict[str, int]:
        response = self.portal.get("/__dev/stats")
        response.raise_for_status()
        return response.json()


# ------------------------------------------------------------- source data
def expected_marks() -> Dict[str, str]:
    """{enrollment: marks as the portal shows them} straight from the spreadsheet."""
    sheet = openpyxl.load_workbook(SAMPLE, read_only=True, data_only=True).worksheets[0]
    expected: Dict[str, str] = {}
    columns: Optional[Tuple[int, int]] = None
    for row in sheet.iter_rows(values_only=True):
        cells = ["" if v is None else str(v).strip() for v in row]
        if columns is None:
            lowered = [c.lower() for c in cells]
            enr = next((i for i, c in enumerate(lowered) if c.startswith("enrollment")), None)
            mark = next((i for i, c in enumerate(lowered) if c.startswith("marks")), None)
            if enr is not None and mark is not None:
                columns = (enr, mark)
            continue
        enrollment, marks = cells[columns[0]], cells[columns[1]]
        if not enrollment:
            continue
        try:
            value = float(marks)
            expected[enrollment] = str(int(value)) if value.is_integer() else f"{value:g}"
        except ValueError:
            expected[enrollment] = marks.upper()
    return expected


def same_mark(shown: Optional[str], wanted: str) -> bool:
    if shown is None:
        return False
    shown, wanted = shown.strip(), wanted.strip()
    if shown.upper() == wanted.upper():
        return True
    try:
        return float(shown) == float(wanted)
    except ValueError:
        return False


class Oracle:
    """Reads the portal over plain HTTP, independent of the engine and its browser.

    Call only with chaos reset (one page, stable field names, no expiry).
    """
    _DRAFT_RE = re.compile(r'name="marks_([^"]+)"\s+id="[^"]*"\s+value="([^"]*)"')
    _RECORD_RE = re.compile(
        r'<tr data-enrollment="([^"]+)">.*?<td class="marks"><b>([^<]*)</b></td>', re.S)

    @staticmethod
    def _page(path: str) -> str:
        """Sign in with a fresh portal session and return the page's HTML."""
        with httpx.Client(base_url=PORTAL, timeout=30, follow_redirects=True) as client:
            client.post("/login", data={"username": PORTAL_LOGIN[0],
                                        "password": PORTAL_LOGIN[1]}).raise_for_status()
            response = client.get(path)
            response.raise_for_status()
            return response.text

    def drafts(self, code: str) -> Dict[str, str]:
        text = self._page(f"/entry/{code}")
        return {e: html.unescape(v) for e, v in self._DRAFT_RE.findall(text)}

    def records(self, code: str) -> Dict[str, str]:
        text = self._page(f"/records/{code}")
        return {e: html.unescape(v).strip() for e, v in self._RECORD_RE.findall(text)}

    @staticmethod
    def compare(found: Dict[str, str], expected: Dict[str, str]) -> Dict[str, Any]:
        wrong = [e for e, v in expected.items() if e in found and found[e]
                 and not same_mark(found[e], v)]
        missing = [e for e, v in expected.items() if not found.get(e)]
        return {"checked": len(expected), "correct": len(expected) - len(wrong) - len(missing),
                "wrong": len(wrong), "missing": len(missing),
                "wrong_sample": wrong[:5], "missing_sample": missing[:5]}


# ------------------------------------------------------------ preparation
class Bench:
    def __init__(self, api: Api, stack: Stack, reps: int,
                 load: Optional[LoadMonitor] = None):
        self.api = api
        self.stack = stack
        self.reps = reps
        self.load = load
        self.expected = expected_marks()
        self.oracle = Oracle()
        self.sample_bytes = SAMPLE.read_bytes()
        self.course_id: Optional[int] = None
        self.results: Dict[str, Any] = {"single": [], "pool": [], "crash": []}

    def course(self) -> int:
        if self.course_id is None:
            courses = self.api.get("/api/admin/courses", headers=self.api.admin)
            self.course_id = next(c["id"] for c in courses if c["code"] == COURSE_CODE)
        return self.course_id

    def new_sheet(self, tag: str) -> Dict[str, Any]:
        """A new exam (and portal sheet) for one batch, pushed to the mock portal."""
        response = self.api.post("/api/admin/exams", headers=self.api.admin, json={
            "course_id": self.course(), "exam_type": f"Benchmark {tag}",
            "max_marks": MAX_MARKS, "portal_code": f"BENCH-{tag}"})
        if response.status_code != 201:
            raise RuntimeError(f"exam create failed: {response.status_code} {response.text}")
        exam = response.json()
        sync = self.api.post("/api/portal/sync-mock", headers=self.api.admin)
        if sync.status_code != 200:
            raise RuntimeError(f"portal sync failed: {sync.status_code} {sync.text}")
        return exam

    def approved_batch(self, tag: str) -> Dict[str, Any]:
        """Upload 01_clean_full_class.xlsx unmodified, validate, match, resolve, approve."""
        exam = self.new_sheet(tag)
        api = self.api
        response = api.post("/api/batches", files={"file": (SAMPLE.name, self.sample_bytes,
                                                            "application/vnd.ms-excel")},
                            data={"exam_id": str(exam["id"])})
        if response.status_code != 201:
            raise RuntimeError(f"upload failed: {response.status_code} {response.text}")
        batch = response.json()
        bid = batch["id"]
        api.post(f"/api/batches/{bid}/validate").raise_for_status()
        api.post(f"/api/batches/{bid}/match").raise_for_status()
        for _ in range(6):  # same resolution policy as test_end_to_end.py
            rows = api.get(f"/api/batches/{bid}/rows")
            pending = [r for r in rows if r["final_status"] in ("REVIEW", "INVALID")]
            if not pending:
                break
            for row in pending:
                action = ("accept" if row["final_status"] == "REVIEW"
                          and (row["candidates"] or row["matched_student_id"]) else "skip")
                api.post(f"/api/batches/{bid}/rows/{row['id']}/resolve",
                         json={"action": action})
        approved = api.post(f"/api/batches/{bid}/approve", json={"confirmation": "APPROVE"})
        if approved.status_code != 200 or approved.json()["status"] != "APPROVED":
            raise RuntimeError(f"approve failed: {approved.status_code} {approved.text[:300]}")
        rows = api.get(f"/api/batches/{bid}/rows")
        ready = [r for r in rows if r["final_status"] in ("READY", "ABSENT")]
        return {"batch_id": bid, "exam_id": exam["id"], "sheet": exam["portal_code"],
                "rows": len(rows), "ready": len(ready),
                "row_enrollment": {r["id"]: r["matched_enrollment"] for r in rows}}

    # -- one run --------------------------------------------------------------
    def queue_run(self, batch_id: int, mode: str) -> Dict[str, Any]:
        response = self.api.post(f"/api/batches/{batch_id}/runs", json={"mode": mode})
        if response.status_code != 201:
            raise RuntimeError(f"{mode} run refused: {response.status_code} {response.text}")
        return response.json()

    def wait(self, run_id: int, timeout: float = RUN_TIMEOUT_S) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            run = self.api.get(f"/api/runs/{run_id}")
            if run["status"] not in ACTIVE or time.monotonic() > deadline:
                return run
            time.sleep(0.25)

    def collect(self, run: Dict[str, Any], wall_s: Optional[float]) -> Dict[str, Any]:
        """Telemetry of a finished run from the run row, /metrics and /events."""
        rid = run["id"]
        metrics = self.api.get(f"/api/runs/{rid}/metrics")
        events = self.api.get(f"/api/runs/{rid}/events")
        actions: Dict[str, int] = {}
        healed: Dict[str, int] = {}
        healed_with: Dict[str, Dict[str, int]] = {}
        # Recovery detail. A portal.transient_error with meta.recovery_try was
        # met while getting back to the sheet (its own budget); one without it
        # used up an attempt of the step. A portal.page with
        # meta.resumed_after_error finished a Save & Next the portal had
        # accepted, without saving the page again. (Engines older than the
        # recovery-budget change write neither key, so both count 0 there.)
        step_retries = recovery_retries = saves_finished = 0
        for event in events:
            actions[event["action"]] = actions.get(event["action"], 0) + 1
            meta = event.get("meta") or {}
            if event["action"] == "locator.healed":
                element = meta.get("element", "?")
                healed[element] = healed.get(element, 0) + 1
                by_candidate = healed_with.setdefault(element, {})
                candidate = str(meta.get("candidate", "?"))
                by_candidate[candidate] = by_candidate.get(candidate, 0) + 1
            elif event["action"] == "portal.transient_error":
                if "recovery_try" in meta:
                    recovery_retries += 1
                else:
                    step_retries += 1
            elif event["action"] == "portal.page" and meta.get("resumed_after_error"):
                saves_finished += 1
        start = next((e for e in events if e["action"] == "run.start"), None)
        queue_wait_ms = None
        if start:
            queue_wait_ms = int((_ts(start["created_at"]) - _ts(run["started_at"]))
                                .total_seconds() * 1000)
        # The whole per-record cycle as the event log sees it: gap between
        # consecutive record outcomes (type + read back + evidence screenshot +
        # event commit). The median ignores the gaps that contain a page save.
        row_times = [_ts(e["created_at"]) for e in events
                     if e["action"] in ("row.fill", "row.already_done", "row.fail")]
        gaps = [(b - a).total_seconds() * 1000 for a, b in zip(row_times, row_times[1:])]
        setup_ms = (int((row_times[0] - _ts(start["created_at"])).total_seconds() * 1000)
                    if start and row_times else None)
        recon = run.get("reconciliation") or {}
        return {
            "run_id": rid, "mode": run["mode"], "status": run["status"],
            "error_message": run["error_message"],
            "total_rows": run["total_rows"], "processed": run["processed_rows"],
            "success": run["success_count"], "failed": run["failure_count"],
            "skipped": run["skipped_count"], "already_done": run["already_done_count"],
            "typed": actions.get("row.fill", 0), "verified_in_place":
                actions.get("row.already_done", 0),
            "wall_s": round(wall_s, 2) if wall_s is not None else None,
            "duration_ms": metrics["duration_ms"],
            "rows_per_min": metrics["rows_per_minute"],
            "avg_row_ms": metrics["avg_row_ms"], "p95_row_ms": metrics["p95_row_ms"],
            "retries": metrics["retries"], "heals": metrics["heals"],
            "relogins": metrics["relogins"], "pages": metrics["pages"],
            "queue_wait_ms": queue_wait_ms,
            "row_cycle_ms_median": round(statistics.median(gaps), 1) if gaps else None,
            "start_to_first_row_ms": setup_ms,
            "events": len(events), "event_counts": actions, "healed_elements": healed,
            "healed_candidates": healed_with,
            "transient_errors_seen": actions.get("portal.transient_error", 0),
            "last_retried_step": next(((e.get("meta") or {}).get("step") for e in reversed(events)
                                       if e["action"] == "portal.transient_error"), None),
            "row_retries": actions.get("row.retry", 0),
            "step_retries": step_retries, "recovery_retries": recovery_retries,
            "saves_finished_without_resave": saves_finished,
            "relogin_events": actions.get("portal.relogin", 0),
            "reconciliation": ({"checked": recon.get("checked"), "matched": recon.get("matched"),
                                "mismatched": len(recon.get("mismatched") or []),
                                "missing": len(recon.get("missing") or [])}
                               if recon else None),
            "portal_reference": run["portal_reference"],
            "trace_file": run.get("trace_file") or "",
            "started_at": run["started_at"], "finished_at": run["finished_at"],
            "machine_load": (self.load.window(run["started_at"], run["finished_at"])
                             if self.load else None),
        }

    def measured_run(self, batch: Dict[str, Any], mode: str, chaos: Dict[str, Any],
                     seed: int = SEED) -> Dict[str, Any]:
        """Set chaos (fixed seed), run, collect telemetry, portal stats and the oracle."""
        applied = self.api.chaos(chaos, seed)
        self.api.stats_reset()
        started = time.perf_counter()
        run = self.queue_run(batch["batch_id"], mode)
        run = self.wait(run["id"])
        wall = time.perf_counter() - started
        stats = self.api.stats()
        self.api.chaos_reset()
        record = self.collect(run, wall)
        record["portal_stats"] = stats
        record["chaos"] = applied
        record["oracle"] = self.check_portal(batch["sheet"], mode)
        if record["trace_file"]:
            trace = (self.stack.workdir / "artifacts" / "screenshots" / f"run-{run['id']}"
                     / record["trace_file"])
            record["trace_bytes"] = trace.stat().st_size if trace.is_file() else None
        return record

    def check_portal(self, sheet: str, mode: str) -> Dict[str, Any]:
        found = self.oracle.records(sheet) if mode == "live" else self.oracle.drafts(sheet)
        result = Oracle.compare(found, self.expected)
        result["source"] = "records page" if mode == "live" else "entry page drafts"
        return result

    # -- scenarios ------------------------------------------------------------
    def single(self, key: str, rep: int) -> Dict[str, Any]:
        spec = SCENARIOS[key]
        self.api.settings({**BASE_SETTINGS, **spec.get("settings", {})})
        tag = f"{key}-R{rep}"
        # Repetition n uses seed SEED + n - 1: each repetition is reproducible
        # and the repetitions sample different fault sequences.
        seed = SEED + rep - 1
        batch = self.approved_batch(tag)
        entry: Dict[str, Any] = {"scenario": key, "rep": rep, "title": spec["title"],
                                 "seed": seed,
                                 "sheet": batch["sheet"], "batch_id": batch["batch_id"],
                                 "rows": batch["rows"], "ready": batch["ready"],
                                 "settings": {**BASE_SETTINGS, **spec.get("settings", {})}}
        log(f"{tag}: batch #{batch['batch_id']} ({batch['ready']} ready) on sheet "
            f"{batch['sheet']}; dry run")
        dry = self.measured_run(batch, "dry_run", spec["chaos"], seed)
        entry["dry"] = dry
        log(f"{tag}: dry {dry['status']} in {dry['wall_s']} s, {dry['rows_per_min']} rows/min, "
            f"retries {dry['retries']}, heals {dry['heals']}, relogins {dry['relogins']}, "
            f"503s {dry['portal_stats']['errors_injected']}, expired "
            f"{dry['portal_stats']['sessions_expired']}, oracle wrong "
            f"{dry['oracle']['wrong']} missing {dry['oracle']['missing']}")
        if dry["status"] == "COMPLETED" and dry["failed"] == 0:
            live = self.measured_run(batch, "live", spec["chaos"], seed)
            entry["live"] = live
            recon = live["reconciliation"] or {}
            log(f"{tag}: live {live['status']} in {live['wall_s']} s, ref "
                f"{live['portal_reference']}, reconciled {recon.get('matched')}/"
                f"{recon.get('checked')}, oracle wrong {live['oracle']['wrong']} missing "
                f"{live['oracle']['missing']}")
        else:
            entry["live"] = None
            entry["live_skipped"] = (f"dry run ended {dry['status']} ({dry['error_message']}); "
                                     "a live run needs a clean dry run")
            log(f"{tag}: live run skipped ({entry['live_skipped']})")
            if dry["status"] == "FAILED":
                # What an operator does next: press Resume, with the portal still as
                # flaky. A different (fixed) seed: the same seed would replay the very
                # fault sequence that stopped the run, from the first request on.
                parent = self.api.get(f"/api/runs/{dry['run_id']}")
                if parent["can_resume"]:
                    try:
                        rescue = self.resume_with_accounting(parent, batch, spec["chaos"],
                                                             seed + RESCUE_SEED_OFFSET)
                    except Exception as exc:  # noqa: BLE001 - keep the failed run's data
                        rescue = {"error": f"resume failed: {exc}"}
                    entry["rescue"] = rescue
                    child = rescue.get("child") or {}
                    log(f"{tag}: resumed FAILED run #{dry['run_id']} as #{child.get('run_id')}: "
                        f"{child.get('status')}; accounting {rescue.get('accounting')}; final "
                        f"oracle {rescue.get('final_oracle', {}).get('wrong')} wrong "
                        f"{rescue.get('final_oracle', {}).get('missing')} missing")
                else:
                    entry["rescue"] = {"error": "the failed run is not resumable"}
        self.results["single"].append(entry)
        return entry

    def resume_with_accounting(self, parent: Dict[str, Any], batch: Dict[str, Any],
                               chaos: Dict[str, Any], seed: int) -> Dict[str, Any]:
        """Resume a stopped dry run and account for every record it had touched.

        Reads the portal's drafts independently before the resume, so a record
        is "durable" only if the portal really holds its value. Then counts
        what the resumed run typed again and what it verified in place.
        """
        api = self.api
        pid = parent["id"]
        events = api.get(f"/api/runs/{pid}/events")
        parent_typed = {e["batch_row_id"] for e in events if e["action"] == "row.fill"}
        api.chaos_reset()
        drafts = self.oracle.drafts(batch["sheet"])
        enrollment_of = batch["row_enrollment"]
        durable = {rid for rid, enr in enrollment_of.items()
                   if enr in self.expected and same_mark(drafts.get(enr), self.expected[enr])}
        out: Dict[str, Any] = {
            "seed": seed, "parent_run": pid, "parent_status": parent["status"],
            "parent_checkpoint": parent["checkpoint_index"],
            "portal_before_resume": {"correct_drafts": len(durable),
                                     "oracle": Oracle.compare(drafts, self.expected)}}
        api.chaos(chaos, seed)
        api.stats_reset()
        started = time.perf_counter()
        response = api.post(f"/api/runs/{pid}/resume")
        if response.status_code != 201:
            api.chaos_reset()
            out["error"] = f"resume refused: {response.status_code} {response.text}"
            return out
        child = self.wait(response.json()["id"])
        wall = time.perf_counter() - started
        stats = api.stats()
        api.chaos_reset()
        out["child"] = self.collect(child, wall)
        out["child"]["portal_stats"] = stats
        child_events = api.get(f"/api/runs/{child['id']}/events")
        child_typed = {e["batch_row_id"] for e in child_events if e["action"] == "row.fill"}
        child_verified = {e["batch_row_id"] for e in child_events
                          if e["action"] == "row.already_done"}
        out["accounting"] = {
            "rows_in_batch": len(enrollment_of),
            "skipped_by_checkpoint": parent["checkpoint_index"],
            "resume_scope": child["total_rows"],
            "typed_before_stop": len(parent_typed),
            "durable_on_portal_at_stop": len(durable),
            "lost_in_browser_at_stop": len(parent_typed - durable),
            "child_typed": len(child_typed),
            "child_verified_in_place": len(child_verified),
            "redone_rows": len(parent_typed & child_typed),
            "retyped_although_on_portal": len(child_typed & durable),
            "never_typed_before_stop_and_typed_by_child": len(child_typed - parent_typed),
        }
        out["final_oracle"] = self.check_portal(batch["sheet"], "dry_run")
        return out

    def pool(self, workers: int, rep: int = 1) -> Dict[str, Any]:
        """POOL_BATCHES dry runs queued at once with automation_max_workers = workers."""
        self.api.settings({**BASE_SETTINGS, "automation_max_workers": str(workers)})
        batches = [self.approved_batch(f"S6-W{workers}-R{rep}-B{i + 1}")
                   for i in range(POOL_BATCHES)]
        self.api.chaos({})
        self.api.stats_reset()
        started = time.perf_counter()
        runs = [self.queue_run(b["batch_id"], "dry_run") for b in batches]
        finished = [self.wait(r["id"]) for r in runs]
        wall = time.perf_counter() - started
        stats = self.api.stats()
        self.api.chaos_reset()
        records = [self.collect(r, None) for r in finished]
        for record, batch in zip(records, batches):
            record["oracle"] = self.check_portal(batch["sheet"], "dry_run")
        first = min(_ts(r["started_at"]) for r in records)
        last = max(_ts(r["finished_at"]) for r in records if r["finished_at"])
        makespan = (last - first).total_seconds()
        rows = sum(r["processed"] for r in records)
        for record in records:
            record["start_offset_s"] = round(
                (_ts(record["started_at"]) - first).total_seconds()
                + (record["queue_wait_ms"] or 0) / 1000, 2)
            record["finish_offset_s"] = round(
                (_ts(record["finished_at"]) - first).total_seconds(), 2)
        entry = {"workers": workers, "rep": rep, "batches": len(batches), "rows": rows,
                 "makespan_s": round(makespan, 2), "wall_s": round(wall, 2),
                 "machine_load": self.load.window(first, last) if self.load else None,
                 "rows_per_min": round(rows * 60 / makespan, 1) if makespan else None,
                 "all_completed": all(r["status"] == "COMPLETED" for r in records),
                 "oracle_wrong": sum(r["oracle"]["wrong"] for r in records),
                 "oracle_missing": sum(r["oracle"]["missing"] for r in records),
                 "portal_stats": stats, "runs": records}
        log(f"S6 workers={workers} rep {rep}: makespan {entry['makespan_s']} s, "
            f"{entry['rows_per_min']} rows/min, statuses "
            f"{[r['status'] for r in records]}")
        self.results["pool"].append(entry)
        return entry

    def crash(self, page_size: int, kill_at: int) -> Dict[str, Any]:
        """Kill the backend mid dry run, restart it, check INTERRUPTED, resume, count redo."""
        api, stack = self.api, self.stack
        chaos = {"page_size": page_size} if page_size else {}
        api.settings(dict(BASE_SETTINGS))
        tag = f"S7-P{page_size}"
        batch = self.approved_batch(tag)
        entry: Dict[str, Any] = {"page_size": page_size, "kill_at_row": kill_at,
                                 "sheet": batch["sheet"], "batch_id": batch["batch_id"]}
        self.results["crash"].append(entry)
        api.chaos(chaos)
        api.stats_reset()
        parent = self.queue_run(batch["batch_id"], "dry_run")
        pid = parent["id"]
        state = parent
        while state["processed_rows"] < kill_at and state["status"] in ACTIVE:
            time.sleep(0.1)
            state = api.get(f"/api/runs/{pid}")
        if state["status"] not in ACTIVE:
            raise RuntimeError(f"run #{pid} finished before the kill point ({state['status']})")
        stack.kill_backend()
        killed_at = time.monotonic()
        entry["portal_stats_parent"] = api.stats()
        entry["at_kill"] = {"processed": state["processed_rows"],
                            "checkpoint": state["checkpoint_index"]}
        log(f"{tag}: killed the backend with run #{pid} at processed "
            f"{state['processed_rows']}, checkpoint {state['checkpoint_index']}")

        entry["restart_s"] = round(stack.start_backend(), 2)
        api.login()
        while True:
            parent_now = api.get(f"/api/runs/{pid}")
            if parent_now["status"] != "RUNNING" or time.monotonic() - killed_at > 300:
                break
            time.sleep(0.5)
        entry["detected_s_after_kill"] = round(time.monotonic() - killed_at, 1)
        entry["parent_status_after_restart"] = parent_now["status"]
        entry["parent_can_resume"] = parent_now["can_resume"]
        entry["parent_checkpoint"] = parent_now["checkpoint_index"]
        entry["parent"] = self.collect(parent_now, None)
        events = api.get(f"/api/runs/{pid}/events")
        interrupted = next((e for e in events if e["action"] == "run.interrupted"), None)
        entry["interrupted_event"] = interrupted["meta"] if interrupted else None
        parent_typed = {e["batch_row_id"] for e in events if e["action"] == "row.fill"}
        entry["typed_before_crash"] = len(parent_typed)
        log(f"{tag}: run #{pid} is {parent_now['status']} "
            f"{entry['detected_s_after_kill']} s after the kill (checkpoint "
            f"{parent_now['checkpoint_index']}, typed {len(parent_typed)})")

        if parent_now["status"] != "INTERRUPTED":
            entry["error"] = f"run #{pid} was {parent_now['status']}, not INTERRUPTED"
            return entry
        entry.update(self.resume_with_accounting(parent_now, batch, chaos, SEED))
        child = entry.get("child") or {}
        log(f"{tag}: resumed run #{child.get('run_id')} {child.get('status')}; accounting "
            f"{entry.get('accounting')}; final oracle {entry.get('final_oracle')}")
        return entry


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", ""))


# ---------------------------------------------------------------- summary
def _median(values: List[Optional[float]]) -> Optional[float]:
    clean = [v for v in values if v is not None]
    return round(statistics.median(clean), 2) if clean else None


def _range(values: List[Optional[float]]) -> str:
    clean = [v for v in values if v is not None]
    if not clean:
        return "-"
    return f"{min(clean):g}-{max(clean):g}" if len(clean) > 1 else f"{clean[0]:g}"


def summarise(results: Dict[str, Any]) -> Dict[str, Any]:
    summary: Dict[str, Any] = {"single": {}}
    by_key: Dict[str, List[Dict[str, Any]]] = {}
    for entry in results["single"]:
        by_key.setdefault(entry["scenario"], []).append(entry)
    for key, entries in by_key.items():
        row: Dict[str, Any] = {"title": SCENARIOS[key]["title"], "reps": len(entries)}
        for mode in ("dry", "live"):
            runs = [e[mode] for e in entries if e.get(mode)]
            if not runs:
                row[mode] = None
                continue
            # Timings describe finished work, so their medians cover COMPLETED
            # runs only; counters and statuses list every run in order.
            done = [r for r in runs if r["status"] == "COMPLETED"]
            pick = lambda f: [r[f] for r in runs]  # noqa: E731
            tpick = lambda f: [r[f] for r in done]  # noqa: E731
            stats = [r.get("portal_stats") or {} for r in runs]
            recon = [r["reconciliation"] for r in runs if r["reconciliation"]]
            row[mode] = {
                "runs": len(runs), "completed": len(done),
                "statuses": pick("status"),
                "wall_s_median": _median(tpick("wall_s")),
                "wall_s_range": _range(tpick("wall_s")),
                "duration_s_median": _median([d / 1000 for d in tpick("duration_ms")]),
                "rows_per_min_median": _median(tpick("rows_per_min")),
                "rows_per_min_range": _range(tpick("rows_per_min")),
                "avg_row_ms_median": _median(tpick("avg_row_ms")),
                "p95_row_ms_median": _median(tpick("p95_row_ms")),
                "row_cycle_ms_median": _median(tpick("row_cycle_ms_median")),
                "start_to_first_row_ms_median": _median(tpick("start_to_first_row_ms")),
                "retries": pick("retries"), "heals": pick("heals"),
                "relogins": pick("relogins"), "pages": pick("pages"),
                "relogin_events": [r.get("relogin_events", r["event_counts"].get(
                    "portal.relogin", 0)) for r in runs],
                "step_retries": [r.get("step_retries") for r in runs],
                "recovery_retries": [r.get("recovery_retries") for r in runs],
                "saves_finished_without_resave": [r.get("saves_finished_without_resave")
                                                  for r in runs],
                "row_retries": pick("row_retries"),
                "foreign_cpu_mean": [(r.get("machine_load") or {}).get("foreign_mean")
                                     for r in runs],
                "foreign_cpu_max": [(r.get("machine_load") or {}).get("foreign_max")
                                    for r in runs],
                "typed": pick("typed"), "verified_in_place": pick("verified_in_place"),
                "success": pick("success"), "failed": pick("failed"), "skipped": pick("skipped"),
                "errors_injected": [s.get("errors_injected") for s in stats],
                "sessions_expired": [s.get("sessions_expired") for s in stats],
                "portal_requests": [s.get("requests") for s in stats],
                "recon_matched": [r["matched"] for r in recon],
                "recon_mismatched": [r["mismatched"] + r["missing"] for r in recon],
                # A wrong value counts in any run; a missing one only where the
                # run claimed to be complete (a stopped run leaves the rest blank).
                "oracle_wrong": sum(r["oracle"]["wrong"] for r in runs),
                "oracle_missing": sum(r["oracle"]["missing"] for r in done),
                "trace_bytes": [r.get("trace_bytes") for r in done if r.get("trace_bytes")],
            }
        row["failures"] = []
        for e in entries:
            dry = e.get("dry")
            if not dry or dry["status"] == "COMPLETED":
                continue
            rescue = e.get("rescue") or {}
            child = rescue.get("child") or {}
            acc = rescue.get("accounting") or {}
            row["failures"].append({
                "rep": e["rep"], "seed": e.get("seed"), "run_id": dry["run_id"],
                "status": dry["status"], "processed": dry["processed"],
                "error": dry["error_message"], "step": dry.get("last_retried_step"),
                "errors_injected": (dry.get("portal_stats") or {}).get("errors_injected"),
                "sessions_expired": (dry.get("portal_stats") or {}).get("sessions_expired"),
                "oracle_wrong": dry["oracle"]["wrong"],
                "rescue_status": child.get("status") or rescue.get("error"),
                "rescue_run_id": child.get("run_id"),
                "rescue_verified_in_place": acc.get("child_verified_in_place"),
                "rescue_typed": acc.get("child_typed"),
                "rescue_retyped_although_on_portal": acc.get("retyped_although_on_portal"),
                "rescue_errors_injected": (child.get("portal_stats") or {}).get(
                    "errors_injected"),
                "final_oracle": rescue.get("final_oracle"),
            })
        summary["single"][key] = row
    if results["pool"]:
        groups: Dict[int, List[Dict[str, Any]]] = {}
        for p in results["pool"]:
            groups.setdefault(p["workers"], []).append(p)
        base = _median([p["makespan_s"] for p in groups.get(1, [])])
        summary["pool"] = []
        for workers in sorted(groups):
            reps = groups[workers]
            makespan = _median([p["makespan_s"] for p in reps])
            runs = [r for p in reps for r in p["runs"]]
            summary["pool"].append({
                "workers": workers, "reps": len(reps),
                "makespan_s_median": makespan,
                "makespan_s_range": _range([p["makespan_s"] for p in reps]),
                "rows_per_min_median": _median([p["rows_per_min"] for p in reps]),
                "speedup": round(base / makespan, 2) if base and makespan else None,
                "per_run_duration_s_median": _median([r["duration_ms"] / 1000 for r in runs]),
                "per_run_avg_row_ms_median": _median([r["avg_row_ms"] for r in runs]),
                "per_run_row_cycle_ms_median": _median([r["row_cycle_ms_median"]
                                                        for r in runs]),
                "all_completed": all(p["all_completed"] for p in reps),
                "runs_completed": sum(r["status"] == "COMPLETED" for r in runs),
                "runs": len(runs),
                "oracle_wrong": sum(p["oracle_wrong"] for p in reps),
                "oracle_missing": sum(p["oracle_missing"] for p in reps),
                "foreign_cpu_mean": [(p.get("machine_load") or {}).get("foreign_mean")
                                     for p in reps],
                "foreign_cpu_max": [(p.get("machine_load") or {}).get("foreign_max")
                                    for p in reps],
            })
    return summary


def engine_runs(results: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any],
                                                      Optional[Dict[str, Any]]]]:
    """(kind, run record, that run's own portal counters or None) for every engine run.

    Worker-pool runs share one set of portal counters per pool, so theirs is
    None here; totals() adds the pool counters once per pool.
    """
    out: List[Tuple[str, Dict[str, Any], Optional[Dict[str, Any]]]] = []
    for entry in results.get("single", []):
        if "error" in entry:
            continue
        for mode in ("dry", "live"):
            run = entry.get(mode)
            if run:
                out.append((mode, run, run.get("portal_stats")))
        child = (entry.get("rescue") or {}).get("child")
        if child:
            out.append(("resume", child, child.get("portal_stats")))
    for pool in results.get("pool", []):
        for run in pool["runs"]:
            out.append(("pool", run, None))
    for crash in results.get("crash", []):
        if crash.get("parent"):
            out.append(("crashed", crash["parent"], crash.get("portal_stats_parent")))
        if crash.get("child"):
            out.append(("crash resume", crash["child"], crash["child"].get("portal_stats")))
    return out


def totals(results: Dict[str, Any]) -> Dict[str, Any]:
    """Sums over every engine run of a results file (the doc's headline figures)."""
    runs = engine_runs(results)
    stats = [s for _, _, s in runs if s] + [p.get("portal_stats") or {}
                                             for p in results.get("pool", [])]
    statuses: Dict[str, int] = {}
    kinds: Dict[str, int] = {}
    healed: Dict[str, Dict[str, int]] = {}
    for kind, run, _ in runs:
        statuses[run["status"]] = statuses.get(run["status"], 0) + 1
        kinds[kind] = kinds.get(kind, 0) + 1
        for element, candidates in (run.get("healed_candidates") or {}).items():
            bucket = healed.setdefault(element, {})
            for candidate, n in candidates.items():
                bucket[candidate] = bucket.get(candidate, 0) + n
    oracles = []
    for entry in results.get("single", []):
        if "error" in entry:
            continue
        oracles += [entry[m]["oracle"] for m in ("dry", "live") if entry.get(m)]
        final = (entry.get("rescue") or {}).get("final_oracle")
        if final:
            oracles.append(final)
    oracles += [r["oracle"] for p in results.get("pool", []) for r in p["runs"]]
    oracles += [c["final_oracle"] for c in results.get("crash", []) if c.get("final_oracle")]
    recon = [r["reconciliation"] for _, r, _ in runs if r.get("reconciliation")]

    def total(field: str) -> int:
        return sum(r.get(field) or 0 for _, r, _ in runs)

    return {
        "engine_runs": len(runs), "by_kind": kinds, "by_status": statuses,
        "errors_injected": sum(s.get("errors_injected") or 0 for s in stats),
        "sessions_expired": sum(s.get("sessions_expired") or 0 for s in stats),
        "portal_requests": sum(s.get("requests") or 0 for s in stats),
        "retries": total("retries"), "heals": total("heals"),
        "relogin_count": total("relogins"),
        "relogin_events": sum(r.get("relogin_events", r["event_counts"].get(
            "portal.relogin", 0)) for _, r, _ in runs),
        "step_retries": total("step_retries"), "recovery_retries": total("recovery_retries"),
        "saves_finished_without_resave": total("saves_finished_without_resave"),
        "row_retries": total("row_retries"),
        "oracle_checks": len(oracles),
        "oracle_values": sum(o["checked"] for o in oracles),
        "oracle_wrong": sum(o["wrong"] for o in oracles),
        "reconciled_runs": len(recon),
        "reconciled_checked": sum(r["checked"] or 0 for r in recon),
        "reconciled_matched": sum(r["matched"] or 0 for r in recon),
        "reconciled_mismatched": sum((r["mismatched"] or 0) + (r["missing"] or 0)
                                     for r in recon),
        "healed": healed,
    }


def relogin_check(results: Dict[str, Any]) -> Dict[str, Any]:
    """Re-logins against the portal's expired sessions, run by run.

    Only runs with counters of their own are compared (not worker-pool runs).
    """
    rows = []
    for kind, run, stats in engine_runs(results):
        if not stats:
            continue
        events = run.get("relogin_events", run["event_counts"].get("portal.relogin", 0))
        rows.append({"kind": kind, "run_id": run["run_id"], "status": run["status"],
                     "expired": stats.get("sessions_expired") or 0,
                     "relogin_count": run.get("relogins") or 0, "relogin_events": events})
    with_expiry = [r for r in rows if r["expired"]]
    return {
        "runs_compared": len(rows), "runs_with_expiry": len(with_expiry),
        "expired": sum(r["expired"] for r in rows),
        "relogin_count": sum(r["relogin_count"] for r in rows),
        "relogin_events": sum(r["relogin_events"] for r in rows),
        "runs_count_below_expired": [r for r in rows if r["relogin_count"] < r["expired"]],
        "runs_events_below_expired": [r for r in rows if r["relogin_events"] < r["expired"]],
        "runs_count_above_expired": [r for r in rows if r["relogin_count"] > r["expired"]],
    }


def totals_markdown(results: Dict[str, Any]) -> str:
    t = totals(results)
    check = relogin_check(results)
    kinds = ", ".join(f"{n} {k}" for k, n in t["by_kind"].items())
    statuses = ", ".join(f"{n} {s}" for s, n in sorted(t["by_status"].items()))
    lines = ["### Totals over every engine run", "",
             "| Figure | Value |", "|---|---|",
             f"| Engine runs | {t['engine_runs']} ({kinds}) |",
             f"| Final statuses | {statuses} |",
             f"| Portal requests / injected 503s / expired sessions (portal counters) | "
             f"{t['portal_requests']} / {t['errors_injected']} / {t['sessions_expired']} |",
             f"| Retries (engine counter) | {t['retries']} |",
             f"| Step retries / recovery tries / values typed again (events) | "
             f"{t['step_retries']} / {t['recovery_retries']} / {t['row_retries']} |",
             f"| Saves finished without saving the page again | "
             f"{t['saves_finished_without_resave']} |",
             f"| Re-logins: relogin_count / portal.relogin events | {t['relogin_count']} / "
             f"{t['relogin_events']} |",
             f"| Locator heals | {t['heals']} |",
             f"| Oracle: checks / values compared / wrong | {t['oracle_checks']} / "
             f"{t['oracle_values']} / {t['oracle_wrong']} |",
             f"| Reconciliation: live runs / records / matched / mismatched or missing | "
             f"{t['reconciled_runs']} / {t['reconciled_checked']} / "
             f"{t['reconciled_matched']} / {t['reconciled_mismatched']} |",
             f"| Re-login check: runs with own counters / with an expiry / expired / "
             f"relogin_count / events | {check['runs_compared']} / "
             f"{check['runs_with_expiry']} / {check['expired']} / {check['relogin_count']} / "
             f"{check['relogin_events']} |",
             f"| Runs whose relogin_count is below / above their expired sessions | "
             f"{len(check['runs_count_below_expired'])} / "
             f"{len(check['runs_count_above_expired'])} |",
             f"| Runs whose relogin events are below their expired sessions | "
             f"{len(check['runs_events_below_expired'])} |",
             ""]
    if t["healed"]:
        lines += ["| Healed locator | Fallback that matched | Heals |", "|---|---|---|"]
        for element, candidates in sorted(t["healed"].items(),
                                          key=lambda kv: -sum(kv[1].values())):
            for candidate, n in sorted(candidates.items(), key=lambda kv: -kv[1]):
                lines.append(f"| `{element}` | `{candidate}` | {n} |")
        lines.append("")
    return "\n".join(lines)


def compare_markdown(before: Dict[str, Any], after: Dict[str, Any],
                     keys: Tuple[str, ...] = ("S3B", "S3BX", "S8", "S8X")) -> str:
    """Before/after tables: the scenarios that used to fail, and re-login counting."""
    def by_rep(results: Dict[str, Any]) -> Dict[Tuple[str, int], Dict[str, Any]]:
        return {(e["scenario"], e["rep"]): e for e in results.get("single", [])
                if "error" not in e}

    def arrow(a: Any, b: Any) -> str:
        return f"{_v(a)} -> {_v(b)}"

    old, new = by_rep(before), by_rep(after)
    lines = ["### Before vs after: the scenarios that used to fail (dry runs, same seeds)", "",
             "| Scenario | Rep (seed) | Dry status | Records processed | Injected 503s | "
             "Sessions expired | Portal requests | Retries | Re-login events / "
             "relogin_count | Wall s | Live run (reconciled matched) | Resume needed |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key in keys:
        for rep in sorted({r for k, r in list(old) + list(new) if k == key}):
            a, b = old.get((key, rep)), new.get((key, rep))
            if not a or not b:
                continue
            da, db = a["dry"], b["dry"]
            sa, sb = da.get("portal_stats") or {}, db.get("portal_stats") or {}

            def live(e: Dict[str, Any]) -> str:
                run = e.get("live")
                if not run:
                    return "skipped"
                return f"{run['status']} ({(run.get('reconciliation') or {}).get('matched')})"

            def relog(d: Dict[str, Any]) -> str:
                events = d.get("relogin_events", d["event_counts"].get("portal.relogin", 0))
                return f"{events} / {d['relogins']}"

            def rescue(e: Dict[str, Any]) -> str:
                child = (e.get("rescue") or {}).get("child")
                return f"#{child['run_id']} {child['status']}" if child else "no"

            lines.append(
                f"| {key} | {rep} ({b.get('seed')}) | {arrow(da['status'], db['status'])} | "
                f"{arrow(da['processed'], db['processed'])} | "
                f"{arrow(sa.get('errors_injected'), sb.get('errors_injected'))} | "
                f"{arrow(sa.get('sessions_expired'), sb.get('sessions_expired'))} | "
                f"{arrow(sa.get('requests'), sb.get('requests'))} | "
                f"{arrow(da['retries'], db['retries'])} | {relog(da)} -> {relog(db)} | "
                f"{arrow(da['wall_s'], db['wall_s'])} | {live(a)} -> {live(b)} | "
                f"{rescue(a)} -> {rescue(b)} |")
    lines.append("")
    ta, tb = totals(before), totals(after)
    ca, cb = relogin_check(before), relogin_check(after)
    lines += ["### Before vs after: re-login counting (every run with its own portal "
              "counters)", "",
              "| Figure | Before | After |", "|---|---|---|",
              f"| Runs compared (with at least one expired session) | "
              f"{ca['runs_compared']} ({ca['runs_with_expiry']}) | "
              f"{cb['runs_compared']} ({cb['runs_with_expiry']}) |",
              f"| Sessions the portal expired | {ca['expired']} | {cb['expired']} |",
              f"| portal.relogin events | {ca['relogin_events']} | {cb['relogin_events']} |",
              f"| relogin_count (run counter) | {ca['relogin_count']} | "
              f"{cb['relogin_count']} |",
              f"| Runs whose relogin_count is below their expired sessions | "
              f"{len(ca['runs_count_below_expired'])} | "
              f"{len(cb['runs_count_below_expired'])} |",
              f"| Runs whose relogin events are below their expired sessions | "
              f"{len(ca['runs_events_below_expired'])} | "
              f"{len(cb['runs_events_below_expired'])} |",
              f"| All runs incl. worker pool: expired / events / relogin_count | "
              f"{ta['sessions_expired']} / {ta['relogin_events']} / {ta['relogin_count']} | "
              f"{tb['sessions_expired']} / {tb['relogin_events']} / {tb['relogin_count']} |",
              ""]
    for label, check in (("Before", ca), ("After", cb)):
        short = check["runs_count_below_expired"]
        if short:
            lines.append(f"{label}: relogin_count below expired sessions in "
                         + ", ".join(f"#{r['run_id']} ({r['kind']}, {r['status']}: "
                                     f"{r['relogin_count']} of {r['expired']})" for r in short)
                         + ".")
    lines.append("")
    return "\n".join(lines)


def _v(value: Any) -> str:
    return "-" if value is None else str(value)


def _cell(values: List[Any]) -> str:
    """One value when every run agrees, else each run's value in order."""
    clean = [v for v in values if v is not None]
    if not clean:
        return "-"
    if len(set(map(str, clean))) == 1:
        return str(clean[0])
    return ", ".join(str(v) for v in clean)


def markdown(results: Dict[str, Any], summary: Dict[str, Any]) -> str:
    lines: List[str] = []
    for mode, heading in (("dry", "Dry runs (cold sheet: every value typed and read back)"),
                          ("live", "Live runs (after the dry run: verify, Final Submit, "
                                   "reconcile)")):
        header = ["Scenario", "Runs", "Status", "Wall s (median, range; completed runs)",
                  "Rows/min (median)",
                  "Avg row ms", "p95 row ms", "Retries", "Heals", "Re-logins", "Pages",
                  "OK/Failed/Skipped", "Injected 503s", "Sessions expired"]
        if mode == "live":
            header.append("Reconciled matched / mismatched")
        header.append("Wrong marks (oracle)")
        lines += [f"### {heading}", "", "| " + " | ".join(header) + " |",
                  "|" + "---|" * len(header)]
        for key in SINGLE_ORDER:
            row = summary["single"].get(key)
            if not row:
                continue
            data = row.get(mode)
            if not data:
                reason = next((e.get("live_skipped") for e in results["single"]
                               if e["scenario"] == key and e.get("live_skipped")), "not run")
                lines.append(f"| {key} | 0 | {reason} |" + " |" * (len(header) - 3))
                continue
            ok = _cell([f"{s}/{f}/{k}" for s, f, k in
                        zip(data["success"], data["failed"], data["skipped"])])
            runs_cell = (str(data["runs"]) if data["completed"] == data["runs"]
                         else f"{data['runs']} ({data['completed']} completed)")
            cells = [key, runs_cell, _cell(data["statuses"]),
                     f"{_v(data['wall_s_median'])} ({data['wall_s_range']})",
                     _v(data["rows_per_min_median"]), _v(data["avg_row_ms_median"]),
                     _v(data["p95_row_ms_median"]), _cell(data["retries"]),
                     _cell(data["heals"]), _cell(data["relogins"]), _cell(data["pages"]),
                     ok, _cell(data["errors_injected"]), _cell(data["sessions_expired"])]
            if mode == "live":
                cells.append(f"{_cell(data['recon_matched'])} / "
                             f"{_cell(data['recon_mismatched'])}")
            cells.append(f"{data['oracle_wrong']} wrong, {data['oracle_missing']} missing")
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    failures = [(key, f) for key in SINGLE_ORDER
                for f in (summary["single"].get(key) or {}).get("failures", [])]
    if failures:
        lines += ["### Runs that did not complete, and what Resume did with them", "",
                  "| Scenario | Rep (seed) | Run | Status | Stopped after record | Cause | "
                  "Injected 503s / expired sessions | Wrong values on portal | Resumed run | "
                  "Resume: verified in place / typed | Re-typed although on portal | "
                  "Final wrong / missing (oracle) |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for key, f in failures:
            final = f.get("final_oracle") or {}
            lines.append(
                f"| {key} | {f['rep']} ({f['seed']}) | #{f['run_id']} | {f['status']} | "
                f"{f['processed']} | {f['error']}"
                + (f" (step: {f['step']})" if f.get("step") else "")
                + f" | {f['errors_injected']} / "
                f"{f['sessions_expired']} | {f['oracle_wrong']} | "
                + (f"#{f['rescue_run_id']} {f['rescue_status']} | "
                   if f["rescue_run_id"] else f"{f['rescue_status'] or 'not resumed'} | ")
                + f"{_v(f['rescue_verified_in_place'])} / {_v(f['rescue_typed'])} | "
                f"{_v(f['rescue_retyped_although_on_portal'])} | "
                f"{final.get('wrong', '-')} / {final.get('missing', '-')} |")
        lines.append("")
    lines += ["### Recovery detail (every run, in rep order; from the run events)", "",
              "| Scenario | Mode | 503s retried by the step | 503s met while getting back to "
              "the sheet (recovery tries) | Values typed again after a reload | Saves "
              "finished without saving again | Re-login events | relogin_count | Sessions "
              "expired (portal) |",
              "|---|---|---|---|---|---|---|---|---|"]
    for key in SINGLE_ORDER:
        for mode in ("dry", "live"):
            data = (summary["single"].get(key) or {}).get(mode)
            if not data:
                continue
            lines.append(
                f"| {key} | {mode} | {_cell(data['step_retries'])} | "
                f"{_cell(data['recovery_retries'])} | {_cell(data['row_retries'])} | "
                f"{_cell(data['saves_finished_without_resave'])} | "
                f"{_cell(data['relogin_events'])} | {_cell(data['relogins'])} | "
                f"{_cell(data['sessions_expired'])} |")
    lines.append("")
    lines += ["### Dry runs: where the time goes (medians of completed runs)", "",
              "| Scenario | Type + read back, ms/record | Whole record cycle, ms (incl. "
              "screenshot and event commit) | Run start to first record, ms (browser launch, "
              "sign-in, open sheet) | Portal requests per run | Trace size, bytes |",
              "|---|---|---|---|---|---|"]
    for key in SINGLE_ORDER:
        data = (summary["single"].get(key) or {}).get("dry")
        if data:
            lines.append(f"| {key} | {_v(data['avg_row_ms_median'])} | "
                         f"{_v(data['row_cycle_ms_median'])} | "
                         f"{_v(data['start_to_first_row_ms_median'])} | "
                         f"{_cell(data['portal_requests'])} | "
                         f"{_cell(data['trace_bytes']) if data['trace_bytes'] else '-'} |")
    lines.append("")
    if summary.get("pool"):
        lines += ["### Worker pool: 4 batches (504 rows) queued at once, dry runs, no chaos "
                  "(medians)", "",
                  "| Workers | Reps | Makespan s (median, range) | Rows/min (aggregate) | "
                  "Speed-up vs 1 worker | Per-run duration s | Per-run type + read back "
                  "ms/record | Per-run record cycle ms | Runs completed | Wrong marks |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for p in summary["pool"]:
            lines.append(f"| {p['workers']} | {p['reps']} | {p['makespan_s_median']} "
                         f"({p['makespan_s_range']}) | {p['rows_per_min_median']} | "
                         f"{p['speedup']} | {p['per_run_duration_s_median']} | "
                         f"{p['per_run_avg_row_ms_median']} | "
                         f"{p['per_run_row_cycle_ms_median']} | "
                         f"{p['runs_completed']}/{p['runs']} | "
                         f"{p['oracle_wrong']} wrong, {p['oracle_missing']} missing |")
        lines.append("")
    if results["crash"]:
        lines += ["### Crash recovery: backend process tree killed mid dry run, restarted, "
                  "run resumed", "",
                  "| Rows per page | Killed at row (checkpoint) | Backend restart s | "
                  "INTERRUPTED after kill s | Resume scope | Typed before crash | "
                  "Durable on portal | Lost in browser, re-entered | Re-typed although on "
                  "portal | Resumed run | Final wrong / missing (oracle) |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for crash in results["crash"]:
            acc = crash.get("accounting") or {}
            final = crash.get("final_oracle") or {}
            at_kill = crash.get("at_kill") or {}
            lines.append(
                f"| {crash['page_size'] or 'one page'} | {at_kill.get('processed')} "
                f"({at_kill.get('checkpoint')}) | {crash.get('restart_s')} | "
                f"{crash.get('detected_s_after_kill')} "
                f"({crash.get('parent_status_after_restart')}) | {acc.get('resume_scope')} | "
                f"{acc.get('typed_before_stop')} | {acc.get('durable_on_portal_at_stop')} | "
                f"{acc.get('lost_in_browser_at_stop')} | "
                f"{acc.get('retyped_although_on_portal')} | "
                f"{(crash.get('child') or {}).get('status', crash.get('error', '-'))} | "
                f"{final.get('wrong', '-')} / {final.get('missing', '-')} |")
        lines.append("")
    lines += load_markdown(results, summary)
    lines.append(totals_markdown(results))
    return "\n".join(lines)


def load_markdown(results: Dict[str, Any], summary: Dict[str, Any]) -> List[str]:
    """Foreign CPU load (other processes) in each run's time window, if measured."""
    overall = results.get("machine_load") or {}
    if not overall.get("samples"):
        return []
    lines = ["### Machine load during the runs (CPU used by processes outside the bench, "
             "% of all logical CPUs; one value per run, in rep order)", "",
             f"Whole bench: {overall['samples']} samples every {overall.get('interval_s')} s, "
             f"foreign CPU mean {overall['foreign_mean']} %, max {overall['foreign_max']} %, "
             f"{round(100 * overall['share_over_10pct'], 1)} % of samples above 10 %.", "",
             "| Runs | Mode | Foreign CPU, mean over the run | Foreign CPU, highest sample |",
             "|---|---|---|---|"]
    for key in SINGLE_ORDER:
        for mode in ("dry", "live"):
            data = (summary["single"].get(key) or {}).get(mode)
            if data:
                lines.append(f"| {key} | {mode} | {_cell(data['foreign_cpu_mean'])} | "
                             f"{_cell(data['foreign_cpu_max'])} |")
    rescues = [(e["scenario"], (e.get("rescue") or {}).get("child"))
               for e in results.get("single", []) if (e.get("rescue") or {}).get("child")]
    for key, child in rescues:
        load = child.get("machine_load") or {}
        lines.append(f"| {key} resume #{child['run_id']} | dry | {_v(load.get('foreign_mean'))} "
                     f"| {_v(load.get('foreign_max'))} |")
    for p in summary.get("pool") or []:
        lines.append(f"| S6, {p['workers']} worker(s) | dry, whole makespan | "
                     f"{_cell(p['foreign_cpu_mean'])} | {_cell(p['foreign_cpu_max'])} |")
    for crash in results.get("crash", []):
        for label, run in (("crashed run", crash.get("parent")),
                           ("resumed run", crash.get("child"))):
            load = (run or {}).get("machine_load") or {}
            if run:
                lines.append(f"| S7 {crash['page_size'] or 'one page'}, {label} | dry | "
                             f"{_v(load.get('foreign_mean'))} | {_v(load.get('foreign_max'))} |")
    lines.append("")
    return lines


# ------------------------------------------------------------------ machine
def machine_info() -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "os": platform.platform(), "python": platform.python_version(),
        "logical_cpus": os.cpu_count(), "machine": platform.machine(),
    }
    if os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                 r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            info["cpu"] = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
        except OSError:
            pass
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            info["ram_gb"] = round(status.ullTotalPhys / 2 ** 30, 1)
        except Exception:  # noqa: BLE001
            pass
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_Processor | Measure-Object NumberOfCores -Sum).Sum"],
                capture_output=True, text=True, timeout=30).stdout.strip()
            info["physical_cores"] = int(out) if out.isdigit() else None
        except Exception:  # noqa: BLE001
            pass
    else:
        try:
            text = Path("/proc/cpuinfo").read_text()
            info["cpu"] = re.search(r"model name\s*:\s*(.*)", text).group(1)
            mem = Path("/proc/meminfo").read_text()
            info["ram_gb"] = round(int(re.search(r"MemTotal:\s*(\d+)", mem).group(1))
                                   / 2 ** 20, 1)
        except Exception:  # noqa: BLE001
            pass
    try:
        from importlib.metadata import version
        info["packages"] = {p: version(p) for p in
                            ("playwright", "fastapi", "uvicorn", "sqlalchemy", "httpx")}
    except Exception:  # noqa: BLE001
        pass
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            info["chromium"] = browser.version
            browser.close()
    except Exception as exc:  # noqa: BLE001
        info["chromium"] = f"unknown ({exc})"
    return info


# --------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--render", metavar="RESULTS_JSON",
                        help="print the tables of an earlier results file and exit")
    parser.add_argument("--write", action="store_true",
                        help="with --render: also store the re-rendered summary and tables "
                             "in that file (the raw run data is not touched)")
    parser.add_argument("--compare", metavar="BEFORE_JSON",
                        help="with --render: also print before/after tables against an "
                             "earlier results file (same scenarios and seeds)")
    parser.add_argument("--workdir", help="scratch directory for databases, artifacts and "
                                          "logs (required unless --render)")
    parser.add_argument("--out", help="results JSON (default <workdir>/results.json)")
    parser.add_argument("--only", default="", help="comma-separated scenario keys")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--external", action="store_true",
                        help="use the stack already running on 8000/9000")
    args = parser.parse_args()
    if args.render:
        path = Path(args.render)
        saved = json.loads(path.read_text(encoding="utf-8"))
        ok_single = [e for e in saved["single"] if "error" not in e]
        summary = summarise({**saved, "single": ok_single})
        tables = markdown({**saved, "single": ok_single}, summary)
        print(tables)
        comparison = None
        if args.compare:
            before = json.loads(Path(args.compare).read_text(encoding="utf-8"))
            comparison = compare_markdown(before, saved)
            print(comparison)
        if args.write:
            saved["summary"], saved["markdown"] = summary, tables
            if comparison is not None:
                saved["comparison"] = {"before": str(Path(args.compare).resolve()),
                                       "markdown": comparison}
            path.write_text(json.dumps(saved, indent=2, default=str), encoding="utf-8")
        return 0
    if not args.workdir:
        parser.error("--workdir is required")

    workdir = Path(args.workdir).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    out = Path(args.out).resolve() if args.out else workdir / "results.json"
    wanted = [k.strip().upper() for k in args.only.split(",") if k.strip()] or \
        SINGLE_ORDER + ["S6", "S7"]

    started = datetime.now(timezone.utc)
    results: Dict[str, Any] = {
        "started_at": started.isoformat(), "command": " ".join([Path(sys.executable).name]
                                                              + sys.argv),
        "machine": machine_info(), "seed": SEED, "rescue_seed_offset": RESCUE_SEED_OFFSET,
        "sample": SAMPLE.name,
        "base_settings": BASE_SETTINGS, "scenarios": SCENARIOS,
        "pool": {"sizes": POOL_SIZES, "batches": POOL_BATCHES},
        "crash_variants": [{"page_size": p, "kill_at_row": k} for p, k in CRASH_VARIANTS],
    }
    log(f"machine: {json.dumps(results['machine'])}")

    stack = Stack(workdir, managed=not args.external)
    api = Api()
    bench: Optional[Bench] = None
    failures: List[str] = []
    load = LoadMonitor()
    load.start()
    try:
        stack.start()
        api.login()
        bench = Bench(api, stack, args.reps, load)
        results["expected_rows"] = len(bench.expected)

        repeated = [k for k in SINGLE_ORDER if k in wanted and SCENARIOS[k].get("repeat")]
        once = [k for k in SINGLE_ORDER if k in wanted and not SCENARIOS[k].get("repeat")]
        # Repetitions are interleaved (S1 S1T S3 S5, S1 S1T S3 S5, ...) so a
        # drift in machine state (thermals, background load) hits every
        # scenario alike instead of one scenario's whole series.
        plan = [(k, rep) for rep in range(1, args.reps + 1) for k in repeated] + \
               [(k, 1) for k in once]
        for key, rep in plan:
            try:
                bench.single(key, rep)
            except Exception as exc:  # noqa: BLE001 - report it, keep benchmarking
                failures.append(f"{key} rep {rep}: {exc}")
                log(f"{key} rep {rep} FAILED: {exc}")
                bench.results["single"].append({"scenario": key, "rep": rep,
                                                "error": str(exc)})
        if "S6" in wanted:
            for rep in range(1, args.reps + 1):
                for workers in POOL_SIZES:
                    try:
                        bench.pool(workers, rep)
                    except Exception as exc:  # noqa: BLE001
                        failures.append(f"S6 workers={workers} rep {rep}: {exc}")
                        log(f"S6 workers={workers} rep {rep} FAILED: {exc}")
        if "S7" in wanted:
            if args.external:
                failures.append("S7 skipped: needs the managed stack (no --external)")
            else:
                for page_size, kill_at in CRASH_VARIANTS:
                    try:
                        bench.crash(page_size, kill_at)
                    except Exception as exc:  # noqa: BLE001
                        failures.append(f"S7 page size {page_size}: {exc}")
                        log(f"S7 page size {page_size} FAILED: {exc}")
    finally:
        if bench is not None:
            results.update(bench.results)
            try:
                api.chaos_reset()
            except Exception:  # noqa: BLE001
                pass
        stack.stop()
        load.stop()
        results["finished_at"] = datetime.now(timezone.utc).isoformat()
        results["failures"] = failures
        results["machine_load"] = load.overall()
        results["load_samples"] = [[t.isoformat(timespec="seconds"), busy, own, foreign]
                                   for t, busy, own, foreign in load.samples]
        results["load_who"] = [[t.isoformat(timespec="seconds"), who] for t, who in load.who]
        results["logs"] = {k: str(v) for k, v in stack.logs.items()}
        results["log_health"] = {}
        for name, path in stack.logs.items():
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            results["log_health"][name] = {
                "tracebacks": text.count("Traceback (most recent call last)"),
                "error_lines": sum(1 for line in text.splitlines()
                                   if line.startswith("ERROR")),
                "http_500": len(re.findall(r'" 500\b', text)),
            }
        if bench is not None:
            ok_single = [e for e in results["single"] if "error" not in e]
            results["summary"] = summarise({**results, "single": ok_single})
            results["markdown"] = markdown({**results, "single": ok_single},
                                           results["summary"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
        log(f"results written to {out}")
    if results.get("markdown"):
        print()
        print(results["markdown"])
    if failures:
        print("\nFAILURES:\n- " + "\n- ".join(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
