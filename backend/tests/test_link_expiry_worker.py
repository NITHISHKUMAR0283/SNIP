import json
import unittest
from unittest.mock import AsyncMock, patch

from src.jobs.link_expiry_worker import process_link_expiry_message


class FakeMessage:
    def __init__(self, attempt: int = 1) -> None:
        self.body = json.dumps(
            {
                "link_id": 12,
                "deleted_at": "2026-12-01T00:00:00+00:00",
            }
        ).encode("utf-8")
        self.headers = {"x-attempt": attempt} if attempt > 1 else {}
        self.message_id = "expiry-event-12"
        self.acked = False
        self.rejected = False
        self.requeue = None

    async def ack(self) -> None:
        self.acked = True

    async def reject(self, requeue: bool) -> None:
        self.rejected = True
        self.requeue = requeue


class LinkExpiryWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_delayed_retries_then_dead_letters_expiry_event(self) -> None:
        retry_queues = {
            attempt: type("FakeRetryQueue", (), {})()
            for attempt in (1, 2, 3)
        }
        for retry_queue in retry_queues.values():
            retry_queue.publish_payload = AsyncMock()
        dlq = type("FakeDLQ", (), {})()
        dlq.publish_payload = AsyncMock()
        messages = [FakeMessage(attempt) for attempt in (1, 2, 3, 4)]

        async def run_inline(function, *args):
            return function(*args)

        with (
            patch("src.jobs.link_expiry_worker.link_expiry_retry_queues", retry_queues),
            patch("src.jobs.link_expiry_worker.link_expiry_dlq_queue", dlq),
            patch(
                "src.jobs.link_expiry_worker.LINK_EXPIRY_RETRY_DELAYS_SECONDS",
                (1, 2, 3),
            ),
            patch(
                "src.jobs.link_expiry_worker.asyncio.to_thread",
                side_effect=run_inline,
            ),
            patch(
                "src.jobs.link_expiry_worker._purge_link",
                side_effect=RuntimeError("injected database failure"),
            ),
        ):
            for message in messages:
                await process_link_expiry_message(message)

        for attempt in (1, 2, 3):
            retry_queues[attempt].publish_payload.assert_awaited_once()
            self.assertTrue(messages[attempt - 1].acked)
        self.assertTrue(messages[3].acked)
        dlq.publish_payload.assert_awaited_once()
