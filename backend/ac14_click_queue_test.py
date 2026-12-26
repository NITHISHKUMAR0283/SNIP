import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager, suppress
import os
import time
from collections.abc import Generator
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

import aio_pika
from sqlalchemy import func, select

from src.db import Click, Link, worker_session
from src.features.links.router import _allow_public_link_lookup
from src.integrations.click_queue import (
    CLICK_LOCAL_BUFFER_CAPACITY,
    CLICK_QUEUE_NAME,
)
from src.integrations.task_queue import TaskQueue
from src.jobs.click_worker import WORKER_CONCURRENCY, run_worker


REQUEST_COUNT = 1000
DEFAULT_RATE_PER_SECOND = 1000
TEST_LINK_RATE_LIMIT = 1_000_000
QUEUE_DRAIN_TIMEOUT_SECONDS = 180
SHORT_LINK_ALIAS = "smalleer"
SHORT_LINK_URL = f"http://127.0.0.1:8000/r/{SHORT_LINK_ALIAS}"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(
        self, _request, _response, _code, _message, _headers, _url
    ):
        return None


async def _queue_state() -> tuple[int, int]:
    connection = await aio_pika.connect_robust(
        os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/"),
        timeout=5,
    )
    try:
        channel = await connection.channel()
        queue = await channel.declare_queue(CLICK_QUEUE_NAME, durable=True)
        result = queue.declaration_result
        return int(result.message_count), int(result.consumer_count)
    finally:
        await connection.close()


def queue_state() -> tuple[int, int]:
    return asyncio.run(_queue_state())


def click_count(link_id: int) -> int:
    with worker_session() as db:
        return int(
            db.scalar(
                select(func.count())
                .select_from(Click)
                .where(Click.link_id == link_id)
            )
            or 0
        )


def resolve_link_id() -> int:
    with worker_session() as db:
        _allow_public_link_lookup(db)
        link_id = db.scalar(
            select(Link.link_id).where(
                Link.alias == SHORT_LINK_ALIAS,
                Link.deleted_at.is_(None),
            )
        )
    if link_id is None:
        raise LookupError(
            f"No active link with alias {SHORT_LINK_ALIAS!r} exists in the database"
        )
    return int(link_id)


@contextmanager
def temporarily_raise_link_rate_limit(
    link_id: int,
) -> Generator[None, None, None]:
    with worker_session() as db:
        _allow_public_link_lookup(db)
        link = db.get(Link, link_id)
        if link is None or link.deleted_at is not None:
            raise LookupError(f"Active test link {link_id} was not found")
        original_limit = link.rate_limit_requests
        owner_user_id = link.created_by_user_id

    with worker_session(actor_user_id=owner_user_id) as db:
        link = db.get(Link, link_id)
        if link is None:
            raise LookupError(f"Active test link {link_id} was not found")
        link.rate_limit_requests = TEST_LINK_RATE_LIMIT
        db.commit()

    try:
        yield
    finally:
        with worker_session(actor_user_id=owner_user_id) as db:
            link = db.get(Link, link_id)
            if link is None:
                raise LookupError(
                    f"Cannot restore rate limit; test link {link_id} is missing"
                )
            link.rate_limit_requests = original_limit
            db.commit()
        warm_status = request_once(url=SHORT_LINK_URL, test_run=True)
        if warm_status != 302:
            raise RuntimeError(
                f"Could not refresh cached link settings after rate restore: {warm_status}"
            )


def request_once(url: str, *, test_run: bool = False) -> int | str:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
        ),
    }
    if test_run:
        headers["X-Test-Run"] = "1"
    request = Request(url, headers=headers)
    opener = build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=10) as response:
            return response.status
    except HTTPError as exc:
        status_code = exc.code
        exc.close()
        return status_code
    except (URLError, TimeoutError, OSError) as exc:
        return f"ERROR:{type(exc).__name__}"


def wait_for_queue_depth(
    expected_messages: int,
    timeout_seconds: int,
) -> tuple[int, int]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        message_count, consumer_count = queue_state()
        if message_count >= expected_messages or time.monotonic() >= deadline:
            return message_count, consumer_count
        time.sleep(0.5)


def generate_redirects(
    url: str,
    rate_per_second: int,
    request_count: int,
) -> Counter:
    opener = build_opener(NoRedirect())
    statuses = Counter()
    started = time.monotonic()
    for sequence in range(request_count):
        scheduled_at = started + sequence / rate_per_second
        delay = scheduled_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        request = Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"
                ),
            },
        )
        try:
            with opener.open(request, timeout=10) as response:
                result: int | str = response.status
        except HTTPError as exc:
            result = exc.code
            exc.close()
        except (URLError, TimeoutError, OSError) as exc:
            result = f"ERROR:{type(exc).__name__}"
        statuses[result] += 1
        if (sequence + 1) % 100 == 0:
            print(f"Progress: {sequence + 1}/{request_count}")
    return statuses


async def _start_worker_and_wait(
    link_id: int,
    initial_click_count: int,
    expected_clicks: int,
    timeout_seconds: int,
) -> None:
    worker_queue = TaskQueue.from_environment(
        prefetch_count=WORKER_CONCURRENCY,
        queue_name=CLICK_QUEUE_NAME,
    )
    worker_task = asyncio.create_task(run_worker(worker_queue))
    deadline = time.monotonic() + timeout_seconds
    try:
        while True:
            if worker_task.done():
                worker_task.result()
                raise RuntimeError("The click worker stopped before draining the queue")

            queued_messages, active_consumers = await _queue_state()
            processed_clicks = click_count(link_id) - initial_click_count
            if (
                active_consumers > 0
                and queued_messages == 0
                and processed_clicks >= expected_clicks
            ):
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    "Timed out waiting for click queue to drain: "
                    f"queued={queued_messages}, clicks={processed_clicks}, "
                    f"expected={expected_clicks}"
                )
            await asyncio.sleep(0.5)
    finally:
        worker_task.cancel()
        with suppress(asyncio.CancelledError):
            await worker_task
        await worker_queue.close()


