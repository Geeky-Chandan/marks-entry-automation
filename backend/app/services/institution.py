"""Institution identity, editable at runtime from the admin screens.

branding.json seeds the defaults; after that the values live in app_settings,
so renaming the institution or replacing the logo never needs a restart.
"""
from pathlib import Path
from typing import Dict, Optional

from sqlalchemy.orm import Session

from ..config import BRANDING_DIR, SEED_DEMO_DATA
from . import settings_store

LOGO_EXTENSIONS = (".png", ".jpg", ".jpeg", ".svg", ".webp")
LOGO_MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".svg": "image/svg+xml", ".webp": "image/webp"}


def custom_logo() -> Optional[Path]:
    for ext in LOGO_EXTENSIONS:
        candidate = BRANDING_DIR / f"logo{ext}"
        if candidate.is_file():
            return candidate
    return None


def save_logo(content: bytes, filename: str) -> Path:
    ext = Path(filename).suffix.lower()
    if ext not in LOGO_EXTENSIONS:
        raise ValueError("Upload the logo as PNG, JPG, SVG or WEBP.")
    for old in BRANDING_DIR.glob("logo.*"):
        old.unlink(missing_ok=True)
    target = BRANDING_DIR / f"logo{ext}"
    target.write_bytes(content)
    return target


def public_branding(db: Session) -> Dict:
    values = settings_store.get_all(db)
    logo = custom_logo()
    return {
        "name": values.get("institution_name", ""),
        "short_name": values.get("institution_short_name", ""),
        "campus": values.get("institution_campus", ""),
        "department": values.get("department_name", ""),
        "academic_year": values.get("academic_year", ""),
        "website": values.get("institution_website", ""),
        "logo": "/logo.png",
        "logo_url": f"/api/branding/logo?v={int(logo.stat().st_mtime)}" if logo else "/logo.png",
        "demo_mode": SEED_DEMO_DATA,
    }
