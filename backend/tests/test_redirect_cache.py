import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from fastapi import HTTPException
from sqlalchemy.exc import OperationalError

from src.features.links.router import (
    _forget_redirect_link,
    _remember_redirect_link,
    _resolve_redirect_link,
)


class RedirectCacheTests(unittest.TestCase):
    alias = "cache-test"

    def tearDown(self) -> None:
        _forget_redirect_link(self.alias)

    def test_uses_cached_link_when_database_query_fails(self) -> None:
        link = SimpleNamespace(
            link_id=42,
            destination_url="https://example.com",
            rate_limit_requests=300,
            rate_limit_window_seconds=60,
        )
        _remember_redirect_link(self.alias, link)
        db = MagicMock()
        db.get_bind.return_value.dialect.name = "sqlite"
        db.scalar.side_effect = OperationalError("select", {}, RuntimeError("offline"))

        resolved = _resolve_redirect_link(self.alias, db)

        self.assertEqual(resolved.link_id, 42)
        self.assertEqual(resolved.destination_url, "https://example.com")
        db.invalidate.assert_called_once()

    def test_returns_service_unavailable_without_database_or_cache(self) -> None:
        with self.assertRaises(HTTPException) as raised:
            _resolve_redirect_link(self.alias, None)

        self.assertEqual(raised.exception.status_code, 503)
