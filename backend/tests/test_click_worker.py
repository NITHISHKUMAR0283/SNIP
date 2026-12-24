import asyncio
import json
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.db import Base, Click, LinkActivity
from src.integrations.click_retry_queue import (
    CLICK_DLQ_NAME,
    CLICK_QUEUE_NAME,
    CLICK_MAX_RETRIES,
    CLICK_RETRY_DELAY_SECONDS,
    click_dlq_queue,
    click_retry_queue,
)
from src.integrations.task_queue import QueueUnavailableError
from src.jobs.click_worker import process_click_message, run_worker


class FakeMessage:
    def __init__(self, body: bytes, headers=None) -> None:
        self.body = body
        self.headers = headers or {}
        self.message_id = "click-message"
        self.acked = False
        self.rejected = False
        self.requeued = False
        self.requeue = None

    def process(self, requeue: bool):
        self.requeue = requeue
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.acked = exc_type is None
        self.requeued = exc_type is not None and self.requeue
        return False

    async def reject(self, requeue: bool) -> None:
        self.rejected = True
        self.requeue = requeue


class ClickWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_worker_declares_retry_topology_before_consuming(self) -> None:
        retry_queue = SimpleNamespace(connect=AsyncMock())
        dead_letter_queue = SimpleNamespace(connect=AsyncMock())
        queue = SimpleNamespace(
            consume=AsyncMock(side_effect=asyncio.CancelledError())
        )
        with (
            patch("src.jobs.click_worker.click_retry_queue", retry_queue),
            patch("src.jobs.click_worker.click_dlq_queue", dead_letter_queue),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await run_worker(queue)

        retry_queue.connect.assert_awaited_once()
        dead_letter_queue.connect.assert_awaited_once()
        queue.consume.assert_awaited_once()

    async def test_single_click_retry_queue_has_ttl_and_routes_to_main(self) -> None:
        self.assertEqual(CLICK_MAX_RETRIES, 3)
        self.assertEqual(CLICK_RETRY_DELAY_SECONDS, 10)
        self.assertEqual(click_dlq_queue._queue_name, CLICK_DLQ_NAME)
        self.assertEqual(click_retry_queue._queue_name, f"{CLICK_QUEUE_NAME}.retry")
        self.assertEqual(
            click_retry_queue._queue_arguments,
            {
                "x-message-ttl": CLICK_RETRY_DELAY_SECONDS * 1000,
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": CLICK_QUEUE_NAME,
            },
        )

    async def test_replayed_click_event_creates_one_click_and_activity(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            engine,
            tables=[Click.__table__, LinkActivity.__table__],
        )
        test_session = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def test_worker_session():
            db = test_session()
            try:
                yield db
            finally:
                db.close()

        event_id = str(uuid4())
        body = json.dumps(
            {
                "event_id": event_id,
                "link_id": 1,
                "ip_address": "192.0.2.1",
                "user_agent": "test-client",
                "clicked_at": datetime.now(timezone.utc).isoformat(),
            }
        ).encode("utf-8")
        first = FakeMessage(body)
        replay = FakeMessage(body)

        with patch("src.jobs.click_worker.worker_session", test_worker_session):
            await process_click_message(first)
            for _ in range(5000):
                await process_click_message(replay)

        with test_session() as db:
            click_count = db.scalar(select(func.count()).select_from(Click))
            activity_count = db.scalar(
                select(func.count()).select_from(LinkActivity)
            )
        engine.dispose()

        self.assertEqual(click_count, 1)
        self.assertEqual(activity_count, 1)
        self.assertTrue(first.acked)
        self.assertTrue(replay.acked)

    async def test_database_failure_requeues_click_without_acknowledging(self) -> None:
        @contextmanager
        def unavailable_worker_session():
            raise OperationalError("insert", {}, RuntimeError("postgres offline"))
            yield

        message = FakeMessage(
            json.dumps(
                {
                    "event_id": str(uuid4()),
                    "link_id": 1,
                    "ip_address": "192.0.2.1",
                    "user_agent": "test-client",
                    "clicked_at": datetime.now(timezone.utc).isoformat(),
                }
            ).encode("utf-8")
        )
        retry_queue = SimpleAsyncQueue()
        with (
            patch(
                "src.jobs.click_worker.worker_session",
                unavailable_worker_session,
            ),
            patch(
                "src.jobs.click_worker.asyncio.to_thread",
                side_effect=lambda fn, *args: _run_inline(fn, *args),
            ),
            patch("src.jobs.click_worker.click_retry_queue", retry_queue),
            self.assertLogs("src.jobs.click_worker", level="WARNING"),
        ):
            await process_click_message(message)

        self.assertTrue(message.acked)
        self.assertFalse(message.requeued)
        self.assertEqual(len(retry_queue.published), 1)
        self.assertEqual(
            retry_queue.published[0]["headers"]["x-attempt"],
            1,
        )
        self.assertIsInstance(
            retry_queue.published[0]["payload"]["clicked_at"],
            str,
        )

    async def test_retry_attempt_increments_when_returned_message_fails_again(
        self,
    ) -> None:
        @contextmanager
        def unavailable_worker_session():
            raise OperationalError("insert", {}, RuntimeError("postgres offline"))
            yield

        message = FakeMessage(
            json.dumps(
                {
                    "event_id": str(uuid4()),
                    "link_id": 1,
                    "ip_address": "192.0.2.1",
                    "user_agent": "test-client",
                    "clicked_at": datetime.now(timezone.utc).isoformat(),
                }
            ).encode("utf-8"),
            headers={"x-attempt": 1},
        )
        retry_queue = SimpleAsyncQueue()
        with (
            patch(
                "src.jobs.click_worker.worker_session",
                unavailable_worker_session,
            ),
            patch(
                "src.jobs.click_worker.asyncio.to_thread",
                side_effect=lambda fn, *args: _run_inline(fn, *args),
            ),
            patch("src.jobs.click_worker.click_retry_queue", retry_queue),
            self.assertLogs("src.jobs.click_worker", level="WARNING"),
        ):
            await process_click_message(message)

        self.assertTrue(message.acked)
        self.assertEqual(len(retry_queue.published), 1)
        self.assertEqual(
            retry_queue.published[0]["headers"]["x-attempt"],
            2,
        )

    async def test_exhausted_click_retries_are_sent_to_dead_letter_queue(self) -> None:
        @contextmanager
        def unavailable_worker_session():
            raise OperationalError("insert", {}, RuntimeError("postgres offline"))
            yield

        retry_queue = SimpleAsyncQueue()
        dead_letter_queue = SimpleAsyncQueue()
        messages = [
            FakeMessage(
                json.dumps(
                    {
                        "event_id": str(uuid4()),
                        "link_id": 1,
                        "ip_address": "192.0.2.1",
                        "user_agent": "test-client",
                        "clicked_at": datetime.now(timezone.utc).isoformat(),
                    }
                ).encode("utf-8"),
                headers={"x-attempt": attempt},
            )
            for attempt in range(CLICK_MAX_RETRIES + 1)
        ]
        with (
            patch(
                "src.jobs.click_worker.worker_session",
                unavailable_worker_session,
            ),
            patch(
                "src.jobs.click_worker.asyncio.to_thread",
                side_effect=lambda fn, *args: _run_inline(fn, *args),
            ),
            patch("src.jobs.click_worker.click_retry_queue", retry_queue),
            patch("src.jobs.click_worker.click_dlq_queue", dead_letter_queue),
            self.assertLogs("src.jobs.click_worker", level="ERROR"),
        ):
            for message in messages:
                await process_click_message(message)

        self.assertTrue(all(message.acked for message in messages))
        self.assertEqual(len(retry_queue.published), CLICK_MAX_RETRIES)
        self.assertEqual(
            [
                published["headers"]["x-attempt"]
                for published in retry_queue.published
            ],
            list(range(1, CLICK_MAX_RETRIES + 1)),
        )
        self.assertEqual(len(dead_letter_queue.published), 1)
        self.assertEqual(
            dead_letter_queue.published[0]["headers"]["x-attempt"],
            CLICK_MAX_RETRIES,
        )
        self.assertIsInstance(
            dead_letter_queue.published[0]["payload"]["clicked_at"],
            str,
        )

    async def test_click_retry_publish_failure_requeues_original_message(self) -> None:
        @contextmanager
        def unavailable_worker_session():
            raise OperationalError("insert", {}, RuntimeError("postgres offline"))
            yield

        retry_queue = SimpleAsyncQueue(
            error=QueueUnavailableError("broker unavailable")
        )
        message = FakeMessage(
            json.dumps(
                {
                    "event_id": str(uuid4()),
                    "link_id": 1,
                    "ip_address": "192.0.2.1",
                    "user_agent": "test-client",
                    "clicked_at": datetime.now(timezone.utc).isoformat(),
                }
            ).encode("utf-8")
        )
        with (
            patch(
                "src.jobs.click_worker.worker_session",
                unavailable_worker_session,
            ),
            patch(
                "src.jobs.click_worker.asyncio.to_thread",
                side_effect=lambda fn, *args: _run_inline(fn, *args),
            ),
            patch(
                "src.jobs.click_worker.click_retry_queue",
                retry_queue,
            ),
            self.assertLogs("src.jobs.click_worker", level="ERROR"),
        ):
            with self.assertRaises(QueueUnavailableError):
                await process_click_message(message)

        self.assertFalse(message.acked)
        self.assertTrue(message.requeued)


class SimpleAsyncQueue:
    def __init__(self, error: Exception | None = None) -> None:
        self.published = []
        self.error = error

    async def publish_payload(self, payload, **kwargs) -> None:
        if self.error is not None:
            raise self.error
        serialized_payload = json.loads(json.dumps(dict(payload)))
        self.published.append({"payload": serialized_payload, **kwargs})


def _run_inline(function, *args):
    return function(*args)
