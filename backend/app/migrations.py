"""Additive schema migrations.

SQLAlchemy's create_all() only creates missing *tables*, never missing columns.
An existing database from an earlier build would therefore be missing newer
columns and every query against them would fail. This module adds any column
that is absent, which is safe to run on every start. It uses SQLAlchemy's
inspector, so it works on SQLite and PostgreSQL alike.

It also creates the unique indexes that make the API's invariants hold under
concurrency (one active run per batch, one event per client_event_id and per
sequence number of a run), and scrubs secrets out of old audit entries.
"""
import json
import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from .security import CHANGED_SECRET, MASKED_SECRET, SECRET_SETTING_KEYS

logger = logging.getLogger("marks-entry.migrations")

# table -> [(column, SQL type, default python value or None)]
ADDITIVE_COLUMNS = {
    "automation_runs": [
        ("scope_row_ids", "TEXT", "[]"),
        ("checkpoint_index", "INTEGER", 0),
        ("last_row_id", "INTEGER", None),
        ("resumed_from_run_id", "INTEGER", None),
        ("already_done_count", "INTEGER", 0),
        ("channel", "VARCHAR(16)", "engine"),
        ("profile_id", "INTEGER", None),
        ("profile_name", "VARCHAR(120)", ""),
        ("retry_count", "INTEGER", 0),
        ("heal_count", "INTEGER", 0),
        ("relogin_count", "INTEGER", 0),
        ("page_count", "INTEGER", 0),
        ("duration_ms", "INTEGER", 0),
        ("avg_row_ms", "INTEGER", 0),
        ("p95_row_ms", "INTEGER", 0),
        ("trace_file", "VARCHAR(255)", ""),
        ("video_file", "VARCHAR(255)", ""),
        ("reconciliation", "TEXT", ""),
        ("priority", "INTEGER", 0),
        ("scheduled_for", "TIMESTAMP", None),
        ("worker_id", "VARCHAR(64)", ""),
        ("heartbeat_at", "TIMESTAMP", None),
    ],
    "automation_events": [
        ("duration_ms", "INTEGER", 0),
        ("attempt", "INTEGER", 1),
        ("meta", "TEXT", ""),
        ("client_event_id", "VARCHAR(64)", ""),
    ],
    "batch_rows": [
        ("recommendation", "TEXT", "{}"),
        ("source_note", "TEXT", ""),
        ("source_page", "INTEGER", None),
        ("source_box", "TEXT", None),
        ("source_confidence", "FLOAT", None),
    ],
    "users": [
        ("is_active", "BOOLEAN", True),
        ("token_version", "INTEGER", 0),
        ("must_change_password", "BOOLEAN", False),
        ("last_login_at", "TIMESTAMP", None),
    ],
    "courses": [
        ("credits", "INTEGER", 0),
        ("faculty_id", "INTEGER", None),
        ("is_active", "BOOLEAN", True),
    ],
    "students": [
        ("programme", "VARCHAR(120)", ""),
        ("batch_year", "VARCHAR(16)", ""),
        ("email", "VARCHAR(160)", ""),
    ],
    "exams": [
        ("is_locked", "BOOLEAN", False),
    ],
    "upload_batches": [
        ("source_type", "VARCHAR(16)", "sheet"),
        ("ai_insights", "TEXT", ""),
        ("source_pages", "TEXT", "[]"),
    ],
}


def _literal(value, dialect: str) -> str:
    if isinstance(value, bool):
        if dialect == "sqlite":
            return "1" if value else "0"
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


# (index name, table, CREATE statement). Partial unique indexes work on
# SQLite (3.8+) and PostgreSQL alike. The API checks these rules before it
# writes; the indexes make them hold when two requests race past the check.
UNIQUE_INDEXES = [
    # At most one queued, running or paused run per batch (one live sheet,
    # one submitter): two concurrent "start run" requests cannot both win.
    ("uq_automation_runs_active_batch", "automation_runs",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_automation_runs_active_batch "
     "ON automation_runs (batch_id) WHERE status IN ('QUEUED', 'RUNNING', 'PAUSED')"),
    # The extension's outbox idempotency key: a replayed event is stored once.
    ("uq_automation_events_client_event", "automation_events",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_automation_events_client_event "
     "ON automation_events (run_id, client_event_id) WHERE client_event_id <> ''"),
    # Stream and event cursors read "sequence > n"; a duplicated sequence
    # number would make them skip an event for good.
    ("uq_automation_events_run_sequence", "automation_events",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_automation_events_run_sequence "
     "ON automation_events (run_id, sequence)"),
]


