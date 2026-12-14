"""Read/write access to the app_settings key-value table."""
import json
from typing import Dict, Optional

from sqlalchemy.orm import Session

from ..config import DEFAULT_SETTINGS
from ..models import AppSetting


def ensure_defaults(db: Session) -> None:
    existing = {s.key for s in db.query(AppSetting).all()}
    for key, value in DEFAULT_SETTINGS.items():
        if key not in existing:
            db.add(AppSetting(key=key, value=value))
    db.commit()


def get_all(db: Session) -> Dict[str, str]:
    values = dict(DEFAULT_SETTINGS)
    for setting in db.query(AppSetting).all():
        values[setting.key] = setting.value
    return values


def get_setting(db: Session, key: str, default: str = "") -> str:
    setting = db.get(AppSetting, key)
    if setting is not None:
        return setting.value
    return DEFAULT_SETTINGS.get(key, default)


def get_float_setting(db: Session, key: str, default: float) -> float:
    try:
        return float(get_setting(db, key, str(default)))
    except (TypeError, ValueError):
        return default


def get_bool_setting(db: Session, key: str, default: bool = False) -> bool:
    raw = get_setting(db, key, "true" if default else "false")
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


NUMERIC_KEYS = {
    "auto_accept_threshold": (0, 100), "review_threshold": (0, 100),
    "name_mismatch_threshold": (0, 100), "max_rows_per_batch": (1, 100000),
    "min_name_length": (0, 50), "outlier_zscore": (0.5, 10),
    "uniform_share_percent": (0, 100), "full_marks_share_percent": (0, 100),
    "anomaly_min_sample": (2, 10000),
    "automation_max_workers": (1, 8), "automation_retry_attempts": (1, 10),
    "automation_backoff_ms": (0, 30000), "automation_circuit_breaker": (1, 1000),
    "automation_action_timeout_ms": (1000, 120000), "automation_type_delay_ms": (0, 500),
    "automation_artifact_keep_runs": (1, 10000),
    "ocr_max_concurrent": (1, 4),
}
# Numeric settings that count something, so a fraction makes no sense.
WHOLE_NUMBER_KEYS = {"ocr_max_concurrent"}
# Settings limited to a fixed set of values (compared case-insensitively).
CHOICE_KEYS = {"scan_engine": ("ocr", "claude")}
# Labels for messages where "Key name" would read badly.
LABELS = {"ocr_max_concurrent": "OCR sheets read at once",
          "scan_engine": "Paper sheet reader"}


def _label(key: str) -> str:
    return LABELS.get(key) or key.replace('_', ' ').capitalize()


def validate(values: Dict[str, str]) -> Optional[str]:
    """Return a message for the first invalid value, or None."""
    for key, (low, high) in NUMERIC_KEYS.items():
        if key not in values:
            continue
        try:
            number = float(values[key])
        except (TypeError, ValueError):
            return f"{_label(key)} must be a number."
        if not low <= number <= high:
            return f"{_label(key)} must be between {low} and {high}."
        if key in WHOLE_NUMBER_KEYS and number != int(number):
            return f"{_label(key)} must be a whole number."
    for key, choices in CHOICE_KEYS.items():
        if key in values and str(values[key] or "").strip().lower() not in choices:
            return f"{_label(key)} must be one of: {', '.join(choices)}."
    if "portal_selectors" in values:
        try:
            parsed = json.loads(values["portal_selectors"] or "{}")
        except json.JSONDecodeError as exc:
            return f"Portal selectors are not valid JSON: {exc.msg} (line {exc.lineno})."
        if not isinstance(parsed, dict) or not all(isinstance(v, str) for v in parsed.values()):
            return "Portal selectors must be a JSON object of name -> selector strings."
    if "portal_url" in values and values["portal_url"] and not str(
            values["portal_url"]).startswith(("http://", "https://")):
        return "Portal URL must start with http:// or https://."
    return None


def update(db: Session, values: Dict[str, str]) -> Dict[str, str]:
    for key, value in values.items():
        setting = db.get(AppSetting, key)
        if setting is None:
            db.add(AppSetting(key=key, value=str(value)))
        else:
            setting.value = str(value)
    db.commit()
    return get_all(db)
