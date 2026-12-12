from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from src.auth import login as auth
from src.auth.database import UserStatus
from src.routes import login as login_routes
from src.routes import user as user_routes
from src.schemas.users import PasswordChangeRequest


class FakeDatabase:
    def __init__(self, user):
        self.user = user
        self.committed = False

    def scalar(self, statement):
        return self.user

    def commit(self):
        self.committed = True

    def refresh(self, instance):
        return None


def make_user(**overrides):
    values = {
        "user_id": 7,
        "user_name": "Member",
        "email": "member@example.test",
        "tenant_id": 3,
        "role_id": 2,
        "hashed_pass": "old-hash",
        "is_active": True,
        "status": UserStatus.INVITED.value,
        "must_change_password": True,
        "disabled_reason": None,
        "created_at": datetime.now(timezone.utc),
        "role": SimpleNamespace(role_name="member"),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class UserStatusFlowTests(unittest.TestCase):
    def test_invited_user_receives_password_change_token(self):
        user = make_user()
        db = FakeDatabase(user)
        form_data = SimpleNamespace(username=user.email, password="temporary")

        with (
            patch.object(login_routes, "verify_pass", return_value=True),
            patch.object(
                login_routes,
                "create_password_change_token",
                return_value="change-token",
            ),
        ):
            response = login_routes.login(form_data, db)

        self.assertTrue(response["requires_password_change"])
        self.assertEqual(response["password_change_token"], "change-token")

    def test_password_change_activates_invited_user(self):
        user = make_user()
        db = FakeDatabase(user)
        request = PasswordChangeRequest(new_password="new-password")

        with (
            patch.object(login_routes, "verify_pass", return_value=False),
            patch.object(login_routes, "hash_pass", return_value="new-hash"),
            patch.object(
                login_routes,
                "create_access_token",
                return_value="access-token",
            ),
        ):
            response = login_routes.change_password(request, user, db)

        self.assertEqual(user.status, UserStatus.ACTIVE.value)
        self.assertFalse(user.must_change_password)
        self.assertEqual(response["access_token"], "access-token")
        self.assertTrue(db.committed)

    def test_invited_user_cannot_use_normal_access_token(self):
        user = make_user()
        db = FakeDatabase(user)

        with patch.object(
            auth,
            "_decode_token",
            return_value={"sub": str(user.user_id), "token_type": "access"},
        ):
            with self.assertRaises(HTTPException) as error:
                auth.get_curr_user("access-token", db)

        self.assertEqual(error.exception.status_code, 401)

    def test_admin_resend_rotates_pending_temporary_password(self):
        user = make_user()
        db = FakeDatabase(user)
        admin = SimpleNamespace(tenant_id=user.tenant_id)

        with (
            patch.object(
                user_routes,
                "generate_temporary_password",
                return_value="new-temporary-password",
            ),
            patch.object(user_routes, "hash_pass", return_value="new-hash"),
        ):
            response = user_routes.resend_temporary_password(
                user.user_id,
                db,
                admin,
            )

        self.assertEqual(response["temporary_password"], "new-temporary-password")
        self.assertEqual(user.hashed_pass, "new-hash")
        self.assertEqual(user.status, UserStatus.INVITED.value)
        self.assertTrue(user.must_change_password)
        self.assertTrue(db.committed)

    def test_admin_can_revoke_only_a_pending_invitation(self):
        user = make_user()
        db = FakeDatabase(user)
        admin = SimpleNamespace(tenant_id=user.tenant_id)

        user_routes.revoke_invitation(user.user_id, db, admin)

        self.assertEqual(user.status, UserStatus.REVOKED.value)
        self.assertFalse(user.is_active)
        self.assertTrue(db.committed)

    def test_active_user_cannot_have_invitation_revoked(self):
        user = make_user(
            status=UserStatus.ACTIVE.value,
            must_change_password=False,
        )
        db = FakeDatabase(user)
        admin = SimpleNamespace(tenant_id=user.tenant_id)

        with self.assertRaises(HTTPException) as error:
            user_routes.revoke_invitation(user.user_id, db, admin)

        self.assertEqual(error.exception.status_code, 409)
        self.assertTrue(user.is_active)
        self.assertFalse(db.committed)

    def test_admin_can_enable_a_disabled_user(self):
        user = make_user(
            status=UserStatus.DISABLED.value,
            is_active=False,
            must_change_password=False,
            disabled_reason="Deactivated by tenant admin",
        )
        db = FakeDatabase(user)
        admin = SimpleNamespace(tenant_id=user.tenant_id)

        enabled_user = user_routes.enable_user(user.user_id, db, admin)

        self.assertIs(enabled_user, user)
        self.assertEqual(user.status, UserStatus.ACTIVE.value)
        self.assertTrue(user.is_active)
        self.assertIsNone(user.disabled_reason)
        self.assertTrue(db.committed)

    def test_revoked_invitation_cannot_be_enabled(self):
        user = make_user(
            status=UserStatus.REVOKED.value,
            is_active=False,
        )
        db = FakeDatabase(user)
        admin = SimpleNamespace(tenant_id=user.tenant_id)

        with self.assertRaises(HTTPException) as error:
            user_routes.enable_user(user.user_id, db, admin)

        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(user.status, UserStatus.REVOKED.value)
        self.assertFalse(db.committed)


if __name__ == "__main__":
    unittest.main()
