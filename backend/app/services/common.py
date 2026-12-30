"""服务层公共工具与业务异常。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Alert, ElderGuardian, FallEvent, User, WorkOrder
from app.timeutils import to_naive_utc, utcnow


class ServiceError(Exception):
    """业务规则不允许的操作。

    Attributes:
        message: 面向用户的错误说明。
        status_code: 建议的 HTTP 状态码。
        code: 稳定的错误码，便于前端和测试判断。
    """

    def __init__(self, message: str, status_code: int = 409, code: str = "BUSINESS_ERROR") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


def resolve_now(now: datetime | None = None) -> datetime:
    """使用调用方提供的时间（测试/模拟）或当前 UTC 时间。"""
    return to_naive_utc(now) or utcnow()


def require_event(db: Session, event_id: int) -> FallEvent:
    event = db.get(FallEvent, event_id)
    if event is None:
        raise ServiceError(f"事件 {event_id} 不存在", 404, "EVENT_NOT_FOUND")
    return event


def require_alert(db: Session, alert_id: int) -> Alert:
    alert = db.get(Alert, alert_id)
    if alert is None:
        raise ServiceError(f"告警 {alert_id} 不存在", 404, "ALERT_NOT_FOUND")
    return alert


def require_order(db: Session, order_id: int) -> WorkOrder:
    order = db.get(WorkOrder, order_id)
    if order is None:
        raise ServiceError(f"工单 {order_id} 不存在", 404, "ORDER_NOT_FOUND")
    return order


def require_actor(db: Session, actor_id: int, roles: set[str] | None = None) -> User:
    """检查操作人存在、启用且角色允许。"""
    actor = db.get(User, actor_id)
    if actor is None:
        raise ServiceError(f"用户 {actor_id} 不存在", 404, "USER_NOT_FOUND")
    if not actor.is_active:
        raise ServiceError(f"用户 {actor.username} 已停用", 403, "USER_DISABLED")
    if roles is not None and actor.role not in roles:
        raise ServiceError(
            f"用户 {actor.username} 的角色 {actor.role} 无权执行该操作",
            403,
            "FORBIDDEN_ROLE",
        )
    return actor


def accessible_elder_ids(db: Session, actor: User) -> set[int] | None:
    """返回账号可访问的老人 ID 集合；None 表示不限制（管理员/社区人员）。

    家属账号只拿到 elder_guardians 中明确绑定的老人，没有绑定则返回空集合。
    """
    if actor.role in {"ADMIN", "COMMUNITY"}:
        return None
    if actor.role != "FAMILY":
        return set()
    return set(
        db.scalars(select(ElderGuardian.elder_id).where(ElderGuardian.user_id == actor.id)).all()
    )


def ensure_elder_access(db: Session, actor: User, elder_id: int) -> None:
    """检查账号是否可访问指定老人的数据，不通过时抛出 403。"""
    allowed = accessible_elder_ids(db, actor)
    if allowed is not None and elder_id not in allowed:
        raise ServiceError("当前账号无权访问该老人的数据", 403, "FORBIDDEN_DATA")
