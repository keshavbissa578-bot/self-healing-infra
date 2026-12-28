import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from healer.api import create_app
from healer.config import AlertingConfig, AppConfig, ProbeConfig, ServiceConfig


class TestAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        cfg = AppConfig(
            mode="simulator",
            database_path=str(Path(self.tmpdir.name) / "api_test.db"),
            alerting=AlertingConfig(console=False),
            services=[
                ServiceConfig(
                    name="demo-api",
                    container_name="demo-api",
                    probe=ProbeConfig(type="http", url="http://demo-api:5001/health"),
                    retries=1,
                    start_period_seconds=0.0,
                    max_restart_attempts=3,
                )
            ],
        )
        cfg.monitor.report_output_dir = str(Path(self.tmpdir.name) / "reports")
        self.app = create_app(config=cfg, auto_start=False)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_dashboard_and_overview(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Self-Healing Infrastructure", r.text)

        ov = self.client.get("/api/overview")
        self.assertEqual(ov.status_code, 200)
        data = ov.json()
        self.assertEqual(data["mode"], "simulator")
        self.assertEqual(len(data["services"]), 1)

    def test_fault_injection_recovery_and_report_endpoints(self):
        r = self.client.post("/api/services/demo-api/fault/crash")
        self.assertEqual(r.status_code, 200)

        chk1 = self.client.post("/api/services/demo-api/check").json()
        self.assertEqual(chk1["state"], "RECOVERING")

        chk2 = self.client.post("/api/services/demo-api/check").json()
        self.assertEqual(chk2["state"], "HEALTHY")

        incs = self.client.get("/api/incidents").json()
        self.assertEqual(len(incs), 1)
        self.assertEqual(incs[0]["status"], "RESOLVED")

        self.assertEqual(self.client.get("/api/report").status_code, 200)
        self.assertEqual(self.client.get("/api/report/markdown").status_code, 200)
        self.assertEqual(self.client.get("/api/report/html").status_code, 200)

        gen = self.client.post("/api/report/generate")
        self.assertEqual(gen.status_code, 200)
        self.assertTrue(Path(gen.json()["files"]["html"]).exists())


if __name__ == "__main__":
    unittest.main()
