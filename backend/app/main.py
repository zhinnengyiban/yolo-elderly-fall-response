"""FastAPI 应用入口：登录鉴权、跌倒事件处置闭环接口和本地操作界面。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import (
    AUTO_VOICE_ENABLED,
    AUTO_VOICE_POLL_SECONDS,
    SCHEDULER_ENABLED,
    SCHEDULER_INTERVAL_SECONDS,
)
from app.database import get_db, init_db
from app.models import Camera, FallEvent, User, WorkOrder
from app.schemas import (
    AcknowledgeResult,
    AlertOut,
    CameraCreate,
    CameraOut,
    CameraUpdate,
    ContactCreate,
    ContactOut,
    ContactUpdate,
    DashboardOut,
    DetectionSessionCreate,
    DetectionSessionHeartbeat,
    DetectionSessionOut,
    DetectionSessionStop,
    ElderCreate,
    ElderOut,
    ElderUpdate,
    EventCreate,
    EventDetailOut,
    EventOut,
    GuardianCreate,
    GuardianOut,
    LoginIn,
    NotificationOutboxOut,
    ReviewIn,
    ReviewOut,
    TokenOut,
    UpdateVersionOut,
    UserCreate,
    UserOut,
    UserUpdate,
    VoiceConfirmationOut,
    VoiceConfirmResult,
    VoiceResponseIn,
    VoiceResponseResult,
    WorkOrderActionIn,
    WorkOrderOut,
)
from app.services.alerts import acknowledge_alert, escalate_alert, escalate_overdue
from app.services.auth import authenticate_user, create_access_token, decode_access_token
from app.services.auto_voice import auto_voice_loop
from app.services.cameras import create_camera, list_cameras, update_camera
from app.services.common import (
    ServiceError,
    accessible_elder_ids,
    ensure_elder_access,
    require_event,
)
from app.services.contacts import create_contact, list_contacts, update_contact
from app.services.dashboard import dashboard_summary
from app.services.detection_control import (
    PREVIEW_MAX_FRAME_BYTES,
    detection_runtime,
    get_preview_frame,
    shutdown_detection_processes,
    start_detection,
    stop_detection,
    store_preview_frame,
)
from app.services.detection_sessions import (
    create_session,
    heartbeat_session,
    list_sessions,
    stop_session,
)
from app.services.elders import create_elder, get_elder, list_elders, update_elder
from app.services.events import create_event, event_detail_data, list_events, submit_voice_response
from app.services.guardians import add_guardian, list_guardians, remove_guardian
from app.services.notifications import list_notifications
from app.services.reviews import review_event
from app.services.scheduler import scheduler_loop
from app.services.updates import event_page_update_version
from app.services.users import create_user, list_users, update_user
from app.services.voice_confirmation import confirm_event_by_voice
from app.services.work_orders import (
    accept_order,
    arrive_order,
    cancel_order,
    complete_order,
    start_order,
)
from app.timeutils import utcnow

BACKEND_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = Path(__file__).resolve().parent / "static"
EVIDENCE_ROOT = BACKEND_ROOT / "data" / "evidence"
bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler_task: asyncio.Task | None = None
    auto_voice_task: asyncio.Task | None = None
    if SCHEDULER_ENABLED:
        scheduler_task = asyncio.create_task(scheduler_loop(SCHEDULER_INTERVAL_SECONDS))
    if AUTO_VOICE_ENABLED:
        auto_voice_task = asyncio.create_task(
            auto_voice_loop(AUTO_VOICE_POLL_SECONDS, utcnow())
        )
    try:
        yield
    finally:
        if scheduler_task is not None:
            scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler_task
        if auto_voice_task is not None:
            auto_voice_task.cancel()
            with suppress(asyncio.CancelledError):
                await auto_voice_task
        shutdown_detection_processes()


app = FastAPI(
    title="基于 YOLO 的居家老人跌倒检测与呼救响应系统",
    version="0.2.0",
    lifespan=lifespan,
)

if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(ServiceError)
async def service_error_handler(request, exc: ServiceError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """从 Authorization: Bearer <token> 解析当前登录用户。"""
    if credentials is None or not credentials.credentials:
        raise ServiceError("请先登录", 401, "NOT_AUTHENTICATED")
    user_id = decode_access_token(credentials.credentials)
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise ServiceError("账号不存在或已停用", 401, "INVALID_USER")
    return user


def require_roles(*roles: str):
    """依赖工厂：只有指定角色可以访问接口。"""

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise ServiceError("当前角色无权执行该操作", 403, "FORBIDDEN_ROLE")
        return current_user

    return dependency


def camera_out(camera, current_user: User, db: Session | None = None) -> CameraOut:
    """非管理员响应中隐藏视频源地址；管理员响应附带后端检测进程状态。"""
    data = CameraOut.model_validate(camera)
    if current_user.role != "ADMIN":
        data.stream_url = None
        return data
    if db is not None:
        runtime = detection_runtime(db, camera)
        data.detection_state = str(runtime["state"])
        data.detection_error = runtime["error"]  # type: ignore[assignment]
        data.detection_session_id = runtime["session_id"]  # type: ignore[assignment]
    return data


@app.get("/", include_in_schema=False)
def index_page() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/auth/login", response_model=TokenOut)
def login_api(payload: LoginIn, db: Session = Depends(get_db)) -> TokenOut:
    user = authenticate_user(db, payload.username, payload.password)
    return TokenOut(
        access_token=create_access_token(user),
        user=UserOut.model_validate(user),
    )


@app.get("/api/v1/auth/me", response_model=UserOut)
def me_api(current_user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(current_user)


@app.get("/api/v1/elders", response_model=list[ElderOut])
def list_elders_api(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ElderOut]:
    return [ElderOut.model_validate(elder) for elder in list_elders(db, current_user)]


@app.post("/api/v1/elders", response_model=ElderOut, status_code=201)
def create_elder_api(
    payload: ElderCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> ElderOut:
    return ElderOut.model_validate(create_elder(db, payload, current_user.id))


@app.get("/api/v1/elders/{elder_id}", response_model=ElderOut)
def get_elder_api(
    elder_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ElderOut:
    return ElderOut.model_validate(get_elder(db, elder_id, current_user))


@app.patch("/api/v1/elders/{elder_id}", response_model=ElderOut)
def update_elder_api(
    elder_id: int,
    payload: ElderUpdate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> ElderOut:
    return ElderOut.model_validate(update_elder(db, elder_id, payload, current_user.id))


@app.get("/api/v1/users", response_model=list[UserOut])
def list_users_api(
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> list[UserOut]:
    return [UserOut.model_validate(user) for user in list_users(db, current_user.id)]


@app.post("/api/v1/users", response_model=UserOut, status_code=201)
def create_user_api(
    payload: UserCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> UserOut:
    return UserOut.model_validate(create_user(db, payload, current_user.id))


@app.patch("/api/v1/users/{user_id}", response_model=UserOut)
def update_user_api(
    user_id: int,
    payload: UserUpdate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> UserOut:
    return UserOut.model_validate(update_user(db, user_id, payload, current_user.id))


@app.get("/api/v1/cameras", response_model=list[CameraOut])
def list_cameras_api(
    elder_id: int | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[CameraOut]:
    cameras = list_cameras(db, current_user, elder_id=elder_id)
    return [camera_out(camera, current_user, db) for camera in cameras]


@app.post("/api/v1/cameras", response_model=CameraOut, status_code=201)
def create_camera_api(
    payload: CameraCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> CameraOut:
    return camera_out(create_camera(db, payload, current_user.id), current_user, db)


@app.patch("/api/v1/cameras/{camera_id}", response_model=CameraOut)
def update_camera_api(
    camera_id: int,
    payload: CameraUpdate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> CameraOut:
    return camera_out(update_camera(db, camera_id, payload, current_user.id), current_user, db)


@app.post(
    "/api/v1/cameras/{camera_id}/detection/start",
    response_model=CameraOut,
    status_code=202,
)
def start_camera_detection_api(
    camera_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> CameraOut:
    camera = start_detection(db, camera_id, current_user)
    return camera_out(camera, current_user, db)


@app.post("/api/v1/cameras/{camera_id}/detection/stop", response_model=CameraOut)
def stop_camera_detection_api(
    camera_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> CameraOut:
    user_id = current_user.id
    stop_detection(db, camera_id, current_user)
    db.rollback()
    camera = db.get(Camera, camera_id)
    actor = db.get(User, user_id)
    if camera is None or actor is None:
        raise ServiceError("摄像头或当前账号不存在", 404, "CAMERA_NOT_FOUND")
    return camera_out(camera, actor, db)


@app.post("/api/v1/cameras/{camera_id}/preview-frame", status_code=204)
async def upload_camera_preview_frame_api(
    camera_id: int,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> Response:
    if db.get(Camera, camera_id) is None:
        raise ServiceError(f"摄像头 {camera_id} 不存在", 404, "CAMERA_NOT_FOUND")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "image/jpeg":
        raise ServiceError("实时画面只接受 JPEG 帧", 415, "INVALID_PREVIEW_FORMAT")
    data = await request.body()
    if len(data) > PREVIEW_MAX_FRAME_BYTES:
        raise ServiceError("实时画面帧过大", 413, "PREVIEW_FRAME_TOO_LARGE")
    store_preview_frame(camera_id, data)
    return Response(status_code=204)


@app.get("/api/v1/cameras/{camera_id}/preview-frame")
def get_camera_preview_frame_api(
    camera_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> Response:
    if db.get(Camera, camera_id) is None:
        raise ServiceError(f"摄像头 {camera_id} 不存在", 404, "CAMERA_NOT_FOUND")
    frame = get_preview_frame(camera_id)
    if frame is None:
        raise ServiceError(
            "当前没有可用的实时画面，请先启动检测", 404, "PREVIEW_NOT_AVAILABLE"
        )
    return Response(
        content=frame,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/v1/detection-sessions", response_model=list[DetectionSessionOut])
def list_detection_sessions_api(
    camera_id: int | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> list[DetectionSessionOut]:
    return [
        DetectionSessionOut.model_validate(session)
        for session in list_sessions(
            db,
            current_user.id,
            camera_id=camera_id,
            status=status,
            limit=limit,
        )
    ]


@app.post("/api/v1/detection-sessions", response_model=DetectionSessionOut, status_code=201)
def create_detection_session_api(
    payload: DetectionSessionCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> DetectionSessionOut:
    return DetectionSessionOut.model_validate(
        create_session(db, payload, current_user.id)
    )


@app.post(
    "/api/v1/detection-sessions/{session_id}/heartbeat",
    response_model=DetectionSessionOut,
)
def heartbeat_detection_session_api(
    session_id: int,
    payload: DetectionSessionHeartbeat,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> DetectionSessionOut:
    return DetectionSessionOut.model_validate(
        heartbeat_session(db, session_id, payload, current_user.id)
    )


@app.post(
    "/api/v1/detection-sessions/{session_id}/stop",
    response_model=DetectionSessionOut,
)
def stop_detection_session_api(
    session_id: int,
    payload: DetectionSessionStop,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> DetectionSessionOut:
    return DetectionSessionOut.model_validate(
        stop_session(db, session_id, payload, current_user.id)
    )


@app.get("/api/v1/notifications", response_model=list[NotificationOutboxOut])
def list_notifications_api(
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> list[NotificationOutboxOut]:
    return [
        NotificationOutboxOut.model_validate(item)
        for item in list_notifications(db, current_user.id, status=status, limit=limit)
    ]


@app.get("/api/v1/elders/{elder_id}/guardians", response_model=list[GuardianOut])
def list_guardians_api(
    elder_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> list[GuardianOut]:
    return [
        GuardianOut.model_validate(item)
        for item in list_guardians(db, elder_id, current_user.id)
    ]


@app.post(
    "/api/v1/elders/{elder_id}/guardians",
    response_model=GuardianOut,
    status_code=201,
)
def add_guardian_api(
    elder_id: int,
    payload: GuardianCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> GuardianOut:
    return GuardianOut.model_validate(
        add_guardian(db, elder_id, payload, current_user.id)
    )


@app.delete("/api/v1/elders/{elder_id}/guardians/{user_id}", status_code=204)
def remove_guardian_api(
    elder_id: int,
    user_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> Response:
    remove_guardian(db, elder_id, user_id, current_user.id)
    return Response(status_code=204)


@app.get("/api/v1/elders/{elder_id}/contacts", response_model=list[ContactOut])
def list_contacts_api(
    elder_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> list[ContactOut]:
    return [
        ContactOut.model_validate(contact)
        for contact in list_contacts(db, elder_id, current_user.id)
    ]


@app.post(
    "/api/v1/elders/{elder_id}/contacts",
    response_model=ContactOut,
    status_code=201,
)
def create_contact_api(
    elder_id: int,
    payload: ContactCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> ContactOut:
    return ContactOut.model_validate(
        create_contact(db, elder_id, payload, current_user.id)
    )


@app.patch("/api/v1/contacts/{contact_id}", response_model=ContactOut)
def update_contact_api(
    contact_id: int,
    payload: ContactUpdate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> ContactOut:
    return ContactOut.model_validate(
        update_contact(db, contact_id, payload, current_user.id)
    )


@app.post("/api/v1/events", response_model=EventOut, status_code=201)
def create_event_api(
    payload: EventCreate,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> EventOut:
    return EventOut.model_validate(create_event(db, payload))


@app.get("/api/v1/events", response_model=list[EventOut])
def list_events_api(
    status: str | None = None,
    elder_id: int | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[EventOut]:
    allowed = accessible_elder_ids(db, current_user)
    return [
        EventOut.model_validate(event)
        for event in list_events(
            db,
            status=status,
            elder_id=elder_id,
            elder_ids=allowed,
            limit=limit,
        )
    ]


@app.get("/api/v1/events/{event_id}", response_model=EventDetailOut)
def event_detail_api(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> EventDetailOut:
    data = event_detail_data(db, event_id)
    event = data["event"]
    ensure_elder_access(db, current_user, event.elder_id)
    confirmation = data["voice_confirmation"]
    alerts = data["alerts"]
    order = data["work_order"]
    reviews = data["reviews"]
    return EventDetailOut(
        **EventOut.model_validate(event).model_dump(),
        voice_confirmation=VoiceConfirmationOut.model_validate(confirmation)
        if confirmation is not None
        else None,
        alerts=[AlertOut.model_validate(item) for item in alerts],
        work_order=WorkOrderOut.model_validate(order) if order is not None else None,
        reviews=[ReviewOut.model_validate(item) for item in reviews],
    )


@app.get("/api/v1/events/{event_id}/snapshot")
def event_snapshot_api(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FileResponse:
    event = require_event(db, event_id)
    ensure_elder_access(db, current_user, event.elder_id)
    if not event.snapshot_path:
        raise ServiceError("该事件没有截图", 404, "SNAPSHOT_NOT_FOUND")
    candidate = Path(event.snapshot_path)
    if not candidate.is_absolute():
        candidate = EVIDENCE_ROOT / candidate
    resolved = candidate.resolve()
    root = EVIDENCE_ROOT.resolve()
    if not resolved.is_relative_to(root) or not resolved.is_file():
        raise ServiceError("事件截图不存在或不在证据目录内", 404, "SNAPSHOT_NOT_FOUND")
    return FileResponse(resolved, media_type="image/jpeg")


@app.post("/api/v1/events/{event_id}/voice-response", response_model=VoiceResponseResult)
def voice_response_api(
    event_id: int,
    payload: VoiceResponseIn,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> VoiceResponseResult:
    event, alert = submit_voice_response(db, event_id, payload)
    return VoiceResponseResult(
        event=EventOut.model_validate(event),
        alert=AlertOut.model_validate(alert) if alert is not None else None,
    )


@app.post("/api/v1/events/{event_id}/voice-confirm", response_model=VoiceConfirmResult)
def voice_confirm_api(
    event_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> VoiceConfirmResult:
    outcome = confirm_event_by_voice(db, event_id, current_user.id)
    return VoiceConfirmResult(
        understood=outcome.understood,
        message=outcome.message,
        response_type=outcome.response_type,
        transcript=outcome.transcript,
        confidence=outcome.confidence,
        event=EventOut.model_validate(outcome.event) if outcome.event is not None else None,
        alert=AlertOut.model_validate(outcome.alert) if outcome.alert is not None else None,
    )


@app.post("/api/v1/alerts/{alert_id}/acknowledge", response_model=AcknowledgeResult)
def acknowledge_alert_api(
    alert_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AcknowledgeResult:
    alert, order = acknowledge_alert(db, alert_id, current_user.id)
    return AcknowledgeResult(
        alert=AlertOut.model_validate(alert),
        work_order=WorkOrderOut.model_validate(order),
    )


@app.post("/api/v1/alerts/{alert_id}/escalate", response_model=AlertOut)
def escalate_alert_api(
    alert_id: int,
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> AlertOut:
    return AlertOut.model_validate(escalate_alert(db, alert_id, actor_id=current_user.id))


@app.post("/api/v1/alerts/escalate-overdue", response_model=list[AlertOut])
def escalate_overdue_api(
    current_user: User = Depends(require_roles("ADMIN")),
    db: Session = Depends(get_db),
) -> list[AlertOut]:
    return [AlertOut.model_validate(alert) for alert in escalate_overdue(db)]


@app.get("/api/v1/work-orders", response_model=list[WorkOrderOut])
def list_work_orders_api(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[WorkOrderOut]:
    statement = select(WorkOrder).order_by(WorkOrder.id.desc())
    allowed = accessible_elder_ids(db, current_user)
    if allowed is not None:
        if not allowed:
            return []
        statement = statement.where(WorkOrder.elder_id.in_(allowed))
    orders = db.scalars(statement).all()
    return [WorkOrderOut.model_validate(order) for order in orders]


@app.post("/api/v1/work-orders/{order_id}/accept", response_model=WorkOrderOut)
def accept_order_api(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(accept_order(db, order_id, current_user.id))


@app.post("/api/v1/work-orders/{order_id}/arrive", response_model=WorkOrderOut)
def arrive_order_api(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(arrive_order(db, order_id, current_user.id))


@app.post("/api/v1/work-orders/{order_id}/start", response_model=WorkOrderOut)
def start_order_api(
    order_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(start_order(db, order_id, current_user.id))


@app.post("/api/v1/work-orders/{order_id}/complete", response_model=WorkOrderOut)
def complete_order_api(
    order_id: int,
    payload: WorkOrderActionIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(
        complete_order(db, order_id, current_user.id, payload.note or "")
    )


@app.post("/api/v1/work-orders/{order_id}/cancel", response_model=WorkOrderOut)
def cancel_order_api(
    order_id: int,
    payload: WorkOrderActionIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(
        cancel_order(db, order_id, current_user.id, payload.note or "")
    )


@app.post("/api/v1/events/{event_id}/review", response_model=ReviewOut)
def review_event_api(
    event_id: int,
    payload: ReviewIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ReviewOut:
    return ReviewOut.model_validate(review_event(db, event_id, current_user.id, payload))


@app.get("/api/v1/dashboard/summary", response_model=DashboardOut)
def dashboard_summary_api(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return dashboard_summary(db, elder_ids=accessible_elder_ids(db, current_user))


@app.get("/api/v1/updates/version", response_model=UpdateVersionOut)
def update_version_api(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UpdateVersionOut:
    return UpdateVersionOut(
        version=event_page_update_version(db, accessible_elder_ids(db, current_user))
    )
