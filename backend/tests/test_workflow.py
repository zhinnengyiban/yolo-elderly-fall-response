"""告警处置闭环接口测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import Alert, AlertLog, FallEvent, WorkOrder, WorkOrderLog
from app.schemas import EventCreate, ReviewIn, VoiceResponseIn
from app.services.alerts import acknowledge_alert, escalate_overdue
from app.services.common import ServiceError
from app.services.events import create_event, submit_voice_response
from app.services.reviews import review_event


def _create_event(client, elder_id: int) -> dict:
    response = client.post(
        "/api/v1/events",
        json={
            "elder_id": elder_id,
            "camera_id": 1,
            "detected_at": "2026-12-30T10:00:00",
            "model_confidence": 0.91,
            "torso_angle": 78.5,
            "head_drop_ratio": 0.62,
            "still_duration_ms": 800,
            "rule_version": "fall-rule-v1",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_full_help_workflow_via_api(client, seeded, db):
    elder_id = seeded["elder"].id
    family_id = seeded["family"].id
    event = _create_event(client, elder_id)
    assert event["status"] == "AWAITING_RESPONSE"

    voice = client.post(
        f"/api/v1/events/{event['id']}/voice-response",
        json={"response_type": "HELP", "transcript": "帮帮我，我摔倒了"},
    )
    assert voice.status_code == 200, voice.text
    body = voice.json()
    assert body["event"]["status"] == "ALARMING"
    alert = body["alert"]
    assert alert["status"] == "NOTIFIED"
    assert alert["level"] == "FAMILY"

    acknowledged = client.post(
        f"/api/v1/alerts/{alert['id']}/acknowledge", json={"actor_id": family_id}
    )
    assert acknowledged.status_code == 200, acknowledged.text
    ack_body = acknowledged.json()
    assert ack_body["alert"]["status"] == "ACKNOWLEDGED"
    assert ack_body["work_order"]["status"] == "PENDING"
    order_id = ack_body["work_order"]["id"]

    for action in ("accept", "arrive", "start"):
        response = client.post(
            f"/api/v1/work-orders/{order_id}/{action}", json={"actor_id": family_id}
        )
        assert response.status_code == 200, response.text
    completed = client.post(
        f"/api/v1/work-orders/{order_id}/complete",
        json={"actor_id": family_id, "note": "已到场确认老人无明显外伤，家属陪同观察"},
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "COMPLETED"

    detail = client.get(f"/api/v1/events/{event['id']}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["status"] == "CLOSED"
    assert detail_body["voice_confirmation"]["response_type"] == "HELP"
    assert detail_body["alerts"][0]["status"] == "CLOSED"
    assert detail_body["work_order"]["status"] == "COMPLETED"

    review = client.post(
        f"/api/v1/events/{event['id']}/review",
        json={"reviewer_id": seeded["community"].id, "verdict": "TRUE_FALL", "note": "确认跌倒"},
    )
    assert review.status_code == 200, review.text
    assert review.json()["verdict"] == "TRUE_FALL"

    dashboard = client.get("/api/v1/dashboard/summary")
    assert dashboard.status_code == 200
    summary = dashboard.json()
    assert summary["events_total"] == 1
    assert summary["true_fall"] == 1
    assert summary["false_alarm"] == 0
    assert summary["false_alarm_rate"] == 0.0
    assert summary["work_orders_total"] == 1
    assert summary["average_ack_seconds"] is not None
    assert summary["average_complete_seconds"] is not None

    assert db.scalar(select(func.count()).select_from(AlertLog)) >= 2
    assert db.scalar(select(func.count()).select_from(WorkOrderLog)) == 5


def test_safe_response_downgrades_event(client, seeded):
    event = _create_event(client, seeded["elder"].id)
    response = client.post(
        f"/api/v1/events/{event['id']}/voice-response",
        json={"response_type": "SAFE", "transcript": "我没事，只是坐下了"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["event"]["status"] == "DOWNGRADED"
    assert body["alert"] is None
    assert client.get("/api/v1/events", params={"status": "DOWNGRADED"}).json()[0]["id"] == event["id"]


def test_no_response_timeout_and_escalation(db, seeded):
    t0 = datetime(2026, 12, 30, 10, 0, 0)
    event = create_event(
        db,
        EventCreate(elder_id=seeded["elder"].id, model_confidence=0.8),
        now=t0,
    )
    early = t0 + timedelta(seconds=5)
    with pytest.raises(ServiceError) as info:
        submit_voice_response(db, event.id, VoiceResponseIn(response_type="NO_RESPONSE"), now=early)
    assert info.value.code == "VOICE_NOT_TIMEOUT"

    timeout = t0 + timedelta(seconds=16)
    event, alert = submit_voice_response(
        db, event.id, VoiceResponseIn(response_type="NO_RESPONSE"), now=timeout
    )
    assert event.status == "ALARMING"
    assert alert is not None
    assert alert.status == "NOTIFIED"
    assert alert.acknowledged_at is None

    escalated = escalate_overdue(db, now=timeout + timedelta(seconds=61))
    assert len(escalated) == 1
    assert escalated[0].level == "COMMUNITY"
    assert escalated[0].status == "ESCALATED"

    acked_alert, order = acknowledge_alert(
        db,
        alert.id,
        seeded["community"].id,
        now=timeout + timedelta(seconds=70),
    )
    assert acked_alert.status == "ACKNOWLEDGED"
    assert acked_alert.acknowledged_by == seeded["community"].id
    assert order.status == "PENDING"


def test_invalid_transitions_and_false_alarm_review(db, seeded):
    t0 = datetime(2026, 12, 30, 11, 0, 0)
    event = create_event(
        db,
        EventCreate(elder_id=seeded["elder"].id, model_confidence=0.6),
        now=t0,
    )
    event, alert = submit_voice_response(
        db, event.id, VoiceResponseIn(response_type="HELP"), now=t0 + timedelta(seconds=1)
    )
    assert alert is not None
    _, order = acknowledge_alert(db, alert.id, seeded["family"].id, now=t0 + timedelta(seconds=2))

    # PENDING 不能直接跳到 COMPLETED
    with pytest.raises(ServiceError) as info:
        from app.services.work_orders import complete_order

        complete_order(db, order.id, seeded["family"].id, "跳过流程完成", now=t0 + timedelta(seconds=3))
    assert info.value.code == "INVALID_ORDER_STATUS"

    # 重复接警不允许
    with pytest.raises(ServiceError):
        acknowledge_alert(db, alert.id, seeded["family"].id, now=t0 + timedelta(seconds=4))

    # 人工复核为误报
    review = review_event(
        db,
        event.id,
        ReviewIn(reviewer_id=seeded["admin"].id, verdict="FALSE_ALARM", note="老人自己弯腰捡东西"),
        now=t0 + timedelta(seconds=20),
    )
    assert review.verdict == "FALSE_ALARM"
    refreshed = db.get(FallEvent, event.id)
    assert refreshed is not None and refreshed.is_true_fall == 0
    order_record = db.get(WorkOrder, order.id)
    assert order_record is not None
    alert_record = db.get(Alert, alert.id)
    assert alert_record is not None
