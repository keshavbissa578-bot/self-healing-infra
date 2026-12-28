import tempfile
import unittest
from pathlib import Path

from healer.alerting import AlertManager
from healer.backends.simulator_backend import SimulatorBackend
from healer.config import (
    AlertingConfig,
    AppConfig,
    MonitorConfig,
    ProbeConfig,
    RecoveryConfig,
    ServiceConfig,
)
from healer.database import IncidentDatabase
from healer.engine import SelfHealingEngine
from healer.models import ServiceState


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestSelfHealingEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        self.clock = FakeClock()
        self.cfg = AppConfig(
            mode="simulator",
            database_path=str(self.db_path),
            monitor=MonitorConfig(default_start_period_seconds=2.0, memory_warn_percent=80.0, cpu_warn_percent=90.0),
            alerting=AlertingConfig(console=False, webhook_url="", cooldown_seconds=10.0),
            recovery=RecoveryConfig(
                max_restart_attempts=3,
                base_backoff_seconds=2.0,
                max_backoff_seconds=10.0,
                backoff_multiplier=2.0,
                flapping_max_failures=3,
                flapping_window_seconds=60.0,
                circuit_breaker_reset_seconds=30.0,
            ),
            services=[
                ServiceConfig(
                    name="demo-api",
                    container_name="demo-api",
                    probe=ProbeConfig(type="http", url="http://demo-api:5001/health"),
                    retries=2,
                    start_period_seconds=2.0,
                    max_restart_attempts=3,
                )
            ],
        )
        self.db = IncidentDatabase(self.db_path)
        self.backend = SimulatorBackend(["demo-api"])
        self.alerter = AlertManager(self.cfg.alerting, self.db, time_fn=self.clock)
        self.engine = SelfHealingEngine(self.cfg, self.backend, self.db, self.alerter, time_fn=self.clock)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_crash_triggers_auto_restart_and_resolves(self):
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.state, ServiceState.HEALTHY)

        self.backend.inject_fault("demo-api", "oom")
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.state, ServiceState.RECOVERING)
        self.assertEqual(snap.total_restarts_by_healer, 1)

        # Next check verifies healthy recovery
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.state, ServiceState.HEALTHY)
        incidents = self.db.get_incidents()
        self.assertEqual(len(incidents), 1)
        self.assertEqual(incidents[0]["status"], "RESOLVED")
        self.assertEqual(incidents[0]["failure_type"], "oom_killed")
        self.assertEqual(incidents[0]["exit_code"], 137)

    def test_retries_threshold_avoids_single_blip_restart(self):
        self.backend.inject_fault("demo-api", "unhealthy")
        snap1 = self.engine.check_service("demo-api")
        self.assertEqual(snap1.state, ServiceState.DEGRADED)
        self.assertEqual(snap1.total_restarts_by_healer, 0)

        snap2 = self.engine.check_service("demo-api")
        self.assertEqual(snap2.state, ServiceState.RECOVERING)
        self.assertEqual(snap2.total_restarts_by_healer, 1)

    def test_persistent_crash_opens_circuit_breaker_and_detects_flapping(self):
        self.backend.inject_fault("demo-api", "persistent_crash")

        # Attempt 1 (backoff 2s)
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.recovery_attempts, 1)
        self.assertEqual(snap.state, ServiceState.RECOVERING)

        # Still inside backoff -> no restart issued
        self.clock.advance(1.0)
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.recovery_attempts, 1)

        # Attempt 2 (backoff 4s)
        self.clock.advance(2.0)
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.recovery_attempts, 2)

        # Attempt 3 (backoff 8s) -> flapping reached (3 failures in window)
        self.clock.advance(5.0)
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.recovery_attempts, 3)
        self.assertTrue(snap.is_flapping)

        # Next check after backoff -> circuit breaker opens!
        self.clock.advance(9.0)
        snap = self.engine.check_service("demo-api")
        self.assertEqual(snap.state, ServiceState.CIRCUIT_OPEN)

        # Incident escalated and flapping + circuit_open alerts logged
        inc = self.db.get_incidents()[0]
        self.assertEqual(inc["status"], "ESCALATED")
        alert_types = {a["event_type"] for a in self.db.get_alerts()}
        self.assertIn("flapping", alert_types)
        self.assertIn("circuit_open", alert_types)

        # Manual reset closes circuit breaker
        self.assertTrue(self.engine.reset_circuit_breaker("demo-api"))
        self.assertEqual(self.engine.runtimes["demo-api"].state, ServiceState.HEALTHY)

    def test_memory_spike_emits_warning_alert(self):
        self.backend.inject_fault("demo-api", "memory_spike")
        self.engine.check_service("demo-api")
        alert_types = [a["event_type"] for a in self.db.get_alerts()]
        self.assertIn("resource_memory_warning", alert_types)


if __name__ == "__main__":
    unittest.main()
