"""管理员账号管理：创建、修改角色/状态/密码，不允许删除账号。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User
from app.schemas import UserCreate, UserUpdate
from app.services.auth import hash_password
from app.services.common import ServiceError, require_actor, resolve_now


def _clean_phone(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def list_users(db: Session, actor_id: int) -> list[User]:
    require_actor(db, actor_id, {"ADMIN"})
    return list(db.scalars(select(User).order_by(User.id)).all())


def create_user(
    db: Session,
    payload: UserCreate,
    actor_id: int,
    now: datetime | None = None,
) -> User:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    username = payload.username.strip()
    display_name = payload.display_name.strip()
    if not display_name:
        raise ServiceError("显示名称不能为空", 422, "INVALID_USER_FIELD")
    if db.scalar(select(User).where(User.username == username)) is not None:
        raise ServiceError(f"用户名 {username} 已存在", 409, "USERNAME_TAKEN")
    user = User(
        username=username,
        display_name=display_name,
        role=payload.role,
        password_hash=hash_password(payload.password),
        phone=_clean_phone(payload.phone),
        is_active=1,
        created_at=timestamp,
        updated_at=timestamp,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ServiceError(f"用户名 {username} 已存在", 409, "USERNAME_TAKEN") from None
    db.refresh(user)
    return user


def update_user(
    db: Session,
    user_id: int,
    payload: UserUpdate,
    actor_id: int,
    now: datetime | None = None,
) -> User:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    user = db.get(User, user_id)
    if user is None:
        raise ServiceError(f"用户 {user_id} 不存在", 404, "USER_NOT_FOUND")
    updates = payload.model_dump(exclude_unset=True)
    if "display_name" in updates:
        value = updates["display_name"]
        if value is None or not str(value).strip():
            raise ServiceError("显示名称不能为空", 422, "INVALID_USER_FIELD")
        updates["display_name"] = str(value).strip()
    for required in ("role", "password", "is_active"):
        if required in updates and updates[required] is None:
            raise ServiceError(f"字段 {required} 不能设为空", 422, "INVALID_USER_FIELD")
    if "role" in updates and user.id == actor_id and updates["role"] != "ADMIN":
        raise ServiceError("不能修改当前登录管理员自己的角色", 409, "CANNOT_MODIFY_SELF_ADMIN")
    if "is_active" in updates and user.id == actor_id and not updates["is_active"]:
        raise ServiceError("不能停用当前登录管理员自己的账号", 409, "CANNOT_MODIFY_SELF_ADMIN")
    if "password" in updates:
        user.password_hash = hash_password(updates["password"])
    if "phone" in updates:
        user.phone = _clean_phone(updates["phone"])
    for field in ("display_name", "role", "is_active"):
        if field in updates:
            setattr(user, field, updates[field])
    user.updated_at = timestamp
    db.commit()
    db.refresh(user)
    return user
