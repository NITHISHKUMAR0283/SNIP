import asyncio
import json
import os
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from src.db import (
    Base,
    EmailJob,
    EmailLog,
    Link,
    LinkActivity,
    LinkShare,
    Notification,
)
from src.features.links.events import record_share_event
from src.integrations.email import EmailDeliveryError
from src.integrations.email_queue import (
    EMAIL_RETRY_DELAYS_SECONDS,
    email_queue,
    email_retry_queues,
)
from src.jobs.email_worker import process_email_message, run_worker


class FakeMessage:
    def __init__(self, job_id: str, attempt: int = 0) -> None:
        self.body = json.dumps({"job_id": job_id}).encode("utf-8")
        self.headers = {"x-attempt": attempt} if attempt else {}
        self.message_id = job_id
        self.acked = False
        self.rejected = False
        self.requeue = None

    async def ack(self) -> None:
        self.acked = True

    async def reject(self, requeue: bool) -> None:
        self.rejected = True
        self.requeue = requeue


def _session_factory():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[
            Link.__table__,
            LinkShare.__table__,
            LinkActivity.__table__,
            Notification.__table__,
            EmailJob.__table__,
            EmailLog.__table__,
        ],
    )
    return engine, sessionmaker(bind=engine, expire_on_commit=False)


class EmailDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_declares_retry_queues_before_consuming(self):
        retry_queues = {
            attempt: SimpleNamespace(connect=AsyncMock())
            for attempt in (1, 2, 3)
        }
        queue = SimpleNamespace(
            consume=AsyncMock(side_effect=asyncio.CancelledError())
        )
        with patch("src.jobs.email_worker.email_retry_queues", retry_queues):
            with self.assertRaises(asyncio.CancelledError):
                await run_worker(queue)

        for retry_queue in retry_queues.values():
            retry_queue.connect.assert_awaited_once()
        queue.consume.assert_awaited_once()

    async def test_email_queue_uses_priority_and_configured_retry_delays(self):
        self.assertEqual(EMAIL_RETRY_DELAYS_SECONDS, (10, 60, 600))
        self.assertEqual(email_queue._queue_arguments["x-max-priority"], 10)
        self.assertEqual(
            email_queue._dead_letter_queue_arguments["x-max-priority"],
            10,
        )
        for attempt, delay in enumerate(EMAIL_RETRY_DELAYS_SECONDS, start=1):
            self.assertEqual(
                email_retry_queues[attempt]._queue_arguments["x-message-ttl"],
                delay * 1000,
            )
            self.assertEqual(
                email_retry_queues[attempt]._queue_arguments["x-max-priority"],
                10,
            )

    async def test_duplicate_share_event_creates_one_notification_audit_and_email(self):
        engine, test_session = _session_factory()
        event_id = str(uuid4())
        with patch.dict(os.environ, {"JWT_SECRET": "test-key-for-email-encryption"}):
            with test_session() as db:
                link = Link(
                    link_id=2,
                    workspace_id=12,
                    created_by_user_id=8,
                    title="Project",
                    destination_url="https://example.test",
                    alias="project",
                )
                db.add(link)
                db.add(
                    LinkShare(
                        event_id=event_id,
                        link_id=2,
                        viewer_user_id=11,
                        shared_by_user_id=8,
                    )
                )
                db.commit()
                viewer = SimpleNamespace(user_id=11, email="viewer@example.test")
                actor = SimpleNamespace(user_id=8, user_name="Coordinator")
                first = record_share_event(db, link, viewer, actor, event_id)
                replay = record_share_event(db, link, viewer, actor, event_id)
                db.commit()
                job_id = first.job_id
                self.assertEqual(replay.job_id, job_id)

        @contextmanager
        def test_worker_session():
            db = test_session()
            try:
                yield db
            finally:
                db.close()

        first_delivery = FakeMessage(job_id)
        duplicate_delivery = FakeMessage(job_id)

        async def run_inline(function, *args):
            return function(*args)

        with (
            patch.dict(os.environ, {"JWT_SECRET": "test-key-for-email-encryption"}),
            patch("src.jobs.email_worker.worker_session", test_worker_session),
            patch("src.jobs.email_worker.asyncio.to_thread", side_effect=run_inline),
            patch("src.jobs.email_worker.send_email_message") as send_email,
        ):
            await process_email_message(first_delivery)
            await process_email_message(duplicate_delivery)

        with test_session() as db:
            notification_count = db.scalar(
                select(func.count()).select_from(Notification)
            )
            audit_count = db.scalar(
                select(func.count())
                .select_from(LinkActivity)
                .where(LinkActivity.event_id == event_id)
            )
            email_log_count = db.scalar(select(func.count()).select_from(EmailLog))
            job = db.get(EmailJob, job_id)
        engine.dispose()

        self.assertEqual(notification_count, 1)
        self.assertEqual(audit_count, 1)
        self.assertEqual(email_log_count, 1)
        self.assertEqual(job.status, "sent")
        send_email.assert_called_once()
        self.assertTrue(first_delivery.acked)
        self.assertTrue(duplicate_delivery.acked)

    async def test_share_event_finds_pending_share_with_autoflush_disabled(self):
        engine, test_session = _session_factory()
        event_id = str(uuid4())
        try:
            with patch.dict(
                os.environ, {"JWT_SECRET": "test-key-for-email-encryption"}
            ):
                with test_session() as db:
                    db.autoflush = False
                    link = Link(
                        link_id=2,
                        workspace_id=12,
                        created_by_user_id=8,
                        title="Project",
                        destination_url="https://example.test",
                        alias="project",
                    )
                    db.add(link)
                    db.add(
                        LinkShare(
                            event_id=event_id,
                            link_id=2,
                            viewer_user_id=11,
                            shared_by_user_id=8,
                        )
                    )
                    viewer = SimpleNamespace(user_id=11, email="viewer@example.test")
                    actor = SimpleNamespace(user_id=8, user_name="Coordinator")

                    email_job = record_share_event(
                        db, link, viewer, actor, event_id
                    )

                    self.assertIsNotNone(email_job)
                    self.assertEqual(email_job.recipient, viewer.email)
        finally:
            engine.dispose()

    async def test_share_email_preference_off_keeps_in_app_notification(self):
        engine, test_session = _session_factory()
        event_id = str(uuid4())
        with patch.dict(os.environ, {"JWT_SECRET": "test-key-for-email-encryption"}):
            with test_session() as db:
                link = Link(
                    link_id=2,
                    workspace_id=12,
                    created_by_user_id=8,
                    title="Project",
                    destination_url="https://example.test",
                    alias="project",
                )
                db.add(link)
                db.add(
                    LinkShare(
                        event_id=event_id,
                        link_id=2,
                        viewer_user_id=11,
                        shared_by_user_id=8,
                    )
                )
                db.commit()
                viewer = SimpleNamespace(
                    user_id=11,
                    email="viewer@example.test",
                    link_share_email_enabled=False,
                )
                actor = SimpleNamespace(user_id=8, user_name="Coordinator")
                email_job = record_share_event(db, link, viewer, actor, event_id)
                db.commit()
                notifications = db.scalars(
                    select(Notification).where(Notification.event_id == event_id)
                ).all()
                jobs = db.scalars(
                    select(EmailJob).where(EmailJob.dedupe_key == f"share:{event_id}")
                ).all()
        engine.dispose()

        self.assertIsNone(email_job)
        self.assertEqual(len(notifications), 1)
        self.assertEqual(jobs, [])

    async def test_three_delayed_retries_then_failed_job_is_dead_lettered(self):
        engine, test_session = _session_factory()
        job_id = str(uuid4())
        with test_session() as db:
            db.add(
                EmailJob(
                    job_id=job_id,
                    recipient="invite@example.test",
                    subject="Invitation",
                    body="Set up your account",
                    priority=9,
                )
            )
            db.commit()

        retry_queues = {
            attempt: SimpleNamespace(publish_payload=AsyncMock())
            for attempt in (1, 2, 3)
        }
        messages = [FakeMessage(job_id, attempt) for attempt in range(4)]

        async def run_inline(function, *args):
            return function(*args)

        with (
            patch.dict(os.environ, {"JWT_SECRET": "test-key-for-email-encryption"}),
            patch("src.jobs.email_worker.worker_session", _worker_session(test_session)),
            patch("src.jobs.email_worker.asyncio.to_thread", side_effect=run_inline),
            patch(
                "src.jobs.email_worker.email_retry_queues",
                retry_queues,
            ),
            patch(
                "src.jobs.email_worker.send_email_message",
                side_effect=EmailDeliveryError("Mailpit unavailable"),
            ),
        ):
            with self.assertLogs("src.jobs.email_worker", level="WARNING"):
                for message in messages:
                    await process_email_message(message)

        with test_session() as db:
            job = db.get(EmailJob, job_id)
            log_count = db.scalar(select(func.count()).select_from(EmailLog))
        engine.dispose()

        self.assertEqual(job.status, "failed")
        self.assertEqual(job.attempt_count, 4)
        self.assertEqual(log_count, 4)
        self.assertEqual(messages[-1].requeue, False)
        for attempt in (1, 2, 3):
            retry_queues[attempt].publish_payload.assert_awaited_once()
            self.assertEqual(
                retry_queues[attempt]
                .publish_payload.await_args.kwargs["priority"],
                9,
            )


def _worker_session(test_session):
    @contextmanager
    def create_session():
        db = test_session()
        try:
            yield db
        finally:
            db.close()

    return create_session
