import os

from src.integrations.task_queue import TaskQueue

CLICK_QUEUE_NAME = os.getenv("CLICK_QUEUE_NAME", "clicks.write")
CLICK_DLQ_NAME = os.getenv("CLICK_DLQ_NAME", "clicks.dlq")
CLICK_MAX_RETRIES = int(os.getenv("CLICK_MAX_RETRIES", "3"))
CLICK_RETRY_DELAY_SECONDS = int(os.getenv("CLICK_RETRY_DELAY_SECONDS", "10"))

if CLICK_MAX_RETRIES < 1:
    raise RuntimeError("CLICK_MAX_RETRIES must be at least one")
if CLICK_RETRY_DELAY_SECONDS < 1:
    raise RuntimeError("CLICK_RETRY_DELAY_SECONDS must be at least one")

click_retry_queue = TaskQueue.from_environment(
    queue_name=f"{CLICK_QUEUE_NAME}.retry",
    queue_arguments={
        "x-message-ttl": CLICK_RETRY_DELAY_SECONDS * 1000,
        "x-dead-letter-exchange": "",
        "x-dead-letter-routing-key": CLICK_QUEUE_NAME,
    },
)
click_dlq_queue = TaskQueue.from_environment(queue_name=CLICK_DLQ_NAME)
