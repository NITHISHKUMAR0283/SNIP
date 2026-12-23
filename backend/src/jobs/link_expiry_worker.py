import asyncio
import json
import logging
import os
from datetime import datetime
from typing import TypedDict

from aio_pika.abc import AbstractIncomingMessage

from src.db import SessionLocal
from src.integrations.task_queue import QueueUnavailableError, TaskQueue
from src.jobs.link_cleanup import purge_expired_link_event

logger = logging.getLogger(__name__)
QUEUE_RETRY_SECONDS = 5
LINK_EXPIRY_QUEUE_NAME = os.getenv("LINK_EXPIRY_QUEUE_NAME", "links.expiry")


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
        await message.reject(requeue=False)
        return

    async with message.process(requeue=True):
        removed = await asyncio.to_thread(_purge_link, event)
        if removed:
            logger.info("Purged expired trashed link_id=%s", event["link_id"])


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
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
    queue = TaskQueue.from_environment(
        prefetch_count=1,
        queue_name=LINK_EXPIRY_QUEUE_NAME,
    )
    try:
        await run_worker(queue)
    finally:
        await queue.close()


if __name__ == "__main__":
    asyncio.run(main())
