"""Authentication: sign in, current user, password change."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..constants import AuditAction
from ..database import get_db
from ..deps import get_current_user
from ..models import User
from ..schemas import LoginRequest, LoginResponse, UserOut
from ..security import (
    create_token, hash_password, needs_rehash, password_problem, verify_password,
)
from ..seed import demo_accounts
from ..services import audit as audit_service

router = APIRouter(prefix="/api/auth", tags=["auth"])


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class ProfileUpdate(BaseModel):
    name: str


@router.post("/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED,
                            "That email and password combination is not recognised.")
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "This account has been deactivated. Contact the exam cell.")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)
    user.last_login_at = datetime.utcnow()
    audit_service.record(
        db, user, AuditAction.LOGIN, "user", user.id,
        summary=f"{user.name} signed in.",
        after={"email": user.email, "role": user.role},
    )
    db.commit()
    return {"token": create_token(user.id, user.token_version or 0),
            "user": UserOut.model_validate(user)}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return UserOut.model_validate(user)


@router.patch("/me", response_model=UserOut)
def update_me(payload: ProfileUpdate, db: Session = Depends(get_db),
              user: User = Depends(get_current_user)):
    name = payload.name.strip()
    if len(name) < 2:
        raise HTTPException(400, "Enter your full name.")
    before = user.name
    user.name = name
    audit_service.record(db, user, AuditAction.USER_UPDATED, "user", user.id,
                         summary=f"{before} renamed their profile to {name}.",
                         before={"name": before}, after={"name": name})
    db.commit()
    return UserOut.model_validate(user)


@router.post("/change-password", response_model=LoginResponse)
def change_password(payload: ChangePasswordRequest, db: Session = Depends(get_db),
                    user: User = Depends(get_current_user)):
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(400, "Your current password is not correct.")
    problem = password_problem(payload.new_password)
    if problem:
        raise HTTPException(400, problem)
    if payload.new_password == payload.current_password:
        raise HTTPException(400, "Choose a password different from the current one.")
    user.password_hash = hash_password(payload.new_password)
    user.must_change_password = False
    user.token_version = (user.token_version or 0) + 1
    audit_service.record(db, user, AuditAction.PASSWORD_CHANGED, "user", user.id,
                         summary=f"{user.name} changed their password.")
    db.commit()
    # Other sessions are signed out; this one gets a fresh token.
    return {"token": create_token(user.id, user.token_version),
            "user": UserOut.model_validate(user)}


@router.get("/demo-accounts")
def list_demo_accounts():
    """One-click sign-in shortcuts. Empty unless SEED_DEMO_DATA is on."""
    return demo_accounts()
