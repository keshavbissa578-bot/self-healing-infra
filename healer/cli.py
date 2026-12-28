"""CLI entrypoint for running the monitor, dashboard, reports, and incident inspection."""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time

import uvicorn

from healer.api import build_backend, create_app
from healer.config import load_config
from healer.database import IncidentDatabase
from healer.reports import build_report_data, render_markdown_report, write_reports


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def cmd_serve(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    app = create_app(config=cfg, auto_start=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


def cmd_report(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    db = IncidentDatabase(cfg.database_path)
    if args.save:
        files = write_reports(db, output_dir=cfg.monitor.report_output_dir)
        print("Generated recovery reports:")
        for kind, path in files.items():
            if not kind.startswith("latest_"):
                print(f"  - {kind}: {path}")
        return
    data = build_report_data(db)
    if args.format == "json":
        print(json.dumps(data, indent=2))
    else:
        print(render_markdown_report(data))


def cmd_incidents(args: argparse.Namespace) -> None:
    cfg = load_config(args.config)
    db = IncidentDatabase(cfg.database_path)
    incidents = db.get_incidents(limit=args.limit, service_name=args.service)
    if not incidents:
        print("No incidents recorded.")
        return
    for inc in incidents:
        dt = f"{inc['downtime_seconds']:.2f}s" if inc["downtime_seconds"] is not None else "active"
        print(
            f"#{inc['id']:<3} | {inc['service_name']:<12} | {inc['failure_type']:<16} | "
            f"exit={str(inc['exit_code']):<4} | {inc['status']:<10} | tries={inc['attempt_count']} | downtime={dt}"
        )


def cmd_demo(args: argparse.Namespace) -> None:
    """Run a quick headless simulator walkthrough and print a recovery report."""
    from healer.alerting import AlertManager
    from healer.backends.simulator_backend import SimulatorBackend
    from healer.engine import SelfHealingEngine

    cfg = load_config(args.config)
    cfg.mode = "simulator"
    cfg.recovery.base_backoff_seconds = 0.2
    cfg.recovery.max_backoff_seconds = 1.0
    cfg.monitor.default_start_period_seconds = 0.0
    for s in cfg.services:
        s.retries = 1
        s.start_period_seconds = 0.0

    db = IncidentDatabase(cfg.database_path)
    backend = SimulatorBackend([s.container_name for s in cfg.services])
    alerter = AlertManager(cfg.alerting, db)
    engine = SelfHealingEngine(cfg, backend, db, alerter)

    print("=== 1. Initial healthy checks ===")
    for snap in engine.check_all_now():
        print(f"  {snap['name']}: {snap['state']} ({snap['last_message']})")

    target = cfg.services[0].name
    print(f"\n=== 2. Injecting OOMKilled (exit 137) crash into '{target}' ===")
    backend.inject_fault(target, "oom")
    snap = engine.check_service(target)
    print(f"  Detected & acted -> state={snap.state.value}, action={snap.last_recovery_action}")
    snap = engine.check_service(target)
    print(f"  Verification -> state={snap.state.value}, message={snap.last_message}")

    print(f"\n=== 3. Injecting persistent crash into '{target}' (circuit breaker test) ===")
    backend.inject_fault(target, "persistent_crash")
    for _ in range(cfg.services[0].max_restart_attempts + 2):
        time.sleep(0.35)
        snap = engine.check_service(target)
        print(f"  Step -> state={snap.state.value}, attempts={snap.recovery_attempts}/{snap.max_restart_attempts}")

    print("\n=== 4. Generating recovery reports ===")
    files = write_reports(db, output_dir=cfg.monitor.report_output_dir)
    for k in ("markdown", "html", "json"):
        print(f"  Saved {k}: {files[k]}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Self-Healing Application Infrastructure CLI")
    parser.add_argument("--config", default="config/config.simulator.yaml", help="Path to YAML config file")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run the monitoring engine + web dashboard")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.set_defaults(func=cmd_serve)

    p_report = sub.add_parser("report", help="Print or save recovery reports")
    p_report.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_report.add_argument("--save", action="store_true", help="Write JSON, MD, and HTML report files")
    p_report.set_defaults(func=cmd_report)

    p_inc = sub.add_parser("incidents", help="List recorded incidents")
    p_inc.add_argument("--limit", type=int, default=25)
    p_inc.add_argument("--service", default=None)
    p_inc.set_defaults(func=cmd_incidents)

    p_demo = sub.add_parser("demo", help="Run a headless self-healing simulation and generate reports")
    p_demo.set_defaults(func=cmd_demo)

    args = parser.parse_args()
    _setup_logging(args.verbose)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())
