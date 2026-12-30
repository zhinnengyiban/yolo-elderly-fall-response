"""FastAPI 应用入口：登录鉴权、跌倒事件处置闭环接口和本地操作界面。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import SCHEDULER_ENABLED, SCHEDULER_INTERVAL_SECONDS
from app.database import get_db, init_db
from app.models import Elder, FallEvent, User, WorkOrder
from app.schemas import (
    AcknowledgeResult,
    AlertOut,
    DashboardOut,
    ElderOut,
    EventCreate,
    EventDetailOut,
    EventOut,
    LoginIn,
    ReviewIn,
    ReviewOut,
    TokenOut,
    UserOut,
    VoiceConfirmationOut,
    VoiceResponseIn,
    VoiceResponseResult,
    WorkOrderActionIn,
    WorkOrderOut,
)
from app.services.alerts import acknowledge_alert, escalate_alert, escalate_overdue
from app.services.auth import authenticate_user, create_access_token, decode_access_token
from app.services.common import ServiceError, require_event
from app.services.dashboard import dashboard_summary
from app.services.events import create_event, event_detail_data, list_events, submit_voice_response
from app.services.reviews import review_event
from app.services.scheduler import scheduler_loop
from app.services.work_orders import (
    accept_order,
    arrive_order,
    cancel_order,
    complete_order,
    start_order,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = Path(__file__).resolve().parent / "static"
EVIDENCE_ROOT = BACKEND_ROOT / "data" / "evidence"
bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler_task: asyncio.Task | None = None
    if SCHEDULER_ENABLED:
        scheduler_task = asyncio.create_task(scheduler_loop(SCHEDULER_INTERVAL_SECONDS))
    try:
        yield
    finally:
        if scheduler_task is not None:
            scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await scheduler_task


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
    elders = db.scalars(select(Elder).order_by(Elder.id)).all()
    return [ElderOut.model_validate(elder) for elder in elders]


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
    return [
        EventOut.model_validate(event)
        for event in list_events(db, status=status, elder_id=elder_id, limit=limit)
    ]


@app.get("/api/v1/events/{event_id}", response_model=EventDetailOut)
def event_detail_api(
    event_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> EventDetailOut:
    data = event_detail_data(db, event_id)
    event = data["event"]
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
    orders = db.scalars(select(WorkOrder).order_by(WorkOrder.id.desc())).all()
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
    return dashboard_summary(db)
