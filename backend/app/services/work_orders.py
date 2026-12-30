"""处置工单状态机：PENDING → ACCEPTED → ARRIVED → IN_PROGRESS → COMPLETED。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Alert, FallEvent, WorkOrder, WorkOrderLog
from app.services.common import (
    ServiceError,
    ensure_elder_access,
    require_actor,
    require_event,
    require_order,
    resolve_now,
)

ACTIVE_ROLES = {"FAMILY", "COMMUNITY", "ADMIN"}


def _log(
    db: Session,
    order: WorkOrder,
    from_status: str | None,
    to_status: str,
    operator_id: int | None,
    note: str | None,
    now: datetime,
) -> None:
    db.add(
        WorkOrderLog(
            order_id=order.id,
            from_status=from_status,
            to_status=to_status,
            operator_id=operator_id,
            note=note,
            created_at=now,
        )
    )


def create_order_for_alert(db: Session, alert: Alert, actor_id: int, now: datetime) -> WorkOrder:
    """接警后生成一张待接单工单；调用方负责提交事务。"""
    event = require_event(db, alert.event_id)
    order = WorkOrder(
        order_no=f"WO-{now:%Y%m%d}-{event.id:04d}",
        event_id=event.id,
        elder_id=event.elder_id,
        status="PENDING",
        created_at=now,
        updated_at=now,
    )
    db.add(order)
    db.flush()
    _log(db, order, None, "PENDING", actor_id, "接警后生成处置工单", now)
    db.flush()
    return order


def accept_order(db: Session, order_id: int, actor_id: int, now: datetime | None = None) -> WorkOrder:
    timestamp = resolve_now(now)
    order = require_order(db, order_id)
    actor = require_actor(db, actor_id, ACTIVE_ROLES)
    ensure_elder_access(db, actor, order.elder_id)
    if order.status != "PENDING":
        raise ServiceError(f"工单当前状态 {order.status} 不能接单", 409, "INVALID_ORDER_STATUS")
    alert = db.scalars(
        select(Alert).where(Alert.event_id == order.event_id).order_by(Alert.id.desc())
    ).first()
    if alert is not None and alert.notified_at is not None:
        order.response_seconds = max(0, int((timestamp - alert.notified_at).total_seconds()))
    previous = order.status
    order.status = "ACCEPTED"
    order.assignee_id = actor.id
    order.accepted_at = timestamp
    order.updated_at = timestamp
    _log(db, order, previous, order.status, actor.id, "已接单", timestamp)
    db.commit()
    db.refresh(order)
    return order


def arrive_order(db: Session, order_id: int, actor_id: int, now: datetime | None = None) -> WorkOrder:
    timestamp = resolve_now(now)
    order = require_order(db, order_id)
    actor = require_actor(db, actor_id, ACTIVE_ROLES)
    ensure_elder_access(db, actor, order.elder_id)
    if order.status != "ACCEPTED":
        raise ServiceError(f"工单当前状态 {order.status} 不能确认到场", 409, "INVALID_ORDER_STATUS")
    previous = order.status
    order.status = "ARRIVED"
    order.arrived_at = timestamp
    order.updated_at = timestamp
    _log(db, order, previous, order.status, actor.id, "已到场", timestamp)
    db.commit()
    db.refresh(order)
    return order


def start_order(db: Session, order_id: int, actor_id: int, now: datetime | None = None) -> WorkOrder:
    timestamp = resolve_now(now)
    order = require_order(db, order_id)
    actor = require_actor(db, actor_id, ACTIVE_ROLES)
    ensure_elder_access(db, actor, order.elder_id)
    if order.status != "ARRIVED":
        raise ServiceError(f"工单当前状态 {order.status} 不能开始处置", 409, "INVALID_ORDER_STATUS")
    previous = order.status
    order.status = "IN_PROGRESS"
    order.started_at = timestamp
    order.updated_at = timestamp
    _log(db, order, previous, order.status, actor.id, "开始处置", timestamp)
    db.commit()
    db.refresh(order)
    return order


def complete_order(
    db: Session,
    order_id: int,
    actor_id: int,
    note: str,
    now: datetime | None = None,
) -> WorkOrder:
    timestamp = resolve_now(now)
    order = require_order(db, order_id)
    actor = require_actor(db, actor_id, ACTIVE_ROLES)
    ensure_elder_access(db, actor, order.elder_id)
    if order.status != "IN_PROGRESS":
        raise ServiceError(f"工单当前状态 {order.status} 不能完成", 409, "INVALID_ORDER_STATUS")
    if not note or not note.strip():
        raise ServiceError("完成工单必须填写处置结果", 422, "RESULT_NOTE_REQUIRED")
    previous = order.status
    order.status = "COMPLETED"
    order.completed_at = timestamp
    order.result_note = note.strip()
    order.updated_at = timestamp
    _log(db, order, previous, order.status, actor.id, order.result_note, timestamp)

    event = db.get(FallEvent, order.event_id)
    if event is not None:
        event.status = "CLOSED"
        event.updated_at = timestamp
    alert = db.scalars(
        select(Alert).where(Alert.event_id == order.event_id).order_by(Alert.id.desc())
    ).first()
    if alert is not None and alert.status != "CLOSED":
        alert.status = "CLOSED"
        alert.closed_at = timestamp
        alert.updated_at = timestamp
    db.commit()
    db.refresh(order)
    return order


def cancel_order(
    db: Session,
    order_id: int,
    actor_id: int,
    reason: str,
    now: datetime | None = None,
) -> WorkOrder:
    timestamp = resolve_now(now)
    order = require_order(db, order_id)
    actor = require_actor(db, actor_id, ACTIVE_ROLES)
    ensure_elder_access(db, actor, order.elder_id)
    if order.status not in {"PENDING", "ACCEPTED"}:
        raise ServiceError(f"工单当前状态 {order.status} 不能取消", 409, "INVALID_ORDER_STATUS")
    if not reason or not reason.strip():
        raise ServiceError("取消工单必须填写原因", 422, "CANCEL_REASON_REQUIRED")
    previous = order.status
    order.status = "CANCELLED"
    order.cancel_reason = reason.strip()
    order.updated_at = timestamp
    _log(db, order, previous, order.status, actor.id, order.cancel_reason, timestamp)
    db.commit()
    db.refresh(order)
    return order
