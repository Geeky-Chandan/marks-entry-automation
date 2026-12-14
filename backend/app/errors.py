"""Global exception handling.

Every error leaving the API uses one shape:

    {"success": false, "message": "...", "error_code": "...", "detail": "..."}

`detail` is kept alongside `message` so that any client written against
FastAPI's default envelope keeps working.
"""
import logging
import traceback
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("marks-entry")

STATUS_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHENTICATED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "STATE_CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
    502: "UPSTREAM_ERROR",
    503: "AI_UNAVAILABLE",
}


def envelope(status: int, message: str, error_code: str = "", **extra) -> JSONResponse:
    payload = {
        "success": False,
        "message": message,
        "error_code": error_code or STATUS_CODES.get(status, "ERROR"),
        # Backwards compatibility with FastAPI's default {"detail": ...}.
        "detail": message,
    }
    payload.update(extra)
    return JSONResponse(status_code=status, content=payload)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_request: Request, exc: StarletteHTTPException):
        message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return envelope(exc.status_code, message)

    @app.exception_handler(HTTPException)
    async def fastapi_http_handler(_request: Request, exc: HTTPException):
        message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return envelope(exc.status_code, message)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError):
        problems = []
        for error in exc.errors():
            location = " → ".join(str(part) for part in error.get("loc", ())[1:])
            problems.append(f"{location or 'body'}: {error.get('msg', 'invalid value')}")
        return envelope(
            422,
            "The request could not be processed: " + "; ".join(problems),
            "VALIDATION_ERROR",
            problems=problems,
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_handler(request: Request, exc: SQLAlchemyError):
        incident = uuid.uuid4().hex[:12]
        logger.error(
            "Database error %s on %s %s\n%s",
            incident, request.method, request.url.path,
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        )
        return envelope(
            500,
            "The database rejected that operation. The incident has been logged.",
            "DATABASE_ERROR",
            incident_id=incident,
        )

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        incident = uuid.uuid4().hex[:12]
        logger.error(
            "Unhandled %s %s on %s %s\n%s",
            incident, exc.__class__.__name__, request.method, request.url.path,
            "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
        )
        return envelope(
            500,
            "Something went wrong on the server. The incident has been logged.",
            "INTERNAL_ERROR",
            incident_id=incident,
        )
