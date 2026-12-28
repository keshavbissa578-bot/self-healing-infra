# Self-Healing Application Infrastructure

An end-to-end self-healing infrastructure system built with **Python, Docker, Linux health checks, FastAPI, and SQLite** that continuously monitors applications, detects crashes and hangs, diagnoses root causes, performs automatic recovery with backoff and circuit breakers, sends deduplicated alerts, tracks incident history, and generates recovery reports.

---

## Architecture

```mermaid
flowchart LR
    A["Monitored Services<br/>(demo-api, demo-worker, redis)"] --> B["Health Probes<br/>(HTTP / TCP / Exec)"]
    A --> C["Container Inspector<br/>(Docker SDK / Exit Codes / Stats / Logs)"]
    B --> D["Self-Healing Engine<br/>(Retries, Flapping, Backoff, Circuit Breaker)"]
    C --> D
    D --> E["Diagnostics Classifier<br/>(OOM 137, Segfault 139, Log Signatures)"]
    D --> F["Auto Recovery<br/>(Restart / Start Container)"]
    D --> G["Alert Manager<br/>(Console, Webhook, SMTP + Cooldown)"]
    D --> H["SQLite Incident History<br/>(Incidents, Checks, Actions, Alerts)"]
    H --> I["Recovery Reports<br/>(MTTR, MTBF, Uptime %, MD / HTML / JSON)"]
    H --> J["Live Dashboard & REST API<br/>(http://localhost:8080)"]
```

---

## What It Does (Core + Extra Features)

### Core Requirements
- **Monitor application health:** Continuous HTTP (`/health`), TCP port, and Docker exec probes with configurable `interval`, `timeout`, `retries`, and `start_period` grace periods.
- **Detect crashed containers:** Tracks lifecycle state, Linux exit codes (`1`, `137` OOMKilled, `139` Segfault, `143` SIGTERM), `OOMKilled` flags, and missing containers.
- **Restart failed services:** Automatically restarts/starts failed containers via the Docker SDK (or Simulator backend when Docker is not installed).
- **Detect repeated failures:** Sliding-window **flapping detection**, **exponential backoff**, and a **circuit breaker** (`CIRCUIT_OPEN`) that pauses restarts after max attempts to avoid infinite crash loops.
- **Send alerts:** Console logs, JSON/Slack/Discord webhooks, and optional SMTP email with **alert deduplication & cooldown**.
- **Maintain incident history:** Persistent SQLite database (`health_checks`, `incidents`, `recovery_actions`, `alerts`).
- **Generate recovery reports:** Exports **Markdown**, **HTML**, and **JSON** reports with **Uptime %**, **MTTR**, **MTBF**, **Auto-Recovery Success Rate**, and failure breakdowns.

### Bonus Features (Strictly On-Topic)
- **Live Web Dashboard (`http://localhost:8080`):** Real-time service status cards, KPI metrics, incident table, alert feed, manual circuit-breaker reset, report generation, and one-click chaos controls (in simulator mode).
- **Root-Cause Diagnostics Engine:** Decodes exit codes and scans tail logs for patterns (`OutOfMemory`, `ConnectionRefused`, `Timeout`, `PermissionError`, `AddressAlreadyInUse`, `ConfigError`, `Traceback`) to attach actionable hints to alerts and incidents.
- **CPU & Memory Threshold Warnings:** Alerts on memory pressure *before* Linux triggers an OOMKill (`137`).
- **Dual Mode (`simulator` & `docker`):** Test everything immediately on Windows without Docker, then switch to full multi-container Docker Compose with one command.
- **Local Webhook Sink:** Included container (`http://localhost:9000`) to inspect webhook alerts locally with zero external setup.

---

## Quick Start 1 — Run Immediately on Windows (No Docker Needed)

Because this project includes a realistic **Simulator Mode**, you can run the full dashboard, inject crashes/OOMs/hangs/crash-loops, and generate reports right now:

```powershell
cd C:\Users\vibha\.gemini\antigravity\scratch\self-healing-infra
python -m healer.cli --config config/config.simulator.yaml serve --host 127.0.0.1 --port 8080
```

Or double-click **`run_local_demo.bat`**.

Then open **http://127.0.0.1:8080** in your browser and click **Crash (1)**, **OOM (137)**, **HTTP 500**, **Hang**, **Mem Spike**, or **Crash Loop** on any service card to watch the self-healing engine react live.

### Headless CLI Demo (Runs a Full Scenario & Saves Reports)

```powershell
python -m healer.cli --config config/config.simulator.yaml demo
```

Reports are written to `reports/latest_report.html`, `reports/latest_report.md`, and `reports/latest_report.json`.

---

## Quick Start 2 — Full Docker Compose Stack (Real Containers)

Once Docker Desktop (WSL 2 backend on Windows) is installed:

