"""Webhook 通知发件箱：告警入队、HTTP 投递、失败重试和投递日志。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import (
    NOTIFY_BATCH_SIZE,
    NOTIFY_WEBHOOK_MAX_ATTEMPTS,
    NOTIFY_WEBHOOK_RETRY_SECONDS,
    NOTIFY_WEBHOOK_TIMEOUT_SECONDS,
)
from app.models import Alert, AlertLog, Elder, FallEvent, NotificationOutbox
from app.services.common import require_actor, resolve_now


def configured_webhook_url() -> str | None:
    """从环境变量读取 Webhook 地址；未配置或地址非法时返回 None。"""
    url = os.getenv("FALL_NOTIFY_WEBHOOK_URL", "").strip()
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return url


def webhook_target_label(url: str) -> str:
    """只保留主机和端口，避免把 URL 中的 token 写入告警日志。"""
    parsed = urlsplit(url)
    host = parsed.hostname or "webhook"
    port = f":{parsed.port}" if parsed.port else ""
    return f"{host}{port}"


def _build_payload(
    db: Session,
    alert: Alert,
    event: FallEvent,
    kind: str,
    timestamp: datetime,
) -> dict[str, object]:
    elder = db.get(Elder, event.elder_id)
    if kind == "ALERT_ESCALATED":
        message = "家属未在时限内接警，告警已升级为社区告警，请及时处置。"
    else:
        message = "检测到疑似跌倒并已发出告警，请及时确认老人状态。"
    return {
        "kind": kind,
        "alert_id": alert.id,
        "event_id": event.id,
        "elder_id": event.elder_id,
        "elder_name": elder.name if elder is not None else None,
        "camera_id": event.camera_id,
        "alert_level": alert.level,
        "alert_status": alert.status,
        "event_status": event.status,
        "message": message,
        "occurred_at": timestamp.isoformat(),
    }


def enqueue_webhook_notification(
    db: Session,
    alert: Alert,
    event: FallEvent,
    kind: str,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """在告警事务中写入 Webhook 发件箱；未配置 Webhook 时不做任何事。"""
    url = configured_webhook_url()
    if url is None:
        return None
    timestamp = resolve_now(now)
    delivery = NotificationOutbox(
        alert_id=alert.id,
        event_id=event.id,
        channel="WEBHOOK",
        kind=kind,
        target=url,
        payload=json.dumps(
            _build_payload(db, alert, event, kind, timestamp),
            ensure_ascii=False,
        ),
        status="PENDING",
        attempts=0,
        next_attempt_at=timestamp,
        created_at=timestamp,
    )
    db.add(delivery)
    return delivery


def list_notifications(
    db: Session,
    actor_id: int,
    *,
    status: str | None = None,
    limit: int = 100,
) -> list[NotificationOutbox]:
    require_actor(db, actor_id, {"ADMIN"})
    statement = select(NotificationOutbox).order_by(NotificationOutbox.id.desc())
    if status is not None:
        statement = statement.where(NotificationOutbox.status == status)
    return list(db.scalars(statement.limit(max(1, min(limit, 500)))).all())


def _delivery_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}: {exc.response.text[:300]}"
    return str(exc) or exc.__class__.__name__


def process_notification_outbox(
    db: Session,
    now: datetime | None = None,
    *,
    timeout_seconds: float | None = None,
    max_attempts: int | None = None,
    retry_seconds: float | None = None,
) -> dict[str, int]:
    """投递到期的 Webhook 通知，失败按次数退避重试。"""
    timestamp = resolve_now(now)
    timeout = NOTIFY_WEBHOOK_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    attempts_limit = max(
        1, NOTIFY_WEBHOOK_MAX_ATTEMPTS if max_attempts is None else max_attempts
    )
    retry_delay = (
        NOTIFY_WEBHOOK_RETRY_SECONDS if retry_seconds is None else retry_seconds
    )
    deliveries = list(
        db.scalars(
            select(NotificationOutbox)
            .where(
                NotificationOutbox.status == "PENDING",
                or_(
                    NotificationOutbox.next_attempt_at.is_(None),
                    NotificationOutbox.next_attempt_at <= timestamp,
                ),
            )
            .order_by(NotificationOutbox.id)
            .limit(max(1, NOTIFY_BATCH_SIZE))
        ).all()
    )
    sent = 0
    retrying = 0
    failed = 0
    for delivery in deliveries:
        delivery.attempts += 1
        target_label = webhook_target_label(delivery.target)
        try:
            payload = json.loads(delivery.payload)
            response = httpx.post(
                delivery.target,
                json=payload,
                timeout=timeout,
            )
            response.raise_for_status()
        except Exception as exc:
            error_text = _delivery_error(exc)
            delivery.last_error = error_text[:1000]
            if delivery.attempts >= attempts_limit:
                delivery.status = "FAILED"
                delivery.next_attempt_at = None
                failed += 1
                detail = f"Webhook 投递失败（第 {delivery.attempts} 次，已停止重试）：{error_text[:300]}"
            else:
                delivery.status = "PENDING"
                delivery.next_attempt_at = timestamp + timedelta(
                    seconds=retry_delay * delivery.attempts
                )
                retrying += 1
                detail = f"Webhook 投递失败（第 {delivery.attempts} 次，将重试）：{error_text[:300]}"
            db.add(
                AlertLog(
                    alert_id=delivery.alert_id,
                    channel="WEBHOOK",
                    target=target_label,
                    result="FAILED",
                    detail=detail,
                    created_at=timestamp,
                )
            )
        else:
            delivery.status = "SENT"
            delivery.sent_at = timestamp
            delivery.next_attempt_at = None
            delivery.last_error = None
            sent += 1
            db.add(
                AlertLog(
                    alert_id=delivery.alert_id,
                    channel="WEBHOOK",
                    target=target_label,
                    result="SENT",
                    detail=f"Webhook 投递成功（第 {delivery.attempts} 次，HTTP {response.status_code}）",
                    created_at=timestamp,
                )
            )
    if deliveries:
        db.commit()
    return {"sent": sent, "retrying": retrying, "failed": failed}
