from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from fastapi import HTTPException

from src.auth import login as auth
from src.auth.database import UserStatus
from src.routes import login as login_routes


class FakeDatabase:
    def __init__(self, user):
        self.user = user

    def scalar(self, statement):
        return self.user


def active_user():
    return SimpleNamespace(
        user_id=12,
        email="member@example.test",
        is_active=True,
        status=UserStatus.ACTIVE.value,
        must_change_password=False,
    )


class GoogleOAuthTests(unittest.TestCase):
    def test_google_flow_preserves_pkce_verifier_between_requests(self):
        with patch.dict(
            "os.environ",
            {
                "CLIENT_ID": "google-client-id",
                "CLIENT_SECRET": "google-client-secret",
                "GOOGLE_REDIRECT_URL": (
                    "http://127.0.0.1:8000/login/google/callback"
                ),
            },
        ):
            start_flow = auth.create_google_flow()
            authorization_url, state = start_flow.authorization_url()
            verifier = start_flow.code_verifier
            requested_scopes = set(
                parse_qs(urlparse(authorization_url).query)["scope"][0].split()
            )
            callback_flow = auth.create_google_flow(
                state=state,
                code_verifier=verifier,
            )

        self.assertIsNotNone(verifier)
        self.assertIn("code_challenge_method=S256", authorization_url)
        self.assertEqual(requested_scopes, set(auth.GOOGLE_SCOPES))
        self.assertEqual(callback_flow.code_verifier, verifier)

    def test_start_stores_state_and_pkce_verifier_in_session(self):
        request = SimpleNamespace(session={})
        flow = SimpleNamespace(
            code_verifier="generated-verifier",
            authorization_url=Mock(return_value=("https://google.test/auth", "state")),
        )

        with patch.object(login_routes, "create_google_flow", return_value=flow):
            response = login_routes.start_google_login(request)

        self.assertEqual(
            request.session,
            {
                "google_oauth_state": "state",
                "google_oauth_code_verifier": "generated-verifier",
            },
        )
        self.assertEqual(response.headers["location"], "https://google.test/auth")

    def test_callback_checks_state_before_exchanging_code(self):
        request = SimpleNamespace(
            session={
                "google_oauth_state": "expected",
                "google_oauth_code_verifier": "verifier",
            }
        )

        with (
            patch.object(login_routes, "create_google_flow") as create_flow,
            self.assertRaises(HTTPException) as error,
        ):
            login_routes.google_callback(
                request,
                db=FakeDatabase(active_user()),
                code="authorization-code",
                state="wrong",
            )

        self.assertEqual(error.exception.status_code, 400)
        create_flow.assert_not_called()
        self.assertNotIn("google_oauth_state", request.session)
        self.assertNotIn("google_oauth_code_verifier", request.session)

    def test_callback_verifies_identity_and_stores_only_user_id_in_session(self):
        user = active_user()
        request = SimpleNamespace(
            session={
                "google_oauth_state": "expected",
                "google_oauth_code_verifier": "stored-verifier",
            }
        )
        flow = SimpleNamespace(
            credentials=SimpleNamespace(id_token="google-id-token"),
            fetch_token=Mock(),
        )

        with (
            patch.object(
                login_routes,
                "create_google_flow",
                return_value=flow,
            ) as create_flow,
            patch.dict("os.environ", {"CLIENT_ID": "google-client-id"}),
            patch.object(
                login_routes.id_token,
                "verify_oauth2_token",
                return_value={
                    "email": user.email,
                    "email_verified": True,
                },
            ) as verify_google_token,
        ):
            response = login_routes.google_callback(
                request,
                db=FakeDatabase(user),
                code="authorization-code",
                state="expected",
            )

        flow.fetch_token.assert_called_once_with(code="authorization-code")
        create_flow.assert_called_once_with(
            state="expected",
            code_verifier="stored-verifier",
        )
        self.assertEqual(
            verify_google_token.call_args.kwargs["clock_skew_in_seconds"],
            login_routes.GOOGLE_ID_TOKEN_CLOCK_SKEW_SECONDS,
        )
        self.assertEqual(request.session, {"google_login_user_id": user.user_id})
        self.assertEqual(response.status_code, 303)
        self.assertIn("google_login=success", response.headers["location"])

    def test_session_exchange_issues_app_token_once(self):
        user = active_user()
        request = SimpleNamespace(session={"google_login_user_id": user.user_id})

        with patch.object(
            login_routes,
            "create_access_token",
            return_value="snip-access-token",
        ):
            response = login_routes.exchange_google_session(
                request,
                FakeDatabase(user),
            )

        self.assertEqual(response["access_token"], "snip-access-token")
        self.assertEqual(response["email"], user.email)
        self.assertEqual(request.session, {})

        with self.assertRaises(HTTPException) as error:
            login_routes.exchange_google_session(request, FakeDatabase(user))
        self.assertEqual(error.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
