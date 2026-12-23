import base64
import hashlib
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken


class EmailDeliveryError(Exception):
    pass


def _get_setting(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is not None:
        return value

    env_file = Path(__file__).resolve().parents[2] / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped_line = line.strip()
            if not stripped_line or stripped_line.startswith("#"):
                continue
            key, separator, value = stripped_line.partition("=")
            if separator and key.strip() == name:
                return value.strip().strip("\"'")

    return default


def _email_cipher() -> Fernet:
    encryption_key = _get_setting("EMAIL_ENCRYPTION_KEY")
    if encryption_key:
        try:
            return Fernet(encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise EmailDeliveryError(
                "EMAIL_ENCRYPTION_KEY must be a valid Fernet key"
            ) from exc

    secret = _get_setting("JWT_SECRET")
    if not secret:
        raise EmailDeliveryError(
            "EMAIL_ENCRYPTION_KEY or JWT_SECRET must be configured"
        )
    derived_key = hashlib.sha256(
        b"snip-email-job-v1\0" + secret.encode("utf-8")
    ).digest()
    return Fernet(base64.urlsafe_b64encode(derived_key))


def encrypt_email_body(body: str) -> str:
    return _email_cipher().encrypt(body.encode("utf-8")).decode("ascii")


def decrypt_email_body(encrypted_body: str) -> str:
    try:
        return _email_cipher().decrypt(encrypted_body.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError) as exc:
        raise EmailDeliveryError("Could not decrypt queued email body") from exc


def _send_email(recipient: str, subject: str, body: str) -> None:
    host = _get_setting("SMTP_HOST")
    sender = _get_setting("SMTP_FROM")
    if not host or not sender:
        raise EmailDeliveryError("SMTP_HOST and SMTP_FROM must be configured")
    if "\r" in recipient or "\n" in recipient:
        raise EmailDeliveryError("Invalid recipient email address")

    try:
        port = int(_get_setting("SMTP_PORT", "587"))
    except ValueError as exc:
        raise EmailDeliveryError("SMTP_PORT must be a valid port number") from exc
    if not 1 <= port <= 65535:
        raise EmailDeliveryError("SMTP_PORT must be between 1 and 65535")

    username = _get_setting("SMTP_USERNAME")
    password = _get_setting("SMTP_PASSWORD")
    if bool(username) != bool(password):
        raise EmailDeliveryError(
            "SMTP_USERNAME and SMTP_PASSWORD must be configured together"
        )

    starttls_value = (_get_setting("SMTP_STARTTLS", "true") or "").casefold()
    if starttls_value not in {"true", "false"}:
        raise EmailDeliveryError("SMTP_STARTTLS must be true or false")
    if username and starttls_value != "true":
        raise EmailDeliveryError("SMTP_STARTTLS must be enabled when SMTP auth is used")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = recipient
    message.set_content(body)

    try:
        with smtplib.SMTP(host, port, timeout=10) as client:
            if starttls_value == "true":
                client.starttls(context=ssl.create_default_context())
            if username and password:
                client.login(username, password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError("SMTP delivery failed") from exc


def send_password_reset_link(recipient: str, token: str) -> None:
    subject, body = password_reset_link_content(token)
    _send_email(recipient, subject, body)


def password_reset_link_content(token: str) -> tuple[str, str]:
    base_url = (
        _get_setting("FRONTEND_BASE_URL", "http://127.0.0.1:5500") or ""
    ).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise EmailDeliveryError("FRONTEND_BASE_URL must be an HTTP(S) URL")

    link = f"{base_url}/?{urlencode({'reset_password': token})}"
    return (
        "Reset your Snip password",
        "We received a request to reset your Snip password.\n\n"
        f"Open this one-time link within 10 minutes:\n{link}\n\n"
        "If you did not request a password reset, you can ignore this message.",
    )


def send_password_reset_code(recipient: str, code: str) -> None:
    subject, body = password_reset_code_content(code)
    _send_email(recipient, subject, body)


def password_reset_code_content(code: str) -> tuple[str, str]:
    return (
        "Your Snip password reset code",
        f"Your password reset code is {code}. It expires in 10 minutes and can only be used once.",
    )


def send_password_setup_link(recipient: str, token: str) -> None:
    subject, body = password_setup_content(token)
    _send_email(recipient, subject, body)


def password_setup_content(token: str) -> tuple[str, str]:
    base_url = (
        _get_setting("FRONTEND_BASE_URL", "http://127.0.0.1:5500") or ""
    ).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise EmailDeliveryError("FRONTEND_BASE_URL must be an HTTP(S) URL")

    link = f"{base_url}/?{urlencode({'setup_password': token})}"
    return (
        "Set up your Snip account",
        "Your workspace admin created a Snip account for you.\n\n"
        f"Open this one-time link within 24 hours to choose your permanent password:\n{link}\n\n"
        "If you were not expecting this invitation, you can ignore this message.",
    )


def send_email_message(recipient: str, subject: str, body: str) -> None:
    _send_email(recipient, subject, body)
