import os

from src.integrations.task_queue import TaskQueue

CLICK_QUEUE_NAME = os.getenv("CLICK_QUEUE_NAME", "clicks.write")
CLICK_DLQ_NAME = os.getenv("CLICK_DLQ_NAME", "clicks.dlq")


def _retry_delays() -> tuple[int, int, int]:
    raw_delays = os.getenv("CLICK_RETRY_DELAYS_SECONDS", "10,60,600")
    try:
        delays = tuple(int(value.strip()) for value in raw_delays.split(","))
    except ValueError as exc:
        raise RuntimeError(
            "CLICK_RETRY_DELAYS_SECONDS must contain integers"
        ) from exc
    if len(delays) != 3 or any(delay < 1 for delay in delays):
        raise RuntimeError(
            "CLICK_RETRY_DELAYS_SECONDS must contain three positive integers"
        )
    return delays


CLICK_RETRY_DELAYS_SECONDS = _retry_delays()
click_retry_queues = {
    attempt: TaskQueue.from_environment(
        queue_name=f"{CLICK_QUEUE_NAME}.retry.{attempt}.{delay}s",
        queue_arguments={
            "x-message-ttl": delay * 1000,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": CLICK_QUEUE_NAME,
        },
    )
    for attempt, delay in enumerate(CLICK_RETRY_DELAYS_SECONDS, start=1)
}
click_dlq_queue = TaskQueue.from_environment(queue_name=CLICK_DLQ_NAME)
