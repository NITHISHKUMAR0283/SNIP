from datetime import datetime, timedelta, timezone
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from fastapi.security import OAuth2PasswordRequestForm

from src.auth.database import (
    PasswordResetChallenge,
    User,
    UserStatus,
    get_db,
)
from src.auth.email import EmailDeliveryError, send_password_reset_code
from src.auth.login import (
    create_access_token,
    create_password_change_token,
    get_password_change_user,
    hash_pass,
    verify_pass,
)
from src.schemas.users import (
    PasswordChangeRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
)

router = APIRouter(prefix="/login", tags=["login"])
logger = logging.getLogger(__name__)
PASSWORD_RESET_TTL = timedelta(minutes=10)
PASSWORD_RESET_COOLDOWN = timedelta(seconds=60)
PASSWORD_RESET_MAX_ATTEMPTS = 5


def _invalid_reset_code() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="The reset code is invalid or expired",
    )


@router.post("")
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.email == form_data.username))
    if (
        user is None
        or not user.is_active
        or user.status
        not in {UserStatus.INVITED.value, UserStatus.ACTIVE.value}
        or not verify_pass(user.hashed_pass, form_data.password)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.must_change_password:
        return {
            "requires_password_change": True,
            "password_change_token": create_password_change_token(user.user_id),
            "token_type": "bearer",
        }

    if user.status != UserStatus.ACTIVE.value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is not active",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token({"sub": str(user.user_id)})
    return {
        "access_token": access_token,
        "requires_password_change": False,
        "token_type": "bearer",
    }


@router.post("/change-password")
def change_password(
    password_data: PasswordChangeRequest,
    user: User = Depends(get_password_change_user),
    db: Session = Depends(get_db),
):
    if verify_pass(user.hashed_pass, password_data.new_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a password different from your temporary password",
        )

    user.hashed_pass = hash_pass(password_data.new_password)
    user.must_change_password = False
    user.status = UserStatus.ACTIVE.value
    db.commit()
    return {
        "access_token": create_access_token({"sub": str(user.user_id)}),
        "token_type": "bearer",
    }


@router.post("/password-reset/request", status_code=status.HTTP_202_ACCEPTED)
def request_password_reset(
    reset_request: PasswordResetRequest,
    db: Session = Depends(get_db),
):
    generic_response = {
        "detail": (
            "If an active account exists for that email and has completed "
            "first-time setup, a reset code may be sent. Check your inbox and spam folder."
        )
    }
    email = reset_request.email.strip().casefold()
    user = db.scalar(
        select(User)
        .where(func.lower(User.email) == email)
        .with_for_update()
    )
    if (
        user is None
        or not user.is_active
        or user.status != UserStatus.ACTIVE.value
        or user.must_change_password
    ):
        return generic_response

    now = datetime.now(timezone.utc)
    recent_challenge = db.scalar(
        select(PasswordResetChallenge)
        .where(
            PasswordResetChallenge.user_id == user.user_id,
            PasswordResetChallenge.created_at >= now - PASSWORD_RESET_COOLDOWN,
        )
        .order_by(PasswordResetChallenge.created_at.desc())
    )
    if recent_challenge is not None:
        return generic_response

    outstanding_challenges = db.scalars(
        select(PasswordResetChallenge).where(
            PasswordResetChallenge.user_id == user.user_id,
            PasswordResetChallenge.consumed_at.is_(None),
        )
    ).all()
    for challenge in outstanding_challenges:
        challenge.consumed_at = now

    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = PasswordResetChallenge(
        user_id=user.user_id,
        code_hash=hash_pass(code),
        expires_at=now + PASSWORD_RESET_TTL,
    )
    db.add(challenge)
    db.commit()

    try:
        send_password_reset_code(user.email, code)
    except EmailDeliveryError as exc:
        logger.exception("Password reset email delivery failed")
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not send the reset email. Try again later.",
        ) from exc

    return generic_response


@router.post("/password-reset/confirm")
def confirm_password_reset(
    reset_data: PasswordResetConfirm,
    db: Session = Depends(get_db),
):
    email = reset_data.email.strip().casefold()
    user = db.scalar(
        select(User)
        .where(func.lower(User.email) == email)
        .with_for_update()
    )
    if (
        user is None
        or not user.is_active
        or user.status != UserStatus.ACTIVE.value
        or user.must_change_password
    ):
        raise _invalid_reset_code()

    challenge = db.scalar(
        select(PasswordResetChallenge)
        .where(
            PasswordResetChallenge.user_id == user.user_id,
            PasswordResetChallenge.consumed_at.is_(None),
        )
        .order_by(PasswordResetChallenge.created_at.desc())
        .with_for_update()
    )
    if challenge is None:
        raise _invalid_reset_code()

    now = datetime.now(timezone.utc)
    if (
        challenge.expires_at <= now
        or challenge.failed_attempts >= PASSWORD_RESET_MAX_ATTEMPTS
    ):
        challenge.consumed_at = now
        db.commit()
        raise _invalid_reset_code()

    if not verify_pass(challenge.code_hash, reset_data.code):
        challenge.failed_attempts += 1
        if challenge.failed_attempts >= PASSWORD_RESET_MAX_ATTEMPTS:
            challenge.consumed_at = now
        db.commit()
        raise _invalid_reset_code()

    if verify_pass(user.hashed_pass, reset_data.new_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a password different from your current password",
        )

    user.hashed_pass = hash_pass(reset_data.new_password)
    user.must_change_password = False
    challenge.consumed_at = now
    db.commit()
    return {
        "detail": "Password reset successful. Sign in with your new password."
    }