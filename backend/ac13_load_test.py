import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
import os
from statistics import median
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

import aio_pika

from src.features.links.router import _get_redirect_redis


DEFAULT_RATES = (10, 25, 50, 100)
MAX_DURATION_SECONDS = 300
MAX_RATE_PER_SECOND = 100
MAX_CLIENT_IPS = 254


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
            "Provide exactly four rates between 1 and 100 requests/second"
        )
    return rates


def percentile(values: list[float], percentage: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, math.ceil(percentage * len(ordered)) - 1)
    return ordered[index]


def get_thread_opener():
    if not hasattr(threading.current_thread(), "ac13_opener"):
        threading.current_thread().ac13_opener = build_opener(NoRedirect())
    return threading.current_thread().ac13_opener


def request_once(url: str, sequence: int, client_ips: int, record_clicks: bool):
    client_ip = "198.51.100." + str(sequence % client_ips + 1)
    headers = {
        "User-Agent": "SNIP-AC13-local-load-test",
        "X-Forwarded-For": client_ip,
    }
    if not record_clicks:
        headers["X-Test-Run"] = "true"

    request = Request(url, headers=headers)
    started = time.perf_counter()
    try:
        with get_thread_opener().open(request, timeout=8) as response:
            status_code = response.status
    except HTTPError as exc:
        status_code = exc.code
        exc.close()
    except (URLError, TimeoutError, OSError) as exc:
        status_code = "ERROR:" + type(exc).__name__
    return status_code, (time.perf_counter() - started) * 1000


def redis_snapshot() -> dict:
    client = _get_redirect_redis()
    stats = client.info("stats")
    command_stats = client.info("commandstats")
    return {
        "commands": stats.get("total_commands_processed", 0),
        "eval_calls": command_stats.get("cmdstat_eval", {}).get("calls", 0),
    }


def click_queue_depth() -> int:
    async def read_depth() -> int:
        connection = await aio_pika.connect_robust(
            os.getenv("RABBITMQ_URL", "amqp://guest:guest@localhost:5672/"),
            timeout=5,
        )
        try:
            channel = await connection.channel()
            queue = await channel.declare_queue("clicks.write", durable=True)
            return int(queue.declaration_result.message_count)
        finally:
            await connection.close()

    return asyncio.run(read_depth())


def run_level(url: str, rate: int, duration: int, client_ips: int, record_clicks: bool):
    worker_count = min(250, max(20, rate * 2))
    statuses = Counter()
    latencies = []
    before_redis = redis_snapshot()
    before_queue_depth = click_queue_depth()
    queue_depth_samples = [before_queue_depth]
    stop_sampling = threading.Event()
    sampling_errors = []

    def sample_queue_depth() -> None:
        while not stop_sampling.wait(1):
            try:
                queue_depth_samples.append(click_queue_depth())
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
            "Could not sample RabbitMQ click queue depth"
        ) from sampling_errors[0]

    after_redis = redis_snapshot()
    after_queue_depth = click_queue_depth()
    queue_depth_samples.append(after_queue_depth)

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
        "click_queue_depth_before": before_queue_depth,
        "click_queue_depth_after": after_queue_depth,
        "click_queue_depth_max": max(queue_depth_samples),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run four bounded load levels against a local SNIP short link."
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
        help="Exactly four request rates, e.g. 10,25,50,100",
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
        default=200,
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

    print(f"Target: {args.url}")
    print(
        f"Four levels: {args.rates} requests/second, "
        f"{args.duration} seconds each"
    )
    if not args.record_clicks:
        print("X-Test-Run is enabled: click/activity writes are skipped.")
    else:
        print("Click/activity writes are enabled and will add test data.")

    report = {
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
        "target": args.url,
        "duration_per_level_seconds": args.duration,
        "rates": list(args.rates),
        "click_writes_enabled": args.record_clicks,
        "levels": [],
    }
    for rate in args.rates:
        result = run_level(
            args.url,
            rate,
            args.duration,
            args.client_ips,
            args.record_clicks,
        )
        report["levels"].append(result)
        print(
            "rate=%s target_rps=%s completed=%s statuses=%s "
            "p50_ms=%.2f p95_ms=%.2f redis_commands=%s redis_eval=%s "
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
                result["click_queue_depth_before"],
                result["click_queue_depth_after"],
                result["click_queue_depth_max"],
            )
        )

    print("Rate-limit counters are measured in Redis; no PostgreSQL metrics are collected.")
    if args.output:
        with open(args.output, "w", encoding="utf-8") as report_file:
            json.dump(report, report_file, indent=2)
        print(f"JSON report saved to: {args.output}")


if __name__ == "__main__":
    main()
