"""告警服务：创建、接警、超时升级和关闭。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import FAMILY_ACK_TIMEOUT_SECONDS
from app.models import Alert, AlertLog, FallEvent, WorkOrder
from app.services.common import (
    ServiceError,
    ensure_elder_access,
    require_actor,
    require_alert,
    require_event,
    resolve_now,
)
from app.services.notifications import enqueue_webhook_notification
from app.services.work_orders import create_order_for_alert


def create_alert_for_event(
    db: Session,
    event: FallEvent,
    *,
    level: str = "FAMILY",
    now: datetime | None = None,
    detail: str | None = None,
) -> Alert:
    """语音确认结果为主动呼救或超时无应答时创建告警。"""
    timestamp = resolve_now(now)
    alert = Alert(
        event_id=event.id,
        level=level,
        status="NOTIFIED",
        notified_at=timestamp,
        escalate_deadline=timestamp + timedelta(seconds=FAMILY_ACK_TIMEOUT_SECONDS)
        if level == "FAMILY"
        else None,
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(alert)
    db.flush()
    db.add(
        AlertLog(
            alert_id=alert.id,
            channel="IN_APP",
            target=level.lower(),
            result="SENT",
            detail=detail or "已通知家属",
            created_at=timestamp,
        )
    )
    db.flush()
    enqueue_webhook_notification(db, alert, event, "ALERT_CREATED", now=timestamp)
    return alert


def acknowledge_alert(db: Session, alert_id: int, actor_id: int, now: datetime | None = None) -> tuple[Alert, WorkOrder]:
    """接警，并在同一事务中自动创建待接单处置工单。"""
    timestamp = resolve_now(now)
    alert = require_alert(db, alert_id)
    allowed_roles = {"FAMILY", "ADMIN"} if alert.level == "FAMILY" else {"COMMUNITY", "ADMIN"}
    actor = require_actor(db, actor_id, allowed_roles)
    event = require_event(db, alert.event_id)
    ensure_elder_access(db, actor, event.elder_id)
    if alert.status not in {"NOTIFIED", "ESCALATED"}:
        raise ServiceError(
            f"告警当前状态 {alert.status} 不能接警", 409, "INVALID_ALERT_STATUS"
        )
    alert.status = "ACKNOWLEDGED"
    alert.acknowledged_at = timestamp
    alert.acknowledged_by = actor.id
    alert.escalate_deadline = None
    alert.updated_at = timestamp
    db.add(
        AlertLog(
            alert_id=alert.id,
            channel="IN_APP",
            target=actor.username,
            result="ACKNOWLEDGED",
            detail="已接警",
            created_at=timestamp,
        )
    )
    order = db.scalars(select(WorkOrder).where(WorkOrder.event_id == alert.event_id)).first()
    if order is None:
        order = create_order_for_alert(db, alert, actor.id, timestamp)
    db.commit()
    db.refresh(alert)
    db.refresh(order)
    return alert, order


def escalate_alert(
    db: Session,
    alert_id: int,
    *,
    actor_id: int | None = None,
    now: datetime | None = None,
    reason: str = "家属未及时接警，升级社区",
) -> Alert:
    """把尚未接警的家属告警升级给社区。"""
    timestamp = resolve_now(now)
    alert = require_alert(db, alert_id)
    if alert.status != "NOTIFIED" or alert.level != "FAMILY":
        raise ServiceError(
            f"告警当前状态 {alert.status}/{alert.level} 不能升级", 409, "INVALID_ALERT_STATUS"
        )
    if actor_id is not None:
        require_actor(db, actor_id, {"ADMIN"})
    alert.level = "COMMUNITY"
    alert.status = "ESCALATED"
    alert.escalated_at = timestamp
    alert.escalate_deadline = None
    alert.updated_at = timestamp
    db.add(
        AlertLog(
            alert_id=alert.id,
            channel="IN_APP",
            target="community",
            result="ESCALATED",
            detail=reason,
            created_at=timestamp,
        )
    )
    event = require_event(db, alert.event_id)
    enqueue_webhook_notification(db, alert, event, "ALERT_ESCALATED", now=timestamp)
    db.commit()
    db.refresh(alert)
    return alert


def escalate_overdue(db: Session, now: datetime | None = None) -> list[Alert]:
    """扫描超时未接警的家属告警并自动升级，返回本次升级的告警。"""
    timestamp = resolve_now(now)
    alerts = db.scalars(
        select(Alert).where(
            Alert.status == "NOTIFIED",
            Alert.level == "FAMILY",
            Alert.escalate_deadline.is_not(None),
            Alert.escalate_deadline <= timestamp,
        )
    ).all()
    for alert in alerts:
        alert.level = "COMMUNITY"
        alert.status = "ESCALATED"
        alert.escalated_at = timestamp
        alert.escalate_deadline = None
        alert.updated_at = timestamp
        db.add(
            AlertLog(
                alert_id=alert.id,
                channel="IN_APP",
                target="community",
                result="ESCALATED",
                detail="家属接警超时，自动升级社区",
                created_at=timestamp,
            )
        )
        event = db.get(FallEvent, alert.event_id)
        if event is not None:
            enqueue_webhook_notification(
                db, alert, event, "ALERT_ESCALATED", now=timestamp
            )
    if alerts:
        db.commit()
        for alert in alerts:
            db.refresh(alert)
    return list(alerts)
