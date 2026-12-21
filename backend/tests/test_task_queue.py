import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aio_pika

from src.integrations.task_queue import TaskQueue


class TaskQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_sends_persistent_json_message(self) -> None:
        task_queue = TaskQueue("amqp://localhost", "demo_tasks")
        exchange = SimpleNamespace(publish=AsyncMock())
        task_queue._channel = SimpleNamespace(default_exchange=exchange)

        with patch.object(task_queue, "connect", new_callable=AsyncMock) as connect:
            task_id = await task_queue.publish("test description")

        connect.assert_awaited_once()
        exchange.publish.assert_awaited_once()
        message = exchange.publish.await_args.args[0]
        self.assertEqual(exchange.publish.await_args.kwargs["routing_key"], "demo_tasks")
        self.assertEqual(message.message_id, task_id)
        self.assertEqual(message.delivery_mode, aio_pika.DeliveryMode.PERSISTENT)
        self.assertEqual(
            json.loads(message.body),
            {"task_id": task_id, "description": "test description"},
        )
