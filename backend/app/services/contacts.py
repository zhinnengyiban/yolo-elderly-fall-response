"""紧急联系人管理：管理员维护，当前仅保存配置，不发送真实通知。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Contact, Elder
from app.schemas import ContactCreate, ContactUpdate
from app.services.common import ServiceError, require_actor, resolve_now


def _require_elder(db: Session, elder_id: int) -> Elder:
    elder = db.get(Elder, elder_id)
    if elder is None:
        raise ServiceError(f"老人档案 {elder_id} 不存在", 404, "ELDER_NOT_FOUND")
    return elder


def _require_contact(db: Session, contact_id: int) -> Contact:
    contact = db.get(Contact, contact_id)
    if contact is None:
        raise ServiceError(f"联系人 {contact_id} 不存在", 404, "CONTACT_NOT_FOUND")
    return contact


def _clean_relation(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def list_contacts(db: Session, elder_id: int, actor_id: int) -> list[Contact]:
    require_actor(db, actor_id, {"ADMIN"})
    _require_elder(db, elder_id)
    return list(
        db.scalars(
            select(Contact)
            .where(Contact.elder_id == elder_id)
            .order_by(Contact.priority, Contact.id)
        ).all()
    )


def create_contact(
    db: Session,
    elder_id: int,
    payload: ContactCreate,
    actor_id: int,
    now: datetime | None = None,
) -> Contact:
    timestamp = resolve_now(now)
    require_actor(db, actor_id, {"ADMIN"})
    elder = _require_elder(db, elder_id)
    name = payload.name.strip()
    phone = payload.phone.strip()
    if not name:
        raise ServiceError("联系人姓名不能为空", 422, "CONTACT_NAME_REQUIRED")
    if len(phone) < 5:
        raise ServiceError("联系人电话至少需要 5 个字符", 422, "CONTACT_PHONE_REQUIRED")
    contact = Contact(
        elder_id=elder.id,
        name=name,
        phone=phone,
        relation=_clean_relation(payload.relation),
        priority=payload.priority,
        notify_channel=payload.notify_channel,
        is_active=payload.is_active,
        created_at=timestamp,
    )
    db.add(contact)
    db.commit()
    db.refresh(contact)
    return contact


def update_contact(
    db: Session,
    contact_id: int,
    payload: ContactUpdate,
    actor_id: int,
) -> Contact:
    require_actor(db, actor_id, {"ADMIN"})
    contact = _require_contact(db, contact_id)
    updates = payload.model_dump(exclude_unset=True)
    for required in ("name", "phone", "priority", "notify_channel", "is_active"):
        if required in updates and updates[required] is None:
            raise ServiceError(f"字段 {required} 不能设为空", 422, "INVALID_CONTACT_FIELD")
    if "name" in updates:
        name = str(updates["name"]).strip()
        if not name:
            raise ServiceError("联系人姓名不能为空", 422, "CONTACT_NAME_REQUIRED")
        updates["name"] = name
    if "phone" in updates:
        phone = str(updates["phone"]).strip()
        if len(phone) < 5:
            raise ServiceError("联系人电话至少需要 5 个字符", 422, "CONTACT_PHONE_REQUIRED")
        updates["phone"] = phone
    if "relation" in updates:
        updates["relation"] = _clean_relation(updates["relation"])
    for field, value in updates.items():
        setattr(contact, field, value)
    db.commit()
    db.refresh(contact)
    return contact
