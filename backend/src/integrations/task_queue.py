import asyncio
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from uuid import uuid4

import aio_pika
from aio_pika.abc import (
    AbstractIncomingMessage,
    AbstractRobustConnection,
    AbstractRobustQueue,
)


class QueueUnavailableError(RuntimeError):
    pass


class TaskQueue:
    def __init__(
        self,
        url: str,
        queue_name: str,
        prefetch_count: int = 1,
        dead_letter_queue: str | None = None,
        queue_arguments: Mapping[str, Any] | None = None,
        dead_letter_queue_arguments: Mapping[str, Any] | None = None,
    ) -> None:
        if prefetch_count < 1:
            raise ValueError("prefetch_count must be at least one")
        self._url = url
        self._queue_name = queue_name
        self._prefetch_count = prefetch_count
        self._dead_letter_queue = dead_letter_queue
        self._queue_arguments = dict(queue_arguments or {})
        self._dead_letter_queue_arguments = dict(
            dead_letter_queue_arguments or {}
        )
        self._connection: AbstractRobustConnection | None = None
        self._channel: aio_pika.abc.AbstractRobustChannel | None = None
        self._queue: AbstractRobustQueue | None = None
        self._connect_lock = asyncio.Lock()

    @classmethod
    def from_environment(
        cls,
        prefetch_count: int = 1,
        queue_name: str | None = None,
        dead_letter_queue: str | None = None,
        queue_arguments: Mapping[str, Any] | None = None,
        dead_letter_queue_arguments: Mapping[str, Any] | None = None,
    ) -> "TaskQueue":
        return cls(
            url=os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/"),
            queue_name=queue_name or os.getenv("TASK_QUEUE_NAME", "demo_tasks"),
            prefetch_count=prefetch_count,
            dead_letter_queue=dead_letter_queue,
            queue_arguments=queue_arguments,
            dead_letter_queue_arguments=dead_letter_queue_arguments,
        )

    async def connect(self) -> None:
        async with self._connect_lock:
            if (
                self._connection is not None
                and not self._connection.is_closed
                and self._queue is not None
            ):
                return

            connection: AbstractRobustConnection | None = None
            try:
                connection = await aio_pika.connect_robust(self._url, timeout=5)
                channel = await connection.channel()
                await channel.set_qos(prefetch_count=self._prefetch_count)
                arguments = dict(self._queue_arguments)
                if self._dead_letter_queue is not None:
                    arguments.update({
                        "x-dead-letter-exchange": "",
                        "x-dead-letter-routing-key": self._dead_letter_queue,
                    })
                    await channel.declare_queue(
                        self._dead_letter_queue,
                        durable=True,
                        arguments=self._dead_letter_queue_arguments or None,
                    )
                queue = await channel.declare_queue(
                    self._queue_name,
                    durable=True,
                    arguments=arguments or None,
                )
            except (aio_pika.exceptions.AMQPException, OSError, TimeoutError) as exc:
                if connection is not None and not connection.is_closed:
                    await connection.close()
                raise QueueUnavailableError(
                    "Could not connect to the task queue"
                ) from exc

            self._connection = connection
            self._channel = channel
            self._queue = queue

    async def publish(self, description: str) -> str:
        task_id = str(uuid4())
        await self.publish_payload(
            {"task_id": task_id, "description": description},
            message_id=task_id,
        )
        return task_id

    async def publish_payload(
        self,
        payload: Mapping[str, Any],
        *,
        message_id: str | None = None,
        headers: Mapping[str, Any] | None = None,
        routing_key: str | None = None,
        priority: int | None = None,
    ) -> None:
        await self.connect()
        if self._channel is None:
            raise RuntimeError("Task queue channel was not initialized")

        body = json.dumps(dict(payload)).encode("utf-8")
        message = aio_pika.Message(
            body=body,
            content_type="application/json",
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            message_id=message_id or str(uuid4()),
            headers=dict(headers) if headers is not None else None,
            priority=priority,
        )
        try:
            await self._channel.default_exchange.publish(
                message,
                routing_key=routing_key or self._queue_name,
            )
        except (aio_pika.exceptions.AMQPException, OSError, TimeoutError) as exc:
            raise QueueUnavailableError(
                "Could not publish task to the queue"
            ) from exc

    async def consume(
        self,
        callback: Callable[[AbstractIncomingMessage], Awaitable[None]],
    ) -> str:
        await self.connect()
        if self._queue is None:
            raise RuntimeError("Task queue was not initialized")
        try:
            return await self._queue.consume(callback)
        except (aio_pika.exceptions.AMQPException, OSError, TimeoutError) as exc:
            raise QueueUnavailableError(
                "Could not start consuming from the task queue"
            ) from exc

    async def close(self) -> None:
        async with self._connect_lock:
            connection = self._connection
            self._connection = None
            self._channel = None
            self._queue = None
            if connection is not None and not connection.is_closed:
                await connection.close()


TASK_QUEUE_NAME = os.getenv("TASK_QUEUE_NAME", "demo_tasks")
TASK_DLQ_NAME = os.getenv("TASK_DLQ_NAME", f"{TASK_QUEUE_NAME}.dlq")


def _task_retry_delays() -> tuple[int, ...]:
    raw_delays = os.getenv("TASK_RETRY_DELAYS_SECONDS", "10,60,600")
    try:
        delays = tuple(int(value.strip()) for value in raw_delays.split(","))
    except ValueError as exc:
        raise RuntimeError("TASK_RETRY_DELAYS_SECONDS must contain integers") from exc
    if not delays or any(delay < 1 for delay in delays):
        raise RuntimeError("TASK_RETRY_DELAYS_SECONDS must contain positive integers")
    return delays


TASK_RETRY_DELAYS_SECONDS = _task_retry_delays()
task_queue = TaskQueue.from_environment(
    prefetch_count=10,
    queue_name=TASK_QUEUE_NAME,
)
task_dlq_queue = TaskQueue.from_environment(queue_name=TASK_DLQ_NAME)
task_retry_queues = {
    attempt: TaskQueue.from_environment(
        queue_name=f"{TASK_QUEUE_NAME}.retry.{delay}s",
        queue_arguments={
            "x-message-ttl": delay * 1000,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": TASK_QUEUE_NAME,
        },
    )
    for attempt, delay in enumerate(TASK_RETRY_DELAYS_SECONDS, start=1)
}


async def close_task_queues() -> None:
    await asyncio.gather(
        task_queue.close(),
        task_dlq_queue.close(),
        *(queue.close() for queue in task_retry_queues.values()),
    )
