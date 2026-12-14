"""The v1 selector vocabulary, kept for the legacy `portal_selectors` setting.

Before portal profiles existed, the engine used one CSS selector per element,
and Settings -> Examination portal -> Selector overrides stored a JSON object
keyed by the names below, e.g. {"MARKS_INPUT": "input[name='m_{enrollment}']"}.
Saved settings still use these names, so they remain the documented keys of
that setting. profiles.LEGACY_KEY_MAP translates each one to a v2 profile
element (or path) and the override is prepended to that element's candidate
list. The values are the v1 defaults for the bundled portal.

New portals should be described with a portal profile instead
(docs/PORTAL_PROFILE_SPEC.md).
"""
from typing import Dict

LOGIN_PATH = "/login"
COURSES_PATH = "/courses"
ENTRY_PATH = "/entry/{portal_code}"

USERNAME_INPUT = "#username"
PASSWORD_INPUT = "#password"
LOGIN_SUBMIT = "#btn-login"
LOGIN_ERROR = ".portal-error"

SESSION_MARKER = "#session-user"

ENTRY_TABLE = "#marks-table"
ENTRY_ROW = "tr[data-enrollment='{enrollment}']"
MARKS_INPUT = "input[name='marks_{enrollment}']"
ROW_STATUS_CELL = "tr[data-enrollment='{enrollment}'] td.row-status"

PREVIEW_SUBMIT = "#btn-preview"
FINAL_SUBMIT = "#btn-final-submit"
CONFIRM_TABLE = "#confirm-table"
SUCCESS_BANNER = "#submission-success"
REFERENCE_NUMBER = "#reference-number"
PORTAL_VALIDATION_ERROR = "#portal-validation-error"

# v1 names with no v2 element: the engine no longer reads the row status cell.
UNMAPPED = ("ROW_STATUS_CELL",)


def defaults() -> Dict[str, str]:
    """Every v1 selector name and its default value."""
    return {k: v for k, v in globals().items() if k.isupper() and isinstance(v, str)}
