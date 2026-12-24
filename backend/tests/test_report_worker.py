import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from src.features.reports.router import _is_expired
from src.jobs.report_worker import process_report_message


class FakeMessage:
    def __init__(self, attempt: int = 1) -> None:
        self.body = json.dumps(
            {"report_id": "report-123", "requested_by_user_id": 7}
        ).encode("utf-8")
        self.headers = {"x-attempt": attempt} if attempt > 1 else {}
        self.message_id = "report-123"
        self.acked = False
        self.rejected = False
        self.requeue = None

    async def ack(self) -> None:
        self.acked = True

    async def reject(self, requeue: bool) -> None:
        self.rejected = True
        self.requeue = requeue


class ReportWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_delayed_retries_then_failed_report_is_dead_lettered(self) -> None:
        retry_queues = {
            attempt: type("FakeRetryQueue", (), {})()
            for attempt in (1, 2, 3)
        }
        for retry_queue in retry_queues.values():
            retry_queue.publish_payload = AsyncMock()
        messages = [FakeMessage(attempt) for attempt in (1, 2, 3, 4)]

        async def run_in_thread(function, *args):
            return function(*args)

        with (
            patch(
                "src.jobs.report_worker.asyncio.to_thread",
                side_effect=run_in_thread,
            ),
            patch(
                "src.jobs.report_worker._generate_report",
                side_effect=RuntimeError("injected failure"),
            ),
            patch("src.jobs.report_worker.report_retry_queues", retry_queues),
            patch("src.jobs.report_worker._mark_report_failed") as mark_failed,
        ):
            with self.assertLogs("src.jobs.report_worker", level="ERROR"):
                for message in messages:
                    await process_report_message(message, queue)

        for attempt in (1, 2, 3):
            retry_queues[attempt].publish_payload.assert_awaited_once()
            self.assertEqual(
                retry_queues[attempt].publish_payload.await_args.kwargs["headers"]["x-attempt"],
                attempt + 1,
            )
        self.assertTrue(all(message.acked for message in messages[:3]))
        self.assertTrue(messages[3].rejected)
        self.assertFalse(messages[3].requeue)
        mark_failed.assert_called_once()

    async def test_frontend_failure_drill_flag_forces_worker_failure(self) -> None:
        message = FakeMessage()
        message.body = json.dumps(
            {
                "report_id": "report-123",
                "requested_by_user_id": 7,
                "simulate_worker_failure": True,
            }
        ).encode("utf-8")
        retry_queue = type("FakeRetryQueue", (), {})()
        retry_queue.publish_payload = AsyncMock()

        with (
            patch("src.jobs.report_worker.report_retry_queues", {1: retry_queue}),
            patch("src.jobs.report_worker.REPORT_RETRY_DELAYS_SECONDS", (1,)),
            patch("src.jobs.report_worker.asyncio.to_thread") as to_thread,
        ):
            await process_report_message(message, type("FakeQueue", (), {})())

        retry_queue.publish_payload.assert_awaited_once()
        to_thread.assert_not_awaited()
        self.assertTrue(message.acked)

    def test_download_expires_at_seven_day_boundary(self) -> None:
        now = datetime(2026, 12, 21, tzinfo=timezone.utc)
        expires_at = now + timedelta(days=7)

        self.assertFalse(_is_expired(expires_at, now=expires_at - timedelta(microseconds=1)))
        self.assertTrue(_is_expired(expires_at, now=expires_at))

