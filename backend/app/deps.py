"""FastAPI dependencies: authentication and role checks."""
from typing import Callable, Optional

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from .database import get_db
from .models import User
from .security import decode_token_payload

ROLES = ("faculty", "hod", "admin")
ROLE_LABELS = {"faculty": "Faculty", "hod": "Head of Department", "admin": "Exam cell admin"}


def account_problem(user: Optional[User], token_version) -> Optional[str]:
    """Why a token issued at `token_version` no longer speaks for `user`, or None.

    Shared by bearer tokens and run stream tokens (and the open event stream,
    which re-checks it), so a deactivated account or a changed password ends
    every kind of access at once.
    """
    if user is None:
        return "Account not found."
    if not user.is_active:
        return "This account has been deactivated."
    try:
        version = int(token_version or 0)
    except (TypeError, ValueError):
        return "Session expired. Sign in again."
    if version != int(user.token_version or 0):
        return "Your password changed. Sign in again."
    return None


def get_current_user(
    authorization: str = Header(default=""),
    db: Session = Depends(get_db),
) -> User:
    if not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue.")
    payload = decode_token_payload(authorization.split(" ", 1)[1].strip())
    if payload is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Session expired. Sign in again.")
    try:
        user = db.get(User, int(payload.get("sub")))
    except (TypeError, ValueError):
        user = None
    problem = account_problem(user, payload.get("ver", 0))
    if problem:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, problem)
    return user


def require_roles(*roles: str) -> Callable[..., User]:
    """Dependency factory: the signed-in user must hold one of `roles`."""
    allowed = set(roles)

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            names = " or ".join(ROLE_LABELS.get(r, r) for r in roles)
            raise HTTPException(status.HTTP_403_FORBIDDEN,
                                f"Only {names} accounts can do that.")
        return user

    return checker


require_admin = require_roles("admin")
require_manager = require_roles("admin", "hod")
