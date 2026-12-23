# AC24 Module 4 Lab Report

Run at: 2026-12-21T14:58:24.214459+00:00

## Redirect p95 and click-queue depth

Live load was skipped by request. Start the local API, Redis, and RabbitMQ, then rerun without `--skip-load` to collect metrics.

```text
Live measurements remain pending.
```
## Failure drills

| Acceptance criteria | Drill | Result |
|---|---|---|
| AC14–16 | Click replay/idempotency | PASS (unit drill) |
| AC17 | Report download expiry | PASS (unit drill) |
| AC18 | Report retries and DLQ | PASS (unit drill) |
| AC19 | Duplicate share event | PASS (unit drill) |
| AC20 | Email retry and dead-letter | PASS (unit drill) |
| AC21 | Email priority | PASS (unit drill) |
| AC22 | Trash expiry and restore | PASS (unit drill) |
| AC23 | Idempotent link create | PASS (unit drill) |

The tests exercise deterministic failure/replay paths. They do not replace a live Docker worker kill/restart or a real Mailpit outage drill.

## Test suite

Exit code: `0`

```text
test_failure_results_handle_asyncio_debug_output (test_ac24_lab_report.Ac24LabReportTests.test_failure_results_handle_asyncio_debug_output) ... ok
test_replayed_click_event_creates_one_click_and_activity (test_click_worker.ClickWorkerTests.test_replayed_click_event_creates_one_click_and_activity) ... Executing <Task finished name='Task-2' coro=<ClickWorkerTests.test_replayed_click_event_creates_one_click_and_activity() done, defined at C:\Users\USER\Desktop\alpha_300\SNIP\backend\tests\test_click_worker.py:40> result=None created at C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.11_3.11.2544.0_x64__qbz5n2kfra8p0\Lib\asyncio\runners.py:100> took 2.047 seconds
ok
test_duplicate_share_event_creates_one_notification_audit_and_email (test_email_delivery.EmailDeliveryTests.test_duplicate_share_event_creates_one_notification_audit_and_email) ... ok
test_email_queue_uses_priority_and_configured_retry_delays (test_email_delivery.EmailDeliveryTests.test_email_queue_uses_priority_and_configured_retry_delays) ... ok
test_three_delayed_retries_then_failed_job_is_dead_lettered (test_email_delivery.EmailDeliveryTests.test_three_delayed_retries_then_failed_job_is_dead_lettered) ... ok
test_expired_delete_event_purges_only_the_matching_trash_state (test_link_expiry.LinkExpiryTests.test_expired_delete_event_purges_only_the_matching_trash_state) ... ok
test_same_key_returns_existing_link_and_rejects_different_payload (test_link_idempotency.LinkIdempotencyTests.test_same_key_returns_existing_link_and_rejects_different_payload) ... ok
test_download_expires_at_seven_day_boundary (test_report_worker.ReportWorkerTests.test_download_expires_at_seven_day_boundary) ... ok
test_third_failure_marks_report_failed_and_rejects_to_dlq (test_report_worker.ReportWorkerTests.test_third_failure_marks_report_failed_and_rejects_to_dlq) ... ok
test_post_creates_queued_report_and_publishes_only_report_id (test_reports.ReportTests.test_post_creates_queued_report_and_publishes_only_report_id) ... ok
test_worker_transitions_report_to_ready_and_builds_workspace_csv (test_reports.ReportTests.test_worker_transitions_report_to_ready_and_builds_workspace_csv) ... ok
test_declares_durable_dead_letter_queue (test_task_queue.TaskQueueTests.test_declares_durable_dead_letter_queue) ... ok
test_publish_sends_persistent_json_message (test_task_queue.TaskQueueTests.test_publish_sends_persistent_json_message) ... ok
test_processes_and_acknowledges_demo_task (test_task_worker.TaskWorkerTests.test_processes_and_acknowledges_demo_task) ... ok
test_rejects_malformed_task_without_requeue (test_task_worker.TaskWorkerTests.test_rejects_malformed_task_without_requeue) ... Rejecting malformed task message_id=test-message error=JSONDecodeError
ok

----------------------------------------------------------------------
Ran 15 tests in 2.383s

OK
```

Live load exit code: `not run`
