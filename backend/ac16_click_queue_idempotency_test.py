"""Publish duplicate click messages for the AC16 idempotency check.

Stop the click worker before running this script if you want to inspect the
backlog before processing. Start the worker afterward and inspect rows for the
printed event_id; all published messages use that same event_id.
"""

import argparse
import asyncio
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select

from src.db import Link, worker_session
from src.features.links.router import _allow_public_link_lookup
from src.integrations.click_retry_queue import CLICK_QUEUE_NAME
from src.integrations.task_queue import TaskQueue


async def publish_duplicate_clicks(
    link_id: int,
    count: int,
    event_id: str,
) -> None:
    queue = TaskQueue.from_environment(queue_name=CLICK_QUEUE_NAME)
    payload = {
        "event_id": event_id,
        "link_id": link_id,
        "ip_address": "192.0.2.16",
        "user_agent": "AC16 idempotency replay test",
        "clicked_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        for sequence in range(count):
            await queue.publish_payload(payload, message_id=event_id)
            if (sequence + 1) % 500 == 0:
                print(f"Published {sequence + 1}/{count} duplicate messages")
    finally:
        await queue.close()

    print(f"AC16 published_messages={count}")
    print(f"queue={CLICK_QUEUE_NAME}")
    print(f"shared_event_id={event_id}")
    print(f"link_id={link_id}")
    print("Inspect clicks.event_id and LinkActivity rows for the event_id above.")


def resolve_link_id(requested_link_id: int | None = None) -> int:
    with worker_session() as db:
        _allow_public_link_lookup(db)
        statement = select(Link.link_id).where(Link.deleted_at.is_(None))
        if requested_link_id is not None:
            statement = statement.where(Link.link_id == requested_link_id)
        else:
            statement = statement.order_by(Link.link_id).limit(1)
        link_id = db.scalar(statement)

    if link_id is None:
        if requested_link_id is not None:
            raise LookupError(f"Active link {requested_link_id} was not found")
        raise LookupError("No active link exists in the database")
    return int(link_id)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Publish repeated copies of one click event for AC16."
    )
    parser.add_argument(
        "--link-id",
        type=int,
        default=None,
        help="Active link ID (defaults to the first active link in the database)",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=100,
        help="Number of identical messages to publish (default: 100)",
    )
    parser.add_argument(
        "--event-id",
        default=None,
        help="Optional UUID to use; generated when omitted",
    )
    args = parser.parse_args()
    if args.link_id is not None and args.link_id < 1:
        parser.error("--link-id must be positive")
    if args.count < 1:
        parser.error("--count must be positive")

    event_id = args.event_id or str(uuid4())
    try:
        event_id = str(UUID(event_id))
        link_id = resolve_link_id(args.link_id)
        asyncio.run(publish_duplicate_clicks(link_id, args.count, event_id))
    except ValueError:
        parser.error("--event-id must be a UUID")
    except Exception as exc:
        print(f"AC16 publish failed: {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
