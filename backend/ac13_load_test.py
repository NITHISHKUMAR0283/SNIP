import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
from statistics import median
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

import aio_pika
from sqlalchemy import text

from src.db.database import (
    DB_MAX_OVERFLOW,
    DB_POOL_SIZE,
    DB_POOL_TIMEOUT_SECONDS,
    engine,
)
from src.features.links.router import _get_redirect_redis


DEFAULT_RATES = (10, 100, 500, 1000)
MAX_DURATION_SECONDS = 300
MAX_RATE_PER_SECOND = 1000
MAX_UNTIL_BREAK_RATE_PER_SECOND = 1000
MAX_CLIENT_IPS = 254
APPLICATION_NAME = "snip-backend"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        return None


def parse_rates(value: str) -> tuple[int, ...]:
    try:
        rates = tuple(int(item.strip()) for item in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use comma-separated whole numbers") from exc
    if len(rates) != 4 or any(rate < 1 or rate > MAX_RATE_PER_SECOND for rate in rates):
        raise argparse.ArgumentTypeError(
            "Provide exactly four rates between 1 and 1000 requests/second"
        )
    return rates


def percentile(values: list[float], percentage: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil(percentage * len(ordered)) - 1)
    return ordered[index]


def build_rate_ramp(start_rate: int, max_rate: int, growth_factor: float) -> tuple[int, ...]:
    rates = [start_rate]
    while rates[-1] < max_rate:
        next_rate = min(
            max_rate,
            max(rates[-1] + 1, math.ceil(rates[-1] * growth_factor)),
        )
        rates.append(next_rate)
    return tuple(rates)


def break_reason(result: dict, max_p95_ms: float | None = None) -> str | None:
    non_redirects = sum(
        count
        for status_code, count in result["status_counts"].items()
        if status_code != 302 and status_code != "302"
    )
    if non_redirects:
        return f"{non_redirects} response(s) were not HTTP 302"
    if max_p95_ms is not None and result["latency_ms_p95"] >= max_p95_ms:
        return f"p95 latency reached {result['latency_ms_p95']:.2f} ms (limit {max_p95_ms:.2f} ms)"
    return None


def render_markdown_report(report: dict) -> str:
    reproducibility = report["reproducibility"]
    postgres = reproducibility["postgres"]
    lines = [
        "# AC13 Local Redirect Load Test",
        "",
        f"**Run date (UTC):** {report['run_at_utc']}",
        f"**Target:** `{report['target']}`",
        f"**Mode:** {report['mode']}",
        f"**Duration per level:** {report['duration_per_level_seconds']} seconds",
        f"**Stop reason:** {report['stop_reason'] or 'Interrupted before completion'}",
        "",
        "## Reproducibility",
        "",
        f"- Machine: {reproducibility['machine_platform']}",
        f"- CPU count: {reproducibility['cpu_count']}",
        f"- Python: {reproducibility['python_version'].splitlines()[0]}",
        f"- Tool: {reproducibility['load_tool']}",
        f"- PostgreSQL: {postgres['server_version']} (database `{postgres['database_name']}`)",
        f"- PostgreSQL max_connections: {postgres['max_connections']}",
        f"- SQLAlchemy pool: size {reproducibility['database_pool_size']}, "
        f"max overflow {reproducibility['database_max_overflow']}, "
        f"timeout {reproducibility['database_pool_timeout_seconds']} seconds",
        f"- PostgreSQL metrics sampling interval: "
        f"{reproducibility['postgres_sample_interval_seconds']} second(s)",
        "",
        "## Results",
        "",
        "| Target req/s | Observed req/s | Attempts | Statuses | p50 ms | p95 ms | "
        "PG connections max | PG active max | Lock waits max | Tuple/xid waits max | "
        "rate_limits dead tuples before → after |",
        "|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for level in report["levels"]:
        lines.append(
            "| {target} | {observed:.2f} | {attempts} | `{statuses}` | "
            "{p50:.2f} | {p95:.2f} | {connections} | {active} | {locks} | "
            "{row_locks} | "
            "{dead_before} → {dead_after} |".format(
                target=level["target_requests_per_second"],
                observed=level["observed_requests_per_second"],
                attempts=level["attempts"],
                statuses=level["status_counts"],
                p50=level["latency_ms_p50"],
                p95=level["latency_ms_p95"],
                connections=level["postgres_connections_total_max"],
                active=level["postgres_connections_active_max"],
                locks=level["postgres_lock_waits_max"],
                row_locks=level["postgres_row_lock_waits_max"],
                dead_before=level["rate_limits_dead_tuples_before"],
                dead_after=level["rate_limits_dead_tuples_after"],
            )
        )
    lines.extend(
        [
            "",
            "## Interpretation",
            "",
            "- Rate-limit counters are stored in Redis in this implementation.",
            "- `rate_limits` dead-tuple values are `None` when that PostgreSQL table is absent.",
            "- PostgreSQL lock waits are sampled observations and can miss waits shorter than the sampling interval.",
            "- `n_dead_tup` is PostgreSQL's estimate, not an exact tuple count.",
            "",
        ]
    )
    return "\n".join(lines)


def get_thread_opener():
    if not hasattr(threading.current_thread(), "ac13_opener"):
        threading.current_thread().ac13_opener = build_opener(NoRedirect())
    return threading.current_thread().ac13_opener


def request_once(
    url: str,
    sequence: int,
    client_ips: int,
    record_clicks: bool,
    scheduled_at: float,
):
    client_ip = "198.51.100." + str(sequence % client_ips + 1)
    headers = {
        "User-Agent": "SNIP-AC13-local-load-test",
        "X-Forwarded-For": client_ip,
    }
    if not record_clicks:
        headers["X-Test-Run"] = "true"

    request = Request(url, headers=headers)
    try:
        with get_thread_opener().open(request, timeout=8) as response:
            status_code = response.status
    except HTTPError as exc:
        status_code = exc.code
        exc.close()
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None)
        suffix = f":{reason}" if reason else ""
        status_code = "ERROR:" + type(exc).__name__ + suffix
    return status_code, (time.perf_counter() - scheduled_at) * 1000


def redis_snapshot() -> dict:
    client = _get_redirect_redis()
    stats = client.info("stats")
    command_stats = client.info("commandstats")
    return {
        "commands": stats.get("total_commands_processed", 0),
        "eval_calls": command_stats.get("cmdstat_eval", {}).get("calls", 0),
    }


def postgres_snapshot() -> dict:
    if engine.dialect.name != "postgresql":
        raise RuntimeError(
            "AC13 PostgreSQL metrics require DATABASE_URL to use PostgreSQL; "
            f"got {engine.dialect.name}"
        )

    with engine.connect() as connection:
        database_stats = connection.execute(
            text(
                "SELECT "
                "count(*) FILTER (WHERE state <> 'idle') AS active_connections, "
                "count(*) AS total_connections, "
                "count(*) FILTER (WHERE wait_event_type = 'Lock') AS lock_waits, "
                "count(*) FILTER (WHERE wait_event_type = 'Lock' AND EXISTS ("
                "SELECT 1 FROM pg_locks AS held "
                "WHERE held.pid = activity.pid AND NOT held.granted "
                "AND held.locktype IN ('tuple', 'transactionid'))) AS row_lock_waits "
                "FROM pg_stat_activity AS activity "
                "WHERE application_name = :application_name "
                "AND pid <> pg_backend_pid()"
            ),
            {"application_name": APPLICATION_NAME},
        ).mappings().one()
        dead_tuples = connection.execute(
            text(
                "SELECT n_dead_tup "
                "FROM pg_stat_user_tables "
                "WHERE relname = 'rate_limits' "
                "ORDER BY schemaname "
                "LIMIT 1"
            )
        ).scalar_one_or_none()
        server_stats = connection.execute(
            text(
                "SELECT current_database() AS database_name, "
                "current_setting('server_version') AS server_version, "
                "current_setting('max_connections')::integer AS max_connections"
            )
        ).mappings().one()

    return {
        "active_connections": int(database_stats["active_connections"]),
        "total_connections": int(database_stats["total_connections"]),
        "lock_waits": int(database_stats["lock_waits"]),
        "row_lock_waits": int(database_stats["row_lock_waits"]),
        "rate_limits_dead_tuples": (
            int(dead_tuples) if dead_tuples is not None else None
        ),
        "database_name": server_stats["database_name"],
        "server_version": server_stats["server_version"],
        "max_connections": int(server_stats["max_connections"]),
    }


def click_queue_depth() -> int:
    async def read_depth() -> int:
        connection = await aio_pika.connect_robust(
            os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/"),
            timeout=5,
        )
        try:
            channel = await connection.channel()
            queue_name = os.getenv("CLICK_QUEUE_NAME", "clicks.write")
            queue = await channel.declare_queue(queue_name, durable=True)
            return int(queue.declaration_result.message_count)
        finally:
            await connection.close()

    return asyncio.run(read_depth())


def run_level(url: str, rate: int, duration: int, client_ips: int, record_clicks: bool):
    worker_count = min(250, max(20, rate * 2))
    statuses = Counter()
    latencies = []
    before_redis = redis_snapshot()
    before_postgres = postgres_snapshot()
    before_queue_depth = click_queue_depth()
    queue_depth_samples = [before_queue_depth]
    postgres_samples = [before_postgres]
    stop_sampling = threading.Event()
    sampling_errors = []

    def sample_queue_depth() -> None:
        while not stop_sampling.wait(1):
            try:
                queue_depth_samples.append(click_queue_depth())
                postgres_samples.append(postgres_snapshot())
            except Exception as exc:
                sampling_errors.append(exc)
                stop_sampling.set()

    sampler = threading.Thread(target=sample_queue_depth, daemon=True)
    sampler.start()

    started = time.perf_counter()
    request_count = rate * duration
    try:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = []
            for sequence in range(request_count):
                target_time = started + sequence / rate
                delay = target_time - time.perf_counter()
                if delay > 0:
                    time.sleep(delay)
                futures.append(
                    executor.submit(
                        request_once,
                        url,
                        sequence,
                        client_ips,
                        record_clicks,
                        target_time,
                    )
                )
            for future in as_completed(futures):
                status_code, latency_ms = future.result()
                statuses[status_code] += 1
                latencies.append(latency_ms)
    finally:
        stop_sampling.set()
        sampler.join()
    if sampling_errors:
        raise RuntimeError(
            "Could not sample RabbitMQ or PostgreSQL metrics"
        ) from sampling_errors[0]

    after_redis = redis_snapshot()
    after_postgres = postgres_snapshot()
    after_queue_depth = click_queue_depth()
    queue_depth_samples.append(after_queue_depth)
    postgres_samples.append(after_postgres)

    return {
        "target_requests_per_second": rate,
        "duration_seconds": duration,
        "attempts": request_count,
        "completed": len(latencies),
        "observed_requests_per_second": len(latencies) / duration,
        "status_counts": dict(statuses),
        "latency_ms_p50": median(latencies),
        "latency_ms_p95": percentile(latencies, 0.95),
        "redis_command_delta": after_redis["commands"] - before_redis["commands"],
        "redis_eval_delta": after_redis["eval_calls"] - before_redis["eval_calls"],
        "postgres_connections_total_before": before_postgres["total_connections"],
        "postgres_connections_total_after": after_postgres["total_connections"],
        "postgres_connections_total_max": max(
            sample["total_connections"] for sample in postgres_samples
        ),
        "postgres_connections_active_max": max(
            sample["active_connections"] for sample in postgres_samples
        ),
        "postgres_lock_waits_max": max(
            sample["lock_waits"] for sample in postgres_samples
        ),
        "postgres_lock_wait_samples": sum(
            sample["lock_waits"] for sample in postgres_samples
        ),
        "postgres_row_lock_waits_max": max(
            sample["row_lock_waits"] for sample in postgres_samples
        ),
        "postgres_row_lock_wait_samples": sum(
            sample["row_lock_waits"] for sample in postgres_samples
        ),
        "rate_limits_table_present": any(
            sample["rate_limits_dead_tuples"] is not None
            for sample in postgres_samples
        ),
        "rate_limits_dead_tuples_before": before_postgres["rate_limits_dead_tuples"],
        "rate_limits_dead_tuples_after": after_postgres["rate_limits_dead_tuples"],
        "rate_limits_dead_tuples_delta": (
            after_postgres["rate_limits_dead_tuples"]
            - before_postgres["rate_limits_dead_tuples"]
            if before_postgres["rate_limits_dead_tuples"] is not None
            and after_postgres["rate_limits_dead_tuples"] is not None
            else None
        ),
        "click_queue_depth_before": before_queue_depth,
        "click_queue_depth_after": after_queue_depth,
        "click_queue_depth_max": max(queue_depth_samples),
        "click_queue_depth_samples": queue_depth_samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run bounded load levels against a local SNIP short link."
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/r/smalleer",
        help="Local short-link URL (localhost only)",
    )
    parser.add_argument(
        "--rates",
        type=parse_rates,
        default=DEFAULT_RATES,
        help="Exactly four fixed request rates, e.g. 10,100,500,1000 (default mode)",
    )
    parser.add_argument(
        "--until-break",
        action="store_true",
        help="Double the request rate after each level until a failure or configured ceiling",
    )
    parser.add_argument(
        "--start-rate",
        type=int,
        default=10,
        help="Starting rate for --until-break (default: 10 requests/second)",
    )
    parser.add_argument(
        "--growth-factor",
        type=float,
        default=2.0,
        help="Rate multiplier for --until-break (must be greater than 1; default: 2)",
    )
    parser.add_argument(
        "--max-rate",
        type=int,
        default=MAX_UNTIL_BREAK_RATE_PER_SECOND,
        help=f"Safety ceiling for --until-break (1-{MAX_UNTIL_BREAK_RATE_PER_SECOND} requests/second)",
    )
    parser.add_argument(
        "--max-p95-ms",
        type=float,
        help="Optional p95 latency threshold that counts as a break",
    )
    parser.add_argument(
        "--duration",
        type=int,
        default=60,
        help=f"Seconds at each rate (1-{MAX_DURATION_SECONDS})",
    )
    parser.add_argument(
        "--client-ips",
        type=int,
        default=MAX_CLIENT_IPS,
        help=f"Simulated local test clients (1-{MAX_CLIENT_IPS})",
    )
    parser.add_argument(
        "--record-clicks",
        action="store_true",
        help="Include click/activity writes; this adds rows to the test database",
    )
    parser.add_argument(
        "--output",
        help="Optional path to save the JSON report",
    )
    parser.add_argument(
        "--markdown-output",
        default="AC13-load-test-report.md",
        help="Markdown report path (default: AC13-load-test-report.md)",
    )
    args = parser.parse_args()

    parsed_url = urlparse(args.url)
    if (
        parsed_url.scheme != "http"
        or parsed_url.hostname not in {"127.0.0.1", "localhost", "::1"}
    ):
        parser.error("Refusing to send load anywhere except a local HTTP server")
    if not parsed_url.path.startswith("/r/"):
        parser.error("URL must point to a short-link redirect route (/r/<alias>)")
    if not 1 <= args.duration <= MAX_DURATION_SECONDS:
        parser.error(f"Duration must be between 1 and {MAX_DURATION_SECONDS} seconds")
    if not 1 <= args.client_ips <= MAX_CLIENT_IPS:
        parser.error(f"Client IP count must be between 1 and {MAX_CLIENT_IPS}")
    if args.until_break:
        if not 1 <= args.start_rate <= MAX_UNTIL_BREAK_RATE_PER_SECOND:
            parser.error(
                f"Starting rate must be between 1 and {MAX_UNTIL_BREAK_RATE_PER_SECOND}"
            )
        if not args.start_rate <= args.max_rate <= MAX_UNTIL_BREAK_RATE_PER_SECOND:
            parser.error(
                f"Max rate must be between the starting rate and {MAX_UNTIL_BREAK_RATE_PER_SECOND}"
            )
        if not math.isfinite(args.growth_factor) or args.growth_factor <= 1:
            parser.error("Growth factor must be a finite number greater than 1")
    if args.max_p95_ms is not None and (
        not math.isfinite(args.max_p95_ms) or args.max_p95_ms <= 0
    ):
        parser.error("p95 latency threshold must be a finite positive number")

    rates = (
        build_rate_ramp(args.start_rate, args.max_rate, args.growth_factor)
        if args.until_break
        else args.rates
    )

    print(f"Target: {args.url}")
    if args.until_break:
        print(
            f"Ramp: {rates} requests/second, {args.duration} seconds each; "
            f"ceiling={args.max_rate} requests/second"
        )
        print("Break condition: any non-302 response or request error.")
        if args.max_p95_ms is not None:
            print(f"Break condition also includes p95 >= {args.max_p95_ms:.2f} ms.")
    else:
        print(f"Four levels: {rates} requests/second, {args.duration} seconds each")
    if not args.record_clicks:
        print("X-Test-Run is enabled: click/activity writes are skipped.")
    else:
        print("Click/activity writes are enabled and will add test data.")

    report = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": args.url,
        "mode": "until_break" if args.until_break else "fixed_rates",
        "duration_per_level_seconds": args.duration,
        "client_ips": args.client_ips,
        "rates": list(rates),
        "rate_ceiling": args.max_rate if args.until_break else None,
        "max_p95_ms": args.max_p95_ms,
        "click_writes_enabled": args.record_clicks,
        "reproducibility": {
            "machine_platform": platform.platform(),
            "cpu_count": os.cpu_count(),
            "python_version": sys.version,
            "load_tool": "ac13_load_test.py (Python urllib + ThreadPoolExecutor)",
            "database_pool_size": DB_POOL_SIZE,
            "database_max_overflow": DB_MAX_OVERFLOW,
            "database_pool_timeout_seconds": DB_POOL_TIMEOUT_SECONDS,
            "postgres": postgres_snapshot(),
            "postgres_sample_interval_seconds": 1,
        },
        "levels": [],
        "stop_reason": None,
    }
    try:
        for rate in rates:
            result = run_level(
                args.url,
                rate,
                args.duration,
                args.client_ips,
                args.record_clicks,
            )
            reason = break_reason(result, args.max_p95_ms)
            result["break_detected"] = reason is not None
            report["levels"].append(result)
            print(
                "rate=%s target_rps=%s completed=%s statuses=%s "
                "p50_ms=%.2f p95_ms=%.2f redis_commands=%s redis_eval=%s "
                "pg_connections=%s active_max=%s lock_wait_max=%s tuple_xid_wait_max=%s "
                "rate_limits_dead_tuples=%s->%s "
                "click_queue_depth=%s->%s max=%s"
                % (
                    rate,
                    result["target_requests_per_second"],
                    result["completed"],
                    result["status_counts"],
                    result["latency_ms_p50"],
                    result["latency_ms_p95"],
                    result["redis_command_delta"],
                    result["redis_eval_delta"],
                    result["postgres_connections_total_max"],
                    result["postgres_connections_active_max"],
                    result["postgres_lock_waits_max"],
                    result["postgres_row_lock_waits_max"],
                    result["rate_limits_dead_tuples_before"],
                    result["rate_limits_dead_tuples_after"],
                    result["click_queue_depth_before"],
                    result["click_queue_depth_after"],
                    result["click_queue_depth_max"],
                )
            )
            if reason:
                report["stop_reason"] = reason
                print(f"Stopping load ramp: {reason}")
                break
        if report["stop_reason"] is None:
            if args.until_break:
                report["stop_reason"] = (
                    f"Rate ceiling reached at {rates[-1]} requests/second; "
                    "no failure condition observed"
                )
            else:
                report["stop_reason"] = (
                    f"No failure observed at highest fixed rate "
                    f"({rates[-1]} requests/second)"
                )
            print(report["stop_reason"])
    except KeyboardInterrupt:
        report["stop_reason"] = "Interrupted by user"
        print("Load test interrupted; saving completed levels.")

    print(
        "PostgreSQL connection/lock metrics are sampled once per second. "
        "rate_limits dead tuples are null when that PostgreSQL table is absent."
    )
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with output_path.open("w", encoding="utf-8") as report_file:
            json.dump(report, report_file, indent=2)
        print(f"JSON report saved to: {output_path}")
    markdown_path = Path(args.markdown_output)
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    with markdown_path.open("w", encoding="utf-8") as report_file:
        report_file.write(render_markdown_report(report))
    print(f"Markdown report saved to: {markdown_path}")


if __name__ == "__main__":
    main()
