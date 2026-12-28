"""Simulated background job processor microservice with health endpoint and fault triggers."""

from __future__ import annotations

import os
import threading
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(title="Demo Worker", version="1.0.0")

STATE = {
    "healthy": True,
    "jobs_processed": 0,
    "running": True,
}


def _job_loop() -> None:
    while STATE["running"]:
        if STATE["healthy"]:
            STATE["jobs_processed"] += 1
        time.sleep(2.0)


threading.Thread(target=_job_loop, daemon=True).start()


@app.get("/health")
def health():
    if not STATE["healthy"]:
        print("[ERROR] Worker heartbeat stalled; /health returning 500", flush=True)
        return JSONResponse({"status": "unhealthy", "reason": "worker_stalled"}, status_code=500)
    return {"status": "healthy", "jobs_processed": STATE["jobs_processed"]}


@app.post("/unhealthy")
def make_unhealthy():
    STATE["healthy"] = False
    return {"ok": True, "message": "demo-worker marked unhealthy."}


@app.post("/recover")
def recover():
    STATE["healthy"] = True
    return {"ok": True, "message": "demo-worker recovered."}


@app.post("/crash")
def crash(exit_code: int = 1):
    print(f"[FATAL] Worker crashed with exit code {exit_code}", flush=True)

    def _die():
        time.sleep(0.2)
        os._exit(exit_code)

    threading.Thread(target=_die, daemon=True).start()
    return {"ok": True, "message": f"Worker crashing with exit code {exit_code}."}
