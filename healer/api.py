"""FastAPI web server providing the live self-healing dashboard and REST API."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse

from healer.alerting import AlertManager
from healer.backends.base import ContainerBackend
from healer.backends.docker_backend import DockerBackend
from healer.backends.simulator_backend import SimulatorBackend
from healer.config import AppConfig, load_config
from healer.database import IncidentDatabase
from healer.engine import SelfHealingEngine
from healer.reports import build_report_data, render_html_report, render_markdown_report, write_reports

logger = logging.getLogger("healer.api")

_TEMPLATE_PATH = Path(__file__).parent / "templates" / "dashboard.html"


def build_backend(config: AppConfig) -> ContainerBackend:
    if config.mode == "simulator":
        return SimulatorBackend([svc.container_name for svc in config.services])
    return DockerBackend()


def create_app(
    config: Optional[AppConfig] = None,
    config_path: Optional[str] = None,
    auto_start: bool = True,
) -> FastAPI:
    """Factory that builds a configured FastAPI app with engine, DB, and dashboard."""
    if config is None:
        cfg_file = config_path or "config/config.simulator.yaml"
        config = load_config(cfg_file)

    db = IncidentDatabase(config.database_path)
    backend = build_backend(config)
    alerter = AlertManager(config.alerting, db)
    engine = SelfHealingEngine(config, backend, db, alerter)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if auto_start:
            engine.start()
        try:
            yield
        finally:
            if auto_start:
                engine.stop()

    app = FastAPI(
        title="Self-Healing Application Infrastructure",
        version="1.0.0",
        lifespan=lifespan,
    )

    # Expose state for tests and CLI integration
    app.state.config = config
    app.state.db = db
    app.state.backend = backend
    app.state.alerter = alerter
    app.state.engine = engine

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        if not _TEMPLATE_PATH.exists():
            return HTMLResponse("<h1>Dashboard template missing</h1>", status_code=500)
        return HTMLResponse(_TEMPLATE_PATH.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def healer_self_health() -> dict:
        return {
            "status": "ok",
            "mode": config.mode,
            "engine_running": engine.is_running(),
            "services_monitored": len(config.services),
            "started_at": engine.started_at,
        }

    @app.get("/api/overview")
    def api_overview() -> dict:
        snapshots = [s.to_dict() for s in engine.get_snapshots()]
        report = build_report_data(db)
        return {
            "mode": config.mode,
            "engine_running": engine.is_running(),
            "started_at": engine.started_at,
            "services": snapshots,
            "summary": report["summary"],
            "failure_breakdown": report["failure_breakdown"],
            "simulator_enabled": isinstance(backend, SimulatorBackend),
        }

    @app.get("/api/services")
    def api_services() -> list[dict]:
        return [s.to_dict() for s in engine.get_snapshots()]

    @app.get("/api/services/{service_name}/history")
    def api_service_history(service_name: str, limit: int = Query(30, ge=1, le=200)) -> dict:
        if service_name not in engine.runtimes:
            raise HTTPException(status_code=404, detail=f"Service '{service_name}' not found.")
        return {
            "service_name": service_name,
            "checks": db.get_recent_checks(service_name, limit=limit),
        }

    @app.post("/api/services/{service_name}/check")
    def api_trigger_service_check(service_name: str) -> dict:
        if service_name not in engine.runtimes:
            raise HTTPException(status_code=404, detail=f"Service '{service_name}' not found.")
        return engine.check_service(service_name).to_dict()

    @app.post("/api/check-all")
    def api_check_all() -> dict:
        return {"services": engine.check_all_now()}

    @app.post("/api/services/{service_name}/reset")
    def api_reset_circuit_breaker(service_name: str) -> dict:
        if not engine.reset_circuit_breaker(service_name):
            raise HTTPException(status_code=404, detail=f"Service '{service_name}' not found.")
        return {"ok": True, "message": f"Circuit breaker reset for '{service_name}'."}

    @app.post("/api/services/{service_name}/fault/{fault_type}")
    def api_inject_fault(service_name: str, fault_type: str) -> dict:
        if not isinstance(backend, SimulatorBackend):
            raise HTTPException(
                status_code=400,
                detail="Fault injection via dashboard API is only enabled in simulator mode. Use demo-api endpoints in Docker mode.",
            )
        rt = engine.runtimes.get(service_name)
        if not rt:
            raise HTTPException(status_code=404, detail=f"Service '{service_name}' not found.")
        ok, message = backend.inject_fault(rt.config.container_name, fault_type)
        if not ok:
            raise HTTPException(status_code=400, detail=message)
        return {"ok": True, "service_name": service_name, "fault": fault_type, "message": message}

    @app.get("/api/incidents")
    def api_incidents(limit: int = Query(50, ge=1, le=200), service: Optional[str] = None) -> list[dict]:
        return db.get_incidents(limit=limit, service_name=service)

    @app.get("/api/alerts")
    def api_alerts(limit: int = Query(50, ge=1, le=200)) -> list[dict]:
        return db.get_alerts(limit=limit)

    @app.get("/api/recovery-actions")
    def api_recovery_actions(limit: int = Query(50, ge=1, le=200)) -> list[dict]:
        return db.get_recovery_actions(limit=limit)

    @app.get("/api/report")
    def api_report_json() -> dict:
        return build_report_data(db)

    @app.get("/api/report/markdown", response_class=PlainTextResponse)
    def api_report_markdown() -> PlainTextResponse:
        return PlainTextResponse(render_markdown_report(build_report_data(db)))

    @app.get("/api/report/html", response_class=HTMLResponse)
    def api_report_html() -> HTMLResponse:
        return HTMLResponse(render_html_report(build_report_data(db)))

    @app.post("/api/report/generate")
    def api_generate_report_files() -> dict:
        paths = write_reports(db, output_dir=config.monitor.report_output_dir)
        return {"ok": True, "files": paths}

    return app
