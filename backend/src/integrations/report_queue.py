import asyncio
import os

from src.integrations.task_queue import TaskQueue

REPORT_QUEUE_NAME = os.getenv("REPORT_QUEUE_NAME", "reports.build")
REPORT_DLQ_NAME = os.getenv("REPORT_DLQ_NAME", "reports.build.dlq")


def _retry_delays() -> tuple[int, ...]:
    raw_delays = os.getenv("REPORT_RETRY_DELAYS_SECONDS", "10,60,600")
    try:
        delays = tuple(int(value.strip()) for value in raw_delays.split(","))
    except ValueError as exc:
        raise RuntimeError("REPORT_RETRY_DELAYS_SECONDS must contain integers") from exc
    if not delays or any(delay < 1 for delay in delays):
        raise RuntimeError(
            "REPORT_RETRY_DELAYS_SECONDS must contain positive integers"
        )
    return delays


REPORT_RETRY_DELAYS_SECONDS = _retry_delays()
report_queue = TaskQueue.from_environment(
    queue_name=REPORT_QUEUE_NAME,
    dead_letter_queue=REPORT_DLQ_NAME,
)
report_retry_queues = {
    attempt: TaskQueue.from_environment(
        queue_name=f"{REPORT_QUEUE_NAME}.retry.{delay}s",
        queue_arguments={
            "x-message-ttl": delay * 1000,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": REPORT_QUEUE_NAME,
        },
    )
    for attempt, delay in enumerate(REPORT_RETRY_DELAYS_SECONDS, start=1)
}


async def close_report_queues() -> None:
    await asyncio.gather(
        report_queue.close(),
        *(queue.close() for queue in report_retry_queues.values()),
    )
