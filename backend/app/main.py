"""FastAPI application entry point."""
import logging
import re
from contextlib import asynccontextmanager
from typing import Optional, Sequence, Tuple

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import update
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from .automation import profiles as portal_profiles
from .automation import queue as run_queue
from .automation import runner
from .config import CORS_ORIGINS, FRONTEND_DIST, IS_PRODUCTION
from .constants import RunMode, RunStatus
from .database import Base, SessionLocal, engine, get_db
from .errors import envelope, register_error_handlers
from .models import AutomationRun
from .migrations import run_migrations
from .routers import (
    admin, ai, audit, automation, auth, batches, exams, extension, portal, profiles,
    scan, settings,
)
from .seed import seed
from .services import institution
from .services import scan as scan_service

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("marks-entry")


class _RedactQueryTokens(logging.Filter):
    """Keep credentials out of the access log.

    The run event stream takes a short-lived stream token in the query
    string (`st`, EventSource cannot send headers), and uvicorn logs the full
    request path. `token` is redacted too, in case an old client still sends
    the session token there (the server refuses it).
    """
    _TOKEN = re.compile(r"([?&](?:token|st)=)[^&\s]+")

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._TOKEN.sub(r"\1***", arg) if isinstance(arg, str)
                                else arg for arg in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactQueryTokens())


def bootstrap() -> None:
    """Create tables, apply additive migrations, load demo data and make sure a
    portal profile is active."""
    Base.metadata.create_all(bind=engine)
    added = run_migrations(engine)
    if added:
        logger.info("Schema updated: %s", ", ".join(added))
    db = SessionLocal()
    try:
        seed(db)
        portal_profiles.ensure_builtin(db)
    finally:
        db.close()


def _release_local_runs() -> int:
    """On shutdown: clear the heartbeat of runs this process was executing.

    Their worker threads die with the process. Without a heartbeat the next
    start, or the dispatcher's periodic recovery in another server sharing
    the database, marks them INTERRUPTED at once instead of a minute later,
    when the heartbeat goes stale. (A quick restart or `uvicorn --reload`
    would otherwise find a fresh heartbeat and leave the run RUNNING.)
    """
    db = SessionLocal()
    try:
        result = db.execute(
            update(AutomationRun)
            .where(AutomationRun.worker_id.startswith(f"{runner.worker_identity()}:",
                                                      autoescape=True),
                   AutomationRun.mode.in_((RunMode.DRY_RUN, RunMode.LIVE)),
                   AutomationRun.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)))
            .values(heartbeat_at=None)
            .execution_options(synchronize_session=False))
        db.commit()
        return result.rowcount or 0
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    bootstrap()
    # Marks runs orphaned by a previous process INTERRUPTED, then starts the
    # dispatcher that hands queued runs to the worker pool (and repeats that
    # recovery every queue.RECOVERY_SECONDS).
    run_queue.start_workers()
    try:
        yield
    finally:
        run_queue.stop_workers()
        # Runs still executing are abandoned with the process; releasing them
        # lets the next start mark them INTERRUPTED (resumable) right away.
        try:
            released = _release_local_runs()
            if released:
                logger.warning("Released %d run(s) this process was executing.", released)
        except Exception:  # noqa: BLE001 - never block shutdown
            logger.exception("Could not release this process's runs on shutdown")


class _BodySizeLimit:
    """Refuse oversized request bodies on routes that store what they receive.

    FastAPI reads and parses the whole body before a route can look at it,
    so the limit sits in front of the app: a declared Content-Length over the
    limit is refused at once (413), and a body streamed without one is cut
    off as soon as it passes the limit. Each entry is (path prefix, limit in
    bytes) or (path prefix, limit, message).
    """

    def __init__(self, app, limits: Sequence[Tuple]):
        self.app = app
        self.limits = tuple(limits)

    def _limit(self, path: str) -> Optional[Tuple[int, str]]:
        for prefix, limit, *message in self.limits:
            if path.startswith(prefix):
                return limit, (message[0] if message else
                               f"The request body is larger than {limit // 1024} KB.")
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in ("POST", "PUT", "PATCH"):
            return await self.app(scope, receive, send)
        found = self._limit(scope["path"])
        if found is None:
            return await self.app(scope, receive, send)
        limit, message = found
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            response = envelope(413, message)
            return await response(scope, receive, send)
        received = 0

        async def limited_receive():
            nonlocal received
            event = await receive()
            if event["type"] == "http.request":
                received += len(event.get("body", b""))
                if received > limit:
                    raise StarletteHTTPException(413, message)
            return event

        return await self.app(scope, limited_receive, send)


app = FastAPI(
    title="AI-Assisted Internal Examination Marks Entry & Verification System",
    version="2.0.0",
    description="Backend for parsing, validating, matching, approving and "
                "auto-entering internal examination marks.",
    lifespan=lifespan,
)

# Portal profiles (recorder uploads included) and extension event batches are
# JSON stored as received. Paper-sheet scans are capped at every file at its
# limit (the route checks each file); spreadsheet uploads are limited elsewhere.
# Added before CORS so its 413 still carries the CORS headers.
_SCAN_TOO_LARGE = (f"The upload is too large: at most {scan_service.MAX_FILES} files of up to "
                   f"{scan_service.MAX_FILE_MB} MB each can be read at once.")
app.add_middleware(_BodySizeLimit, limits=[
    ("/api/extension/profiles", 512 * 1024),
    ("/api/portal/profiles", 512 * 1024),
    ("/api/extension/runs/", 4 * 1024 * 1024),
    ("/api/scan", scan_service.MAX_UPLOAD_BYTES, _SCAN_TOO_LARGE),
    ("/api/ai/scan", scan_service.MAX_UPLOAD_BYTES, _SCAN_TOO_LARGE),
])

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    # localhost on any port, plus the Chrome extension origin.
    # The Chrome extension origin, plus localhost on any port in development.
    allow_origin_regex=(r"^chrome-extension://[a-z]+$" if IS_PRODUCTION else
                        r"^(chrome-extension://[a-z]+|http://(localhost|127\.0\.0\.1):\d+)$"),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_error_handlers(app)

app.include_router(auth.router)
app.include_router(exams.router)
app.include_router(batches.router)
app.include_router(automation.router)
app.include_router(extension.router)
app.include_router(audit.router)
app.include_router(settings.router)
app.include_router(admin.router)
app.include_router(ai.router)
app.include_router(scan.router)
app.include_router(portal.router)
app.include_router(profiles.router)

# Tables exist as soon as the module is imported, so scripts and tests that do
# not run the lifespan hook still work.
bootstrap()


@app.get("/api/branding")
def branding(db: Session = Depends(get_db)):
    """Institution details for the sign-in and landing screens.

    Public on purpose: it is the same information printed on a letterhead, and
    the login page needs it before anyone has a token.
    """
    return JSONResponse(institution.public_branding(db))


@app.get("/api/branding/logo")
def branding_logo():
    logo = institution.custom_logo()
    if logo is None:
        raise HTTPException(404, "No custom logo uploaded.")
    return FileResponse(logo, media_type=institution.LOGO_MEDIA_TYPES.get(logo.suffix.lower()))


@app.get("/api/health")
def health():
    return JSONResponse({"status": "ok", "service": "marks-entry-api", "version": app.version})


# --- production: serve the built React app from the same origin -------------
if (FRONTEND_DIST / "index.html").is_file():
    if (FRONTEND_DIST / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(404, "Not found.")
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and candidate.is_file() and FRONTEND_DIST.resolve() in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
