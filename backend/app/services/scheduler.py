"""后台超时调度：语音无应答自动告警，家属接警超时自动升级社区。"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.services.alerts import escalate_overdue
from app.services.detection_sessions import recover_stale_sessions
from app.services.events import check_voice_timeouts
from app.services.notifications import process_notification_outbox

logger = logging.getLogger(__name__)


def run_timeout_scan(db: Session, now: datetime | None = None) -> dict[str, int]:
    """执行一次扫描，供调度器和测试共用。"""
    timed_out = check_voice_timeouts(db, now)
    escalated = escalate_overdue(db, now)
    stale_sessions = recover_stale_sessions(db, now)
    notifications = process_notification_outbox(db, now)
    return {
        "voice_timeouts": len(timed_out),
        "alerts_escalated": len(escalated),
        "sessions_expired": len(stale_sessions),
        "notifications_sent": notifications["sent"],
        "notifications_retrying": notifications["retrying"],
        "notifications_failed": notifications["failed"],
    }


def scan_once() -> dict[str, int]:
    """在独立会话中扫描一次，供后台线程执行。"""
    with SessionLocal() as db:
        return run_timeout_scan(db)


async def scheduler_loop(interval_seconds: float) -> None:
    """FastAPI 启动时运行的后台循环；进程退出时由 lifespan 取消。"""
    while True:
        try:
            result = await asyncio.to_thread(scan_once)
            if (
                result["voice_timeouts"]
                or result["alerts_escalated"]
                or result["sessions_expired"]
                or result["notifications_sent"]
                or result["notifications_retrying"]
                or result["notifications_failed"]
            ):
                logger.info(
                    "超时扫描完成：语音超时 %s 条，告警升级 %s 条，检测会话心跳超时 %s 条，"
                    "通知发送 %s 条、重试 %s 条、失败 %s 条",
                    result["voice_timeouts"],
                    result["alerts_escalated"],
                    result["sessions_expired"],
                    result["notifications_sent"],
                    result["notifications_retrying"],
                    result["notifications_failed"],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("后台超时扫描失败，下一轮继续")
        await asyncio.sleep(interval_seconds)
