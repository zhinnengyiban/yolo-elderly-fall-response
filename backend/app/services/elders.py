"""老人档案服务：按数据范围查询，管理员创建和修改核心字段。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Elder, User
from app.schemas import ElderCreate, ElderUpdate
from app.services.common import (
    ServiceError,
    accessible_elder_ids,
    ensure_elder_access,
    require_actor,
    resolve_now,
)


def _clean_optional(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def list_elders(db: Session, actor: User) -> list[Elder]:
    statement = select(Elder).order_by(Elder.id)
    allowed = accessible_elder_ids(db, actor)
    if allowed is not None:
        if not allowed:
            return []
        statement = statement.where(Elder.id.in_(allowed))
    return list(db.scalars(statement).all())


def get_elder(db: Session, elder_id: int, actor: User) -> Elder:
    elder = db.get(Elder, elder_id)
    if elder is None:
        raise ServiceError(f"老人档案 {elder_id} 不存在", 404, "ELDER_NOT_FOUND")
    ensure_elder_access(db, actor, elder.id)
    return elder


def create_elder(
    db: Session,
    payload: ElderCreate,
    actor_id: int,
    now: datetime | None = None,
) -> Elder:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    name = payload.name.strip()
    if not name:
        raise ServiceError("老人姓名不能为空", 422, "ELDER_NAME_REQUIRED")
    elder = Elder(
        name=name,
        gender=payload.gender,
        address=_clean_optional(payload.address),
        living_type=payload.living_type,
        is_active=1,
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(elder)
    db.commit()
    db.refresh(elder)
    return elder


def update_elder(
    db: Session,
    elder_id: int,
    payload: ElderUpdate,
    actor_id: int,
    now: datetime | None = None,
) -> Elder:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    elder = db.get(Elder, elder_id)
    if elder is None:
        raise ServiceError(f"老人档案 {elder_id} 不存在", 404, "ELDER_NOT_FOUND")
    updates = payload.model_dump(exclude_unset=True)
    for required in ("name", "is_active"):
        if required in updates and updates[required] is None:
            raise ServiceError(f"字段 {required} 不能设为空", 422, "INVALID_ELDER_FIELD")
    if "name" in updates:
        name = str(updates["name"]).strip()
        if not name:
            raise ServiceError("老人姓名不能为空", 422, "ELDER_NAME_REQUIRED")
        updates["name"] = name
    if "address" in updates:
        updates["address"] = _clean_optional(updates["address"])
    for field, value in updates.items():
        setattr(elder, field, value)
    elder.updated_at = timestamp
    db.commit()
    db.refresh(elder)
    return elder
