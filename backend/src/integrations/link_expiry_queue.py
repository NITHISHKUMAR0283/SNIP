import os

from src.integrations.task_queue import TaskQueue
from src.jobs.link_cleanup import LINK_RETENTION_PERIOD

LINK_EXPIRY_QUEUE_NAME = os.getenv("LINK_EXPIRY_QUEUE_NAME", "links.expiry")
LINK_EXPIRY_DELAY_QUEUE_NAME = os.getenv(
    "LINK_EXPIRY_DELAY_QUEUE_NAME",
    "links.expiry.delay",
)
LINK_EXPIRY_DELAY_MS = int(LINK_RETENTION_PERIOD.total_seconds() * 1000)
link_expiry_delay_queue = TaskQueue.from_environment(
    queue_name=LINK_EXPIRY_DELAY_QUEUE_NAME,
    queue_arguments={
        "x-message-ttl": LINK_EXPIRY_DELAY_MS,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": LINK_EXPIRY_QUEUE_NAME,
    },
)
