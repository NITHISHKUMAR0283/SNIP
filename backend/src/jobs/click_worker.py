import asyncio
import json
import logging
import os
from datetime import datetime
from typing import TypedDict
from uuid import UUID

from aio_pika.abc import AbstractIncomingMessage
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.db import Click, LinkActivity, worker_session
from src.integrations.click_retry_queue import (
    CLICK_DLQ_NAME,
    CLICK_MAX_RETRIES,
    CLICK_RETRY_DELAY_SECONDS,
    click_dlq_queue,
    click_retry_queue,
)
from src.integrations.task_queue import QueueUnavailableError, TaskQueue
from src.jobs.failure_simulation import worker_failure_simulation_enabled

logger = logging.getLogger(__name__)
WORKER_CONCURRENCY = 10
QUEUE_RETRY_SECONDS = 5


class ClickEvent(TypedDict):
    event_id: str
    link_id: int
    ip_address: str
    user_agent: str | None
    clicked_at: datetime


class ClickEventPayload(TypedDict):
    event_id: str
    link_id: int
    ip_address: str
    user_agent: str | None
    clicked_at: str


def _parse_click_event(body: bytes) -> ClickEvent:
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("Click event must be an object")

    event_id = payload["event_id"]
    link_id = payload["link_id"]
    ip_address = payload["ip_address"]
    user_agent = payload.get("user_agent")
    clicked_at = datetime.fromisoformat(payload["clicked_at"])
    if not isinstance(event_id, str):
        raise ValueError("event_id must be a string")
    UUID(event_id)
    if not isinstance(link_id, int) or isinstance(link_id, bool) or link_id < 1:
        raise ValueError("link_id must be a positive integer")
    if not isinstance(ip_address, str) or not 1 <= len(ip_address) <= 45:
        raise ValueError("ip_address must be a non-empty string of at most 45 chars")
    if user_agent is not None and not isinstance(user_agent, str):
        raise ValueError("user_agent must be a string or null")
    if clicked_at.tzinfo is None:
        raise ValueError("clicked_at must include a timezone")
    return {
        "event_id": event_id,
        "link_id": link_id,
        "ip_address": ip_address,
        "user_agent": user_agent,
        "clicked_at": clicked_at,
    }


def _serialize_click_event(event: ClickEvent) -> ClickEventPayload:
    return {
        "event_id": event["event_id"],
        "link_id": event["link_id"],
        "ip_address": event["ip_address"],
        "user_agent": event["user_agent"],
        "clicked_at": event["clicked_at"].isoformat(),
    }


def _insert_click_once(db: Session, event: ClickEvent) -> bool:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        insert = postgresql_insert
    elif dialect == "sqlite":
        insert = sqlite_insert
    else:
        raise RuntimeError(f"Unsupported click database dialect: {dialect}")

    statement = (
        insert(Click)
        .values(**event)
        .on_conflict_do_nothing(index_elements=[Click.event_id])
        .returning(Click.click_id)
    )
    return db.execute(statement).scalar_one_or_none() is not None


def _persist_click_event(event: ClickEvent) -> None:
    with worker_session() as db:
        if not _insert_click_once(db, event):
            return
        db.add(
            LinkActivity(
                link_id=event["link_id"],
                action="visit",
                event_id=event["event_id"],
                created_at=event["clicked_at"],
            )
        )
        db.commit()


async def process_click_message(message: AbstractIncomingMessage) -> None:
    try:
        event = _parse_click_event(message.body)
        previous_attempts = int((message.headers or {}).get("x-attempt", 0))
        if not 0 <= previous_attempts <= CLICK_MAX_RETRIES:
            raise ValueError("x-attempt is outside the configured retry range")
    except (KeyError, TypeError, UnicodeDecodeError, ValueError) as exc:
        logger.warning(
            "Rejecting malformed click event message_id=%s error=%s",
            message.message_id,
            type(exc).__name__,
        )
        await message.reject(requeue=False)
        return

    async with message.process(requeue=True):
        try:
            if worker_failure_simulation_enabled():
                raise SQLAlchemyError("Simulated click worker failure")
            await asyncio.to_thread(_persist_click_event, event)
        except SQLAlchemyError as exc:
            logger.warning(
                "Click persistence failed event_id=%s error=%s",
                event["event_id"],
                type(exc).__name__,
            )
            retry_number = previous_attempts + 1
            payload = _serialize_click_event(event)
            if retry_number <= CLICK_MAX_RETRIES:
                try:
                    await click_retry_queue.publish_payload(
                        payload,
                        message_id=event["event_id"],
                        headers={
                            "x-attempt": retry_number,
                            "x-last-error": type(exc).__name__,
                        },
                    )
                except QueueUnavailableError:
                    logger.exception(
                        "Could not schedule click retry event_id=%s; "
                        "returning it to the main queue",
                        event["event_id"],
                    )
                    raise
                logger.warning(
                    "Scheduled click retry event_id=%s attempt=%s delay_seconds=%s",
                    event["event_id"],
                    retry_number,
                    CLICK_RETRY_DELAY_SECONDS,
                )
            else:
                try:
                    await click_dlq_queue.publish_payload(
                        payload,
                        message_id=event["event_id"],
                        headers={
                            "x-attempt": previous_attempts,
                            "x-last-error": type(exc).__name__,
                        },
                    )
                except QueueUnavailableError:
                    logger.exception(
                        "Could not dead-letter click event_id=%s; "
                        "returning it to the main queue",
                        event["event_id"],
                    )
                    raise
                logger.error(
                    "Click event exhausted retries and was sent to %s "
                    "event_id=%s attempts=%s",
                    CLICK_DLQ_NAME,
                    event["event_id"],
                    previous_attempts + 1,
                )
            return
        logger.info("Persisted click event_id=%s", event["event_id"])


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
            await asyncio.gather(
                click_retry_queue.connect(),
                click_dlq_queue.connect(),
            )
            await queue.consume(process_click_message)
            logger.info(
                "Click writer is listening with concurrency=%s",
                WORKER_CONCURRENCY,
            )
            await asyncio.Future()
        except asyncio.CancelledError:
            raise
        except QueueUnavailableError:
            logger.exception(
                "Click queue unavailable; retrying in %s seconds",
                QUEUE_RETRY_SECONDS,
            )
            await asyncio.sleep(QUEUE_RETRY_SECONDS)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    logger.info(
        "Starting click worker queue=%s concurrency=%s",
        os.getenv("CLICK_QUEUE_NAME", "clicks.write"),
        WORKER_CONCURRENCY,
    )
    queue = TaskQueue.from_environment(
        prefetch_count=WORKER_CONCURRENCY,
        queue_name=os.getenv("CLICK_QUEUE_NAME", "clicks.write"),
    )
    try:
        await run_worker(queue)
    finally:
        await queue.close()
        await asyncio.gather(
            click_dlq_queue.close(),
            click_retry_queue.close(),
        )


if __name__ == "__main__":
    asyncio.run(main())
