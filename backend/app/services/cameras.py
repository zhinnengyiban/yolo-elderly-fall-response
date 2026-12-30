"""摄像头点位档案服务：按数据权限列出，管理员负责创建和修改。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Camera, Elder, User
from app.schemas import CameraCreate, CameraUpdate
from app.services.common import ServiceError, accessible_elder_ids, require_actor, resolve_now


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _require_elder(db: Session, elder_id: int) -> Elder:
    elder = db.get(Elder, elder_id)
    if elder is None or not elder.is_active:
        raise ServiceError(f"老人档案 {elder_id} 不存在或已停用", 404, "ELDER_NOT_FOUND")
    return elder


def _require_camera(db: Session, camera_id: int) -> Camera:
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise ServiceError(f"摄像头 {camera_id} 不存在", 404, "CAMERA_NOT_FOUND")
    return camera


def list_cameras(db: Session, actor: User, elder_id: int | None = None) -> list[Camera]:
    """列出账号可访问的摄像头；家属只看到已绑定老人的点位。"""
    statement = select(Camera).order_by(Camera.elder_id, Camera.id)
    if elder_id is not None:
        statement = statement.where(Camera.elder_id == elder_id)
    allowed = accessible_elder_ids(db, actor)
    if allowed is not None:
        if not allowed:
            return []
        statement = statement.where(Camera.elder_id.in_(allowed))
    return list(db.scalars(statement).all())


def create_camera(
    db: Session,
    payload: CameraCreate,
    actor_id: int,
    now: datetime | None = None,
) -> Camera:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    elder = _require_elder(db, payload.elder_id)
    name = payload.name.strip()
    if not name:
        raise ServiceError("摄像头名称不能为空", 422, "CAMERA_NAME_REQUIRED")
    camera = Camera(
        elder_id=elder.id,
        name=name,
        room_type=payload.room_type,
        stream_url=_clean_optional(payload.stream_url),
        privacy_masked=payload.privacy_masked,
        risk_zones=_clean_optional(payload.risk_zones),
        status=payload.status,
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(camera)
    db.commit()
    db.refresh(camera)
    return camera


def update_camera(
    db: Session,
    camera_id: int,
    payload: CameraUpdate,
    actor_id: int,
    now: datetime | None = None,
) -> Camera:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    camera = _require_camera(db, camera_id)
    updates = payload.model_dump(exclude_unset=True)
    for required in ("elder_id", "name", "privacy_masked", "status"):
        if required in updates and updates[required] is None:
            raise ServiceError(f"字段 {required} 不能设为空", 422, "INVALID_CAMERA_FIELD")
    if "elder_id" in updates:
        updates["elder_id"] = _require_elder(db, updates["elder_id"]).id
    if "name" in updates:
        name = updates["name"].strip()
        if not name:
            raise ServiceError("摄像头名称不能为空", 422, "CAMERA_NAME_REQUIRED")
        updates["name"] = name
    for field in ("stream_url", "risk_zones"):
        if field in updates:
            updates[field] = _clean_optional(updates[field])
    for field, value in updates.items():
        setattr(camera, field, value)
    camera.updated_at = timestamp
    db.commit()
    db.refresh(camera)
    return camera
