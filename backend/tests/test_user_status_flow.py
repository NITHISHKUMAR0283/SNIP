from datetime import datetime, timedelta, timezone
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from src.auth import login as auth
from src.auth import email as email_service
from src.auth.database import PasswordSetupLink, UserStatus
from src.routes import login as login_routes
from src.routes import user as user_routes
from src.schemas.users import PasswordChangeRequest, PasswordSetupConfirm, UserCreate


class FakeRows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class FakeDatabase:
    def __init__(self, user):
        self.user = user
        self.committed = False

    def scalar(self, statement):
        return self.user

    def scalars(self, statement):
        return FakeRows([])

    def commit(self):
        self.committed = True

    def refresh(self, instance):
        return None


class FakeSequenceDatabase:
    def __init__(self, scalar_results):
        self.scalar_results = list(scalar_results)
        self.added = []
        self.committed = False

    def scalar(self, statement):
        return self.scalar_results.pop(0)

    def scalars(self, statement):
        return FakeRows([])

    def add(self, instance):
        self.added.append(instance)

    def flush(self):
        user = self.added[0]
        user.user_id = 20
        user.is_active = True
        user.created_at = datetime.now(timezone.utc)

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
    def test_create_user_can_send_a_setup_link_instead_of_password(self):
        role = SimpleNamespace(role_id=2, role_name="member")
        db = FakeSequenceDatabase([role, None])
        request = UserCreate(
            user_name="Member",
            email="member@example.test",
            tenant_id=3,
            role_id=2,
            delivery_method="setup_link",
        )
        admin = SimpleNamespace(tenant_id=3)
        token = "s" * 43

        with (
            patch.object(user_routes, "generate_temporary_password", return_value="hidden-temp"),
            patch.object(user_routes, "hash_pass", return_value="temporary-hash"),
            patch.object(user_routes.secrets, "token_urlsafe", return_value=token),
            patch.object(user_routes, "send_password_setup_link") as send_email,
        ):
            response = user_routes.create_user(request, db, admin)

        self.assertIsNone(response["temporary_password"])
        self.assertTrue(response["setup_link_sent"])
        self.assertEqual(send_email.call_args.args, ("member@example.test", token))
        setup_link = db.added[1]
        self.assertIsInstance(setup_link, PasswordSetupLink)
        self.assertEqual(
            setup_link.token_hash,
            hashlib.sha256(token.encode("utf-8")).hexdigest(),
        )
        self.assertTrue(db.committed)

    def test_setup_link_sets_permanent_password_and_activates_user(self):
        user = make_user()
        token = "s" * 43
        setup_link = SimpleNamespace(
            user_id=user.user_id,
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            consumed_at=None,
        )
        db = FakeSequenceDatabase([setup_link, user, setup_link])

        with patch.object(login_routes, "hash_pass", return_value="permanent-hash"):
            response = login_routes.confirm_password_setup(
                PasswordSetupConfirm(token=token, new_password="new-password"),
                db,
            )

        self.assertEqual(response["detail"], "Password set successfully. You can now sign in.")
        self.assertEqual(user.hashed_pass, "permanent-hash")
        self.assertFalse(user.must_change_password)
        self.assertEqual(user.status, UserStatus.ACTIVE.value)
        self.assertIsNotNone(setup_link.consumed_at)
        self.assertTrue(db.committed)

    def test_expired_setup_link_is_consumed_and_rejected(self):
        token = "s" * 43
        setup_link = SimpleNamespace(
            user_id=7,
            token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            consumed_at=None,
        )
        db = FakeSequenceDatabase([setup_link, setup_link])

        with self.assertRaises(HTTPException) as error:
            login_routes.confirm_password_setup(
                PasswordSetupConfirm(token=token, new_password="new-password"),
                db,
            )

        self.assertEqual(error.exception.status_code, 400)
        self.assertIsNotNone(setup_link.consumed_at)
        self.assertTrue(db.committed)

    def test_setup_email_helper_builds_frontend_magic_link(self):
        with (
            patch.object(email_service, "_get_setting", return_value="http://127.0.0.1:5500"),
            patch.object(email_service, "_send_email") as send_email,
        ):
            email_service.send_password_setup_link(
                "member@example.test",
                "token+with/slash",
            )

        self.assertIn(
            "http://127.0.0.1:5500/?setup_password=token%2Bwith%2Fslash",
            send_email.call_args.args[2],
        )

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
