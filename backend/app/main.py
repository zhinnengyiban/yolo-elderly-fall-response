"""FastAPI 应用入口：跌倒事件处置闭环接口。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db, init_db
from app.schemas import (
    ActorIn,
    AcknowledgeResult,
    AlertOut,
    DashboardOut,
    EventCreate,
    EventDetailOut,
    EventOut,
    ReviewIn,
    ReviewOut,
    VoiceConfirmationOut,
    VoiceResponseIn,
    VoiceResponseResult,
    WorkOrderActionIn,
    WorkOrderOut,
)
from app.services.alerts import acknowledge_alert, escalate_alert, escalate_overdue
from app.services.common import ServiceError
from app.services.dashboard import dashboard_summary
from app.services.events import create_event, event_detail_data, list_events, submit_voice_response
from app.services.reviews import review_event
from app.services.work_orders import (
    accept_order,
    arrive_order,
    cancel_order,
    complete_order,
    start_order,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="基于 YOLO 的居家老人跌倒检测与呼救响应系统",
    version="0.1.0",
    lifespan=lifespan,
)


@app.exception_handler(ServiceError)
async def service_error_handler(request, exc: ServiceError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/events", response_model=EventOut, status_code=201)
def create_event_api(payload: EventCreate, db: Session = Depends(get_db)) -> EventOut:
    return EventOut.model_validate(create_event(db, payload))


@app.get("/api/v1/events", response_model=list[EventOut])
def list_events_api(
    status: str | None = None,
    elder_id: int | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[EventOut]:
    return [
        EventOut.model_validate(event)
        for event in list_events(db, status=status, elder_id=elder_id, limit=limit)
    ]


@app.get("/api/v1/events/{event_id}", response_model=EventDetailOut)
def event_detail_api(event_id: int, db: Session = Depends(get_db)) -> EventDetailOut:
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


@app.post("/api/v1/events/{event_id}/voice-response", response_model=VoiceResponseResult)
def voice_response_api(
    event_id: int,
    payload: VoiceResponseIn,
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
    payload: ActorIn,
    db: Session = Depends(get_db),
) -> AcknowledgeResult:
    alert, order = acknowledge_alert(db, alert_id, payload.actor_id)
    return AcknowledgeResult(
        alert=AlertOut.model_validate(alert),
        work_order=WorkOrderOut.model_validate(order),
    )


@app.post("/api/v1/alerts/{alert_id}/escalate", response_model=AlertOut)
def escalate_alert_api(
    alert_id: int,
    payload: ActorIn,
    db: Session = Depends(get_db),
) -> AlertOut:
    return AlertOut.model_validate(escalate_alert(db, alert_id, actor_id=payload.actor_id))


@app.post("/api/v1/alerts/escalate-overdue", response_model=list[AlertOut])
def escalate_overdue_api(db: Session = Depends(get_db)) -> list[AlertOut]:
    return [AlertOut.model_validate(alert) for alert in escalate_overdue(db)]


@app.get("/api/v1/work-orders", response_model=list[WorkOrderOut])
def list_work_orders_api(db: Session = Depends(get_db)) -> list[WorkOrderOut]:
    from sqlalchemy import select

    from app.models import WorkOrder

    orders = db.scalars(select(WorkOrder).order_by(WorkOrder.id.desc())).all()
    return [WorkOrderOut.model_validate(order) for order in orders]


@app.post("/api/v1/work-orders/{order_id}/accept", response_model=WorkOrderOut)
def accept_order_api(order_id: int, payload: ActorIn, db: Session = Depends(get_db)) -> WorkOrderOut:
    return WorkOrderOut.model_validate(accept_order(db, order_id, payload.actor_id))


@app.post("/api/v1/work-orders/{order_id}/arrive", response_model=WorkOrderOut)
def arrive_order_api(order_id: int, payload: ActorIn, db: Session = Depends(get_db)) -> WorkOrderOut:
    return WorkOrderOut.model_validate(arrive_order(db, order_id, payload.actor_id))


@app.post("/api/v1/work-orders/{order_id}/start", response_model=WorkOrderOut)
def start_order_api(order_id: int, payload: ActorIn, db: Session = Depends(get_db)) -> WorkOrderOut:
    return WorkOrderOut.model_validate(start_order(db, order_id, payload.actor_id))


@app.post("/api/v1/work-orders/{order_id}/complete", response_model=WorkOrderOut)
def complete_order_api(
    order_id: int,
    payload: WorkOrderActionIn,
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(
        complete_order(db, order_id, payload.actor_id, payload.note or "")
    )


@app.post("/api/v1/work-orders/{order_id}/cancel", response_model=WorkOrderOut)
def cancel_order_api(
    order_id: int,
    payload: WorkOrderActionIn,
    db: Session = Depends(get_db),
) -> WorkOrderOut:
    return WorkOrderOut.model_validate(
        cancel_order(db, order_id, payload.actor_id, payload.note or "")
    )


@app.post("/api/v1/events/{event_id}/review", response_model=ReviewOut)
def review_event_api(event_id: int, payload: ReviewIn, db: Session = Depends(get_db)) -> ReviewOut:
    return ReviewOut.model_validate(review_event(db, event_id, payload))


@app.get("/api/v1/dashboard/summary", response_model=DashboardOut)
def dashboard_summary_api(db: Session = Depends(get_db)) -> dict[str, Any]:
    return dashboard_summary(db)