```powershell
cd C:\Users\vibha\.gemini\antigravity\scratch\self-healing-infra
docker compose up --build
```

Services started:
| Service | URL / Port | Purpose |
| :--- | :--- | :--- |
| **healer** (Dashboard & API) | http://localhost:8080 | Self-healing monitor, REST API, live UI |
| **demo-api** | http://localhost:5001 | FastAPI service with fault endpoints |
| **demo-worker** | http://localhost:5002 | Secondary worker microservice |
| **redis** | `localhost:6379` | Real cache dependency (TCP probe) |
| **webhook-sink** | http://localhost:9000 | Captures and displays webhook alerts |

> **Why `demo-api` and `demo-worker` don't set `restart: always`:** So our Python self-healing controller handles detection, exit-code diagnostics, backoff, incident logging, alerting, and circuit-breaker escalation instead of Docker silently restarting containers in the background.

### Trigger Real Failures Against Docker Containers

```powershell
# Crash demo-api with exit code 1
Invoke-RestMethod -Method Post http://localhost:5001/crash

# Crash demo-api with simulated SIGKILL (137)
Invoke-RestMethod -Method Post "http://localhost:5001/crash?exit_code=137"

# Return HTTP 500 on /health (alive but unhealthy)
Invoke-RestMethod -Method Post http://localhost:5001/unhealthy

# Freeze /health for 10s (timeout detection)
Invoke-RestMethod -Method Post "http://localhost:5001/hang?seconds=10"
```

---

## CLI Commands

```powershell
# Run dashboard + engine
python -m healer.cli --config config/config.simulator.yaml serve --port 8080

# List recent incidents
python -m healer.cli --config config/config.simulator.yaml incidents --limit 20

# Print Markdown or JSON report to terminal
python -m healer.cli --config config/config.simulator.yaml report --format markdown
python -m healer.cli --config config/config.simulator.yaml report --format json

# Save JSON, Markdown, and HTML report files to reports/
python -m healer.cli --config config/config.simulator.yaml report --save
```

---

## REST API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Live monitoring web dashboard |
| `GET` | `/api/health` | Self-health status of the healer |
| `GET` | `/api/overview` | All services + KPI summary + failure breakdown |
| `GET` | `/api/services` | Current snapshot of every monitored service |
| `GET` | `/api/services/{name}/history` | Recent health check samples |
| `POST` | `/api/services/{name}/check` | Trigger immediate check on one service |
| `POST` | `/api/check-all` | Trigger immediate checks on all services |
| `POST` | `/api/services/{name}/reset` | Manually reset an open circuit breaker |
| `POST` | `/api/services/{name}/fault/{type}` | Inject fault (simulator mode only) |
| `GET` | `/api/incidents` | Incident history (filterable by `?service=`) |
| `GET` | `/api/alerts` | Alert history |
| `GET` | `/api/recovery-actions` | Every restart attempt and backoff delay |
| `GET` | `/api/report` | JSON recovery report |
| `GET` | `/api/report/markdown` | Markdown recovery report |
| `GET` | `/api/report/html` | HTML recovery report |
| `POST` | `/api/report/generate` | Write timestamped + `latest_*` report files |

---

## Project Structure

```text
self-healing-infra/
├── config/
│   ├── config.docker.yaml          # Real Docker Compose config
│   └── config.simulator.yaml       # Local simulator config (no Docker needed)
├── demo_apps/
│   ├── demo_api/                   # Fault-injectable FastAPI service
│   ├── demo_worker/                # Secondary worker microservice
│   └── webhook_sink/               # Local alert webhook receiver
├── healer/
│   ├── backends/
│   │   ├── base.py                 # Abstract ContainerBackend
│   │   ├── docker_backend.py       # Docker SDK implementation
│   │   └── simulator_backend.py    # Local container simulator
│   ├── templates/dashboard.html    # Live dark-mode dashboard
│   ├── alerting.py                 # Console / Webhook / SMTP + cooldown
│   ├── api.py                      # FastAPI dashboard & REST API
│   ├── cli.py                      # CLI entrypoint
│   ├── config.py                   # YAML config loader + env interpolation
│   ├── database.py                 # SQLite incident & telemetry store
│   ├── diagnostics.py              # Exit-code & log-signature classifier
│   ├── engine.py                   # State machine, flapping, backoff, circuit breaker
│   ├── models.py                   # Enums & dataclasses
│   ├── probes.py                   # HTTP, TCP, and exec health checks
│   └── reports.py                  # MTTR/MTBF/uptime report generator (JSON/MD/HTML)
├── tests/                          # Automated unit & integration tests
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── run_local_demo.bat
```

---

## Running Automated Tests

Works with built-in `unittest` (zero extra test dependencies) or `pytest`:

```powershell
python -m unittest discover -s tests -v
# or if pytest is installed:
pytest -v
```
