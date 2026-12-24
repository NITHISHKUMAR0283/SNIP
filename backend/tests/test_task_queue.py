import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import aio_pika

from src.integrations.task_queue import TaskQueue


class TaskQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_declares_durable_dead_letter_queue(self) -> None:
        task_queue = TaskQueue(
            "amqp://localhost",
            "reports.build",
            dead_letter_queue="reports.build.dlq",
            dead_letter_queue_arguments={"x-max-priority": 10},
        )
        dead_letter = SimpleNamespace()
        work_queue = SimpleNamespace()
        channel = SimpleNamespace(
            set_qos=AsyncMock(),
            declare_queue=AsyncMock(side_effect=[dead_letter, work_queue]),
        )
        connection = SimpleNamespace(
            is_closed=False,
            channel=AsyncMock(return_value=channel),
            close=AsyncMock(),
        )

        with patch(
            "src.integrations.task_queue.aio_pika.connect_robust",
            new_callable=AsyncMock,
            return_value=connection,
        ):
            await task_queue.connect()

        channel.declare_queue.assert_has_awaits(
            [
                call(
                    "reports.build.dlq",
                    durable=True,
                    arguments={"x-max-priority": 10},
                ),
                call(
                    "reports.build",
                    durable=True,
                    arguments={
                        "x-dead-letter-exchange": "",
                        "x-dead-letter-routing-key": "reports.build.dlq",
                    },
                ),
            ]
        )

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
