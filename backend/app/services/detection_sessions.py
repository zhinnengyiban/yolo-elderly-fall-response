"""检测会话：工作进程登记、周期性心跳、结束和超时恢复。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import SCHEDULER_SESSION_HEARTBEAT_TIMEOUT_SECONDS
from app.models import Camera, DetectionSession
from app.schemas import (
    DetectionSessionCreate,
    DetectionSessionHeartbeat,
    DetectionSessionStop,
)
from app.services.common import ServiceError, require_actor, resolve_now

ACTIVE_SESSION_STATUSES = {"STARTING", "RUNNING"}


def _require_session(db: Session, session_id: int) -> DetectionSession:
    session = db.get(DetectionSession, session_id)
    if session is None:
        raise ServiceError(f"检测会话 {session_id} 不存在", 404, "SESSION_NOT_FOUND")
    return session


def _active_session_exists(db: Session, camera_id: int) -> bool:
    session = db.scalar(
        select(DetectionSession)
        .where(
            DetectionSession.camera_id == camera_id,
            DetectionSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
        .limit(1)
    )
    return session is not None


def list_sessions(
    db: Session,
    actor_id: int,
    *,
    camera_id: int | None = None,
    status: str | None = None,
    limit: int = 100,
) -> list[DetectionSession]:
    require_actor(db, actor_id, {"ADMIN"})
    statement = select(DetectionSession).order_by(
        DetectionSession.started_at.desc(), DetectionSession.id.desc()
    )
    if camera_id is not None:
        statement = statement.where(DetectionSession.camera_id == camera_id)
    if status is not None:
        statement = statement.where(DetectionSession.status == status)
    return list(db.scalars(statement.limit(max(1, min(limit, 500)))).all())


def create_session(
    db: Session,
    payload: DetectionSessionCreate,
    actor_id: int,
    now: datetime | None = None,
) -> DetectionSession:
    """登记检测会话并把摄像头标记为在线。"""
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    camera = db.get(Camera, payload.camera_id)
    if camera is None:
        raise ServiceError(f"摄像头 {payload.camera_id} 不存在", 404, "CAMERA_NOT_FOUND")
    if camera.status == "DISABLED":
        raise ServiceError("摄像头已停用，不能创建检测会话", 409, "CAMERA_DISABLED")
    session = DetectionSession(
        camera_id=camera.id,
        source_type=payload.source_type,
        source_path=(payload.source_path or "").strip() or None,
        status="RUNNING",
        started_at=timestamp,
        heartbeat_at=timestamp,
    )
    camera.status = "ONLINE"
    camera.updated_at = timestamp
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def heartbeat_session(
    db: Session,
    session_id: int,
    payload: DetectionSessionHeartbeat,
    actor_id: int,
    now: datetime | None = None,
) -> DetectionSession:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    session = _require_session(db, session_id)
    if session.status not in ACTIVE_SESSION_STATUSES:
        raise ServiceError(
            f"检测会话当前状态 {session.status} 不能接收心跳", 409, "INVALID_SESSION_STATUS"
        )
    session.heartbeat_at = timestamp
    if payload.fps is not None:
        session.fps = payload.fps
    if payload.avg_inference_ms is not None:
        session.avg_inference_ms = payload.avg_inference_ms
    db.commit()
    db.refresh(session)
    return session


def stop_session(
    db: Session,
    session_id: int,
    payload: DetectionSessionStop,
    actor_id: int,
    now: datetime | None = None,
) -> DetectionSession:
    """结束会话；该摄像头没有其他活动会话时恢复为 OFFLINE。"""
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    session = _require_session(db, session_id)
    if session.status not in ACTIVE_SESSION_STATUSES:
        raise ServiceError(
            f"检测会话当前状态 {session.status} 不能结束", 409, "INVALID_SESSION_STATUS"
        )
    session.status = payload.status
    session.stopped_at = timestamp
    if payload.fps is not None:
        session.fps = payload.fps
    if payload.avg_inference_ms is not None:
        session.avg_inference_ms = payload.avg_inference_ms
    if payload.error_message and payload.error_message.strip():
        session.error_message = payload.error_message.strip()
    db.flush()
    if not _active_session_exists(db, session.camera_id):
        camera = db.get(Camera, session.camera_id)
        if camera is not None and camera.status == "ONLINE":
            camera.status = "OFFLINE"
            camera.updated_at = timestamp
    db.commit()
    db.refresh(session)
    return session


def recover_stale_sessions(
    db: Session,
    now: datetime | None = None,
    timeout_seconds: int | None = None,
) -> list[DetectionSession]:
    """把心跳超时的活动会话标记为 FAILED，并在无其他会话时把摄像头置为离线。"""
    timestamp = resolve_now(now)
    timeout = (
        SCHEDULER_SESSION_HEARTBEAT_TIMEOUT_SECONDS
        if timeout_seconds is None
        else timeout_seconds
    )
    if timeout <= 0:
        return []
    cutoff = timestamp - timedelta(seconds=timeout)
    sessions = list(
        db.scalars(
            select(DetectionSession).where(
                DetectionSession.status.in_(ACTIVE_SESSION_STATUSES),
                DetectionSession.heartbeat_at.is_not(None),
                DetectionSession.heartbeat_at <= cutoff,
            )
        ).all()
    )
    if not sessions:
        return []
    affected_cameras: set[int] = set()
    for session in sessions:
        session.status = "FAILED"
        session.stopped_at = timestamp
        session.error_message = f"心跳超时：超过 {timeout} 秒未收到检测工作进程心跳"
        affected_cameras.add(session.camera_id)
    db.flush()
    for camera_id in affected_cameras:
        if not _active_session_exists(db, camera_id):
            camera = db.get(Camera, camera_id)
            if camera is not None and camera.status == "ONLINE":
                camera.status = "OFFLINE"
                camera.updated_at = timestamp
    db.commit()
    for session in sessions:
        db.refresh(session)
    return sessions
