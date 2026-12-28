"""Built-in local webhook receiver so alerting works out-of-the-box in Docker Compose."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

app = FastAPI(title="Webhook Alert Sink", version="1.0.0")
RECEIVED: deque[dict[str, Any]] = deque(maxlen=100)


@app.post("/alerts")
async def receive_alert(request: Request):
    payload = await request.json()
    entry = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "payload": payload,
    }
    RECEIVED.appendleft(entry)
    print(f"[WEBHOOK RECEIVED] {payload.get('severity')} | {payload.get('service_name')} | {payload.get('title')}", flush=True)
    return {"ok": True, "stored": len(RECEIVED)}


@app.get("/api/alerts")
def list_alerts():
    return list(RECEIVED)


@app.get("/", response_class=HTMLResponse)
def view_alerts():
    rows = "".join(
        f"<tr><td>{a['received_at']}</td><td>{a['payload'].get('severity','')}</td>"
        f"<td>{a['payload'].get('service_name','')}</td><td>{a['payload'].get('title','')}</td>"
        f"<td>{a['payload'].get('message','')}</td></tr>"
        for a in RECEIVED
    ) or "<tr><td colspan='5'>No webhook alerts received yet.</td></tr>"
    return HTMLResponse(
        f"""<html><head><title>Webhook Sink</title>
        <style>body{{font-family:system-ui;background:#0f172a;color:#e2e8f0;padding:24px}}
        table{{width:100%;border-collapse:collapse;background:#1e293b}}
        th,td{{padding:10px;border-bottom:1px solid #334155;text-align:left;font-size:13px}}</style></head>
        <body><h1>Webhook Alert Sink ({len(RECEIVED)})</h1>
        <table><thead><tr><th>Time</th><th>Severity</th><th>Service</th><th>Title</th><th>Message</th></tr></thead>
        <tbody>{rows}</tbody></table></body></html>"""
    )
