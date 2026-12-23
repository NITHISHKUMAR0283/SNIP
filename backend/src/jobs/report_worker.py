import asyncio
import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone

from aio_pika.abc import AbstractIncomingMessage
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import Link, LinkActivity, Report, worker_session
from src.integrations.task_queue import QueueUnavailableError, TaskQueue

logger = logging.getLogger(__name__)
MAX_REPORT_ATTEMPTS = 3
QUEUE_RETRY_SECONDS = 5


def build_report_csv(
    db: Session,
    workspace_id: int,
    days: int,
    now: datetime | None = None,
) -> str:
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    start = current_time - timedelta(days=days - 1)

    links = db.scalars(
        select(Link)
        .where(
            Link.workspace_id == workspace_id,
            Link.deleted_at.is_(None),
        )
        .order_by(Link.link_id)
    ).all()
    link_by_id = {link.link_id: link for link in links}
    visits = db.execute(
        select(LinkActivity.link_id, LinkActivity.created_at)
        .where(
            LinkActivity.link_id.in_(link_by_id or {-1}),
            LinkActivity.action == "visit",
            LinkActivity.created_at >= start,
            LinkActivity.created_at <= current_time,
        )
    ).all()

    daily_counts: dict[str, int] = {}
    link_counts: dict[int, int] = {}
    for link_id, clicked_at in visits:
        if clicked_at.tzinfo is None:
            clicked_at = clicked_at.replace(tzinfo=timezone.utc)
        day = clicked_at.date().isoformat()
        daily_counts[day] = daily_counts.get(day, 0) + 1
        link_counts[link_id] = link_counts.get(link_id, 0) + 1

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(
        ["record_type", "date", "title", "alias", "destination_url", "clicks"]
    )
    for link_id, link in link_by_id.items():
        writer.writerow(
            [
                "link",
                "",
                link.title,
                link.alias,
                link.destination_url,
                link_counts.get(link_id, 0),
            ]
        )

    today = current_time.date()
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        writer.writerow(["daily", day, "", "", "", daily_counts.get(day, 0)])
    return output.getvalue()


def _generate_report(report_id: str, requested_by_user_id: int) -> None:
    with worker_session(requested_by_user_id) as db:
        report = db.get(Report, report_id)
        if report is None:
            raise ValueError(f"Report {report_id} does not exist")
        if report.status == "ready":
            return
        report.status = "running"
        report.error = None
        db.commit()
        content = build_report_csv(
            db,
            report.workspace_id,
            report.days,
        )
        report = db.get(Report, report_id)
        if report is None:
            raise ValueError(f"Report {report_id} was deleted while building")
        report.content = content
        report.status = "ready"
        report.error = None
        db.commit()


def _mark_report_failed(
    report_id: str,
    requested_by_user_id: int,
    error: Exception,
) -> None:
    with worker_session(requested_by_user_id) as db:
        report = db.get(Report, report_id)
        if report is None:
            return
        report.status = "failed"
        report.error = type(error).__name__
        db.commit()


def _parse_report_message(message: AbstractIncomingMessage) -> tuple[str, int, int]:
    payload = json.loads(message.body)
    if not isinstance(payload, dict):
        raise ValueError("Report task must be an object")
    report_id = payload["report_id"]
    requested_by_user_id = payload["requested_by_user_id"]
    if not isinstance(report_id, str) or not report_id:
        raise ValueError("report_id must be a non-empty string")
    if (
        not isinstance(requested_by_user_id, int)
        or isinstance(requested_by_user_id, bool)
        or requested_by_user_id < 1
    ):
        raise ValueError("requested_by_user_id must be a positive integer")
    try:
        attempt = int((message.headers or {}).get("x-attempt", 1))
    except (TypeError, ValueError) as exc:
        raise ValueError("x-attempt must be an integer") from exc
    if attempt < 1:
        raise ValueError("x-attempt must be positive")
    return report_id, requested_by_user_id, attempt


async def process_report_message(
    message: AbstractIncomingMessage,
    queue: TaskQueue,
) -> None:
    try:
        report_id, requested_by_user_id, attempt = _parse_report_message(message)
    except (KeyError, TypeError, UnicodeDecodeError, ValueError) as exc:
        logger.warning(
            "Rejecting malformed report task message_id=%s error=%s",
            message.message_id,
            type(exc).__name__,
        )
        await message.reject(requeue=False)
        return

    try:
        await asyncio.to_thread(_generate_report, report_id, requested_by_user_id)
    except Exception as exc:
        logger.exception(
            "Report build failed report_id=%s attempt=%s",
            report_id,
            attempt,
        )
        if attempt >= MAX_REPORT_ATTEMPTS:
            await asyncio.to_thread(
                _mark_report_failed,
                report_id,
                requested_by_user_id,
                exc,
            )
            await message.reject(requeue=False)
            return
        try:
            await queue.publish_payload(
                {
                    "report_id": report_id,
                    "requested_by_user_id": requested_by_user_id,
                },
                message_id=report_id,
                headers={"x-attempt": attempt + 1},
            )
        except QueueUnavailableError:
            logger.exception(
                "Could not enqueue report retry report_id=%s",
                report_id,
            )
            await message.reject(requeue=True)
            return
    await message.ack()


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
            await queue.consume(lambda message: process_report_message(message, queue))
            logger.info("Report worker is listening")
            await asyncio.Future()
        except asyncio.CancelledError:
            raise
        except QueueUnavailableError:
            logger.exception(
                "Report queue unavailable; retrying in %s seconds",
                QUEUE_RETRY_SECONDS,
            )
            await asyncio.sleep(QUEUE_RETRY_SECONDS)


async def main() -> None:
    from src.features.reports.router import REPORT_DLQ_NAME, REPORT_QUEUE_NAME

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    queue = TaskQueue.from_environment(
        prefetch_count=1,
        queue_name=REPORT_QUEUE_NAME,
        dead_letter_queue=REPORT_DLQ_NAME,
    )
    try:
        await run_worker(queue)
    finally:
        await queue.close()


if __name__ == "__main__":
    asyncio.run(main())
