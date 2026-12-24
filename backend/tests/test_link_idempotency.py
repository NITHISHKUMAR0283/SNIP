import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from src.db import Base, Link, LinkActivity
from src.db.database import get_db
from src.features.links import router as links_router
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
        self.assertEqual(context.exception.status_code, 422)

    def test_key_is_treated_as_new_after_24_hours(self) -> None:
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
        with (
            test_session() as db,
            patch("src.features.links.router._get_workspace", return_value=workspace),
            patch("src.features.links.router._get_membership", return_value=membership),
        ):
            first = create_link(
                create_data,
                db=db,
                current_user=user,
                idempotency_key="request-1",
            )
            link = db.get(Link, first["link_id"])
            link.created_at = datetime.now(timezone.utc) - timedelta(hours=25)
            db.commit()
            after_expiry = create_link(
                create_data,
                db=db,
                current_user=user,
                idempotency_key="request-1",
            )
            link_count = db.scalar(select(func.count()).select_from(Link))

        engine.dispose()
        self.assertNotEqual(first["link_id"], after_expiry["link_id"])
        self.assertEqual(link_count, 2)

    def test_same_key_is_scoped_to_the_creating_user(self) -> None:
        engine = create_engine("sqlite://")
        Base.metadata.create_all(
            engine,
            tables=[Link.__table__, LinkActivity.__table__],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)
        workspace = SimpleNamespace(workspace_id=12)
        membership = SimpleNamespace(role="member")
        create_data = LinkCreate(
            workspace_id=12,
            title="Project",
            destination_url="https://example.test",
        )
        with (
            test_session() as db,
            patch("src.features.links.router._get_workspace", return_value=workspace),
            patch("src.features.links.router._get_membership", return_value=membership),
        ):
            acme_link = create_link(
                create_data,
                db=db,
                current_user=SimpleNamespace(user_id=8, tenant_id=3),
                idempotency_key="same-key",
            )
            beta_link = create_link(
                create_data,
                db=db,
                current_user=SimpleNamespace(user_id=9, tenant_id=3),
                idempotency_key="same-key",
            )
            link_count = db.scalar(select(func.count()).select_from(Link))

        engine.dispose()
        self.assertNotEqual(acme_link["link_id"], beta_link["link_id"])
        self.assertEqual(link_count, 2)

    def test_unique_constraint_race_returns_the_winning_link(self) -> None:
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
        with (
            test_session() as db,
            patch("src.features.links.router._get_workspace", return_value=workspace),
            patch("src.features.links.router._get_membership", return_value=membership),
        ):
            first = create_link(
                create_data,
                db=db,
                current_user=user,
                idempotency_key="race-key",
            )
            original_scalar = db.scalar
            scalar_calls = 0

            def miss_first_lookup(statement):
                nonlocal scalar_calls
                scalar_calls += 1
                if scalar_calls == 1:
                    return None
                return original_scalar(statement)

            with patch.object(db, "scalar", side_effect=miss_first_lookup):
                replay = create_link(
                    create_data,
                    db=db,
                    current_user=user,
                    idempotency_key="race-key",
                )
            link_count = db.scalar(select(func.count()).select_from(Link))

        engine.dispose()
        self.assertEqual(first["link_id"], replay["link_id"])
        self.assertEqual(link_count, 1)

    def test_api_replay_returns_same_link_and_different_key_creates_another(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            engine,
            tables=[Link.__table__, LinkActivity.__table__],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)
        user = SimpleNamespace(user_id=8, tenant_id=3)
        workspace = SimpleNamespace(workspace_id=12)
        membership = SimpleNamespace(role="member")

        def override_db():
            with test_session() as db:
                yield db

        app = FastAPI()
        app.include_router(links_router.router)
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[links_router.get_curr_user] = lambda: user
        body = {
            "workspace_id": 12,
            "title": "Project",
            "destination_url": "https://example.test",
        }
        try:
            with patch.object(
                links_router, "_get_workspace", return_value=workspace
            ), patch.object(
                links_router, "_get_membership", return_value=membership
            ), TestClient(app) as client:
                first = client.post(
                    "/links", json=body, headers={"Idempotency-Key": "request-1"}
                )
                replay = client.post(
                    "/links", json=body, headers={"Idempotency-Key": "request-1"}
                )
                distinct = client.post(
                    "/links", json=body, headers={"Idempotency-Key": "request-2"}
                )
                conflict = client.post(
                    "/links",
                    json={**body, "title": "Different"},
                    headers={"Idempotency-Key": "request-1"},
                )

            with test_session() as db:
                link_count = db.scalar(select(func.count()).select_from(Link))
        finally:
            app.dependency_overrides.clear()
            engine.dispose()

        self.assertEqual(first.status_code, 201)
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(first.json()["link_id"], replay.json()["link_id"])
        self.assertEqual(distinct.status_code, 201)
        self.assertNotEqual(first.json()["link_id"], distinct.json()["link_id"])
        self.assertEqual(conflict.status_code, 422)
        self.assertEqual(
            conflict.json()["detail"],
            "Idempotency-Key reused with a different request",
        )
        self.assertEqual(link_count, 2)
