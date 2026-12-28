import unittest

from healer.diagnostics import diagnose_failure, explain_exit_code
from healer.models import ContainerStatusInfo, ProbeResult


class TestDiagnostics(unittest.TestCase):
    def test_oom_killed_flag(self):
        ftype, summary, hint = explain_exit_code(137, oom_killed=True)
        self.assertEqual(ftype, "oom_killed")
        self.assertIn("OOM-killed", summary)
        self.assertIn("memory", hint.lower())

    def test_segfault_exit_code(self):
        ftype, summary, _ = explain_exit_code(139, oom_killed=False)
        self.assertEqual(ftype, "segfault")
        self.assertIn("139", summary)

    def test_missing_container(self):
        info = ContainerStatusInfo(name="web", exists=False, status="missing", running=False)
        diag = diagnose_failure(info)
        self.assertEqual(diag.failure_type, "container_missing")

    def test_log_signature_upgrades_generic_crash(self):
        info = ContainerStatusInfo(name="api", exists=True, status="exited", running=False, exit_code=1)
        logs = "ConfigError: Missing required env var DATABASE_URL"
        diag = diagnose_failure(info, log_snippet=logs)
        self.assertEqual(diag.failure_type, "config_error")
        self.assertEqual(diag.matched_signature, "config_error")

    def test_latest_log_line_wins_over_older_oom_entry(self):
        info = ContainerStatusInfo(name="api", exists=True, status="exited", running=False, exit_code=1, oom_killed=False)
        logs = (
            "[FATAL] Out of memory: Killed process 1\n"
            "[INFO] Container restarted by healer\n"
            "[ERROR] ConfigError: Missing required env var DATABASE_URL\n"
            "[FATAL] Process exited with status code 1\n"
        )
        diag = diagnose_failure(info, log_snippet=logs)
        self.assertEqual(diag.failure_type, "config_error")

    def test_http_500_while_running(self):
        info = ContainerStatusInfo(name="api", exists=True, status="running", running=True)
        probe = ProbeResult(ok=False, probe_type="http", latency_ms=12.0, status_code=500, message="HTTP 500")
        diag = diagnose_failure(info, probe_result=probe, log_snippet="")
        self.assertEqual(diag.failure_type, "http_5xx")


if __name__ == "__main__":
    unittest.main()