def run_load_test(
    args: argparse.Namespace,
    link_id: int,
    clicks_before: int,
    queued_before: int,
    consumers_before: int,
) -> int:
    warmup_status = request_once(SHORT_LINK_URL, test_run=True)
    if warmup_status != 302:
        print(f"Could not warm redirect cache; got {warmup_status}")
        return 1

    print(
        f"Starting queue state: {queued_before} messages, "
        f"{consumers_before} consumer(s)."
    )
    print(
        f"Sending {args.requests} tracked redirects at {args.rate}/second "
        f"to {SHORT_LINK_URL} (database link_id={link_id})"
    )
    statuses = generate_redirects(SHORT_LINK_URL, args.rate, args.requests)
    successful_redirects = statuses.get(302, 0)
    queued_after = None
    consumers_after = None
    queued_delta = None
    if not args.broker_down:
        queued_after, consumers_after = wait_for_queue_depth(
            successful_redirects,
            args.timeout,
        )
        queued_delta = queued_after - queued_before

    print(f"Redirect responses: {dict(statuses)}")
    if args.broker_down:
        retained = min(args.requests, CLICK_LOCAL_BUFFER_CAPACITY)
        overflow = max(0, args.requests - CLICK_LOCAL_BUFFER_CAPACITY)
        print(
            "RabbitMQ queue checks skipped; expected local buffer retention="
            f"{retained}, overflow_count={overflow}. Check API logs for each overflow."
        )
    else:
        print(
            f"Queue after load: {queued_after} "
            f"(delta {queued_delta}, consumers {consumers_after})"
        )

    load_passed = statuses == Counter({302: args.requests})
    if not args.broker_down:
        load_passed = (
            load_passed
            and queued_after == args.requests
            and consumers_after == 0
        )
    if not load_passed:
        print("AC14 load stage: FAIL; leaving any queued events untouched.")
        return 1

    if args.broker_down:
        print(
            "AC14 broker-outage load: PASS; restore RabbitMQ to publish the "
            "buffered events."
        )
        return 0
    if not args.drain:
        print("AC14 T14.1: PASS; queue left intact for the writer restart test.")
        print(
            "Start the click writer manually to run T14.2, or rerun with --drain "
            "to drain it automatically."
        )
        return 0

    try:
        asyncio.run(
            _start_worker_and_wait(
                link_id,
                clicks_before,
                successful_redirects,
                args.timeout,
            )
        )
    except (RuntimeError, TimeoutError, OSError) as exc:
        print(f"Worker drain failed: {exc}")
        return 1

    queued_final, consumers_final = queue_state()
    clicks_after = click_count(link_id)
    clicks_delta = clicks_after - clicks_before
    passed = (
        queued_final == 0
        and consumers_final == 0
        and clicks_delta == args.requests
    )

    print(
        f"Queue after processing: {queued_final} "
        f"(consumers {consumers_final})"
    )
    print(f"Click rows: {clicks_before} -> {clicks_after} (delta {clicks_delta})")
    print(f"AC14 T14.2: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Test click queue buffering for the local smalleer link. "
            "Rate limits are raised temporarily and restored afterward."
        )
    )
    parser.add_argument(
        "--rate",
        type=int,
        default=DEFAULT_RATE_PER_SECOND,
        help="Redirects per second (link rate limit is temporarily raised)",
    )
    parser.add_argument(
        "--requests",
        type=int,
        default=REQUEST_COUNT,
        help="Number of redirect GETs to send (default: 1000)",
    )
    parser.add_argument(
        "--broker-down",
        action="store_true",
        help="Skip RabbitMQ queue checks while testing the API's local click buffer",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=QUEUE_DRAIN_TIMEOUT_SECONDS,
        help="Maximum seconds to wait for queue delivery or click persistence",
    )
    parser.add_argument(
        "--drain",
        action="store_true",
        help="After T14.1, start a worker and verify the queue drains and rows persist",
    )
    args = parser.parse_args()

    if not 1 <= args.rate <= DEFAULT_RATE_PER_SECOND:
        parser.error(f"--rate must be between 1 and {DEFAULT_RATE_PER_SECOND}")
    if args.requests < 1:
        parser.error("--requests must be positive")
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    if args.broker_down and args.drain:
        parser.error("--drain cannot be used with --broker-down")

    try:
        link_id = resolve_link_id()
        clicks_before = click_count(link_id)
    except LookupError as exc:
        parser.error(str(exc))

    queued_before = 0
    consumers_before = 0
    if args.broker_down:
        try:
            queue_state()
        except (
            aio_pika.exceptions.AMQPException,
            OSError,
            TimeoutError,
        ):
            pass
        else:
            parser.error("--broker-down was set, but RabbitMQ is reachable.")
    else:
        queued_before, consumers_before = queue_state()
        if consumers_before:
            parser.error(
                f"Stop the click writer first; {consumers_before} consumer(s) are active."
            )
        if queued_before:
            parser.error(
                f"Start with an empty {CLICK_QUEUE_NAME} queue; found {queued_before} messages."
            )

    try:
        with temporarily_raise_link_rate_limit(link_id):
            return run_load_test(
                args,
                link_id,
                clicks_before,
                queued_before,
                consumers_before,
            )
    except (LookupError, RuntimeError) as exc:
        print(f"AC14 setup or cleanup failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
