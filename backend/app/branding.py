"""Reads branding.json, the single source of truth for institution details.

The backend, the mock portal and the sample-data generator all load the same
file, so rebranding the system for a different college is a one-file change.
If the file is missing or malformed the defaults below keep the system running.
"""
import json
from pathlib import Path
from typing import Any, Dict, List

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
BRANDING_PATH = PROJECT_ROOT / "branding.json"

FALLBACK: Dict[str, Any] = {
    "institution": {
        "name": "GURU GOBIND SINGH INDRAPRASTHA UNIVERSITY",
        "short_name": "GGSIPU EDC",
        "campus": "East Delhi Campus",
        "department": "Department of Computer Science & Engineering",
        "portal_title": "Controller of Examinations - Internal Assessment Entry System",
        "logo": "logo.png",
        "academic_year": "2025-26",
    },
    "enrollment": {"format": "{index:03d}13302722"},
    "faculty": [],
    "courses": [],
    "exams": [],
    "students": [],
}


def _load() -> Dict[str, Any]:
    try:
        data = json.loads(BRANDING_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(FALLBACK)
    merged = dict(FALLBACK)
    merged.update({k: v for k, v in data.items() if not k.startswith("_")})
    institution = dict(FALLBACK["institution"])
    institution.update(data.get("institution", {}))
    merged["institution"] = institution
    return merged


BRANDING = _load()

INSTITUTION: Dict[str, str] = BRANDING["institution"]
ENROLLMENT_FORMAT: str = BRANDING.get("enrollment", {}).get(
    "format", FALLBACK["enrollment"]["format"]
)
# A real roster's enrollment numbers rarely follow one arithmetic pattern, so
# an explicit list takes priority when present: numbers[i] belongs to
# students[i]. The pattern remains a fallback for any index beyond the list,
# so growing the roster later does not require editing this file.
ENROLLMENT_NUMBERS: List[str] = BRANDING.get("enrollment", {}).get("numbers", [])
FACULTY: List[Dict[str, str]] = BRANDING.get("faculty", [])
COURSES: List[Dict[str, Any]] = BRANDING.get("courses", [])
EXAMS: List[Dict[str, Any]] = BRANDING.get("exams", [])
STUDENTS: List[str] = BRANDING.get("students", [])


def enrollment_for(index: int) -> str:
    """Return the enrollment number for student `index` (1-based).

    Prefers the explicit `enrollment.numbers` list; falls back to the
    `enrollment.format` pattern for any index that list does not cover.
    """
    if 1 <= index <= len(ENROLLMENT_NUMBERS):
        return ENROLLMENT_NUMBERS[index - 1]
    try:
        return ENROLLMENT_FORMAT.format(index=index)
    except (KeyError, IndexError, ValueError):
        return f"{index:03d}13302722"


def public_branding() -> Dict[str, str]:
    """The subset the web app and the extension are allowed to read."""
    return {
        "name": INSTITUTION.get("name", ""),
        "short_name": INSTITUTION.get("short_name", ""),
        "campus": INSTITUTION.get("campus", ""),
        "department": INSTITUTION.get("department", ""),
        "logo": INSTITUTION.get("logo", "logo.png"),
        "academic_year": INSTITUTION.get("academic_year", ""),
    }