def run_migrations(engine: Engine) -> list:
    """Add any missing column and index, and scrub secrets from the audit log.

    Returns what was changed (column and index names, scrubbed entries).
    """
    added = []
    dialect = engine.dialect.name
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    with engine.begin() as connection:
        for table, columns in ADDITIVE_COLUMNS.items():
            if table not in tables:
                continue
            present = {c["name"] for c in inspector.get_columns(table)}
            for name, sql_type, default in columns:
                if name in present:
                    continue
                definition = sql_type
                if default is not None:
                    definition += f" NOT NULL DEFAULT {_literal(default, dialect)}"
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
                added.append(f"{table}.{name}")
                logger.info("Added column %s.%s", table, name)
    added.extend(_create_unique_indexes(engine, tables))
    if "audit_logs" in tables:
        with engine.begin() as connection:
            scrubbed = scrub_audit_secrets(connection)
        if scrubbed:
            added.append(f"audit_logs: secrets masked in {scrubbed} entr"
                         + ("y" if scrubbed == 1 else "ies"))
    return added


def _create_unique_indexes(engine: Engine, tables: set) -> list:
    """Create each missing unique index in its own transaction.

    A database written by an earlier build may already break a rule (two
    active runs on one batch, a duplicated event sequence). Then that one
    index is skipped with a warning instead of stopping the server; the API's
    own checks still apply, and the next start tries again.
    """
    created = []
    existing = {}
    for table in {t for _, t, _ in UNIQUE_INDEXES} & tables:
        existing[table] = {ix["name"] for ix in inspect(engine).get_indexes(table)}
    for name, table, statement in UNIQUE_INDEXES:
        if table not in tables or name in existing.get(table, set()):
            continue
        try:
            with engine.begin() as connection:
                connection.execute(text(statement))
        except SQLAlchemyError as exc:
            logger.warning(
                "Could not create unique index %s on %s: existing rows break the rule "
                "it enforces (%s). Clean them up and restart to enable it.",
                name, table, exc.__class__.__name__)
            continue
        created.append(f"index {name}")
        logger.info("Created unique index %s", name)
    return created


def scrub_audit_secrets(connection: Connection) -> int:
    """Mask secret settings that older builds wrote into audit entries.

    SETTINGS_UPDATED used to store the portal password in plain text in
    before_state / after_state, and every signed-in user can read the audit
    log. Idempotent: already masked values are left alone. Returns the number
    of entries rewritten.
    """
    clauses = " OR ".join(
        f"before_state LIKE :k{i} OR after_state LIKE :k{i}"
        for i in range(len(SECRET_SETTING_KEYS)))
    params = {f"k{i}": f"%{key}%" for i, key in enumerate(sorted(SECRET_SETTING_KEYS))}
    rows = connection.execute(
        text(f"SELECT id, before_state, after_state FROM audit_logs WHERE {clauses}"),
        params).fetchall()
    rewritten = 0
    for entry_id, before_raw, after_raw in rows:
        before, before_changed = _masked_state(before_raw, MASKED_SECRET)
        after, after_changed = _masked_state(after_raw, CHANGED_SECRET)
        if not (before_changed or after_changed):
            continue
        connection.execute(
            text("UPDATE audit_logs SET before_state = :before, after_state = :after "
                 "WHERE id = :id"),
            {"before": before, "after": after, "id": entry_id})
        rewritten += 1
    if rewritten:
        logger.info("Masked secret settings in %d audit entr%s", rewritten,
                    "y" if rewritten == 1 else "ies")
    return rewritten


def _masked_state(raw: str, marker: str):
    """(JSON text with secret keys masked, whether anything changed)."""
    try:
        state = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return raw, False
    if not isinstance(state, dict):
        return raw, False
    changed = False
    for key in SECRET_SETTING_KEYS:
        value = state.get(key)
        if value and value not in (MASKED_SECRET, CHANGED_SECRET):
            state[key] = marker
            changed = True
    if not changed:
        return raw, False
    return json.dumps(state, ensure_ascii=False, default=str), True
