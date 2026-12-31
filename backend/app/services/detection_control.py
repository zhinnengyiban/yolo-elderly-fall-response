"""前端摄像头启停：由后端启动、跟踪和停止本机检测工作进程。

当前实现面向本机单机演示：每个摄像头最多由一个后端进程管理，
进程句柄保存在内存中；后端关闭时会停止其管理的全部检测进程。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import (
    DETECTION_API_URL,
    DETECTION_CONTROL_ENABLED,
    DETECTION_NO_SNAPSHOT,
    DETECTION_PREVIEW_ENABLED,
    DETECTION_PREVIEW_INTERVAL_SECONDS,
    DETECTION_PREVIEW_TTL_SECONDS,
    DETECTION_STOP_TIMEOUT_SECONDS,
    DETECTION_WORKER_CROP,
    DETECTION_WORKER_HEARTBEAT_SECONDS,
    DETECTION_WORKER_STRIDE,
    DETECTION_WORKER_TOKEN_MINUTES,
)
from app.database import SessionLocal
from app.models import Camera, DetectionSession, User
from app.services.auth import create_access_token
from app.services.common import ServiceError, require_actor
from app.services.detection_sessions import ACTIVE_SESSION_STATUSES
from app.timeutils import utcnow

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
WORKER_SCRIPT = PROJECT_ROOT / "scripts" / "detection_worker.py"
LOG_DIR = PROJECT_ROOT / "backend" / "data" / "logs"
CONTROL_DIR = PROJECT_ROOT / "backend" / "data" / "detection-control"


@dataclass
class _ManagedProcess:
    camera_id: int
    process: subprocess.Popen
    log_path: Path
    stop_file: Path
    started_at: float
    started_by: int
    stopping: bool = False


_managed: dict[int, _ManagedProcess] = {}
_last_errors: dict[int, str] = {}
_preview_frames: dict[int, tuple[bytes, float]] = {}
_lock = threading.RLock()
PREVIEW_MAX_FRAME_BYTES = 2_000_000


def _read_log_tail(path: Path, max_chars: int = 3000) -> str:
    """读取日志末尾，用于把启动失败原因反馈到前端。"""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(size - max_chars * 4, 0))
            data = handle.read()
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")[-max_chars:]


def _error_summary(path: Path, returncode: int | None = None) -> str:
    lines = [line.strip() for line in _read_log_tail(path).splitlines() if line.strip()]
    if lines:
        return lines[-1][:300]
    if returncode is not None:
        return f"检测进程异常退出（退出码 {returncode}）"
    return "检测进程异常退出"


def _active_session(db: Session, camera_id: int) -> DetectionSession | None:
    return db.scalar(
        select(DetectionSession)
        .where(
            DetectionSession.camera_id == camera_id,
            DetectionSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
        .order_by(DetectionSession.id.desc())
        .limit(1)
    )


def _finish_active_sessions(db: Session, camera_id: int, message: str) -> None:
    """后端收尾：停止工作进程后，把仍遗留的活动会话结束并把摄像头置离线。"""
    timestamp = utcnow()
    sessions = list(
        db.scalars(
            select(DetectionSession).where(
                DetectionSession.camera_id == camera_id,
                DetectionSession.status.in_(ACTIVE_SESSION_STATUSES),
            )
        ).all()
    )
    for session in sessions:
        session.status = "STOPPED"
        session.stopped_at = timestamp
        session.error_message = message
    db.flush()
    still_active = db.scalar(
        select(DetectionSession.id)
        .where(
            DetectionSession.camera_id == camera_id,
            DetectionSession.status.in_(ACTIVE_SESSION_STATUSES),
        )
        .limit(1)
    )
    camera = db.get(Camera, camera_id)
    if still_active is None and camera is not None and camera.status == "ONLINE":
        camera.status = "OFFLINE"
        camera.updated_at = timestamp
    db.commit()


def _refresh_process_locked(camera_id: int) -> _ManagedProcess | None:
    """清理已经退出的工作进程；调用方必须持有 _lock。"""
    managed = _managed.get(camera_id)
    if managed is None:
        return None
    returncode = managed.process.poll()
    if returncode is None:
        return managed
    _managed.pop(camera_id, None)
    clear_preview_frame(camera_id)
    if not managed.stopping and returncode != 0:
        _last_errors[camera_id] = _error_summary(managed.log_path, returncode)
    try:
        managed.stop_file.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def store_preview_frame(camera_id: int, data: bytes) -> None:
    """保存检测工作进程上传的最新 JPEG 帧（每个摄像头仅保留一帧）。"""
    if not DETECTION_PREVIEW_ENABLED:
        raise ServiceError("实时摄像头画面未启用", 409, "PREVIEW_DISABLED")
    if not data or len(data) > PREVIEW_MAX_FRAME_BYTES or not data.startswith(b"\xff\xd8"):
        raise ServiceError("无效的 JPEG 预览帧", 400, "INVALID_PREVIEW_FRAME")
    with _lock:
        _preview_frames[camera_id] = (data, time.monotonic())


def get_preview_frame(camera_id: int) -> bytes | None:
    """返回未过期的最近一帧；工作进程停止或超时后不再返回旧画面。"""
    if not DETECTION_PREVIEW_ENABLED:
        return None
    with _lock:
        item = _preview_frames.get(camera_id)
        if item is None:
            return None
        data, captured_at = item
        if time.monotonic() - captured_at > DETECTION_PREVIEW_TTL_SECONDS:
            _preview_frames.pop(camera_id, None)
            return None
        return data


def clear_preview_frame(camera_id: int) -> None:
    with _lock:
        _preview_frames.pop(camera_id, None)


def detection_runtime(db: Session, camera: Camera) -> dict[str, object]:
    """返回摄像头检测状态、错误说明和活动会话，供管理员界面展示。"""
    with _lock:
        managed = _refresh_process_locked(camera.id)
        active = _active_session(db, camera.id)
        error = _last_errors.get(camera.id)
        if managed is not None:
            if managed.stopping:
                state = "STOPPING"
            elif active is not None:
                state = "RUNNING"
            else:
                state = "STARTING"
            error = None
        elif active is not None:
            state = "EXTERNAL"
        elif camera.status == "DISABLED":
            state = "DISABLED"
        elif error:
            state = "FAILED"
        else:
            state = "STOPPED"
        return {
            "state": state,
            "error": error if state == "FAILED" else None,
            "session_id": active.id if active is not None else None,
        }


def _worker_command(camera_id: int) -> list[str]:
    command = [
        sys.executable,
        str(WORKER_SCRIPT),
        "--camera-id",
        str(camera_id),
        "--crop",
        DETECTION_WORKER_CROP,
        "--stride",
        str(DETECTION_WORKER_STRIDE),
        "--heartbeat-interval-seconds",
        str(DETECTION_WORKER_HEARTBEAT_SECONDS),
        "--api-url",
        DETECTION_API_URL,
    ]
    if DETECTION_NO_SNAPSHOT:
        command.append("--no-snapshot")
    return command


def start_detection(db: Session, camera_id: int, actor: User) -> Camera:
    """为摄像头启动一个本机检测工作进程；进程稍后自行登记检测会话。"""
    if not DETECTION_CONTROL_ENABLED:
        raise ServiceError("前端摄像头控制未启用", 409, "DETECTION_CONTROL_DISABLED")
    require_actor(db, actor.id, {"ADMIN"})
    camera = db.get(Camera, camera_id)
    if camera is None:
        raise ServiceError(f"摄像头 {camera_id} 不存在", 404, "CAMERA_NOT_FOUND")
    if camera.status == "DISABLED":
        raise ServiceError("摄像头已停用，不能启动检测", 409, "CAMERA_DISABLED")
    if not (camera.stream_url or "").strip():
        raise ServiceError(
            "摄像头未配置视频源，不能启动检测", 409, "CAMERA_STREAM_NOT_CONFIGURED"
        )
    if DETECTION_WORKER_CROP not in {"full", "right-half"}:
        raise ServiceError("检测工作进程裁剪配置无效", 500, "DETECTION_CONFIG_INVALID")
    if DETECTION_WORKER_STRIDE <= 0:
        raise ServiceError("检测工作进程步长配置无效", 500, "DETECTION_CONFIG_INVALID")
    if not WORKER_SCRIPT.is_file():
        raise ServiceError("未找到检测工作进程脚本", 500, "DETECTION_START_FAILED")

    with _lock:
        _refresh_process_locked(camera_id)
        if _managed.get(camera_id) is not None:
            raise ServiceError("该摄像头的检测已经在运行", 409, "CAMERA_ALREADY_RUNNING")
        if _active_session(db, camera_id) is not None:
            raise ServiceError(
                "该摄像头已有检测会话在运行；如果检测是手动启动的，"
                "请先在终端停止，或等待心跳超时后再试",
                409,
                "CAMERA_ALREADY_RUNNING",
            )

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        CONTROL_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / f"detection-camera-{camera_id}.log"
        stop_file = CONTROL_DIR / f"camera-{camera_id}-{uuid.uuid4().hex}.stop"
        token = create_access_token(actor, expire_minutes=DETECTION_WORKER_TOKEN_MINUTES)
        command = _worker_command(camera_id)
        env = os.environ.copy()
        env["FALL_DETECTION_API_TOKEN"] = token
        env["FALL_DETECTION_STOP_FILE"] = str(stop_file)
        env["FALL_DETECTION_PREVIEW_ENABLED"] = "1" if DETECTION_PREVIEW_ENABLED else "0"
        env["FALL_DETECTION_PREVIEW_INTERVAL_SECONDS"] = str(
            DETECTION_PREVIEW_INTERVAL_SECONDS
        )
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        creation_kwargs: dict[str, object] = {}
        if os.name == "nt":
            creation_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            creation_kwargs["start_new_session"] = True
        try:
            with log_path.open("ab") as log:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                log.write(
                    f"\n=== {stamp} 启动摄像头 {camera_id} 检测 ===\n".encode("utf-8")
                )
                log.flush()
                process = subprocess.Popen(
                    command,
                    cwd=PROJECT_ROOT,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    **creation_kwargs,
                )
        except OSError as exc:
            message = f"无法启动检测进程：{exc}"
            _last_errors[camera_id] = message
            raise ServiceError(message, 500, "DETECTION_START_FAILED") from exc

        clear_preview_frame(camera_id)
        _managed[camera_id] = _ManagedProcess(
            camera_id=camera_id,
            process=process,
            log_path=log_path,
            stop_file=stop_file,
            started_at=time.monotonic(),
            started_by=actor.id,
        )
        _last_errors.pop(camera_id, None)
        return camera


def stop_detection(db: Session, camera_id: int, actor: User) -> bool:
    """停止由后端管理的检测进程；返回是否确实停止了进程。"""
    require_actor(db, actor.id, {"ADMIN"})
    if db.get(Camera, camera_id) is None:
        raise ServiceError(f"摄像头 {camera_id} 不存在", 404, "CAMERA_NOT_FOUND")
    with _lock:
        _refresh_process_locked(camera_id)
        managed = _managed.get(camera_id)
        if managed is None:
            db.rollback()
            if _active_session(db, camera_id) is not None:
                raise ServiceError(
                    "该摄像头正在由外部进程检测，前端无法停止；"
                    "请在运行该进程的终端按 Ctrl+C",
                    409,
                    "EXTERNAL_DETECTION_RUNNING",
                )
            return False
        if managed.stopping:
            raise ServiceError("该摄像头的检测正在停止，请稍候", 409, "DETECTION_STOPPING")

        managed.stopping = True
        stop_file = managed.stop_file
        # 先结束本请求的只读事务，避免工作进程最后一次会话上报被 SQLite 读事务拖住。
        db.rollback()
        try:
            stop_file.parent.mkdir(parents=True, exist_ok=True)
            stop_file.write_text("stop", encoding="utf-8")
        except OSError as exc:
            managed.stopping = False
            raise ServiceError("无法通知检测进程停止", 500, "DETECTION_STOP_FAILED") from exc

        process = managed.process
        forced = False
        try:
            process.wait(timeout=DETECTION_STOP_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            forced = True
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        _managed.pop(camera_id, None)
        clear_preview_frame(camera_id)
        try:
            stop_file.unlink(missing_ok=True)
        except OSError:
            pass

        db.rollback()
        message = (
            "检测进程未能在时限内响应停止请求，已由后端强制结束"
            if forced
            else "检测进程已停止，后端收尾结束遗留会话"
        )
        _finish_active_sessions(db, camera_id, message)
        _last_errors.pop(camera_id, None)
        return True


def shutdown_detection_processes(timeout_seconds: float = 5.0) -> None:
    """后端退出时停止其管理的检测进程，并收尾遗留会话。"""
    with _lock:
        items = list(_managed.items())
        if not items:
            return
        for _, managed in items:
            managed.stopping = True
    for _, managed in items:
        try:
            managed.stop_file.parent.mkdir(parents=True, exist_ok=True)
            managed.stop_file.write_text("stop", encoding="utf-8")
        except OSError:
            pass
    for _, managed in items:
        try:
            managed.process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            managed.process.terminate()
            try:
                managed.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                managed.process.kill()
        except OSError:
            pass
    try:
        with SessionLocal() as db:
            for camera_id, managed in items:
                _finish_active_sessions(db, camera_id, "后端服务关闭，检测工作进程已停止")
                try:
                    managed.stop_file.unlink(missing_ok=True)
                except OSError:
                    pass
    except Exception:
        logger.exception("收尾后端管理的检测会话失败")
    with _lock:
        for camera_id, _ in items:
            _managed.pop(camera_id, None)
            clear_preview_frame(camera_id)
