from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from fastapi.security import OAuth2PasswordRequestForm

from src.auth.database import (
    PasswordResetChallenge,
    PasswordResetLink,
    PasswordSetupLink,
    User,
    UserStatus,
    get_db,
)
from src.auth.email import (
    EmailDeliveryError,
    send_password_reset_code,
    send_password_reset_link,
)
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
    PasswordResetOtpConfirm,
    PasswordResetRequest,
    PasswordSetupConfirm,
)

router = APIRouter(prefix="/login", tags=["login"])
logger = logging.getLogger(__name__)
PASSWORD_RESET_TTL = timedelta(minutes=10)
PASSWORD_RESET_COOLDOWN = timedelta(seconds=60)
PASSWORD_RESET_MAX_ATTEMPTS = 5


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
    is_otp = reset_request.delivery_method == "otp"
    delivery_description = "reset code" if is_otp else "reset link"
    generic_response = {
        "detail": (
            "If an active account exists for that email and has completed "
            f"first-time setup, a password {delivery_description} may be sent. "
            "Check your inbox and spam folder."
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
    recent_link = db.scalar(
        select(PasswordResetLink)
        .where(
            PasswordResetLink.user_id == user.user_id,
            PasswordResetLink.created_at >= now - PASSWORD_RESET_COOLDOWN,
        )
        .order_by(PasswordResetLink.created_at.desc())
    )
    recent_code = db.scalar(
        select(PasswordResetChallenge)
        .where(
            PasswordResetChallenge.user_id == user.user_id,
            PasswordResetChallenge.created_at >= now - PASSWORD_RESET_COOLDOWN,
        )
        .order_by(PasswordResetChallenge.created_at.desc())
    )
    if recent_link is not None or recent_code is not None:
        return generic_response

    outstanding_links = db.scalars(
        select(PasswordResetLink).where(
            PasswordResetLink.user_id == user.user_id,
            PasswordResetLink.consumed_at.is_(None),
        )
    ).all()
    outstanding_codes = db.scalars(
        select(PasswordResetChallenge).where(
            PasswordResetChallenge.user_id == user.user_id,
            PasswordResetChallenge.consumed_at.is_(None),
        )
    ).all()
    for challenge in [*outstanding_links, *outstanding_codes]:
        challenge.consumed_at = now

    if is_otp:
        credential = f"{secrets.randbelow(1_000_000):06d}"
        challenge = PasswordResetChallenge(
            user_id=user.user_id,
            code_hash=hash_pass(credential),
            expires_at=now + PASSWORD_RESET_TTL,
        )
        send_reset_email = send_password_reset_code
    else:
        credential = secrets.token_urlsafe(32)
        challenge = PasswordResetLink(
            user_id=user.user_id,
            token_hash=hashlib.sha256(credential.encode("utf-8")).hexdigest(),
            expires_at=now + PASSWORD_RESET_TTL,
        )
        send_reset_email = send_password_reset_link
    db.add(challenge)
    db.commit()

    try:
        send_reset_email(user.email, credential)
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
    token_hash = hashlib.sha256(reset_data.token.encode("utf-8")).hexdigest()
    challenge = db.scalar(
        select(PasswordResetLink)
        .where(
            PasswordResetLink.token_hash == token_hash,
            PasswordResetLink.consumed_at.is_(None),
        )
    )
    if challenge is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is invalid, expired, or already used",
        )

    now = datetime.now(timezone.utc)
    if challenge.expires_at <= now:
        expired_challenge = db.scalar(
            select(PasswordResetLink)
            .where(
                PasswordResetLink.token_hash == token_hash,
                PasswordResetLink.consumed_at.is_(None),
            )
            .with_for_update()
        )
        if expired_challenge is not None:
            expired_challenge.consumed_at = now
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is invalid, expired, or already used",
        )

    user = db.scalar(
        select(User)
        .where(User.user_id == challenge.user_id)
        .with_for_update()
    )
    challenge = db.scalar(
        select(PasswordResetLink)
        .where(
            PasswordResetLink.token_hash == token_hash,
            PasswordResetLink.consumed_at.is_(None),
        )
        .with_for_update()
    )
    if challenge is None or challenge.expires_at <= now:
        if challenge is not None:
            challenge.consumed_at = now
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is invalid, expired, or already used",
        )

    if (
        user is None
        or not user.is_active
        or user.status != UserStatus.ACTIVE.value
        or user.must_change_password
    ):
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset link is invalid, expired, or already used",
        )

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


@router.post("/password-reset/confirm-otp")
def confirm_password_reset_otp(
    reset_data: PasswordResetOtpConfirm,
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
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset code is invalid or expired",
        )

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
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset code is invalid or expired",
        )

    now = datetime.now(timezone.utc)
    if (
        challenge.expires_at <= now
        or challenge.failed_attempts >= PASSWORD_RESET_MAX_ATTEMPTS
    ):
        challenge.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset code is invalid or expired",
        )

    if not verify_pass(challenge.code_hash, reset_data.code):
        challenge.failed_attempts += 1
        if challenge.failed_attempts >= PASSWORD_RESET_MAX_ATTEMPTS:
            challenge.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The reset code is invalid or expired",
        )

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


@router.post("/setup-password/confirm")
def confirm_password_setup(
    setup_data: PasswordSetupConfirm,
    db: Session = Depends(get_db),
):
    token_hash = hashlib.sha256(setup_data.token.encode("utf-8")).hexdigest()
    setup_link = db.scalar(
        select(PasswordSetupLink)
        .where(
            PasswordSetupLink.token_hash == token_hash,
            PasswordSetupLink.consumed_at.is_(None),
        )
    )
    if setup_link is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The setup link is invalid, expired, or already used",
        )

    now = datetime.now(timezone.utc)
    if setup_link.expires_at <= now:
        expired_link = db.scalar(
            select(PasswordSetupLink)
            .where(
                PasswordSetupLink.token_hash == token_hash,
                PasswordSetupLink.consumed_at.is_(None),
            )
            .with_for_update()
        )
        if expired_link is not None:
            expired_link.consumed_at = now
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The setup link is invalid, expired, or already used",
        )

    user = db.scalar(
        select(User)
        .where(User.user_id == setup_link.user_id)
        .with_for_update()
    )
    setup_link = db.scalar(
        select(PasswordSetupLink)
        .where(
            PasswordSetupLink.token_hash == token_hash,
            PasswordSetupLink.consumed_at.is_(None),
        )
        .with_for_update()
    )
    if setup_link is None or setup_link.expires_at <= now:
        if setup_link is not None:
            setup_link.consumed_at = now
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The setup link is invalid, expired, or already used",
        )

    if (
        user is None
        or not user.is_active
        or user.status != UserStatus.INVITED.value
        or not user.must_change_password
    ):
        setup_link.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The setup link is invalid, expired, or already used",
        )

    user.hashed_pass = hash_pass(setup_data.new_password)
    user.must_change_password = False
    user.status = UserStatus.ACTIVE.value
    setup_link.consumed_at = now
    db.commit()
    return {"detail": "Password set successfully. You can now sign in."}