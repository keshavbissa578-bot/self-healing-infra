"""Recovery report generator: MTTR, MTBF, uptime, auto-recovery rate in JSON/MD/HTML."""

from __future__ import annotations

import html
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from healer.database import IncidentDatabase, _parse_iso
from healer.models import utc_now_iso


def build_report_data(db: IncidentDatabase) -> dict[str, Any]:
    """Compute reliability metrics and incident summaries from SQLite history."""
    incidents = db.get_all_incidents()
    health_stats = db.get_all_health_stats()
    recovery_actions = db.get_recovery_actions(limit=100)
    alerts = db.get_alerts(limit=50)

    total_incidents = len(incidents)
    resolved = [i for i in incidents if i["status"] == "RESOLVED"]
    escalated = [i for i in incidents if i["status"] == "ESCALATED"]
    active = [i for i in incidents if i["status"] in {"OPEN", "RECOVERING"}]

    downtimes = [float(i["downtime_seconds"]) for i in resolved if i["downtime_seconds"] is not None]
    mttr = round(sum(downtimes) / len(downtimes), 2) if downtimes else 0.0
    total_downtime = round(sum(downtimes), 2)

    # MTBF across incidents ordered by detection time
    detected_times = sorted(dt for dt in (_parse_iso(i["detected_at"]) for i in incidents) if dt is not None)
    gaps = [
        (detected_times[idx] - detected_times[idx - 1]).total_seconds()
        for idx in range(1, len(detected_times))
    ]
    mtbf = round(sum(gaps) / len(gaps), 2) if gaps else 0.0

    auto_recovery_rate = round((len(resolved) / total_incidents) * 100.0, 2) if total_incidents else 100.0

    by_failure_type = dict(Counter(i["failure_type"] for i in incidents).most_common())
    by_service = dict(Counter(i["service_name"] for i in incidents).most_common())
    flapping_count = sum(1 for i in incidents if i["is_flapping"])

    total_checks = sum(s["total_checks"] for s in health_stats.values())
    ok_checks = sum(s["ok_checks"] for s in health_stats.values())
    overall_uptime = round((ok_checks / total_checks) * 100.0, 2) if total_checks else 100.0

    return {
        "generated_at": utc_now_iso(),
        "summary": {
            "overall_uptime_percent": overall_uptime,
            "total_health_checks": total_checks,
            "total_incidents": total_incidents,
            "resolved_incidents": len(resolved),
            "escalated_incidents": len(escalated),
            "active_incidents": len(active),
            "flapping_incidents": flapping_count,
            "auto_recovery_rate_percent": auto_recovery_rate,
            "mttr_seconds": mttr,
            "mtbf_seconds": mtbf,
            "total_downtime_seconds": total_downtime,
            "total_recovery_actions": len(recovery_actions),
            "total_alerts_logged": len(alerts),
        },
        "services": health_stats,
        "failure_breakdown": by_failure_type,
        "service_incident_counts": by_service,
        "recent_incidents": list(reversed(incidents[-25:])),
    }


