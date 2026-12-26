import asyncio
import json
import logging

from aio_pika.abc import AbstractIncomingMessage

from src.integrations.task_queue import (
    TASK_RETRY_DELAYS_SECONDS,
    TASK_QUEUE_NAME,
    TASK_DLQ_NAME,
    task_queue,
    task_dlq_queue,
    task_retry_queues,
    close_task_queues,
    QueueUnavailableError,
    TaskQueue,
)
from src.jobs.failure_simulation import worker_failure_simulation_enabled

logger = logging.getLogger(__name__)
SIMULATED_WORK_SECONDS = 5
WORKER_CONCURRENCY = 10
QUEUE_RETRY_SECONDS = 5


async def process_demo_task(message: AbstractIncomingMessage) -> None:
    try:
        payload = json.loads(message.body)
        task_id = payload["task_id"]
        description = payload["description"]
        if not isinstance(task_id, str) or not isinstance(description, str):
            raise ValueError("Task fields must be strings")
        attempt = int((getattr(message, "headers", None) or {}).get("x-attempt", 1))
        if not 1 <= attempt <= len(TASK_RETRY_DELAYS_SECONDS) + 1:
            raise ValueError("x-attempt is outside the configured retry range")
    except (KeyError, TypeError, UnicodeDecodeError, ValueError) as exc:
        logger.warning(
            "Rejecting malformed task message_id=%s error=%s",
            message.message_id,
            type(exc).__name__,
        )
        try:
            await task_dlq_queue.publish_payload(
                {
                    "raw_body": message.body.decode("utf-8", errors="replace"),
                    "error": type(exc).__name__,
                },
                message_id=message.message_id,
                headers={"x-last-error": type(exc).__name__},
            )
        except QueueUnavailableError:
            logger.exception("Could not dead-letter malformed task message")
            await message.reject(requeue=True)
            return
        await message.ack()
        return

    try:
        if worker_failure_simulation_enabled():
            raise RuntimeError("Simulated demo task worker failure")
        logger.info("Started simulated task task_id=%s", task_id)
        await asyncio.sleep(SIMULATED_WORK_SECONDS)
    except Exception as exc:
        if attempt > len(TASK_RETRY_DELAYS_SECONDS):
            logger.error(
                "Demo task exhausted retries task_id=%s attempts=%s",
                task_id,
                attempt,
                exc_info=True,
            )
            try:
                await task_dlq_queue.publish_payload(
                    {"task_id": task_id, "description": description},
                    message_id=message.message_id,
                    headers={
                        "x-attempt": attempt,
                        "x-last-error": type(exc).__name__,
                    },
                )
            except QueueUnavailableError:
                logger.exception("Could not dead-letter demo task task_id=%s", task_id)
                await message.reject(requeue=True)
                return
            await message.ack()
            logger.error("Demo task sent to %s task_id=%s", TASK_DLQ_NAME, task_id)
            return
        retry_queue = task_retry_queues[attempt]
        try:
            await retry_queue.publish_payload(
                {"task_id": task_id, "description": description},
                message_id=message.message_id,
                headers={
                    "x-attempt": attempt + 1,
                    "x-last-error": type(exc).__name__,
                },
            )
        except QueueUnavailableError:
            logger.exception("Could not schedule task retry task_id=%s", task_id)
            await message.reject(requeue=True)
            return
        logger.warning(
            "Scheduled demo task retry task_id=%s attempt=%s delay_seconds=%s",
            task_id,
            attempt + 1,
            TASK_RETRY_DELAYS_SECONDS[attempt - 1],
        )
        await message.ack()
        return
    logger.info("Finished simulated task task_id=%s", task_id)
    await message.ack()


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
            await asyncio.gather(
                task_dlq_queue.connect(),
                *(retry_queue.connect() for retry_queue in task_retry_queues.values())
            )
            await queue.consume(process_demo_task)
            logger.info(
                "Demo task worker is listening with concurrency=%s",
                WORKER_CONCURRENCY,
            )
            await asyncio.Future()
        except asyncio.CancelledError:
            raise
        except QueueUnavailableError:
            logger.exception(
                "Task queue unavailable; retrying in %s seconds",
                QUEUE_RETRY_SECONDS,
            )
            await asyncio.sleep(QUEUE_RETRY_SECONDS)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    queue = task_queue
    logger.info(
        "Starting demo task worker queue=%s concurrency=%s",
        TASK_QUEUE_NAME,
        WORKER_CONCURRENCY,
    )
    try:
        await run_worker(queue)
    finally:
        await close_task_queues()


if __name__ == "__main__":
    asyncio.run(main())
