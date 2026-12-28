"""Intentionally breakable FastAPI demo service for testing self-healing recovery."""

from __future__ import annotations

import os
import threading
import time

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(title="Demo API", version="1.0.0")

STATE = {
    "healthy": True,
    "ready": True,
    "hang_seconds": 0.0,
    "started_at": time.time(),
    "requests": 0,
}


@app.get("/")
def root():
    STATE["requests"] += 1
    return {
        "service": "demo-api",
        "status": "running",
        "uptime_seconds": round(time.time() - STATE["started_at"], 1),
        "requests": STATE["requests"],
    }


@app.get("/health")
def health():
    STATE["requests"] += 1
    if STATE["hang_seconds"] > 0:
        time.sleep(STATE["hang_seconds"])
    if not STATE["healthy"]:
        print("[ERROR] /health returning 500: simulated internal dependency failure", flush=True)
        return JSONResponse({"status": "unhealthy", "reason": "simulated_failure"}, status_code=500)
    return {"status": "healthy", "uptime_seconds": round(time.time() - STATE["started_at"], 1)}


@app.get("/ready")
def ready():
    if not STATE["ready"]:
        return JSONResponse({"status": "not_ready"}, status_code=503)
    return {"status": "ready"}


@app.post("/unhealthy")
def make_unhealthy():
    STATE["healthy"] = False
    print("[WARN] Demo API switched to UNHEALTHY (HTTP 500)", flush=True)
    return {"ok": True, "message": "demo-api /health will now return HTTP 500."}


@app.post("/hang")
def make_hang(seconds: float = 10.0):
    STATE["hang_seconds"] = max(0.0, min(seconds, 60.0))
    print(f"[WARN] Demo API /health will hang for {STATE['hang_seconds']}s", flush=True)
    return {"ok": True, "message": f"demo-api /health will sleep {STATE['hang_seconds']}s per request."}


@app.post("/recover")
def recover():
    STATE["healthy"] = True
    STATE["ready"] = True
    STATE["hang_seconds"] = 0.0
    print("[INFO] Demo API recovered manually", flush=True)
    return {"ok": True, "message": "demo-api restored to healthy state."}


@app.post("/crash")
def crash(exit_code: int = 1):
    print(f"[FATAL] Simulated unhandled crash! Exiting PID 1 with code {exit_code}", flush=True)

    def _die():
        time.sleep(0.2)
        os._exit(exit_code)

    threading.Thread(target=_die, daemon=True).start()
    return {"ok": True, "message": f"Crashing container with exit code {exit_code} in 0.2s."}
