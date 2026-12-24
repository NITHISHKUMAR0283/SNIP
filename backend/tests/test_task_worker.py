import json
import unittest
from unittest.mock import AsyncMock, patch

from src.jobs.task_worker import SIMULATED_WORK_SECONDS, process_demo_task


class FakeMessage:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.message_id = "test-message"
        self.headers = {}
        self.acked = False
        self.rejected = False
        self.requeue = None

    def process(self, requeue: bool):
        self.requeue = requeue
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        self.acked = exc_type is None
        return False

    async def reject(self, requeue: bool) -> None:
        self.rejected = True
        self.requeue = requeue


class TaskWorkerTests(unittest.IsolatedAsyncioTestCase):
    @patch("src.jobs.task_worker.asyncio.sleep", new_callable=AsyncMock)
    async def test_processes_and_acknowledges_demo_task(self, sleep_mock) -> None:
        body = json.dumps(
            {"task_id": "task-123", "description": "demo"}
        ).encode("utf-8")
        message = FakeMessage(body)

        await process_demo_task(message)

        self.assertTrue(message.acked)
        self.assertTrue(message.requeue)
        sleep_mock.assert_awaited_once_with(SIMULATED_WORK_SECONDS)

    async def test_dead_letters_malformed_task(self) -> None:
        message = FakeMessage(b"not-json")
        dlq = type("FakeDLQ", (), {})()
        dlq.publish_payload = AsyncMock()

        with patch("src.jobs.task_worker.task_dlq_queue", dlq):
            await process_demo_task(message)

        self.assertTrue(message.acked)
        dlq.publish_payload.assert_awaited_once()

    async def test_retries_three_times_then_dead_letters_task(self) -> None:
        retry_queues = {
            attempt: type("FakeRetryQueue", (), {})()
            for attempt in (1, 2, 3)
        }
        for retry_queue in retry_queues.values():
            retry_queue.publish_payload = AsyncMock()
        dlq = type("FakeDLQ", (), {})()
        dlq.publish_payload = AsyncMock()
        messages = [FakeMessage(b'{"task_id":"task-123","description":"demo"}') for _ in range(4)]
        for attempt, message in enumerate(messages, start=1):
            if attempt > 1:
                message.headers["x-attempt"] = attempt

        with (
            patch("src.jobs.task_worker.task_retry_queues", retry_queues),
            patch("src.jobs.task_worker.task_dlq_queue", dlq),
            patch("src.jobs.task_worker.TASK_RETRY_DELAYS_SECONDS", (1, 2, 3)),
            patch(
                "src.jobs.task_worker.asyncio.sleep",
                new_callable=AsyncMock,
                side_effect=RuntimeError("injected failure"),
            ),
        ):
            for message in messages:
                await process_demo_task(message)

        for attempt in (1, 2, 3):
            retry_queues[attempt].publish_payload.assert_awaited_once()
            self.assertTrue(messages[attempt - 1].acked)
        self.assertTrue(messages[3].acked)
        dlq.publish_payload.assert_awaited_once()