def render_markdown_report(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Self-Healing Infrastructure — Recovery Report",
        "",
        f"**Generated at:** `{report['generated_at']}`",
        "",
        "## Executive Reliability Summary",
        "",
        "| Metric | Value |",
        "| :--- | :--- |",
        f"| Overall Uptime | **{s['overall_uptime_percent']}%** ({s['total_health_checks']} checks) |",
        f"| Total Incidents | {s['total_incidents']} |",
        f"| Auto-Recovered (Resolved) | {s['resolved_incidents']} |",
        f"| Escalated (Circuit Breaker Open) | {s['escalated_incidents']} |",
        f"| Active Incidents | {s['active_incidents']} |",
        f"| Auto-Recovery Success Rate | **{s['auto_recovery_rate_percent']}%** |",
        f"| MTTR (Mean Time To Recovery) | **{s['mttr_seconds']}s** |",
        f"| MTBF (Mean Time Between Failures) | **{s['mtbf_seconds']}s** |",
        f"| Total Recorded Downtime | {s['total_downtime_seconds']}s |",
        f"| Flapping Incidents | {s['flapping_incidents']} |",
        "",
        "## Per-Service Health",
        "",
        "| Service | Checks | Passed | Uptime % | Avg Latency (ms) |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]
    if report["services"]:
        for name, stats in report["services"].items():
            lines.append(
                f"| `{name}` | {stats['total_checks']} | {stats['ok_checks']} | "
                f"{stats['uptime_percent']}% | {stats['avg_latency_ms']} |"
            )
    else:
        lines.append("| *(no health checks recorded yet)* | 0 | 0 | 100% | 0 |")

    lines.extend(["", "## Failure Type Breakdown", ""])
    if report["failure_breakdown"]:
        for ftype, count in report["failure_breakdown"].items():
            lines.append(f"- **`{ftype}`**: {count}")
    else:
        lines.append("- No failures recorded.")

    lines.extend([
        "",
        "## Recent Incidents",
        "",
        "| ID | Service | Type | Exit | Status | Attempts | Downtime (s) | Detected At |",
        "| ---: | :--- | :--- | :---: | :--- | ---: | ---: | :--- |",
    ])
    if report["recent_incidents"]:
        for inc in report["recent_incidents"]:
            dt = f"{inc['downtime_seconds']:.2f}" if inc["downtime_seconds"] is not None else "-"
            ex = str(inc["exit_code"]) if inc["exit_code"] is not None else "-"
            lines.append(
                f"| {inc['id']} | `{inc['service_name']}` | `{inc['failure_type']}` | "
                f"{ex} | {inc['status']} | {inc['attempt_count']} | {dt} | `{inc['detected_at']}` |"
            )
    else:
        lines.append("| - | *(none)* | - | - | - | - | - | - |")

    lines.append("")
    return "\n".join(lines)


def render_html_report(report: dict[str, Any]) -> str:
    s = report["summary"]
    esc = html.escape

    service_rows = ""
    for name, stats in report["services"].items():
        service_rows += (
            f"<tr><td><code>{esc(name)}</code></td><td>{stats['total_checks']}</td>"
            f"<td>{stats['uptime_percent']}%</td><td>{stats['avg_latency_ms']} ms</td></tr>"
        )
    if not service_rows:
        service_rows = "<tr><td colspan='4'>No health checks recorded yet.</td></tr>"

    incident_rows = ""
    for inc in report["recent_incidents"]:
        badge_cls = "ok" if inc["status"] == "RESOLVED" else ("crit" if inc["status"] == "ESCALATED" else "warn")
        dt = f"{inc['downtime_seconds']:.2f}s" if inc["downtime_seconds"] is not None else "—"
        ex = str(inc["exit_code"]) if inc["exit_code"] is not None else "—"
        incident_rows += (
            f"<tr><td>#{inc['id']}</td><td><code>{esc(inc['service_name'])}</code></td>"
            f"<td>{esc(inc['failure_type'])}</td><td>{esc(ex)}</td>"
            f"<td><span class='badge {badge_cls}'>{esc(inc['status'])}</span></td>"
            f"<td>{inc['attempt_count']}</td><td>{dt}</td>"
            f"<td>{esc(inc['summary'])}</td></tr>"
        )
    if not incident_rows:
        incident_rows = "<tr><td colspan='8'>No incidents recorded yet.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Self-Healing Recovery Report</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; background:#0f172a; color:#e2e8f0; margin:0; padding:32px; }}
  .wrap {{ max-width: 1100px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 26px; }}
  .meta {{ color: #94a3b8; font-size: 13px; margin-bottom: 24px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin-bottom: 24px; }}
  .card {{ background:#1e293b; border:1px solid #334155; border-radius:10px; padding:16px; }}
  .label {{ color:#94a3b8; font-size:12px; text-transform:uppercase; letter-spacing:.05em; }}
  .val {{ font-size:24px; font-weight:700; margin-top:6px; color:#f8fafc; }}
  table {{ width:100%; border-collapse:collapse; background:#1e293b; border-radius:10px; overflow:hidden; margin-bottom:24px; }}
  th, td {{ text-align:left; padding:10px 12px; border-bottom:1px solid #334155; font-size:13px; }}
  th {{ background:#0b1220; color:#94a3b8; font-weight:600; }}
  code {{ background:#0f172a; padding:2px 6px; border-radius:4px; color:#7dd3fc; }}
  .badge {{ padding:3px 8px; border-radius:999px; font-size:11px; font-weight:600; }}
  .badge.ok {{ background:#064e3b; color:#6ee7b7; }}
  .badge.warn {{ background:#78350f; color:#fcd34d; }}
  .badge.crit {{ background:#7f1d1d; color:#fca5a5; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>Self-Healing Infrastructure — Recovery Report</h1>
  <div class="meta">Generated at {esc(report['generated_at'])}</div>
  <div class="grid">
    <div class="card"><div class="label">Overall Uptime</div><div class="val">{s['overall_uptime_percent']}%</div></div>
    <div class="card"><div class="label">Auto-Recovery Rate</div><div class="val">{s['auto_recovery_rate_percent']}%</div></div>
    <div class="card"><div class="label">MTTR</div><div class="val">{s['mttr_seconds']}s</div></div>
    <div class="card"><div class="label">MTBF</div><div class="val">{s['mtbf_seconds']}s</div></div>
    <div class="card"><div class="label">Incidents</div><div class="val">{s['total_incidents']}</div></div>
    <div class="card"><div class="label">Escalated</div><div class="val">{s['escalated_incidents']}</div></div>
  </div>
  <h2>Per-Service Health</h2>
  <table>
    <thead><tr><th>Service</th><th>Checks</th><th>Uptime</th><th>Avg Latency</th></tr></thead>
    <tbody>{service_rows}</tbody>
  </table>
  <h2>Recent Incidents</h2>
  <table>
    <thead><tr><th>ID</th><th>Service</th><th>Failure Type</th><th>Exit</th><th>Status</th><th>Attempts</th><th>Downtime</th><th>Summary</th></tr></thead>
    <tbody>{incident_rows}</tbody>
  </table>
</div>
</body>
</html>"""


def write_reports(db: IncidentDatabase, output_dir: str | Path = "reports") -> dict[str, str]:
    """Generate JSON, Markdown, and HTML recovery reports and return their file paths."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    report = build_report_data(db)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    json_path = out / f"recovery_report_{stamp}.json"
    md_path = out / f"recovery_report_{stamp}.md"
    html_path = out / f"recovery_report_{stamp}.html"

    latest_json = out / "latest_report.json"
    latest_md = out / "latest_report.md"
    latest_html = out / "latest_report.html"

    json_text = json.dumps(report, indent=2)
    md_text = render_markdown_report(report)
    html_text = render_html_report(report)

    for path, content in [
        (json_path, json_text), (latest_json, json_text),
        (md_path, md_text), (latest_md, md_text),
        (html_path, html_text), (latest_html, html_text),
    ]:
        path.write_text(content, encoding="utf-8")

    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "html": str(html_path),
        "latest_html": str(latest_html),
        "latest_markdown": str(latest_md),
        "latest_json": str(latest_json),
    }
