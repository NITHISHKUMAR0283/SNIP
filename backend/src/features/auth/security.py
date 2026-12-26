from datetime import datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import secrets
import string

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from google_auth_oauthlib.flow import Flow
from pwdlib import PasswordHash
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.db import User, UserStatus, get_db, get_redirect_db

JWT_SECRET_ENV = "JWT_SECRET"
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRY_MINUTES = 50
PASSWORD_CHANGE_EXPIRY = 10
PASSWORD_SETUP_LINK_EXPIRY = timedelta(hours=1)
GOOGLE_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]


password_hash = PasswordHash.recommended()
oauth_schema = OAuth2PasswordBearer(tokenUrl="login")
optional_oauth_schema = OAuth2PasswordBearer(tokenUrl="login", auto_error=False)
logger = logging.getLogger(__name__)


def _get_jwt_secret() -> str:
    secret = os.environ.get(JWT_SECRET_ENV)
    if not secret:
        env_file = Path(__file__).resolve().parents[2] / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                key, separator, value = line.partition("=")
                if separator and key.strip() == JWT_SECRET_ENV:
                    secret = value.strip().strip("\"'")
                    if secret:
                        os.environ[JWT_SECRET_ENV] = secret
                    break
    if not secret:
        raise RuntimeError(f"{JWT_SECRET_ENV} environment variable must be set")
    return secret


def hash_pass(password: str):
    return password_hash.hash(password)


def verify_pass(hashed_pass: str, plain_pass: str):
    return password_hash.verify(plain_pass, hashed_pass)


def create_google_flow(
    state: str | None = None,
    code_verifier: str | None = None,
):
    client_id = os.environ.get("CLIENT_ID")
    client_secret = os.environ.get("CLIENT_SECRET")
    redirect_uri = os.environ.get("GOOGLE_REDIRECT_URL")
    if not client_id or not client_secret or not redirect_uri:
        raise RuntimeError(
            "CLIENT_ID, CLIENT_SECRET, and GOOGLE_REDIRECT_URL must be configured"
        )

    client_config = {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [redirect_uri],
        }
    }
    flow = Flow.from_client_config(
        client_config,
        scopes=GOOGLE_SCOPES,
        state=state,
        code_verifier=code_verifier,
        autogenerate_code_verifier=True,
    )
    flow.redirect_uri = redirect_uri
    return flow


def generate_temporary_password() -> str:
    symbols = "!@#$%_-"
    password_chars = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice(symbols),
    ]
    alphabet = string.ascii_letters + string.digits + symbols
    password_chars.extend(secrets.choice(alphabet) for _ in range(16))
    secrets.SystemRandom().shuffle(password_chars)
    return "".join(password_chars)


def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=ACCESS_TOKEN_EXPIRY_MINUTES
    )
    to_encode.update({"exp": expire, "token_type": "access"})
    return jwt.encode(to_encode, _get_jwt_secret(), JWT_ALGORITHM)


def create_password_change_token(user_id: int) -> str:
    payload = {
        "sub": str(user_id),
        "purpose": "password_change",
        "exp": datetime.now(timezone.utc) + timedelta(minutes=PASSWORD_CHANGE_EXPIRY),
    }
    return jwt.encode(payload, _get_jwt_secret(), JWT_ALGORITHM)


def _decode_token(token: str) -> dict:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        return jwt.decode(token, _get_jwt_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        raise credentials_exception


def _get_token_user(payload: dict, db: Session) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        user_id = int(payload.get("sub"))
        if user_id <= 0:
            raise credentials_exception
    except (TypeError, ValueError):
        raise credentials_exception

    user = db.scalar(select(User).where(User.user_id == user_id))
    if (
        user is None
        or not user.is_active
        or user.status in {UserStatus.DISABLED.value, UserStatus.REVOKED.value}
    ):
        raise credentials_exception
    return user


def get_curr_user(
    token: str = Depends(oauth_schema),
    db: Session = Depends(get_db),
) -> User:
    payload = _decode_token(token)
    if (
        payload.get("purpose") is not None
        or payload.get("token_type", "access") != "access"
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = _get_token_user(payload, db)
    if user.status != UserStatus.ACTIVE.value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is not active",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('snip.user_id', :user_id, false)"),
            {"user_id": str(user.user_id)},
        )
    return user


def get_optional_curr_user(
    token: str | None = Depends(optional_oauth_schema),
    db: Session | None = Depends(get_redirect_db),
) -> User | None:
    if token is None or db is None:
        return None

    payload = _decode_token(token)
    if (
        payload.get("purpose") is not None
        or payload.get("token_type", "access") != "access"
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        user = _get_token_user(payload, db)
    except SQLAlchemyError:
        logger.warning(
            "Could not validate optional redirect user while database is unavailable"
        )
        db.invalidate()
        return None
    if user.status != UserStatus.ACTIVE.value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is not active",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('snip.user_id', :user_id, true)"),
            {"user_id": str(user.user_id)},
        )
    return user


def get_password_change_user(
    token: str = Depends(oauth_schema),
    db: Session = Depends(get_db),
) -> User:
    payload = _decode_token(token)
    if payload.get("purpose") != "password_change":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A password-change token is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = _get_token_user(payload, db)
    if (
        user.status not in {UserStatus.INVITED.value, UserStatus.ACTIVE.value}
        or not user.must_change_password
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Password change is no longer required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
