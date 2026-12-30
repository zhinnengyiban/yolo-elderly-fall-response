"""老人-家属监护关系管理：只有管理员可以增删查。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Elder, ElderGuardian, User
from app.schemas import GuardianCreate
from app.services.common import ServiceError, require_actor, resolve_now


def _require_elder(db: Session, elder_id: int) -> Elder:
    elder = db.get(Elder, elder_id)
    if elder is None:
        raise ServiceError(f"老人档案 {elder_id} 不存在", 404, "ELDER_NOT_FOUND")
    return elder


def _guardian_data(link: ElderGuardian, user: User) -> dict[str, Any]:
    return {
        "id": link.id,
        "elder_id": link.elder_id,
        "user_id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "relation": link.relation,
        "is_primary": link.is_primary,
        "created_at": link.created_at,
    }


def list_guardians(db: Session, elder_id: int, actor_id: int) -> list[dict[str, Any]]:
    require_actor(db, actor_id, {"ADMIN"})
    _require_elder(db, elder_id)
    rows = db.execute(
        select(ElderGuardian, User)
        .join(User, User.id == ElderGuardian.user_id)
        .where(ElderGuardian.elder_id == elder_id)
        .order_by(ElderGuardian.is_primary.desc(), ElderGuardian.id)
    ).all()
    return [_guardian_data(link, user) for link, user in rows]


def add_guardian(
    db: Session,
    elder_id: int,
    payload: GuardianCreate,
    actor_id: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """新增或更新监护关系；指定为主要联系人时，会取消该老人的其他主要标记。"""
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    elder = _require_elder(db, elder_id)
    target = require_actor(db, payload.user_id, {"FAMILY"})
    relation = payload.relation.strip() if payload.relation and payload.relation.strip() else None
    links = list(
        db.scalars(select(ElderGuardian).where(ElderGuardian.elder_id == elder.id)).all()
    )
    existing = next((link for link in links if link.user_id == target.id), None)
    if payload.is_primary:
        for link in links:
            link.is_primary = 0
    if existing is None:
        link = ElderGuardian(
            elder_id=elder.id,
            user_id=target.id,
            relation=relation,
            is_primary=1 if payload.is_primary else 0,
            created_at=timestamp,
        )
        db.add(link)
        db.flush()
    else:
        link = existing
        link.relation = relation
        link.is_primary = 1 if payload.is_primary else 0
    db.commit()
    db.refresh(link)
    db.refresh(target)
    return _guardian_data(link, target)


def remove_guardian(db: Session, elder_id: int, user_id: int, actor_id: int) -> None:
    require_actor(db, actor_id, {"ADMIN"})
    _require_elder(db, elder_id)
    link = db.scalar(
        select(ElderGuardian).where(
            ElderGuardian.elder_id == elder_id,
            ElderGuardian.user_id == user_id,
        )
    )
    if link is None:
        raise ServiceError("该监护关系不存在", 404, "GUARDIAN_NOT_FOUND")
    db.delete(link)
    db.commit()
