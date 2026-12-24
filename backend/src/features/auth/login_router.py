from datetime import datetime, timedelta, timezone
import hashlib
import logging
import secrets
import os
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from google.auth.exceptions import GoogleAuthError
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from oauthlib.oauth2 import OAuth2Error
from requests.exceptions import RequestException
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from fastapi.security import OAuth2PasswordRequestForm
from src.db import (
    PasswordResetChallenge,
    PasswordResetLink,
    PasswordSetupLink,
    User,
    UserStatus,
    get_db,
)
from src.integrations.email import (
    password_reset_code_content,
    password_reset_link_content,
)
from src.integrations.email_queue import (
    EMAIL_HIGH_PRIORITY,
    create_email_job,
    publish_email_job,
)
from src.integrations.task_queue import QueueUnavailableError
from src.features.auth.security import (
    create_access_token,
    create_password_change_token,
    create_google_flow,
    get_password_change_user,
    hash_pass,
    verify_pass,
)
from src.features.users.schemas import (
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
GOOGLE_ID_TOKEN_CLOCK_SKEW_SECONDS = 60


def _is_expired(expires_at: datetime, now: datetime) -> bool:
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= now


def _google_frontend_redirect(result: str) -> RedirectResponse:
    frontend_url = os.environ.get(
        "FRONTEND_BASE_URL",
        "http://127.0.0.1:5500",
    ).rstrip("/")
    query = urlencode({"google_login": result})
    return RedirectResponse(f"{frontend_url}/?{query}", status_code=303)


@router.post("")
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    logger.info("Handling POST /login")
    user = db.scalar(select(User).where(User.email == form_data.username))
    if (
        user is None
        or not user.is_active
        or user.status not in {UserStatus.INVITED.value, UserStatus.ACTIVE.value}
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


@router.get("/google")
def start_google_login(request: Request):
    logger.info("Handling GET /login/google")
    flow = create_google_flow()
    authorization_url, state = flow.authorization_url(prompt="select_account")
    request.session["google_oauth_state"] = state
    request.session["google_oauth_code_verifier"] = flow.code_verifier
    return RedirectResponse(authorization_url)


@router.get("/google/callback")
def google_callback(
    request: Request,
    db: Session = Depends(get_db),
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    logger.info("Handling GET /login/google/callback")
    expected_state = request.session.pop("google_oauth_state", None)
    expected_code_verifier = request.session.pop(
        "google_oauth_code_verifier",
        None,
    )
    if (
        not expected_state
        or not expected_code_verifier
        or not state
        or not secrets.compare_digest(state, expected_state)
    ):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")

    if error or not code:
        return _google_frontend_redirect("cancelled")

    flow = create_google_flow(
        state=expected_state,
        code_verifier=expected_code_verifier,
    )
    try:
        flow.fetch_token(code=code)
    except OAuth2Error as exc:
        logger.warning(
            "Google OAuth token exchange failed: error=%s description=%s redirect_uri=%s",
            getattr(exc, "error", type(exc).__name__),
            getattr(exc, "description", None) or "No provider description",
            flow.redirect_uri,
        )
        return _google_frontend_redirect("failed")
    except RequestException as exc:
        logger.warning(
            "Google OAuth token endpoint request failed (%s)",
            type(exc).__name__,
        )
        return _google_frontend_redirect("failed")

    credentials = flow.credentials
    if not credentials.id_token:
        logger.warning("Google OAuth token response did not contain an ID token")
        return _google_frontend_redirect("failed")

    try:
        claims = id_token.verify_oauth2_token(
            credentials.id_token,
            google_requests.Request(),
            audience=os.environ["CLIENT_ID"],
            clock_skew_in_seconds=GOOGLE_ID_TOKEN_CLOCK_SKEW_SECONDS,
        )
    except (GoogleAuthError, ValueError) as exc:
        logger.warning(
            "Google ID token verification failed (%s): %s",
            type(exc).__name__,
            str(exc).replace("\n", " ")[:200],
        )
        return _google_frontend_redirect("failed")

    email = claims.get("email")
    if claims.get("email_verified") is not True or not isinstance(email, str):
        logger.warning("Google ID token did not contain a verified email")
        return _google_frontend_redirect("failed")

    user = db.scalar(
        select(User).where(func.lower(User.email) == email.strip().casefold())
    )
    if (
        user is None
        or not user.is_active
        or user.status != UserStatus.ACTIVE.value
        or user.must_change_password
    ):
        return _google_frontend_redirect("not_allowed")

    request.session["google_login_user_id"] = user.user_id
    return _google_frontend_redirect("success")


@router.get("/google/session")
def exchange_google_session(
    request: Request,
    db: Session = Depends(get_db),
):
    logger.info("Handling GET /login/google/session")
    user_id = request.session.pop("google_login_user_id", None)
    if not isinstance(user_id, int):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Google sign-in session is missing or already used",
        )

    user = db.scalar(select(User).where(User.user_id == user_id))
    if (
        user is None
        or not user.is_active
        or user.status != UserStatus.ACTIVE.value
        or user.must_change_password
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No active workspace account matches this Google account",
        )

    return {
        "access_token": create_access_token({"sub": str(user.user_id)}),
        "token_type": "bearer",
        "email": user.email,
    }


@router.post("/change-password")
def change_password(
    password_data: PasswordChangeRequest,
    user: User = Depends(get_password_change_user),
    db: Session = Depends(get_db),
):
    logger.info("Handling POST /login/change-password")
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
    logger.info("Handling POST /login/password-reset/request")
    is_otp = reset_request.delivery_method == "otp"
    delivery_description = "reset code" if is_otp else "reset link"
    generic_response: dict[str, str | int] = {
        "detail": (
            "If an active account exists for that email and has completed "
            f"first-time setup, a password {delivery_description} may be sent. "
            "Check your inbox and spam folder."
        )
    }
    if is_otp:
        generic_response["attempts_remaining"] = PASSWORD_RESET_MAX_ATTEMPTS
    email = reset_request.email.strip().casefold()
    user = db.scalar(
        select(User).where(func.lower(User.email) == email).with_for_update()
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
        email_subject, email_body = password_reset_code_content(credential)
    else:
        credential = secrets.token_urlsafe(32)
        challenge = PasswordResetLink(
            user_id=user.user_id,
            token_hash=hashlib.sha256(credential.encode("utf-8")).hexdigest(),
            expires_at=now + PASSWORD_RESET_TTL,
        )
        email_subject, email_body = password_reset_link_content(credential)
    db.add(challenge)
    db.flush()
    challenge_id = (
        challenge.challenge_id
        if is_otp
        else challenge.reset_link_id
    )
    email_job = create_email_job(
        db,
        user.email,
        email_subject,
        email_body,
        priority=EMAIL_HIGH_PRIORITY,
        dedupe_key=f"password-reset:{'otp' if is_otp else 'link'}:{challenge_id}",
    )
    db.commit()

    try:
        publish_email_job(email_job)
    except QueueUnavailableError as exc:
        logger.exception("Could not enqueue password reset email")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not queue the reset email. Try again later.",
        ) from exc

    return generic_response


@router.post("/password-reset/confirm")
def confirm_password_reset(
    reset_data: PasswordResetConfirm,
    db: Session = Depends(get_db),
):
    logger.info("Handling POST /login/password-reset/confirm")
    token_hash = hashlib.sha256(reset_data.token.encode("utf-8")).hexdigest()
    challenge = db.scalar(
        select(PasswordResetLink).where(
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
    if _is_expired(challenge.expires_at, now):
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
        select(User).where(User.user_id == challenge.user_id).with_for_update()
    )
    challenge = db.scalar(
        select(PasswordResetLink)
        .where(
            PasswordResetLink.token_hash == token_hash,
            PasswordResetLink.consumed_at.is_(None),
        )
        .with_for_update()
    )
    if challenge is None or _is_expired(challenge.expires_at, now):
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
    return {"detail": "Password reset successful. Sign in with your new password."}


@router.post("/password-reset/confirm-otp")
def confirm_password_reset_otp(
    reset_data: PasswordResetOtpConfirm,
    db: Session = Depends(get_db),
):
    logger.info("Handling POST /login/password-reset/confirm-otp")
    email = reset_data.email.strip().casefold()
    user = db.scalar(
        select(User).where(func.lower(User.email) == email).with_for_update()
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
        _is_expired(challenge.expires_at, now)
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
        attempts_remaining = PASSWORD_RESET_MAX_ATTEMPTS - challenge.failed_attempts
        if attempts_remaining == 0:
            challenge.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "message": (
                    "No attempts remain. The reset code has been invalidated. "
                    "Request a new code."
                    if attempts_remaining == 0
                    else "Incorrect reset code."
                ),
                "attempts_remaining": attempts_remaining,
            },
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
    return {"detail": "Password reset successful. Sign in with your new password."}


@router.post("/setup-password/confirm")
def confirm_password_setup(
    setup_data: PasswordSetupConfirm,
    db: Session = Depends(get_db),
):
    logger.info("Handling POST /login/setup-password/confirm")
    token_hash = hashlib.sha256(setup_data.token.encode("utf-8")).hexdigest()
    setup_link = db.scalar(
        select(PasswordSetupLink).where(
            PasswordSetupLink.token_hash == token_hash,
        )
    )
    if setup_link is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The setup link is invalid",
        )

    now = datetime.now(timezone.utc)
    if setup_link.replaced_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This setup link was already replaced.",
        )
    if setup_link.consumed_at is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This setup link was already used.",
        )
    if _is_expired(setup_link.expires_at, now):
        expired_link = db.scalar(
            select(PasswordSetupLink)
            .where(
                PasswordSetupLink.token_hash == token_hash,
                PasswordSetupLink.consumed_at.is_(None),
                PasswordSetupLink.replaced_at.is_(None),
            )
            .with_for_update()
        )
        if expired_link is not None:
            expired_link.consumed_at = now
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This setup link has expired.",
        )

    user = db.scalar(
        select(User).where(User.user_id == setup_link.user_id).with_for_update()
    )
    setup_link = db.scalar(
        select(PasswordSetupLink)
        .where(
            PasswordSetupLink.token_hash == token_hash,
            PasswordSetupLink.consumed_at.is_(None),
            PasswordSetupLink.replaced_at.is_(None),
        )
        .with_for_update()
    )
    if setup_link is None:
        current_link = db.scalar(
            select(PasswordSetupLink).where(
                PasswordSetupLink.token_hash == token_hash
            )
        )
        if current_link is not None and current_link.replaced_at is not None:
            detail = "This setup link was already replaced."
        elif current_link is not None and current_link.consumed_at is not None:
            detail = "This setup link was already used."
        else:
            detail = "The setup link is invalid"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=detail,
        )
    if _is_expired(setup_link.expires_at, now):
        setup_link.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This setup link has expired.",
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
            detail="This setup link is invalid or no longer active.",
        )

    user.hashed_pass = hash_pass(setup_data.new_password)
    user.must_change_password = False
    user.status = UserStatus.ACTIVE.value
    setup_link.consumed_at = now
    db.commit()
    return {"detail": "Password set successfully. You can now sign in."}
