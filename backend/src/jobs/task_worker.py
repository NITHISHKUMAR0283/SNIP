import asyncio
import json
import logging
from pathlib import Path

from aio_pika.abc import AbstractIncomingMessage

from src.integrations.task_queue import QueueUnavailableError, TaskQueue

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
    except (KeyError, TypeError, UnicodeDecodeError, ValueError) as exc:
        logger.warning(
            "Rejecting malformed task message_id=%s error=%s",
            message.message_id,
            type(exc).__name__,
        )
        await message.reject(requeue=False)
        return

    async with message.process(requeue=True):
        logger.info("Started simulated task task_id=%s", task_id)
        await asyncio.sleep(SIMULATED_WORK_SECONDS)
        logger.info("Finished simulated task task_id=%s", task_id)


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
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
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from src.integrations.task_queue import TaskQueue

    queue = TaskQueue.from_environment(prefetch_count=WORKER_CONCURRENCY)
    try:
        await run_worker(queue)
    finally:
        await queue.close()


if __name__ == "__main__":
    asyncio.run(main())
