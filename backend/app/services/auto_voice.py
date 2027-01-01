"""跌倒事件创建后的自动语音询问后台任务。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.models import FallEvent, VoiceConfirmation
from app.services.common import ServiceError, utcnow
from app.services.voice_confirmation import (
    auto_confirm_event_by_voice,
    voice_dialog_busy,
)

logger = logging.getLogger(__name__)
_attempted_event_ids: set[int] = set()


def reset_auto_voice_state() -> None:
    """清空进程内的已尝试事件记录（用于测试和后台重新启动）。"""
    _attempted_event_ids.clear()


def pending_auto_voice_event_ids(db: Session, since: datetime) -> list[int]:
    """返回启动后新创建、仍等待回答且尚未过期的语音确认事件。"""
    statement = (
        select(FallEvent.id)
        .join(VoiceConfirmation, VoiceConfirmation.event_id == FallEvent.id)
        .where(
            FallEvent.status == "AWAITING_RESPONSE",
            VoiceConfirmation.response_type.is_(None),
            VoiceConfirmation.asked_at >= since,
            VoiceConfirmation.deadline_at > utcnow(),
        )
        .order_by(FallEvent.id)
    )
    return list(db.scalars(statement).all())


def auto_voice_scan_once(db: Session, since: datetime) -> list[int]:
    """对尚未尝试的待确认事件自动发起语音询问，返回本次尝试的事件 ID。"""
    if voice_dialog_busy():
        return []
    attempted: list[int] = []
    for event_id in pending_auto_voice_event_ids(db, since):
        if event_id in _attempted_event_ids:
            continue
        try:
            outcome = auto_confirm_event_by_voice(db, event_id)
        except ServiceError as exc:
            if exc.code == "VOICE_CONFIRMATION_BUSY":
                continue
            _attempted_event_ids.add(event_id)
            if exc.code not in {
                "INVALID_EVENT_STATUS",
                "VOICE_ALREADY_ANSWERED",
                "VOICE_CONFIRMATION_MISSING",
            }:
                logger.warning("自动语音确认失败（事件 %s）：%s", event_id, exc.message)
        except Exception:
            _attempted_event_ids.add(event_id)
            logger.exception("自动语音确认异常（事件 %s）", event_id)
        else:
            _attempted_event_ids.add(event_id)
            attempted.append(event_id)
            logger.info(
                "自动语音确认完成：事件 %s，结果=%s，文本=%s",
                event_id,
                outcome.response_type or "未识别",
                outcome.transcript or "",
            )
        finally:
            db.rollback()
    return attempted


def auto_voice_check(since: datetime) -> list[int]:
    """独立数据库会话执行一次扫描，供后台任务线程调用。"""
    with SessionLocal() as db:
        return auto_voice_scan_once(db, since)


async def auto_voice_loop(interval_seconds: float, since: datetime) -> None:
    """事件创建后自动询问；检查间隔默认 0.25 秒。"""
    while True:
        try:
            await asyncio.to_thread(auto_voice_check, since)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("自动语音后台扫描失败，下一轮继续")
        await asyncio.sleep(interval_seconds)
