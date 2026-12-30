"""Webhook 告警通知投递、重试和查询接口测试。"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
from sqlalchemy import select

from app.models import AlertLog, NotificationOutbox
from app.schemas import EventCreate, VoiceResponseIn
from app.services.events import create_event, submit_voice_response
from app.services.notifications import process_notification_outbox


class WebhookSink:
    """真实的本地 HTTP 接收器，按队列返回状态码并记录收到的 JSON。"""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.statuses: list[int] = []
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                sink.requests.append(json.loads(raw.decode("utf-8")))
                status = sink.statuses.pop(0) if sink.statuses else 200
                body = json.dumps({"ok": 200 <= status < 300}).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/hook"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def webhook_sink():
    sink = WebhookSink()
    try:
        yield sink
    finally:
        sink.close()


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_webhook_alert_created_and_escalated(client, seeded, db, monkeypatch, webhook_sink):
    monkeypatch.setenv("FALL_NOTIFY_WEBHOOK_URL", webhook_sink.url)
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    event = client.post(
        "/api/v1/events",
        headers=admin_headers,
        json={"elder_id": seeded["elder"].id, "model_confidence": 0.9},
    )
    assert event.status_code == 201
    event_id = event.json()["id"]
    voice = client.post(
        f"/api/v1/events/{event_id}/voice-response",
        headers=admin_headers,
        json={"response_type": "HELP"},
    )
    assert voice.status_code == 200
    alert_id = voice.json()["alert"]["id"]

    queued = client.get("/api/v1/notifications", headers=admin_headers)
    assert queued.status_code == 200
    assert [item["status"] for item in queued.json()] == ["PENDING"]
    assert queued.json()[0]["kind"] == "ALERT_CREATED"
    assert client.get("/api/v1/notifications", headers=family_headers).status_code == 403

    result = process_notification_outbox(db)
    assert result == {"sent": 1, "retrying": 0, "failed": 0}
    assert len(webhook_sink.requests) == 1
    payload = webhook_sink.requests[0]
    assert payload["kind"] == "ALERT_CREATED"
    assert payload["alert_id"] == alert_id
    assert payload["event_id"] == event_id
    assert payload["elder_id"] == seeded["elder"].id
    assert payload["elder_name"] == "测试老人"
    assert payload["alert_level"] == "FAMILY"
    assert payload["alert_status"] == "NOTIFIED"
    assert "疑似跌倒" in payload["message"]
    db.expire_all()
    deliveries = list(db.scalars(select(NotificationOutbox)).all())
    assert deliveries[0].status == "SENT"
    assert deliveries[0].attempts == 1
    assert deliveries[0].sent_at is not None
    webhook_logs = list(
        db.scalars(select(AlertLog).where(AlertLog.channel == "WEBHOOK")).all()
    )
    assert [log.result for log in webhook_logs] == ["SENT"]

    escalated = client.post(
        f"/api/v1/alerts/{alert_id}/escalate", headers=admin_headers
    )
    assert escalated.status_code == 200, escalated.text
    queued = client.get("/api/v1/notifications", headers=admin_headers).json()
    assert [item["kind"] for item in queued] == ["ALERT_ESCALATED", "ALERT_CREATED"]
    result = process_notification_outbox(db)
    assert result == {"sent": 1, "retrying": 0, "failed": 0}
    assert len(webhook_sink.requests) == 2
    escalated_payload = webhook_sink.requests[1]
    assert escalated_payload["kind"] == "ALERT_ESCALATED"
    assert escalated_payload["alert_level"] == "COMMUNITY"
    assert escalated_payload["alert_status"] == "ESCALATED"
    assert "升级为社区告警" in escalated_payload["message"]
    assert len(client.get("/api/v1/notifications", params={"status": "SENT"}, headers=admin_headers).json()) == 2


def test_webhook_retry_then_success(seeded, db, monkeypatch, webhook_sink):
    monkeypatch.setenv("FALL_NOTIFY_WEBHOOK_URL", webhook_sink.url)
    webhook_sink.statuses.extend([500, 200])
    t0 = datetime(2026, 12, 31, 13, 0, 0)
    event = create_event(
        db,
        EventCreate(elder_id=seeded["elder"].id, model_confidence=0.8),
        now=t0,
    )
    event, alert = submit_voice_response(
        db,
        event.id,
        VoiceResponseIn(response_type="HELP"),
        now=t0 + timedelta(seconds=1),
    )
    assert alert is not None

    first = process_notification_outbox(
        db,
        now=t0 + timedelta(seconds=2),
        timeout_seconds=1,
        max_attempts=3,
        retry_seconds=10,
    )
    assert first == {"sent": 0, "retrying": 1, "failed": 0}
    assert len(webhook_sink.requests) == 1
    db.expire_all()
    delivery = db.scalars(select(NotificationOutbox)).one()
    assert delivery.status == "PENDING"
    assert delivery.attempts == 1
    assert delivery.next_attempt_at == t0 + timedelta(seconds=12)
    assert "HTTP 500" in (delivery.last_error or "")
    retry_logs = list(
        db.scalars(select(AlertLog).where(AlertLog.channel == "WEBHOOK")).all()
    )
    assert [log.result for log in retry_logs] == ["FAILED"]

    too_early = process_notification_outbox(
        db,
        now=t0 + timedelta(seconds=11),
        timeout_seconds=1,
        max_attempts=3,
        retry_seconds=10,
    )
    assert too_early == {"sent": 0, "retrying": 0, "failed": 0}
    assert len(webhook_sink.requests) == 1

    second = process_notification_outbox(
        db,
        now=t0 + timedelta(seconds=12),
        timeout_seconds=1,
        max_attempts=3,
        retry_seconds=10,
    )
    assert second == {"sent": 1, "retrying": 0, "failed": 0}
    assert len(webhook_sink.requests) == 2
    assert webhook_sink.requests[0] == webhook_sink.requests[1]
    db.expire_all()
    delivery = db.scalars(select(NotificationOutbox)).one()
    assert delivery.status == "SENT"
    assert delivery.attempts == 2
    assert delivery.sent_at == t0 + timedelta(seconds=12)
    assert delivery.last_error is None
    results = [
        log.result
        for log in db.scalars(
            select(AlertLog)
            .where(AlertLog.channel == "WEBHOOK")
            .order_by(AlertLog.id)
        ).all()
    ]
    assert results == ["FAILED", "SENT"]
