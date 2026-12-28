import json
import tempfile
import unittest
from pathlib import Path

from healer.alerting import AlertManager, format_webhook_payload
from healer.config import AlertingConfig
from healer.database import IncidentDatabase
from healer.models import AlertEvent, AlertSeverity, ProbeResult
from healer.reports import build_report_data, render_html_report, render_markdown_report, write_reports


class FakeClock:
    def __init__(self) -> None:
        self.t = 50.0

    def __call__(self) -> float:
        return self.t


class TestAlertingAndReports(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.db = IncidentDatabase(self.root / "ops.db")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_alert_deduplication_cooldown(self):
        clock = FakeClock()
        mgr = AlertManager(AlertingConfig(console=False, cooldown_seconds=30.0), self.db, time_fn=clock)
        ev = AlertEvent(
            service_name="api",
            severity=AlertSeverity.WARNING,
            event_type="resource_memory_warning",
            title="High memory",
            message="88% used",
        )
        self.assertIsNotNone(mgr.send(ev))
        self.assertIsNone(mgr.send(ev))  # suppressed
        clock.t += 31.0
        self.assertIsNotNone(mgr.send(ev))  # allowed after cooldown
        self.assertEqual(len(self.db.get_alerts()), 2)

    def test_webhook_formatters(self):
        ev = AlertEvent(
            service_name="api",
            severity=AlertSeverity.CRITICAL,
            event_type="circuit_open",
            title="Circuit Open",
            message="Paused restarts",
            details={"attempts": 3},
        )
        self.assertIn("text", format_webhook_payload(ev, "slack"))
        self.assertIn("embeds", format_webhook_payload(ev, "discord"))
        self.assertEqual(format_webhook_payload(ev, "generic")["service_name"], "api")

    def test_reports_generation_and_metrics(self):
        self.db.record_health_check("api", ProbeResult(True, "http", 10.0, 200, "OK"), "running")
        self.db.record_health_check("api", ProbeResult(False, "http", 20.0, 500, "ERR"), "running")
        inc_id = self.db.create_incident("api", "api", "oom_killed", "CRITICAL", "OOM", "Raise mem", exit_code=137, oom_killed=True)
        self.db.resolve_incident(inc_id)
        self.db.create_incident("worker", "worker", "config_error", "CRITICAL", "Missing env", "Fix .env", exit_code=1)

        data = build_report_data(self.db)
        self.assertEqual(data["summary"]["total_incidents"], 2)
        self.assertEqual(data["summary"]["resolved_incidents"], 1)
        self.assertEqual(data["summary"]["auto_recovery_rate_percent"], 50.0)
        self.assertEqual(data["summary"]["overall_uptime_percent"], 50.0)

        md = render_markdown_report(data)
        self.assertIn("MTTR", md)
        self.assertIn("oom_killed", md)

        html = render_html_report(data)
        self.assertIn("Self-Healing Infrastructure", html)

        paths = write_reports(self.db, self.root / "out")
        self.assertTrue(Path(paths["html"]).exists())
        self.assertTrue(Path(paths["markdown"]).exists())
        parsed = json.loads(Path(paths["json"]).read_text(encoding="utf-8"))
        self.assertEqual(parsed["summary"]["total_incidents"], 2)


if __name__ == "__main__":
    unittest.main()
