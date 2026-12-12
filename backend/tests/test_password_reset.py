from datetime import datetime, timedelta, timezone
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from src.auth.database import PasswordResetChallenge, PasswordResetLink, UserStatus
from src.auth import email as email_service
from src.routes import login as login_routes
from src.schemas.users import (
    PasswordResetConfirm,
    PasswordResetOtpConfirm,
    PasswordResetRequest,
)


class FakeRows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class FakeResetDatabase:
    def __init__(self, scalar_results, rows=None):
        self.scalar_results = list(scalar_results)
        self.rows = rows or []
        self.added = []
        self.committed = False

    def scalar(self, statement):
        return self.scalar_results.pop(0)

    def scalars(self, statement):
        return FakeRows(self.rows)

    def add(self, instance):
        self.added.append(instance)

    def commit(self):
        self.committed = True


def active_user():
    return SimpleNamespace(
        user_id=11,
        email="active@example.test",
        hashed_pass="current-hash",
        is_active=True,
        status=UserStatus.ACTIVE.value,
        must_change_password=False,
    )


class PasswordResetTests(unittest.TestCase):
    def test_request_sends_one_time_link_without_disclosing_account_existence(self):
        user = active_user()
        db = FakeResetDatabase([user, None, None])
        token = "t" * 43

        with (
            patch.object(login_routes.secrets, "token_urlsafe", return_value=token),
            patch.object(login_routes, "send_password_reset_link") as send_email,
        ):
            response = login_routes.request_password_reset(
                PasswordResetRequest(email=user.email),
                db,
            )

        self.assertIn("password reset link may be sent", response["detail"])
        self.assertEqual(send_email.call_args.args, (user.email, token))
        challenge = db.added[0]
        self.assertIsInstance(challenge, PasswordResetLink)
        self.assertEqual(
            challenge.token_hash,
            hashlib.sha256(token.encode("utf-8")).hexdigest(),
        )
        self.assertNotEqual(challenge.token_hash, token)
        self.assertTrue(db.committed)

    def test_request_can_send_a_hashed_one_time_code(self):
        user = active_user()
        db = FakeResetDatabase([user, None, None])

        with (
            patch.object(login_routes.secrets, "randbelow", return_value=123456),
            patch.object(login_routes, "hash_pass", return_value="hashed-code"),
            patch.object(login_routes, "send_password_reset_code") as send_email,
        ):
            response = login_routes.request_password_reset(
                PasswordResetRequest(email=user.email, delivery_method="otp"),
                db,
            )

        self.assertIn("password reset code may be sent", response["detail"])
        send_email.assert_called_once_with(user.email, "123456")
        challenge = db.added[0]
        self.assertIsInstance(challenge, PasswordResetChallenge)
        self.assertEqual(challenge.code_hash, "hashed-code")
        self.assertTrue(db.committed)

    def test_confirm_resets_password_and_consumes_link(self):
        user = active_user()
        token = "t" * 43
        challenge = SimpleNamespace(
            user_id=user.user_id,
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            consumed_at=None,
        )
        db = FakeResetDatabase([challenge, user, challenge])

        with (
            patch.object(login_routes, "verify_pass", return_value=False),
            patch.object(login_routes, "hash_pass", return_value="new-hash"),
        ):
            response = login_routes.confirm_password_reset(
                PasswordResetConfirm(
                    token=token,
                    new_password="new-password",
                ),
                db,
            )

        self.assertEqual(user.hashed_pass, "new-hash")
        self.assertIsNotNone(challenge.consumed_at)
        self.assertTrue(db.committed)
        self.assertIn("Sign in", response["detail"])

    def test_expired_link_is_consumed_and_rejected(self):
        token = "t" * 43
        challenge = SimpleNamespace(
            user_id=11,
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            consumed_at=None,
        )
        db = FakeResetDatabase([challenge, challenge])

        with self.assertRaises(HTTPException) as error:
            login_routes.confirm_password_reset(
                PasswordResetConfirm(token=token, new_password="new-password"),
                db,
            )

        self.assertEqual(error.exception.status_code, 400)
        self.assertIsNotNone(challenge.consumed_at)
        self.assertTrue(db.committed)

    def test_missing_link_is_rejected(self):
        db = FakeResetDatabase([None])

        with self.assertRaises(HTTPException) as error:
            login_routes.confirm_password_reset(
                PasswordResetConfirm(token="t" * 43, new_password="new-password"),
                db,
            )

        self.assertEqual(error.exception.status_code, 400)

    def test_confirm_resets_password_and_consumes_otp(self):
        user = active_user()
        challenge = SimpleNamespace(
            user_id=user.user_id,
            code_hash="code-hash",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            consumed_at=None,
            failed_attempts=0,
        )
        db = FakeResetDatabase([user, challenge])

        with (
            patch.object(login_routes, "verify_pass", side_effect=[True, False]),
            patch.object(login_routes, "hash_pass", return_value="new-hash"),
        ):
            response = login_routes.confirm_password_reset_otp(
                PasswordResetOtpConfirm(
                    email=user.email,
                    code="123456",
                    new_password="new-password",
                ),
                db,
            )

        self.assertEqual(user.hashed_pass, "new-hash")
        self.assertIsNotNone(challenge.consumed_at)
        self.assertTrue(db.committed)
        self.assertIn("Sign in", response["detail"])

    def test_wrong_otp_increments_attempt_count_and_fifth_attempt_consumes(self):
        user = active_user()
        challenge = SimpleNamespace(
            user_id=user.user_id,
            code_hash="code-hash",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            consumed_at=None,
            failed_attempts=4,
        )
        db = FakeResetDatabase([user, challenge])

        with patch.object(login_routes, "verify_pass", return_value=False):
            with self.assertRaises(HTTPException) as error:
                login_routes.confirm_password_reset_otp(
                    PasswordResetOtpConfirm(
                        email=user.email,
                        code="000000",
                        new_password="new-password",
                    ),
                    db,
                )

        self.assertEqual(error.exception.status_code, 400)
        self.assertEqual(challenge.failed_attempts, 5)
        self.assertIsNotNone(challenge.consumed_at)
        self.assertTrue(db.committed)

    def test_missing_account_gets_generic_request_response(self):
        db = FakeResetDatabase([None])

        with patch.object(login_routes, "send_password_reset_link") as send_email:
            response = login_routes.request_password_reset(
                PasswordResetRequest(email="missing@example.test"),
                db,
            )

        self.assertIn("If an active account exists", response["detail"])
        send_email.assert_not_called()
        self.assertFalse(db.added)

    def test_email_helper_builds_frontend_reset_link(self):
        with (
            patch.object(
                email_service,
                "_get_setting",
                return_value="http://127.0.0.1:5500",
            ),
            patch.object(email_service, "_send_email") as send_email,
        ):
            email_service.send_password_reset_link(
                "active@example.test",
                "token+with/slash",
            )

        body = send_email.call_args.args[2]
        self.assertIn(
            "http://127.0.0.1:5500/?reset_password=token%2Bwith%2Fslash",
            body,
        )

    def test_email_helper_sends_reset_code(self):
        with patch.object(email_service, "_send_email") as send_email:
            email_service.send_password_reset_code(
                "active@example.test",
                "123456",
            )

        self.assertIn("123456", send_email.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
