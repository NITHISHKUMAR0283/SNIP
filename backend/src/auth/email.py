import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path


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


def send_password_reset_code(recipient: str, code: str) -> None:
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
    message["Subject"] = "Password reset code"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        f"Your password reset code is {code}. "
        "It expires in 10 minutes and can only be used once."
    )

    try:
        with smtplib.SMTP(host, port, timeout=10) as client:
            if starttls_value == "true":
                client.starttls(context=ssl.create_default_context())
            if username and password:
                client.login(username, password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise EmailDeliveryError("SMTP delivery failed") from exc
