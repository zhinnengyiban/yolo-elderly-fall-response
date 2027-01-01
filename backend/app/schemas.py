"""FastAPI 请求与响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EventCreate(BaseModel):
    elder_id: int
    camera_id: int | None = None
    session_id: int | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    detected_at: datetime | None = None
    model_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    torso_angle: float | None = None
    head_drop_ratio: float | None = None
    still_duration_ms: int | None = None
    rule_version: str | None = None
    snapshot_path: str | None = None
    clip_path: str | None = None


class LoginIn(BaseModel):
    username: str
    password: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    role: str
    phone: str | None = None
    is_active: int


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(min_length=1, max_length=64)
    role: Literal["ADMIN", "FAMILY", "COMMUNITY"]
    password: str = Field(min_length=6, max_length=128)
    phone: str | None = Field(default=None, max_length=32)


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=64)
    role: Literal["ADMIN", "FAMILY", "COMMUNITY"] | None = None
    password: str | None = Field(default=None, min_length=6, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    is_active: int | None = Field(default=None, ge=0, le=1)


class ElderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    gender: str | None
    address: str | None
    living_type: str | None
    is_active: int


class ElderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    gender: Literal["MALE", "FEMALE", "UNKNOWN"] | None = None
    address: str | None = Field(default=None, max_length=255)
    living_type: Literal["ALONE", "FAMILY", "COMMUNITY"] | None = None


class ElderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    gender: Literal["MALE", "FEMALE", "UNKNOWN"] | None = None
    address: str | None = Field(default=None, max_length=255)
    living_type: Literal["ALONE", "FAMILY", "COMMUNITY"] | None = None
    is_active: int | None = Field(default=None, ge=0, le=1)


class CameraCreate(BaseModel):
    elder_id: int
    name: str = Field(min_length=1, max_length=64)
    room_type: Literal["LIVING_ROOM", "BEDROOM", "OTHER"] | None = None
    stream_url: str | None = Field(default=None, max_length=512)
    privacy_masked: int = Field(default=0, ge=0, le=1)
    risk_zones: str | None = Field(default=None, max_length=2048)
    status: Literal["ONLINE", "OFFLINE", "DISABLED"] = "OFFLINE"


class CameraUpdate(BaseModel):
    elder_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=64)
    room_type: Literal["LIVING_ROOM", "BEDROOM", "OTHER"] | None = None
    stream_url: str | None = Field(default=None, max_length=512)
    privacy_masked: int | None = Field(default=None, ge=0, le=1)
    risk_zones: str | None = Field(default=None, max_length=2048)
    status: Literal["ONLINE", "OFFLINE", "DISABLED"] | None = None


class CameraOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    elder_id: int
    name: str
    room_type: str | None
    stream_url: str | None
    privacy_masked: int
    risk_zones: str | None
    status: str
    created_at: datetime
    updated_at: datetime
    # 仅管理员响应返回：后端检测子进程的实时状态，不来自 cameras 表。
    detection_state: str | None = None
    detection_error: str | None = None
    detection_session_id: int | None = None


class DetectionSessionCreate(BaseModel):
    camera_id: int
    source_type: Literal["CAMERA", "VIDEO_FILE"] = "CAMERA"
    source_path: str | None = Field(default=None, max_length=512)


class DetectionSessionHeartbeat(BaseModel):
    fps: float | None = Field(default=None, ge=0.0)
    avg_inference_ms: float | None = Field(default=None, ge=0.0)


class DetectionSessionStop(BaseModel):
    status: Literal["STOPPED", "FAILED"] = "STOPPED"
    error_message: str | None = Field(default=None, max_length=500)
    fps: float | None = Field(default=None, ge=0.0)
    avg_inference_ms: float | None = Field(default=None, ge=0.0)


class DetectionSessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    camera_id: int
    source_type: str
    source_path: str | None
    status: str
    fps: float | None
    avg_inference_ms: float | None
    started_at: datetime
    heartbeat_at: datetime | None
    stopped_at: datetime | None
    error_message: str | None


class NotificationOutboxOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    alert_id: int
    event_id: int
    channel: str
    kind: str
    status: str
    attempts: int
    last_error: str | None
    next_attempt_at: datetime | None
    created_at: datetime
    sent_at: datetime | None


class ContactCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    phone: str = Field(min_length=5, max_length=32)
    relation: str | None = Field(default=None, max_length=32)
    priority: int = Field(default=1, ge=1, le=99)
    notify_channel: Literal["IN_APP", "SMS", "PHONE"] = "IN_APP"
    is_active: int = Field(default=1, ge=0, le=1)


class ContactUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    phone: str | None = Field(default=None, min_length=5, max_length=32)
    relation: str | None = Field(default=None, max_length=32)
    priority: int | None = Field(default=None, ge=1, le=99)
    notify_channel: Literal["IN_APP", "SMS", "PHONE"] | None = None
    is_active: int | None = Field(default=None, ge=0, le=1)


class ContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    elder_id: int
    name: str
    phone: str
    relation: str | None
    priority: int
    notify_channel: str
    is_active: int
    created_at: datetime


class GuardianCreate(BaseModel):
    user_id: int
    relation: str | None = Field(default=None, max_length=32)
    is_primary: bool = False


class GuardianOut(BaseModel):
    id: int
    elder_id: int
    user_id: int
    username: str
    display_name: str
    role: str
    relation: str | None
    is_primary: int
    created_at: datetime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class VoiceResponseIn(BaseModel):
    response_type: Literal["SAFE", "HELP", "NO_RESPONSE", "MANUAL_CANCEL"]
    transcript: str | None = None


class WorkOrderActionIn(BaseModel):
    note: str | None = None


class ReviewIn(BaseModel):
    verdict: Literal["TRUE_FALL", "FALSE_ALARM"]
    note: str | None = None


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    elder_id: int
    camera_id: int | None
    session_id: int | None
    status: str
    detected_at: datetime
    track_id: int | None
    torso_angle: float | None
    head_drop_ratio: float | None
    still_duration_ms: int | None
    model_confidence: float | None
    rule_version: str | None
    snapshot_path: str | None
    clip_path: str | None
    is_true_fall: int | None
    created_at: datetime
    updated_at: datetime


class VoiceConfirmationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    asked_at: datetime
    deadline_at: datetime
    response_type: str | None
    responded_at: datetime | None
    transcript: str | None
    created_at: datetime


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    level: str
    status: str
    notified_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_by: int | None
    escalated_at: datetime | None
    escalate_deadline: datetime | None
    closed_at: datetime | None
    cancel_reason: str | None
    created_at: datetime
    updated_at: datetime


class WorkOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_no: str
    event_id: int
    elder_id: int
    assignee_id: int | None
    status: str
    accepted_at: datetime | None
    arrived_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    result_note: str | None
    cancel_reason: str | None
    response_seconds: int | None
    created_at: datetime
    updated_at: datetime


class ReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    reviewer_id: int
    verdict: str
    note: str | None
    reviewed_at: datetime


class EventDetailOut(EventOut):
    voice_confirmation: VoiceConfirmationOut | None = None
    alerts: list[AlertOut] = Field(default_factory=list)
    work_order: WorkOrderOut | None = None
    reviews: list[ReviewOut] = Field(default_factory=list)


class VoiceResponseResult(BaseModel):
    event: EventOut
    alert: AlertOut | None = None


class VoiceConfirmResult(BaseModel):
    understood: bool
    message: str
    response_type: Literal["SAFE", "HELP"] | None = None
    transcript: str | None = None
    confidence: float | None = None
    event: EventOut | None = None
    alert: AlertOut | None = None


class AcknowledgeResult(BaseModel):
    alert: AlertOut
    work_order: WorkOrderOut


class DashboardOut(BaseModel):
    events_total: int
    events_by_status: dict[str, int]
    reviewed_events: int
    true_fall: int
    false_alarm: int
    false_alarm_rate: float | None
    alerts_total: int
    alerts_by_status: dict[str, int]
    work_orders_total: int
    work_orders_by_status: dict[str, int]
    average_ack_seconds: float | None
    average_complete_seconds: float | None


class UpdateVersionOut(BaseModel):
    version: str
