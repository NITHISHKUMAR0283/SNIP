"""Build an evidence-backed AC24 Module 4 lab report."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile


DRILLS = {
    "postgres_down": "Postgres down during Module 2 load",
    "rabbitmq_down": "RabbitMQ down during Module 2 load",
    "writer_killed": "Kill click writer during Module 2 load",
    "mailpit_down": "Mailpit down during Module 2 load",
    "otp_email_blast": "Request OTP during an email blast under Module 2 load",
    "same_load_module4": "Repeat the same load with the Module 4 build",
}


def _failure_results(test_output: str) -> dict[str, str]:
    """Parse unittest's verbose summary for compatibility with existing tooling."""
    results = {}
    current_test = None
    for line in test_output.splitlines():
        if line.startswith("test_"):
            current_test = line.split(" ", 1)[0]
            if " ... " in line:
                result = line.rsplit(" ... ", 1)[1].strip()
                if result in {"ok", "FAIL", "ERROR", "unexpected success"} or result.startswith("skipped"):
                    results[current_test] = result
                    current_test = None
            continue
        if current_test is not None and line.strip() in {"ok", "FAIL", "ERROR", "unexpected success"}:
            results[current_test] = line.strip()
            current_test = None
    return results


def _manifest_template() -> dict:
    return {
        "drills": {
            drill_id: {
                "completed": False,
                "what_done": "",
                "expected": "",
                "observed": "",
                "evidence": [],
            }
            for drill_id in DRILLS
        }
    }


def _evidence_result(item: dict, base_dir: Path) -> tuple[str, list[Path]]:
    evidence = item.get("evidence", [])
    existing = []
    if isinstance(evidence, list):
        for entry in evidence:
            path = (base_dir / str(entry)).resolve()
            if path.is_file():
                existing.append(path)
    complete = bool(item.get("completed"))
    fields_present = all(str(item.get(key, "")).strip() for key in ("what_done", "expected", "observed"))
    if complete and (not fields_present or not existing):
        return "REJECTED (missing evidence or drill details)", existing
    if complete:
        return "PASS (evidence attached)", existing
    if fields_present or existing:
        return "INCOMPLETE (not marked completed)", existing
    return "NOT RUN", existing


def _same_load(module2: dict, module4: dict) -> bool:
    """Require matching load shape and write behavior before comparing p95."""
    required = ("rates", "duration_per_level_seconds", "click_writes_enabled")
    if any(module2.get(key) != module4.get(key) for key in required):
        return False
    for key in ("target", "client_ips"):
        if key in module2 and module2.get(key) != module4.get(key):
            return False
    return True


