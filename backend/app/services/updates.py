"""事件页轻量版本号：供前端高频轮询，避免每秒重新渲染整页。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Alert, EventReview, FallEvent, WorkOrder


def event_page_update_version(db: Session, elder_ids: set[int] | None) -> str:
    """返回当前账号可见事件、告警、工单和复核数据的版本摘要。"""
    if elder_ids is not None and not elder_ids:
        return "empty"

    event_statement = select(
        func.count(FallEvent.id),
        func.max(FallEvent.id),
        func.max(FallEvent.updated_at),
    )
    alert_statement = select(
        func.count(Alert.id),
        func.max(Alert.id),
        func.max(Alert.updated_at),
    ).join(FallEvent, FallEvent.id == Alert.event_id)
    order_statement = select(
        func.count(WorkOrder.id),
        func.max(WorkOrder.id),
        func.max(WorkOrder.updated_at),
    )
    review_statement = select(
        func.count(EventReview.id),
        func.max(EventReview.id),
        func.max(EventReview.reviewed_at),
    ).join(FallEvent, FallEvent.id == EventReview.event_id)
    statements = [event_statement, alert_statement, order_statement, review_statement]
    if elder_ids is not None:
        event_statement = event_statement.where(FallEvent.elder_id.in_(elder_ids))
        alert_statement = alert_statement.where(FallEvent.elder_id.in_(elder_ids))
        order_statement = order_statement.where(WorkOrder.elder_id.in_(elder_ids))
        review_statement = review_statement.where(FallEvent.elder_id.in_(elder_ids))
        statements = [event_statement, alert_statement, order_statement, review_statement]

    rows = []
    for statement in statements:
        row = db.execute(statement).one()
        rows.append(
            [str(value) if isinstance(value, datetime) else value for value in row]
        )
    raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
