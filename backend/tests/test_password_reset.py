from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from src.auth.database import UserStatus
from src.routes import login as login_routes
from src.schemas.users import PasswordResetConfirm, PasswordResetRequest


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
    def test_request_sends_code_without_disclosing_account_existence(self):
        user = active_user()
        db = FakeResetDatabase([user, None])

        with (
            patch.object(
                login_routes,
                "hash_pass",
                side_effect=lambda code: f"hashed:{code}",
            ),
            patch.object(login_routes, "send_password_reset_code") as send_email,
        ):
            response = login_routes.request_password_reset(
                PasswordResetRequest(email=user.email),
                db,
            )

        self.assertIn("If an active account exists", response["detail"])
        self.assertEqual(send_email.call_args.args[0], user.email)
        code = send_email.call_args.args[1]
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(db.added[0].code_hash, f"hashed:{code}")
        self.assertTrue(db.committed)

    def test_confirm_resets_password_and_consumes_code(self):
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
            patch.object(
                login_routes,
                "verify_pass",
                side_effect=[True, False],
            ),
            patch.object(login_routes, "hash_pass", return_value="new-hash"),
        ):
            response = login_routes.confirm_password_reset(
                PasswordResetConfirm(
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

    def test_wrong_code_increments_attempt_count(self):
        user = active_user()
        challenge = SimpleNamespace(
            user_id=user.user_id,
            code_hash="code-hash",
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            consumed_at=None,
            failed_attempts=0,
        )
        db = FakeResetDatabase([user, challenge])

        with patch.object(login_routes, "verify_pass", return_value=False):
            with self.assertRaises(HTTPException) as error:
                login_routes.confirm_password_reset(
                    PasswordResetConfirm(
                        email=user.email,
                        code="000000",
                        new_password="new-password",
                    ),
                    db,
                )

        self.assertEqual(error.exception.status_code, 400)
        self.assertEqual(challenge.failed_attempts, 1)
        self.assertTrue(db.committed)

    def test_fifth_wrong_code_consumes_challenge(self):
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
            with self.assertRaises(HTTPException):
                login_routes.confirm_password_reset(
                    PasswordResetConfirm(
                        email=user.email,
                        code="000000",
                        new_password="new-password",
                    ),
                    db,
                )

        self.assertEqual(challenge.failed_attempts, 5)
        self.assertIsNotNone(challenge.consumed_at)

    def test_missing_account_gets_generic_request_response(self):
        db = FakeResetDatabase([None])

        with patch.object(login_routes, "send_password_reset_code") as send_email:
            response = login_routes.request_password_reset(
                PasswordResetRequest(email="missing@example.test"),
                db,
            )

        self.assertIn("If an active account exists", response["detail"])
        send_email.assert_not_called()
        self.assertFalse(db.added)


if __name__ == "__main__":
    unittest.main()
