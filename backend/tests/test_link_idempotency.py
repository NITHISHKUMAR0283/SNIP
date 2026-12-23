import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from src.db import Base, Link, LinkActivity
from src.features.links.router import create_link
from src.features.links.schemas import LinkCreate


class LinkIdempotencyTests(unittest.TestCase):
    def test_same_key_returns_existing_link_and_rejects_different_payload(self) -> None:
        engine = create_engine("sqlite://")
        Base.metadata.create_all(
            engine,
            tables=[Link.__table__, LinkActivity.__table__],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)
        user = SimpleNamespace(user_id=8, tenant_id=3)
        workspace = SimpleNamespace(workspace_id=12)
        membership = SimpleNamespace(role="member")
        create_data = LinkCreate(
            workspace_id=12,
            title="Project",
            destination_url="https://example.test",
        )
        dependencies = (
            patch(
                "src.features.links.router._get_workspace",
                return_value=workspace,
            ),
            patch(
                "src.features.links.router._get_membership",
                return_value=membership,
            ),
        )
        with test_session() as db, dependencies[0], dependencies[1]:
            first = create_link(
                create_data,
                db=db,
                current_user=user,
                idempotency_key="request-1",
            )
            replay = create_link(
                create_data,
                db=db,
                current_user=user,
                idempotency_key="request-1",
            )
            with self.assertRaises(HTTPException) as context:
                create_link(
                    create_data.model_copy(update={"title": "Different"}),
                    db=db,
                    current_user=user,
                    idempotency_key="request-1",
                )
            link_count = db.scalar(select(func.count()).select_from(Link))
            audit_count = db.scalar(select(func.count()).select_from(LinkActivity))

        engine.dispose()
        self.assertEqual(first["link_id"], replay["link_id"])
        self.assertEqual(link_count, 1)
        self.assertEqual(audit_count, 1)
        self.assertEqual(context.exception.status_code, 409)