def _render_report(
    module2: dict | None,
    module4: dict | None,
    manifest: dict | None,
    manifest_dir: Path,
    load_note: str,
) -> str:
    lines = [
        "# AC24 Module 4 Lab Report",
        "",
        f"Run at: {datetime.now(timezone.utc).isoformat()}",
        "",
        "## Redirect p95 and click queue under the Module 2 load",
        "",
    ]
    if module2 is None or module4 is None:
        lines.extend([load_note or "Both Module 2 and Module 4 AC13 JSON reports are required.", ""])
    else:
        same_load = _same_load(module2, module4)
        lines.extend([
            f"Module 2 source: `{module2.get('_source', 'provided JSON')}`  ",
            f"Module 4 source: `{module4.get('_source', 'live run')}`  ",
            f"Module 2 run: `{module2.get('run_at_utc', 'unknown')}`  ",
            f"Module 4 run: `{module4.get('run_at_utc', 'unknown')}`  ",
            f"Same load settings: `{'yes' if same_load else 'NO — comparison is not equivalent'}`  ",
            "",
            "| Target RPS | Module 2 p95 ms | Module 4 p95 ms | Delta ms | M2 queue before / max / after | M4 queue before / max / after | M4 queue behavior |",
            "|---:|---:|---:|---:|---:|---:|---|",
        ])
        old_levels = {row["target_requests_per_second"]: row for row in module2.get("levels", [])}
        for new in module4.get("levels", []):
            rate = new["target_requests_per_second"]
            old = old_levels.get(rate)
            if old is None:
                lines.append(f"| {rate} | n/a | {new['latency_ms_p95']:.2f} | n/a | n/a | {new['click_queue_depth_before']} / {new['click_queue_depth_max']} / {new['click_queue_depth_after']} | no matching Module 2 rate |")
                continue
            samples = new.get("click_queue_depth_samples", [])
            rose = bool(samples) and max(samples) > samples[0]
            drained = bool(samples) and samples[-1] < max(samples)
            behavior = "rose and drained" if rose and drained else "rose; did not drain during sample" if rose else "no rise observed"
            lines.append(
                f"| {rate} | {old['latency_ms_p95']:.2f} | {new['latency_ms_p95']:.2f} | "
                f"{new['latency_ms_p95'] - old['latency_ms_p95']:+.2f} | "
                f"{old['click_queue_depth_before']} / {old['click_queue_depth_max']} / {old['click_queue_depth_after']} | "
                f"{new['click_queue_depth_before']} / {new['click_queue_depth_max']} / {new['click_queue_depth_after']} | {behavior} |"
            )
        lines.append("")

    lines.extend(["## Failure drills", "", "Each completed drill requires what was done, expected behavior, observed behavior, and an existing screenshot or log artifact. A claimed pass without those fields and evidence is rejected.", "", "| ID | Drill | Result | What was done | Expected | Observed | Evidence |", "|---|---|---|---|---|---|---|"])
    for drill_id, title in DRILLS.items():
        item = (manifest or {}).get("drills", {}).get(drill_id, {})
        result, evidence_paths = _evidence_result(item, manifest_dir)
        links = ", ".join(f"[{p.name}]({p.as_uri()})" for p in evidence_paths) or "—"
        def cell(value: object) -> str:
            return str(value or "—").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {drill_id} | {title} | {result} | {cell(item.get('what_done'))} | {cell(item.get('expected'))} | {cell(item.get('observed'))} | {links} |")
    lines.extend(["", "## Evidence policy", "", "Unit tests can support implementation checks, but they do not count as these live drills. Queue screenshots should show queue depth; email delivery screenshots should show the relevant Mailpit/email_log result. Keep the artifacts alongside the manifest or use paths relative to it.", ""])
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Capture AC24 comparative load results and evidence-backed failure drills.")
    parser.add_argument("--url", help="Defaults to the Module 2 target when a baseline is supplied")
    parser.add_argument("--rates", help="Comma-separated rates; defaults to the Module 2 rates")
    parser.add_argument("--duration", type=int, help="Defaults to the Module 2 duration")
    parser.add_argument("--client-ips", type=int, help="Defaults to the Module 2 setting, or 200")
    parser.add_argument("--record-clicks", action="store_true", default=None)
    parser.add_argument("--module2-report", help="AC13 JSON baseline from the Module 2 build")
    parser.add_argument("--drill-manifest", help="JSON with six operational drill records")
    parser.add_argument("--init-drill-manifest", help="Write a blank drill manifest to this path and exit")
    parser.add_argument("--skip-load", action="store_true", help="Do not run Module 4 load; requires --module4-report to render comparison")
    parser.add_argument("--module4-report", help="Existing AC13 JSON for Module 4; otherwise run a live load")
    parser.add_argument("--output", default="AC24-module-4-lab-report.md")
    args = parser.parse_args()

    backend_dir = Path(__file__).resolve().parent
    if args.init_drill_manifest:
        target = Path(args.init_drill_manifest).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(_manifest_template(), indent=2), encoding="utf-8")
        print(f"Blank AC24 drill manifest created: {target}")
        return 0

    module2 = None
    if args.module2_report:
        path = Path(args.module2_report).resolve()
        module2 = json.loads(path.read_text(encoding="utf-8"))
        module2["_source"] = str(path)
    rates = args.rates
    if rates is None:
        rates = ",".join(str(rate) for rate in module2["rates"]) if module2 else "10,25,50,100"
    duration = args.duration if args.duration is not None else (module2.get("duration_per_level_seconds", 10) if module2 else 10)
    client_ips = args.client_ips
    if client_ips is None:
        client_ips = module2.get("client_ips", 200) if module2 else 200
    record_clicks = args.record_clicks
    if record_clicks is None:
        record_clicks = module2.get("click_writes_enabled", False) if module2 else False
    url = args.url or (module2.get("target") if module2 else None) or "http://127.0.0.1:8000/r/test-alias"
    module4 = None
    load_note = ""
    if args.module4_report:
        path = Path(args.module4_report).resolve()
        module4 = json.loads(path.read_text(encoding="utf-8"))
        module4["_source"] = str(path)
    elif not args.skip_load:
        with tempfile.TemporaryDirectory() as temp_dir:
            json_path = Path(temp_dir) / "module4-load.json"
            command = [sys.executable, str(backend_dir / "ac13_load_test.py"), "--url", url, "--rates", rates, "--duration", str(duration), "--client-ips", str(client_ips), "--output", str(json_path)]
            if record_clicks:
                command.append("--record-clicks")
            result = subprocess.run(command, cwd=backend_dir, capture_output=True, text=True, check=False)
            if result.returncode == 0 and json_path.exists():
                module4 = json.loads(json_path.read_text(encoding="utf-8"))
                module4["_source"] = "live Module 4 run"
            else:
                load_note = "Module 4 live load failed; no measurement is claimed.\n\n```text\n" + (result.stdout + result.stderr).strip()[-2000:] + "\n```"

    manifest, manifest_dir = None, backend_dir
    if args.drill_manifest:
        path = Path(args.drill_manifest).resolve()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest_dir = path.parent
    report = _render_report(module2, module4, manifest, manifest_dir, load_note)
    output_path = Path(args.output)
    if not output_path.is_absolute():
        output_path = backend_dir / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(report, encoding="utf-8")
    print(f"AC24 lab report saved to: {output_path.resolve()}")
    equivalent = module2 is not None and module4 is not None and _same_load(module2, module4)
    drills_complete = manifest is not None and all(
        _evidence_result(manifest.get("drills", {}).get(drill_id, {}), manifest_dir)[0]
        == "PASS (evidence attached)"
        for drill_id in DRILLS
    )
    return 0 if equivalent and drills_complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
