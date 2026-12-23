import asyncio
import unittest

from src.integrations.click_queue import BufferedClickQueue
from src.integrations.task_queue import QueueUnavailableError


class FakeTaskQueue:
    def __init__(self) -> None:
        self.available = False
        self.attempted = asyncio.Event()
        self.messages: list[tuple[dict, str | None]] = []
        self.closed = False

    async def publish_payload(self, payload, *, message_id=None) -> None:
        self.attempted.set()
        if not self.available:
            raise QueueUnavailableError("broker unavailable")
        self.messages.append((dict(payload), message_id))

    async def close(self) -> None:
        self.closed = True


class BufferedClickQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_buffers_then_publishes_events_after_broker_recovers(self) -> None:
        task_queue = FakeTaskQueue()
        buffered_queue = BufferedClickQueue(
            task_queue,
            capacity=200,
            retry_seconds=1,
        )
        await buffered_queue.start()
        for sequence in range(3):
            await buffered_queue.publish_payload(
                {"event_id": str(sequence)},
                message_id=str(sequence),
            )

        await asyncio.wait_for(task_queue.attempted.wait(), timeout=1)
        self.assertEqual(buffered_queue.pending_count, 3)

        task_queue.available = True
        deadline = asyncio.get_running_loop().time() + 3
        while buffered_queue.pending_count and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.01)

        self.assertEqual(buffered_queue.pending_count, 0)
        self.assertEqual(
            [message_id for _, message_id in task_queue.messages],
            ["0", "1", "2"],
        )
        await buffered_queue.close()
        self.assertTrue(task_queue.closed)

    async def test_caps_buffer_and_counts_each_overflow_event(self) -> None:
        task_queue = FakeTaskQueue()
        buffered_queue = BufferedClickQueue(
            task_queue,
            capacity=1000,
            retry_seconds=1,
        )

        with self.assertLogs("src.integrations.click_queue", level="WARNING") as logs:
            accepted = [
                await buffered_queue.publish_payload(
                    {"event_id": str(sequence)},
                    message_id=str(sequence),
                )
                for sequence in range(1200)
            ]
            await asyncio.wait_for(task_queue.attempted.wait(), timeout=1)

        self.assertEqual(sum(accepted), 1000)
        self.assertEqual(buffered_queue.pending_count, 1000)
        self.assertEqual(buffered_queue.overflow_count, 200)
        self.assertTrue(any("overflow_count=200" in entry for entry in logs.output))
        await buffered_queue.close()
