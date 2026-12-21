import json
import unittest
from unittest.mock import AsyncMock, patch

from src.jobs.task_worker import SIMULATED_WORK_SECONDS, process_demo_task


class FakeMessage:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.message_id = "test-message"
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

    async def test_rejects_malformed_task_without_requeue(self) -> None:
        message = FakeMessage(b"not-json")

        await process_demo_task(message)

        self.assertTrue(message.rejected)
        self.assertFalse(message.requeue)
