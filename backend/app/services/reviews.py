"""人工复核服务：保存复核记录并同步事件最新复核缓存。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.models import EventReview
from app.schemas import ReviewIn
from app.services.common import (
    ServiceError,
    ensure_elder_access,
    require_actor,
    require_event,
    resolve_now,
)


def review_event(
    db: Session,
    event_id: int,
    reviewer_id: int,
    payload: ReviewIn,
    now: datetime | None = None,
) -> EventReview:
    timestamp = resolve_now(now)
    event = require_event(db, event_id)
    actor = require_actor(db, reviewer_id, {"ADMIN", "FAMILY", "COMMUNITY"})
    ensure_elder_access(db, actor, event.elder_id)
    if payload.verdict not in {"TRUE_FALL", "FALSE_ALARM"}:
        raise ServiceError("复核结论必须是 TRUE_FALL 或 FALSE_ALARM", 422, "INVALID_VERDICT")
    review = EventReview(
        event_id=event.id,
        reviewer_id=reviewer_id,
        verdict=payload.verdict,
        note=payload.note,
        reviewed_at=timestamp,
    )
    db.add(review)
    event.is_true_fall = 1 if payload.verdict == "TRUE_FALL" else 0
    event.updated_at = timestamp
    db.commit()
    db.refresh(review)
    return review
