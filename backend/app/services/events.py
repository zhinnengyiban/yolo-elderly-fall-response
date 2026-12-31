"""事件服务：创建疑似跌倒事件、提交语音确认和查询事件。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import VOICE_CONFIRMATION_DEADLINE_SECONDS, VOICE_RESPONSE_TIMEOUT_SECONDS
from app.models import (
    Alert,
    Elder,
    EventIdempotencyKey,
    EventReview,
    FallEvent,
    VoiceConfirmation,
    WorkOrder,
)
from app.schemas import EventCreate, VoiceResponseIn
from app.services.alerts import create_alert_for_event
from app.services.common import ServiceError, require_event, resolve_now
from app.timeutils import to_naive_utc


def create_event(db: Session, payload: EventCreate, now: datetime | None = None) -> FallEvent:
    """创建疑似跌倒事件，同时发起语音确认。"""
    timestamp = resolve_now(now)
    idempotency_key = payload.idempotency_key
    if idempotency_key is not None:
        existing = db.get(EventIdempotencyKey, idempotency_key)
        if existing is not None:
            event = db.get(FallEvent, existing.event_id)
            if event is not None:
                return event
    elder = db.get(Elder, payload.elder_id)
    if elder is None or not elder.is_active:
        raise ServiceError(f"老人档案 {payload.elder_id} 不存在或已停用", 404, "ELDER_NOT_FOUND")
    detected_at = to_naive_utc(payload.detected_at) or timestamp
    event = FallEvent(
        elder_id=elder.id,
        camera_id=payload.camera_id,
        session_id=payload.session_id,
        status="AWAITING_RESPONSE",
        detected_at=detected_at,
        model_confidence=payload.model_confidence,
        torso_angle=payload.torso_angle,
        head_drop_ratio=payload.head_drop_ratio,
        still_duration_ms=payload.still_duration_ms,
        rule_version=payload.rule_version,
        snapshot_path=payload.snapshot_path,
        clip_path=payload.clip_path,
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(event)
    db.flush()
    db.add(
        VoiceConfirmation(
            event_id=event.id,
            asked_at=timestamp,
            deadline_at=timestamp + timedelta(seconds=VOICE_RESPONSE_TIMEOUT_SECONDS),
            created_at=timestamp,
        )
    )
    if idempotency_key is not None:
        db.add(
            EventIdempotencyKey(
                key=idempotency_key,
                event_id=event.id,
                created_at=timestamp,
            )
        )
    try:
        db.commit()
    except IntegrityError:
        # 两个请求同时使用同一个幂等键时，后提交者回滚并返回先创建的事件。
        db.rollback()
        if idempotency_key is not None:
            existing = db.get(EventIdempotencyKey, idempotency_key)
            if existing is not None:
                event = db.get(FallEvent, existing.event_id)
                if event is not None:
                    return event
        raise
    db.refresh(event)
    return event


def submit_voice_response(
    db: Session,
    event_id: int,
    payload: VoiceResponseIn,
    now: datetime | None = None,
) -> tuple[FallEvent, Alert | None]:
    """处理语音确认：报平安降级，主动呼救或无应答则触发告警。"""
    timestamp = resolve_now(now)
    event = require_event(db, event_id)
    if event.status != "AWAITING_RESPONSE":
        raise ServiceError(f"事件当前状态 {event.status} 不能提交语音确认", 409, "INVALID_EVENT_STATUS")
    confirmation = db.scalars(
        select(VoiceConfirmation).where(VoiceConfirmation.event_id == event.id)
    ).first()
    if confirmation is None:
        raise ServiceError("事件缺少语音确认记录", 409, "VOICE_CONFIRMATION_MISSING")
    if confirmation.response_type is not None:
        raise ServiceError("该事件已经提交过语音确认", 409, "VOICE_ALREADY_ANSWERED")
    response_type = payload.response_type
    if response_type == "NO_RESPONSE" and timestamp < confirmation.deadline_at:
        raise ServiceError("尚未到语音确认截止时间，不能提交超时无应答", 409, "VOICE_NOT_TIMEOUT")

    confirmation.response_type = response_type
    confirmation.transcript = payload.transcript
    confirmation.responded_at = None if response_type == "NO_RESPONSE" else timestamp
    event.updated_at = timestamp

    if response_type in {"SAFE", "MANUAL_CANCEL"}:
        event.status = "DOWNGRADED"
        db.commit()
        db.refresh(event)
        return event, None

    event.status = "ALARMING"
    db.flush()
    detail = "老人主动呼救" if response_type == "HELP" else "语音询问超时无应答"
    alert = create_alert_for_event(db, event, level="FAMILY", now=timestamp, detail=detail)
    db.commit()
    db.refresh(event)
    db.refresh(alert)
    return event, alert


def extend_voice_confirmation(
    db: Session,
    event_id: int,
    now: datetime | None = None,
    deadline_seconds: int | None = None,
) -> FallEvent:
    """用户主动开始语音对话时，给正在等待确认的事件延长一次应答窗口。"""
    timestamp = resolve_now(now)
    event = require_event(db, event_id)
    if event.status != "AWAITING_RESPONSE":
        raise ServiceError(
            f"事件当前状态 {event.status} 不能进行语音确认", 409, "INVALID_EVENT_STATUS"
        )
    confirmation = db.scalars(
        select(VoiceConfirmation).where(VoiceConfirmation.event_id == event.id)
    ).first()
    if confirmation is None:
        raise ServiceError("事件缺少语音确认记录", 409, "VOICE_CONFIRMATION_MISSING")
    if confirmation.response_type is not None:
        raise ServiceError("该事件已经提交过语音确认", 409, "VOICE_ALREADY_ANSWERED")
    seconds = (
        VOICE_CONFIRMATION_DEADLINE_SECONDS if deadline_seconds is None else deadline_seconds
    )
    new_deadline = timestamp + timedelta(seconds=seconds)
    if confirmation.deadline_at is None or new_deadline > confirmation.deadline_at:
        confirmation.deadline_at = new_deadline
    event.updated_at = timestamp
    db.commit()
    db.refresh(event)
    return event


def check_voice_timeouts(db: Session, now: datetime | None = None) -> list[tuple[FallEvent, Alert]]:
    """自动处理超过语音确认截止时间且无应答的事件，返回新生成的告警。"""
    timestamp = resolve_now(now)
    events = db.scalars(select(FallEvent).where(FallEvent.status == "AWAITING_RESPONSE")).all()
    created: list[tuple[FallEvent, Alert]] = []
    for event in events:
        confirmation = db.scalars(
            select(VoiceConfirmation).where(VoiceConfirmation.event_id == event.id)
        ).first()
        if (
            confirmation is None
            or confirmation.response_type is not None
            or confirmation.deadline_at > timestamp
        ):
            continue
        confirmation.response_type = "NO_RESPONSE"
        confirmation.responded_at = None
        event.status = "ALARMING"
        event.updated_at = timestamp
        db.flush()
        alert = create_alert_for_event(
            db,
            event,
            level="FAMILY",
            now=timestamp,
            detail="语音询问超时无应答（自动）",
        )
        created.append((event, alert))
    if created:
        db.commit()
        for event, alert in created:
            db.refresh(event)
            db.refresh(alert)
    return created


def list_events(
    db: Session,
    *,
    status: str | None = None,
    elder_id: int | None = None,
    elder_ids: set[int] | None = None,
    limit: int = 100,
) -> list[FallEvent]:
    statement = select(FallEvent).order_by(FallEvent.detected_at.desc(), FallEvent.id.desc())
    if status is not None:
        statement = statement.where(FallEvent.status == status)
    if elder_id is not None:
        statement = statement.where(FallEvent.elder_id == elder_id)
    if elder_ids is not None:
        if not elder_ids:
            return []
        statement = statement.where(FallEvent.elder_id.in_(elder_ids))
    return list(db.scalars(statement.limit(max(1, min(limit, 500)))).all())


def event_detail_data(db: Session, event_id: int) -> dict[str, object]:
    """返回事件详情所需的关联对象，供接口层组装响应。"""
    event = require_event(db, event_id)
    confirmation = db.scalars(
        select(VoiceConfirmation).where(VoiceConfirmation.event_id == event.id)
    ).first()
    alerts = list(db.scalars(select(Alert).where(Alert.event_id == event.id).order_by(Alert.id)).all())
    orders = list(
        db.scalars(select(WorkOrder).where(WorkOrder.event_id == event.id).order_by(WorkOrder.id)).all()
    )
    reviews = list(
        db.scalars(
            select(EventReview).where(EventReview.event_id == event.id).order_by(EventReview.reviewed_at)
        ).all()
    )
    return {
        "event": event,
        "voice_confirmation": confirmation,
        "alerts": alerts,
        "work_order": orders[-1] if orders else None,
        "reviews": reviews,
    }
