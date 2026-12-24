import os
import asyncio

from src.integrations.task_queue import TaskQueue
from src.jobs.link_cleanup import LINK_RETENTION_PERIOD

LINK_EXPIRY_QUEUE_NAME = os.getenv("LINK_EXPIRY_QUEUE_NAME", "links.expiry")
LINK_EXPIRY_DLQ_NAME = os.getenv(
    "LINK_EXPIRY_DLQ_NAME", f"{LINK_EXPIRY_QUEUE_NAME}.dlq"
)
LINK_EXPIRY_DELAY_QUEUE_NAME = os.getenv(
    "LINK_EXPIRY_DELAY_QUEUE_NAME",
    "links.expiry.delay",
)
LINK_EXPIRY_RETRY_DELAYS_SECONDS = tuple(
    int(value.strip())
    for value in os.getenv("LINK_EXPIRY_RETRY_DELAYS_SECONDS", "10,60,600").split(",")
)
if not LINK_EXPIRY_RETRY_DELAYS_SECONDS or any(
    delay < 1 for delay in LINK_EXPIRY_RETRY_DELAYS_SECONDS
):
    raise RuntimeError(
        "LINK_EXPIRY_RETRY_DELAYS_SECONDS must contain positive integers"
    )
LINK_EXPIRY_DELAY_MS = int(LINK_RETENTION_PERIOD.total_seconds() * 1000)
link_expiry_queue = TaskQueue.from_environment(
    queue_name=LINK_EXPIRY_QUEUE_NAME,
)
link_expiry_dlq_queue = TaskQueue.from_environment(queue_name=LINK_EXPIRY_DLQ_NAME)
link_expiry_delay_queue = TaskQueue.from_environment(
    queue_name=LINK_EXPIRY_DELAY_QUEUE_NAME,
    queue_arguments={
        "x-message-ttl": LINK_EXPIRY_DELAY_MS,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": LINK_EXPIRY_QUEUE_NAME,
    },
)
link_expiry_retry_queues = {
    attempt: TaskQueue.from_environment(
        queue_name=f"{LINK_EXPIRY_QUEUE_NAME}.retry.{delay}s",
        queue_arguments={
            "x-message-ttl": delay * 1000,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": LINK_EXPIRY_QUEUE_NAME,
        },
    )
    for attempt, delay in enumerate(LINK_EXPIRY_RETRY_DELAYS_SECONDS, start=1)
}


async def close_link_expiry_queues() -> None:
    await asyncio.gather(
        link_expiry_queue.close(),
        link_expiry_dlq_queue.close(),
        link_expiry_delay_queue.close(),
        *(queue.close() for queue in link_expiry_retry_queues.values()),
    )
