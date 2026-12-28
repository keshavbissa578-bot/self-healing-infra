"""Multi-channel alerting (console, webhook, SMTP) with cooldown deduplication."""

from __future__ import annotations

import logging
import smtplib
import threading
import time
from email.message import EmailMessage
from typing import Any, Callable, Optional

import httpx

from healer.config import AlertingConfig
from healer.database import IncidentDatabase
from healer.models import AlertEvent

logger = logging.getLogger("healer.alerting")

_SEVERITY_COLOR = {
    "INFO": 0x3B82F6,
    "WARNING": 0xF59E0B,
    "CRITICAL": 0xEF4444,
    "RESOLVED": 0x10B981,
}


def format_webhook_payload(event: AlertEvent, webhook_format: str = "generic") -> dict[str, Any]:
    fmt = webhook_format.lower()
    if fmt == "slack":
        return {
            "text": f"*[{event.severity.value}] {event.title}*\nService: `{event.service_name}`\n{event.message}",
            "attachments": [
                {
                    "color": f"#{_SEVERITY_COLOR.get(event.severity.value, 0x64748B):06x}",
                    "fields": [{"title": k, "value": str(v), "short": True} for k, v in event.details.items()],
                }
            ],
        }
    if fmt == "discord":
        return {
            "embeds": [
                {
                    "title": f"[{event.severity.value}] {event.title}",
                    "description": f"**Service:** `{event.service_name}`\n{event.message}",
                    "color": _SEVERITY_COLOR.get(event.severity.value, 0x64748B),
                    "fields": [{"name": k, "value": str(v), "inline": True} for k, v in event.details.items()],
                    "timestamp": event.created_at,
                }
            ]
        }
    return {
        "service_name": event.service_name,
        "severity": event.severity.value,
        "event_type": event.event_type,
        "title": event.title,
        "message": event.message,
        "details": event.details,
        "created_at": event.created_at,
    }


class AlertManager:
    """Dispatches alerts across configured channels and prevents alert spam."""

    def __init__(
        self,
        config: AlertingConfig,
        db: IncidentDatabase,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.db = db
        self._time_fn = time_fn
        self._lock = threading.Lock()
        self._last_sent: dict[tuple[str, str], float] = {}

    def _should_suppress(self, event: AlertEvent, bypass_cooldown: bool) -> bool:
        if bypass_cooldown:
            return False
        key = (event.service_name, event.event_type)
        now = self._time_fn()
        with self._lock:
            prev = self._last_sent.get(key)
            if prev is not None and (now - prev) < self.config.cooldown_seconds:
                return True
            self._last_sent[key] = now
        return False

    def send(self, event: AlertEvent, bypass_cooldown: bool = False) -> Optional[list[str]]:
        """Send an alert if not suppressed by cooldown. Returns channels sent or None."""
        if self._should_suppress(event, bypass_cooldown=bypass_cooldown):
            logger.debug("Suppressed duplicate alert (%s, %s)", event.service_name, event.event_type)
            return None

        channels: list[str] = []

        if self.config.console:
            level = logging.ERROR if event.severity.value == "CRITICAL" else (
                logging.WARNING if event.severity.value == "WARNING" else logging.INFO
            )
            logger.log(
                level,
                "[ALERT][%s][%s] %s — %s",
                event.severity.value,
                event.service_name,
                event.title,
                event.message,
            )
            channels.append("console")

        if self.config.webhook_url:
            if self._send_webhook(event):
                channels.append("webhook")

        if self.config.smtp.enabled and self.config.smtp.host and self.config.smtp.to_addr:
            if self._send_email(event):
                channels.append("smtp")

        self.db.record_alert(event, channels or ["logged_only"])
        return channels

    def _send_webhook(self, event: AlertEvent) -> bool:
        payload = format_webhook_payload(event, self.config.webhook_format)
        try:
            resp = httpx.post(
                self.config.webhook_url,
                json=payload,
                timeout=self.config.webhook_timeout_seconds,
            )
            if 200 <= resp.status_code < 300:
                return True
            logger.warning("Webhook returned HTTP %s: %s", resp.status_code, resp.text[:200])
            return False
        except httpx.HTTPError as exc:
            logger.warning("Webhook delivery failed (%s): %s", self.config.webhook_url, exc)
            return False

    def _send_email(self, event: AlertEvent) -> bool:
        cfg = self.config.smtp
        try:
            msg = EmailMessage()
            msg["Subject"] = f"[Self-Healing][{event.severity.value}] {event.title}"
            msg["From"] = cfg.from_addr or cfg.username
            msg["To"] = cfg.to_addr
            details_txt = "\n".join(f"- {k}: {v}" for k, v in event.details.items())
            msg.set_content(
                f"Service: {event.service_name}\n"
                f"Severity: {event.severity.value}\n"
                f"Event: {event.event_type}\n"
                f"Time: {event.created_at}\n\n"
                f"{event.message}\n\n"
                f"Details:\n{details_txt}\n"
            )
            with smtplib.SMTP(cfg.host, cfg.port, timeout=10) as server:
                if cfg.use_tls:
                    server.starttls()
                if cfg.username and cfg.password:
                    server.login(cfg.username, cfg.password)
                server.send_message(msg)
            return True
        except Exception as exc:
            logger.warning("SMTP alert delivery failed: %s", exc)
            return False
