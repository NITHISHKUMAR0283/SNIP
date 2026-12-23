import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.db import Base, Link, LinkActivity, Report
from src.features.reports.router import create_report
from src.features.reports.schemas import ReportCreate
from src.jobs.report_worker import _generate_report


class FakeDatabase:
    def __init__(self) -> None:
        self.added = []
        self.commits = 0

    def add(self, item) -> None:
        self.added.append(item)

    def commit(self) -> None:
        self.commits += 1


class ReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_post_creates_queued_report_and_publishes_only_report_id(self):
        db = FakeDatabase()
        workspace = SimpleNamespace(workspace_id=14)
        user = SimpleNamespace(user_id=8, tenant_id=3)
        membership = SimpleNamespace(role="member")

        with (
            patch(
                "src.features.reports.router._get_workspace",
                return_value=workspace,
            ),
            patch(
                "src.features.reports.router._get_membership",
                return_value=membership,
            ),
            patch(
                "src.features.reports.router.report_queue.publish_payload",
                new_callable=AsyncMock,
            ) as publish,
        ):
            response = await create_report(
                ReportCreate(workspace_id=14, days=30),
                db=db,
                current_user=user,
            )

        report = db.added[0]
        self.assertEqual(response.status, "queued")
        self.assertEqual(report.expires_at - report.created_at, timedelta(days=7))
        self.assertEqual(db.commits, 1)
        self.assertEqual(publish.await_args.args[0]["report_id"], report.report_id)
        self.assertEqual(publish.await_args.args[0]["requested_by_user_id"], 8)

    def test_worker_transitions_report_to_ready_and_builds_workspace_csv(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(
            engine,
            tables=[Link.__table__, LinkActivity.__table__, Report.__table__],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)
        now = datetime.now(timezone.utc)
        with test_session() as db:
            db.add(
                Link(
                    link_id=2,
                    workspace_id=14,
                    created_by_user_id=8,
                    title="Project",
                    destination_url="https://example.test",
                    alias="project",
                    created_at=now,
                    updated_at=now,
                )
            )
            db.add(
                LinkActivity(
                    link_id=2,
                    action="visit",
                    created_at=now,
                )
            )
            db.add(
                Report(
                    report_id="report-1",
                    workspace_id=14,
                    requested_by_user_id=8,
                    days=7,
                    status="queued",
                    created_at=now,
                    expires_at=now + timedelta(days=7),
                )
            )
            db.commit()

        @contextmanager
        def test_worker_session(actor_user_id=None):
            db = test_session()
            try:
                yield db
            finally:
                db.close()

        with patch("src.jobs.report_worker.worker_session", test_worker_session):
            _generate_report("report-1", 8)

        with test_session() as db:
            report = db.get(Report, "report-1")
            self.assertEqual(report.status, "ready")
            self.assertIn("project", report.content)
            self.assertIn("https://example.test", report.content)
            self.assertIn(",1\r\n", report.content)
        engine.dispose()
