"""统计看板服务。"""

from __future__ import annotations

from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Alert, FallEvent, WorkOrder


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def dashboard_summary(db: Session, elder_ids: set[int] | None = None) -> dict[str, object]:
    """统计看板；传入 elder_ids 时只统计这些老人的事件、告警和工单。"""
    event_statement = select(FallEvent)
    alert_statement = select(Alert).join(FallEvent, Alert.event_id == FallEvent.id)
    order_statement = select(WorkOrder)
    if elder_ids is not None:
        allowed = list(elder_ids)
        event_statement = event_statement.where(FallEvent.elder_id.in_(allowed))
        alert_statement = alert_statement.where(FallEvent.elder_id.in_(allowed))
        order_statement = order_statement.where(WorkOrder.elder_id.in_(allowed))
    events = list(db.scalars(event_statement).all())
    alerts = list(db.scalars(alert_statement).all())
    orders = list(db.scalars(order_statement).all())
    reviewed = [event for event in events if event.is_true_fall is not None]
    true_fall = sum(1 for event in reviewed if event.is_true_fall == 1)
    false_alarm = sum(1 for event in reviewed if event.is_true_fall == 0)
    ack_values = [
        (alert.acknowledged_at - alert.notified_at).total_seconds()
        for alert in alerts
        if alert.acknowledged_at is not None and alert.notified_at is not None
    ]
    alert_notified = {alert.event_id: alert.notified_at for alert in alerts if alert.notified_at is not None}
    complete_values = [
        (order.completed_at - alert_notified[order.event_id]).total_seconds()
        for order in orders
        if order.completed_at is not None and order.event_id in alert_notified
    ]
    return {
        "events_total": len(events),
        "events_by_status": dict(Counter(event.status for event in events)),
        "reviewed_events": len(reviewed),
        "true_fall": true_fall,
        "false_alarm": false_alarm,
        "false_alarm_rate": round(false_alarm / len(reviewed), 4) if reviewed else None,
        "alerts_total": len(alerts),
        "alerts_by_status": dict(Counter(alert.status for alert in alerts)),
        "work_orders_total": len(orders),
        "work_orders_by_status": dict(Counter(order.status for order in orders)),
        "average_ack_seconds": _mean(ack_values),
        "average_complete_seconds": _mean(complete_values),
    }
