import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi import HTTPException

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

    async def test_requested_expiry_is_saved_on_report(self):
        db = FakeDatabase()
        with (
            patch(
                "src.features.reports.router._get_workspace",
                return_value=SimpleNamespace(workspace_id=14),
            ),
            patch(
                "src.features.reports.router._get_membership",
                return_value=SimpleNamespace(role="member"),
            ),
            patch(
                "src.features.reports.router.report_queue.publish_payload",
                new_callable=AsyncMock,
            ),
        ):
            await create_report(
                ReportCreate(workspace_id=14, days=30, expiry_value=3, expiry_unit="days"),
                db=db,
                current_user=SimpleNamespace(user_id=8, tenant_id=3),
            )
        report = db.added[0]
        self.assertEqual(report.expires_at - report.created_at, timedelta(days=3))
        self.assertEqual(report.expiry_seconds, 3 * 86400)

    async def test_requested_expiry_can_be_set_in_seconds(self):
        db = FakeDatabase()
        with (
            patch(
                "src.features.reports.router._get_workspace",
                return_value=SimpleNamespace(workspace_id=14),
            ),
            patch(
                "src.features.reports.router._get_membership",
                return_value=SimpleNamespace(role="member"),
            ),
            patch(
                "src.features.reports.router.report_queue.publish_payload",
                new_callable=AsyncMock,
            ),
        ):
            await create_report(
                ReportCreate(workspace_id=14, expiry_value=45, expiry_unit="seconds"),
                db=db,
                current_user=SimpleNamespace(user_id=8, tenant_id=3),
            )
        report = db.added[0]
        self.assertEqual(report.expires_at - report.created_at, timedelta(seconds=45))
        self.assertEqual(report.expiry_seconds, 45)

    async def test_worker_failure_simulation_requires_explicit_backend_flag(self):
        db = FakeDatabase()
        with (
            patch(
                "src.features.reports.router._get_workspace",
                return_value=SimpleNamespace(workspace_id=14),
            ),
            patch(
                "src.features.reports.router._get_membership",
                return_value=SimpleNamespace(role="member"),
            ),
            patch(
                "src.features.reports.router.REPORT_WORKER_FAILURE_SIMULATION_ENABLED",
                False,
            ),
            patch(
                "src.features.reports.router.report_queue.publish_payload",
                new_callable=AsyncMock,
            ) as publish,
        ):
            with self.assertRaises(HTTPException) as raised:
                await create_report(
                    ReportCreate(
                        workspace_id=14,
                        days=7,
                        simulate_worker_failure=True,
                    ),
                    db=db,
                    current_user=SimpleNamespace(user_id=8, tenant_id=3),
                )

        self.assertEqual(raised.exception.status_code, 403)
        self.assertEqual(db.added, [])
        publish.assert_not_awaited()

    async def test_enabled_worker_failure_simulation_is_published_on_report_job(self):
        db = FakeDatabase()
        with (
            patch(
                "src.features.reports.router._get_workspace",
                return_value=SimpleNamespace(workspace_id=14),
            ),
            patch(
                "src.features.reports.router._get_membership",
                return_value=SimpleNamespace(role="member"),
            ),
            patch(
                "src.features.reports.router.REPORT_WORKER_FAILURE_SIMULATION_ENABLED",
                True,
            ),
            patch(
                "src.features.reports.router.report_queue.publish_payload",
                new_callable=AsyncMock,
            ) as publish,
        ):
            await create_report(
                ReportCreate(
                    workspace_id=14,
                    days=7,
                    simulate_worker_failure=True,
                ),
                db=db,
                current_user=SimpleNamespace(user_id=8, tenant_id=3),
            )

        self.assertTrue(publish.await_args.args[0]["simulate_worker_failure"])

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

        with (
            patch("src.jobs.report_worker.worker_session", test_worker_session),
            patch("src.integrations.report_storage.upload_report_csv") as upload,
        ):
            _generate_report("report-1", 8)

        with test_session() as db:
            report = db.get(Report, "report-1")
            self.assertEqual(report.status, "ready")
            self.assertEqual(
                report.storage_object_name, "reports/14/report-1.csv"
            )
        self.assertIn("project", upload.call_args.args[1])
        self.assertIn("https://example.test", upload.call_args.args[1])
        self.assertIn(",1\r\n", upload.call_args.args[1])
        engine.dispose()
