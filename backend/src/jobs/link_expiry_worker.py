import asyncio
import json
import logging
from datetime import datetime
from typing import TypedDict

from aio_pika.abc import AbstractIncomingMessage

from src.db import SessionLocal
from src.integrations.link_expiry_queue import (
    LINK_EXPIRY_DLQ_NAME,
    LINK_EXPIRY_QUEUE_NAME,
    LINK_EXPIRY_RETRY_DELAYS_SECONDS,
    link_expiry_dlq_queue,
    link_expiry_dlq_queue,
    link_expiry_retry_queues,
)
from src.integrations.task_queue import QueueUnavailableError, TaskQueue
from src.jobs.failure_simulation import worker_failure_simulation_enabled
from src.jobs.link_cleanup import purge_expired_link_event

logger = logging.getLogger(__name__)
QUEUE_RETRY_SECONDS = 5


class LinkExpiryEvent(TypedDict):
    link_id: int
    deleted_at: datetime


def _parse_link_expiry_event(body: bytes) -> LinkExpiryEvent:
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("Link expiry event must be an object")
    link_id = payload["link_id"]
    deleted_at = datetime.fromisoformat(payload["deleted_at"])
    if not isinstance(link_id, int) or isinstance(link_id, bool) or link_id < 1:
        raise ValueError("link_id must be a positive integer")
    if deleted_at.tzinfo is None:
        raise ValueError("deleted_at must include a timezone")
    return {"link_id": link_id, "deleted_at": deleted_at}


def _purge_link(event: LinkExpiryEvent) -> int:
    db = SessionLocal()
    try:
        return purge_expired_link_event(
            db,
            event["link_id"],
            event["deleted_at"],
        )
    finally:
        db.close()


async def process_link_expiry_message(
    message: AbstractIncomingMessage,
) -> None:
    try:
        event = _parse_link_expiry_event(message.body)
    except (KeyError, TypeError, UnicodeDecodeError, ValueError) as exc:
        logger.warning(
            "Rejecting malformed link expiry message_id=%s error=%s",
            message.message_id,
            type(exc).__name__,
        )
        try:
            await link_expiry_dlq_queue.publish_payload(
                {
                    "raw_body": message.body.decode("utf-8", errors="replace"),
                    "error": type(exc).__name__,
                },
                message_id=message.message_id,
                headers={"x-last-error": type(exc).__name__},
            )
        except QueueUnavailableError:
            logger.exception("Could not dead-letter malformed link expiry message")
            await message.reject(requeue=True)
            return
        await message.ack()
        return

    try:
        previous_attempts = int((message.headers or {}).get("x-attempt", 1))
        if not 1 <= previous_attempts <= len(LINK_EXPIRY_RETRY_DELAYS_SECONDS) + 1:
            raise ValueError("x-attempt is outside the configured retry range")
    except (TypeError, ValueError):
        logger.warning(
            "Rejecting invalid link expiry retry header message_id=%s",
            message.message_id,
        )
        try:
            await link_expiry_dlq_queue.publish_payload(
                {
                    "raw_body": message.body.decode("utf-8", errors="replace"),
                    "error": "InvalidRetryHeader",
                },
                message_id=message.message_id,
                headers={"x-last-error": "InvalidRetryHeader"},
            )
        except QueueUnavailableError:
            logger.exception("Could not dead-letter invalid link expiry retry header")
            await message.reject(requeue=True)
            return
        await message.ack()
        return

    try:
        if worker_failure_simulation_enabled():
            raise RuntimeError("Simulated link expiry worker failure")
        removed = await asyncio.to_thread(_purge_link, event)
    except Exception as exc:
        if previous_attempts > len(LINK_EXPIRY_RETRY_DELAYS_SECONDS):
            logger.error(
                "Link expiry exhausted retries link_id=%s attempts=%s",
                event["link_id"],
                previous_attempts,
                exc_info=True,
            )
            try:
                await link_expiry_dlq_queue.publish_payload(
                    {
                        "link_id": event["link_id"],
                        "deleted_at": event["deleted_at"].isoformat(),
                    },
                    message_id=message.message_id,
                    headers={
                        "x-attempt": previous_attempts,
                        "x-last-error": type(exc).__name__,
                    },
                )
            except QueueUnavailableError:
                logger.exception(
                    "Could not dead-letter link expiry link_id=%s; requeueing",
                    event["link_id"],
                )
                await message.reject(requeue=True)
                return
            await message.ack()
            logger.error(
                "Link expiry sent to %s link_id=%s",
                LINK_EXPIRY_DLQ_NAME,
                event["link_id"],
            )
            return
        retry_queue = link_expiry_retry_queues[previous_attempts]
        try:
            await retry_queue.publish_payload(
                {
                    "link_id": event["link_id"],
                    "deleted_at": event["deleted_at"].isoformat(),
                },
                message_id=message.message_id,
                headers={
                    "x-attempt": previous_attempts + 1,
                    "x-last-error": type(exc).__name__,
                },
            )
        except QueueUnavailableError:
            logger.exception(
                "Could not schedule link expiry retry link_id=%s; requeueing",
                event["link_id"],
            )
            await message.reject(requeue=True)
            return
        logger.warning(
            "Scheduled link expiry retry link_id=%s attempt=%s delay_seconds=%s error=%s",
            event["link_id"],
            previous_attempts + 1,
            LINK_EXPIRY_RETRY_DELAYS_SECONDS[previous_attempts - 1],
            type(exc).__name__,
        )
        await message.ack()
        return
    if removed:
        logger.info("Purged expired trashed link_id=%s", event["link_id"])
    await message.ack()


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
            await asyncio.gather(
                link_expiry_dlq_queue.connect(),
                *(retry_queue.connect() for retry_queue in link_expiry_retry_queues.values())
            )
            await queue.consume(process_link_expiry_message)
            logger.info("Link expiry worker is listening")
            await asyncio.Future()
        except asyncio.CancelledError:
            raise
        except QueueUnavailableError:
            logger.exception(
                "Link expiry queue unavailable; retrying in %s seconds",
                QUEUE_RETRY_SECONDS,
            )
            await asyncio.sleep(QUEUE_RETRY_SECONDS)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from src.integrations.link_expiry_queue import link_expiry_queue

    queue = link_expiry_queue
    try:
        await run_worker(queue)
    finally:
        from src.integrations.link_expiry_queue import close_link_expiry_queues

        await close_link_expiry_queues()


if __name__ == "__main__":
    asyncio.run(main())
