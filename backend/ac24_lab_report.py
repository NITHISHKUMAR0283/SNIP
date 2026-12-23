import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile


FAILURE_DRILLS = (
    (
        "AC14–16",
        "Click replay/idempotency",
        "test_replayed_click_event_creates_one_click_and_activity",
    ),
    (
        "AC17",
        "Report download expiry",
        "test_download_expires_at_seven_day_boundary",
    ),
    (
        "AC18",
        "Report retries and DLQ",
        "test_third_failure_marks_report_failed_and_rejects_to_dlq",
    ),
    (
        "AC19",
        "Duplicate share event",
        "test_duplicate_share_event_creates_one_notification_audit_and_email",
    ),
    (
        "AC20",
        "Email retry and dead-letter",
        "test_three_delayed_retries_then_failed_job_is_dead_lettered",
    ),
    (
        "AC21",
        "Email priority",
        "test_email_queue_uses_priority_and_configured_retry_delays",
    ),
    (
        "AC22",
        "Trash expiry and restore",
        "test_expired_delete_event_purges_only_the_matching_trash_state",
    ),
    (
        "AC23",
        "Idempotent link create",
        "test_same_key_returns_existing_link_and_rejects_different_payload",
    ),
)


def _failure_results(test_output: str) -> dict[str, str]:
    results = {}
    current_test = None
    for line in test_output.splitlines():
        if line.startswith("test_"):
            current_test = line.split(" ", 1)[0]
            if " ... " not in line:
                continue
            result = line.rsplit(" ... ", 1)[1].strip()
            if (
                result in {"ok", "FAIL", "ERROR", "unexpected success"}
                or result.startswith("skipped")
            ):
                results[current_test] = result
                current_test = None
            continue
        if current_test is not None:
            result = line.strip()
            if (
                result in {"ok", "FAIL", "ERROR", "unexpected success"}
                or result.startswith("skipped")
            ):
                results[current_test] = result
                current_test = None
    return results


def _render_report(
    load_report: dict | None,
    load_output: str,
    load_returncode: int | None,
    test_output: str,
    test_returncode: int,
) -> str:
    lines = [
        "# AC24 Module 4 Lab Report",
        "",
        f"Run at: {datetime.now(timezone.utc).isoformat()}",
        "",
        "## Redirect p95 and click-queue depth",
        "",
    ]
    if load_report is None:
        if load_returncode is None:
            load_status = (
                "Live load was skipped by request. Start the local API, Redis, and "
                "RabbitMQ, then rerun without `--skip-load` to collect metrics."
            )
            load_details = "Live measurements remain pending."
        else:
            load_status = (
                "Live load did not complete successfully. Start the local API, Redis, "
                "and RabbitMQ, then rerun `ac24_lab_report.py`."
            )
            load_details = (
                load_output.strip()[-2000:] or "Load test did not produce output."
            )
        lines.extend(
            [
                load_status,
                "",
                "```text",
                load_details,
                "```",
            ]
        )
    else:
        lines.extend(
            [
                f"Target: `{load_report['target']}`",
                f"Run at UTC: `{load_report['run_at_utc']}`",
                f"Click writes enabled: `{load_report['click_writes_enabled']}`",
                "",
                "| Target RPS | Completed | Status counts | p95 (ms) | Queue depth before / max / after |",
                "|---:|---:|---|---:|---:|",
            ]
        )
        for level in load_report["levels"]:
            lines.append(
                "| {target_requests_per_second} | {completed} | `{status_counts}` "
                "| {latency_ms_p95:.2f} | {click_queue_depth_before} / "
                "{click_queue_depth_max} / {click_queue_depth_after} |".format(
                    **level
                )
            )
        lines.append("")

    lines.extend(
        [
            "## Failure drills",
            "",
            "| Acceptance criteria | Drill | Result |",
            "|---|---|---|",
        ]
    )
    results = _failure_results(test_output)
    for criteria, description, test_name in FAILURE_DRILLS:
        result = results.get(test_name, "NOT RUN")
        if test_returncode == 0 and result == "ok":
            result = "PASS (unit drill)"
        elif result == "ok":
            result = "PASS (unit drill; other test failures occurred)"
        lines.append(f"| {criteria} | {description} | {result} |")

    lines.extend(
        [
            "",
            "The tests exercise deterministic failure/replay paths. They do not replace "
            "a live Docker worker kill/restart or a real Mailpit outage drill.",
            "",
            "## Test suite",
            "",
            f"Exit code: `{test_returncode}`",
            "",
            "```text",
            test_output.strip()[-3000:] or "Test suite produced no output.",
            "```",
            "",
            "Live load exit code: "
            f"`{load_returncode if load_returncode is not None else 'not run'}`",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Capture localhost redirect p95, queue depth, and failure-drill results."
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/r/test-alias",
        help="Local short-link URL; remote hosts are refused by the load test",
    )
    parser.add_argument("--rates", default="10,25,50,100")
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--client-ips", type=int, default=200)
    parser.add_argument(
        "--record-clicks",
        action="store_true",
        help="Write test click events; use only with a disposable test database",
    )
    parser.add_argument(
        "--skip-load",
        action="store_true",
        help="Run failure-drill tests only and mark live measurements as pending",
    )
    parser.add_argument(
        "--output",
        default="AC24-module-4-lab-report.md",
        help="Markdown report destination",
    )
    args = parser.parse_args()

    backend_dir = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as temporary_directory:
        json_path = Path(temporary_directory) / "load-report.json"
        load_result = None
        load_output = "Live load was skipped by request."
        load_report = None
        if not args.skip_load:
            load_command = [
                sys.executable,
                str(backend_dir / "ac13_load_test.py"),
                "--url",
                args.url,
                "--rates",
                args.rates,
                "--duration",
                str(args.duration),
                "--client-ips",
                str(args.client_ips),
                "--output",
                str(json_path),
            ]
            if args.record_clicks:
                load_command.append("--record-clicks")
            load_result = subprocess.run(
                load_command,
                cwd=backend_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            load_output = load_result.stdout + load_result.stderr
            if load_result.returncode == 0 and json_path.exists():
                load_report = json.loads(json_path.read_text(encoding="utf-8"))
        test_result = subprocess.run(
            [
                sys.executable,
                "-m",
                "unittest",
                "discover",
                "-s",
                "tests",
                "-v",
            ],
            cwd=backend_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        test_output = test_result.stdout + test_result.stderr

    report = _render_report(
        load_report,
        load_output,
        load_result.returncode if load_result is not None else None,
        test_output,
        test_result.returncode,
    )
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = backend_dir / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8")
    print(f"AC24 lab report saved to: {output_path}")
    load_succeeded = load_result is None or load_result.returncode == 0
    return 0 if load_succeeded and test_result.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
