"""本机语音确认：Windows 中文语音播报、固定短语识别和事件语音结果提交。"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.models import Alert, FallEvent
from app.schemas import VoiceResponseIn
from app.services.common import ServiceError, require_actor
from app.services.events import extend_voice_confirmation, submit_voice_response

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
VOICE_SCRIPT = PROJECT_ROOT / "scripts" / "voice_confirm.ps1"
VOICE_CONFIG = PROJECT_ROOT / "scripts" / "voice_confirm_config.json"
VOICE_DIALOG_TIMEOUT_SECONDS = 35.0
_voice_lock = threading.Lock()


@dataclass(frozen=True)
class VoiceDialogResult:
    success: bool
    transcript: str | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class VoiceConfirmationOutcome:
    understood: bool
    message: str
    response_type: str | None = None
    transcript: str | None = None
    confidence: float | None = None
    event: FallEvent | None = None
    alert: Alert | None = None


def load_voice_config(config_path: Path | None = None) -> dict[str, Any]:
    path = VOICE_CONFIG if config_path is None else config_path
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ServiceError(
            "语音确认配置不存在或格式错误", 503, "VOICE_ENGINE_UNAVAILABLE"
        ) from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("phrases"), list):
        raise ServiceError("语音确认配置格式错误", 503, "VOICE_ENGINE_UNAVAILABLE")
    return payload


def classify_voice_transcript(
    transcript: str | None,
    confidence: float | None,
    config: dict[str, Any] | None = None,
) -> tuple[str | None, str]:
    """把固定短语语法的识别文本映射为 SAFE/HELP。

    返回 (response_type, 面向用户的提示)；未通过阈值或不认识时 response_type 为 None。
    """
    text = (transcript or "").strip().strip("。！？，,.!? ")
    if not text:
        return None, "没有听到有效回答，请靠近麦克风后重试。"
    voice_config = load_voice_config() if config is None else config
    threshold = float(voice_config.get("min_confidence", 0.0))
    if confidence is not None and confidence < threshold:
        return None, f"听到“{text}”，但识别置信度不足，请重试或使用页面按钮。"
    mapping = {
        str(item.get("text", "")).strip(): str(item.get("response_type", ""))
        for item in voice_config["phrases"]
        if isinstance(item, dict)
    }
    response_type = mapping.get(text)
    if response_type not in {"SAFE", "HELP"}:
        return None, "没有识别到有效回答，请说“救命”或“我没事”，也可以使用页面按钮。"
    return response_type, ""


def _powershell_executable() -> str:
    candidate = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    if candidate.is_file():
        return str(candidate)
    found = shutil.which("powershell.exe") or shutil.which("powershell")
    if found:
        return found
    raise ServiceError(
        "语音确认需要 Windows PowerShell，当前环境不可用", 503, "VOICE_ENGINE_UNAVAILABLE"
    )


def run_voice_dialog(audio_path: str | None = None) -> VoiceDialogResult:
    """播报中文询问并采集默认麦克风，返回固定短语识别结果。

    调用方 confirm_event_by_voice 已持有全局语音锁，本函数不再加锁。
    """
    if sys.platform != "win32":
        raise ServiceError("语音确认目前仅支持 Windows 本机", 503, "VOICE_ENGINE_UNAVAILABLE")
    if not VOICE_SCRIPT.is_file() or not VOICE_CONFIG.is_file():
        raise ServiceError("语音确认组件文件缺失", 503, "VOICE_ENGINE_UNAVAILABLE")
    powershell = _powershell_executable()
    with tempfile.TemporaryDirectory(prefix="fall-voice-") as temp_dir:
        output_path = Path(temp_dir) / "result.json"
        command = [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(VOICE_SCRIPT),
            "-ConfigPath",
            str(VOICE_CONFIG),
            "-OutputPath",
            str(output_path),
        ]
        if audio_path:
            command.extend(["-AudioPath", audio_path])
        try:
            completed = subprocess.run(
                command,
                cwd=PROJECT_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=VOICE_DIALOG_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            logger.warning("语音对话超时")
            raise ServiceError("语音确认超时，请重试", 504, "VOICE_DIALOG_TIMEOUT") from exc
        except OSError as exc:
            logger.warning("无法启动语音脚本：%s", exc)
            raise ServiceError(
                "无法启动语音确认组件", 503, "VOICE_ENGINE_UNAVAILABLE"
            ) from exc
        raw = ""
        if output_path.is_file():
            raw = output_path.read_text(encoding="utf-8-sig")
        if not raw:
            logger.warning(
                "语音脚本未返回结果 stdout=%s stderr=%s",
                completed.stdout[-1000:],
                completed.stderr[-1000:],
            )
            raise ServiceError(
                "语音识别组件未返回结果，请检查 Windows 中文语音组件",
                503,
                "VOICE_ENGINE_UNAVAILABLE",
            )
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.warning("语音脚本结果无法解析：%s", raw[:1000])
            raise ServiceError(
                "语音识别结果格式错误", 503, "VOICE_ENGINE_UNAVAILABLE"
            ) from exc
        if payload.get("error"):
            logger.warning(
                "语音脚本失败：%s stderr=%s", payload["error"], completed.stderr[-1000:]
            )
            raise ServiceError(
                "语音设备不可用，请检查麦克风、扬声器和 Windows 中文语音组件",
                503,
                "VOICE_ENGINE_UNAVAILABLE",
            )
        confidence_value = payload.get("confidence")
        try:
            confidence = None if confidence_value is None else float(confidence_value)
        except (TypeError, ValueError):
            confidence = None
        transcript = payload.get("transcript")
        return VoiceDialogResult(
            success=bool(payload.get("success")),
            transcript=str(transcript) if transcript else None,
            confidence=confidence,
        )


def voice_dialog_busy() -> bool:
    """当前是否已有一次语音对话占用扬声器和麦克风。"""
    return _voice_lock.locked()


def _confirm_event_by_voice_core(
    db: Session, event_id: int
) -> VoiceConfirmationOutcome:
    """语音确认内部核心流程；调用前已完成权限或系统来源判定。"""
    if sys.platform != "win32":
        raise ServiceError("语音确认目前仅支持 Windows 本机", 503, "VOICE_ENGINE_UNAVAILABLE")
    if not _voice_lock.acquire(blocking=False):
        raise ServiceError("语音确认正在进行中，请稍候", 409, "VOICE_CONFIRMATION_BUSY")
    try:
        # 先给这次主动对话留出足够的应答窗口，再释放数据库事务等待音频。
        extend_voice_confirmation(db, event_id)
        db.rollback()
        speech = run_voice_dialog()
        if not speech.success:
            return VoiceConfirmationOutcome(
                understood=False,
                message="没有听到有效回答，请靠近麦克风后重试。",
                transcript=speech.transcript,
                confidence=speech.confidence,
            )
        response_type, message = classify_voice_transcript(
            speech.transcript, speech.confidence
        )
        if response_type is None:
            return VoiceConfirmationOutcome(
                understood=False,
                message=message,
                transcript=speech.transcript,
                confidence=speech.confidence,
            )
        event, alert = submit_voice_response(
            db,
            event_id,
            VoiceResponseIn(response_type=response_type, transcript=speech.transcript),
        )
        if response_type == "HELP":
            success_message = "已识别到求助语音，事件进入告警中。"
        else:
            success_message = "已识别到报平安语音，事件已解除。"
        return VoiceConfirmationOutcome(
            understood=True,
            message=success_message,
            response_type=response_type,
            transcript=speech.transcript,
            confidence=speech.confidence,
            event=event,
            alert=alert,
        )
    finally:
        _voice_lock.release()


def confirm_event_by_voice(db: Session, event_id: int, actor_id: int) -> VoiceConfirmationOutcome:
    """管理员手动触发：播报语音询问、识别回答并提交固定短语结果。"""
    require_actor(db, actor_id, {"ADMIN"})
    return _confirm_event_by_voice_core(db, event_id)


def auto_confirm_event_by_voice(db: Session, event_id: int) -> VoiceConfirmationOutcome:
    """跌倒事件创建后由后台任务自动触发，不依赖管理员在线或点击。"""
    return _confirm_event_by_voice_core(db, event_id)
