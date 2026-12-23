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
    async def test_third_failure_marks_report_failed_and_rejects_to_dlq(self) -> None:
        queue = type("FakeQueue", (), {})()
        queue.publish_payload = AsyncMock()
        messages = [FakeMessage(attempt) for attempt in (1, 2, 3)]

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
            patch("src.jobs.report_worker._mark_report_failed") as mark_failed,
        ):
            with self.assertLogs("src.jobs.report_worker", level="ERROR"):
                for message in messages:
                    await process_report_message(message, queue)

        self.assertEqual(queue.publish_payload.await_count, 2)
        self.assertEqual(
            queue.publish_payload.await_args_list[0].kwargs["headers"],
            {"x-attempt": 2},
        )
        self.assertEqual(
            queue.publish_payload.await_args_list[1].kwargs["headers"],
            {"x-attempt": 3},
        )
        self.assertTrue(messages[0].acked)
        self.assertTrue(messages[1].acked)
        self.assertTrue(messages[2].rejected)
        self.assertFalse(messages[2].requeue)
        mark_failed.assert_called_once()

    def test_download_expires_at_seven_day_boundary(self) -> None:
        now = datetime(2026, 12, 21, tzinfo=timezone.utc)
        expires_at = now + timedelta(days=7)

        self.assertFalse(_is_expired(expires_at, now=expires_at - timedelta(microseconds=1)))
        self.assertTrue(_is_expired(expires_at, now=expires_at))

