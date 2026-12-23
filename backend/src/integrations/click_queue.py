import asyncio
import logging
import os
from collections import deque
from collections.abc import Mapping
from typing import Any

from src.integrations.task_queue import QueueUnavailableError, TaskQueue

logger = logging.getLogger(__name__)

CLICK_QUEUE_NAME = os.getenv("CLICK_QUEUE_NAME", "clicks.write")
CLICK_LOCAL_BUFFER_CAPACITY = 1000
CLICK_QUEUE_RETRY_SECONDS = 1


class BufferedClickQueue:
    def __init__(
        self,
        queue: TaskQueue,
        *,
        capacity: int = CLICK_LOCAL_BUFFER_CAPACITY,
        retry_seconds: int = CLICK_QUEUE_RETRY_SECONDS,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least one")
        if retry_seconds < 1:
            raise ValueError("retry_seconds must be at least one")
        self._queue = queue
        self._capacity = capacity
        self._retry_seconds = retry_seconds
        self._pending: deque[tuple[dict[str, Any], str | None]] = deque()
        self._lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._worker_task: asyncio.Task[None] | None = None
        self._overflow_count = 0
        self._broker_unavailable = False

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def overflow_count(self) -> int:
        return self._overflow_count

    async def start(self) -> None:
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = asyncio.create_task(self._flush_pending())

    async def publish_payload(
        self,
        payload: Mapping[str, Any],
        *,
        message_id: str | None = None,
    ) -> bool:
        await self.start()
        async with self._lock:
            if len(self._pending) >= self._capacity:
                self._overflow_count += 1
                logger.warning(
                    "Dropped click event because the local buffer is full "
                    "event_id=%s overflow_count=%s capacity=%s",
                    message_id,
                    self._overflow_count,
                    self._capacity,
                )
                return False
            self._pending.append((dict(payload), message_id))
            self._wake.set()
            return True

    async def _flush_pending(self) -> None:
        while True:
            await self._wake.wait()
            while True:
                async with self._lock:
                    if not self._pending:
                        self._wake.clear()
                        break
                    payload, message_id = self._pending[0]

                try:
                    await self._queue.publish_payload(
                        payload,
                        message_id=message_id,
                    )
                except QueueUnavailableError:
                    if not self._broker_unavailable:
                        logger.warning(
                            "Click queue unavailable; retaining events in local buffer"
                        )
                        self._broker_unavailable = True
                    await asyncio.sleep(self._retry_seconds)
                    continue

                self._broker_unavailable = False
                async with self._lock:
                    if self._pending and self._pending[0][1] == message_id:
                        self._pending.popleft()

    async def close(self) -> None:
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        if self._pending:
            logger.warning(
                "Closing click queue with %s un-published event(s) in local memory",
                len(self._pending),
            )
        await self._queue.close()


click_queue = BufferedClickQueue(
    TaskQueue.from_environment(queue_name=CLICK_QUEUE_NAME),
)
