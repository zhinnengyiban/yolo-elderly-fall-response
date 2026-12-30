"""告警处置闭环接口测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import (
    Alert,
    AlertLog,
    EventIdempotencyKey,
    FallEvent,
    VoiceConfirmation,
    WorkOrder,
    WorkOrderLog,
)
from app.schemas import EventCreate, ReviewIn, VoiceResponseIn
from app.services.alerts import acknowledge_alert, escalate_overdue
from app.services.common import ServiceError
from app.services.events import create_event, submit_voice_response
from app.services.reviews import review_event
from app.services.scheduler import run_timeout_scan


def _create_event(client, elder_id: int) -> dict:
    headers = _login(client, "admin1", "admin123")
    response = client.post(
        "/api/v1/events",
        headers=headers,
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


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_full_help_workflow_via_api(client, seeded, db):
    elder_id = seeded["elder"].id
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    community_headers = _login(client, "community1", "community123")
    event = _create_event(client, elder_id)
    assert event["status"] == "AWAITING_RESPONSE"

    voice = client.post(
        f"/api/v1/events/{event['id']}/voice-response",
        headers=admin_headers,
        json={"response_type": "HELP", "transcript": "帮帮我，我摔倒了"},
    )
    assert voice.status_code == 200, voice.text
    body = voice.json()
    assert body["event"]["status"] == "ALARMING"
    alert = body["alert"]
    assert alert["status"] == "NOTIFIED"
    assert alert["level"] == "FAMILY"

    acknowledged = client.post(f"/api/v1/alerts/{alert['id']}/acknowledge", headers=family_headers)
    assert acknowledged.status_code == 200, acknowledged.text
    ack_body = acknowledged.json()
    assert ack_body["alert"]["status"] == "ACKNOWLEDGED"
    assert ack_body["work_order"]["status"] == "PENDING"
    order_id = ack_body["work_order"]["id"]

    for action in ("accept", "arrive", "start"):
        response = client.post(f"/api/v1/work-orders/{order_id}/{action}", headers=family_headers)
        assert response.status_code == 200, response.text
    completed = client.post(
        f"/api/v1/work-orders/{order_id}/complete",
        headers=family_headers,
        json={"note": "已到场确认老人无明显外伤，家属陪同观察"},
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "COMPLETED"

    detail = client.get(f"/api/v1/events/{event['id']}", headers=family_headers)
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["status"] == "CLOSED"
    assert detail_body["voice_confirmation"]["response_type"] == "HELP"
    assert detail_body["alerts"][0]["status"] == "CLOSED"
    assert detail_body["work_order"]["status"] == "COMPLETED"

    review = client.post(
        f"/api/v1/events/{event['id']}/review",
        headers=community_headers,
        json={"verdict": "TRUE_FALL", "note": "确认跌倒"},
    )
    assert review.status_code == 200, review.text
    assert review.json()["verdict"] == "TRUE_FALL"

    dashboard = client.get("/api/v1/dashboard/summary", headers=admin_headers)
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
    admin_headers = _login(client, "admin1", "admin123")
    response = client.post(
        f"/api/v1/events/{event['id']}/voice-response",
        headers=admin_headers,
        json={"response_type": "SAFE", "transcript": "我没事，只是坐下了"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["event"]["status"] == "DOWNGRADED"
    assert body["alert"] is None
    events = client.get("/api/v1/events", params={"status": "DOWNGRADED"}, headers=admin_headers).json()
    assert events[0]["id"] == event["id"]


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
        seeded["admin"].id,
        ReviewIn(verdict="FALSE_ALARM", note="老人自己弯腰捡东西"),
        now=t0 + timedelta(seconds=20),
    )
    assert review.verdict == "FALSE_ALARM"
    refreshed = db.get(FallEvent, event.id)
    assert refreshed is not None and refreshed.is_true_fall == 0
    order_record = db.get(WorkOrder, order.id)
    assert order_record is not None
    alert_record = db.get(Alert, alert.id)
    assert alert_record is not None


def test_automatic_voice_timeout_and_family_escalation(db, seeded):
    t0 = datetime(2026, 12, 31, 9, 0, 0)
    event = create_event(
        db,
        EventCreate(elder_id=seeded["elder"].id, model_confidence=0.88),
        now=t0,
    )

    # 截止时间之前不产生任何自动动作
    result = run_timeout_scan(db, now=t0 + timedelta(seconds=5))
    assert result == {"voice_timeouts": 0, "alerts_escalated": 0}
    db.expire_all()
    assert db.get(FallEvent, event.id).status == "AWAITING_RESPONSE"

    # 截止时间之后，后台扫描自动标记无应答并创建家属告警
    result = run_timeout_scan(db, now=t0 + timedelta(seconds=16))
    assert result == {"voice_timeouts": 1, "alerts_escalated": 0}
    db.expire_all()
    refreshed = db.get(FallEvent, event.id)
    assert refreshed is not None and refreshed.status == "ALARMING"
    confirmation = db.scalars(
        select(VoiceConfirmation).where(VoiceConfirmation.event_id == event.id)
    ).one()
    assert confirmation.response_type == "NO_RESPONSE"
    assert confirmation.responded_at is None
    alert = db.scalars(select(Alert).where(Alert.event_id == event.id)).one()
    assert alert.status == "NOTIFIED" and alert.level == "FAMILY"

    # 家属继续未接警，下一轮扫描自动升级社区
    result = run_timeout_scan(db, now=t0 + timedelta(seconds=77))
    assert result == {"voice_timeouts": 0, "alerts_escalated": 1}
    db.expire_all()
    escalated = db.get(Alert, alert.id)
    assert escalated is not None
    assert escalated.status == "ESCALATED"
    assert escalated.level == "COMMUNITY"
    assert escalated.escalated_at == t0 + timedelta(seconds=77)
    logs = list(db.scalars(select(AlertLog).where(AlertLog.alert_id == alert.id)).all())
    assert [log.result for log in logs] == ["SENT", "ESCALATED"]

    # 已处理的事件不会重复生成告警
    result = run_timeout_scan(db, now=t0 + timedelta(seconds=120))
    assert result == {"voice_timeouts": 0, "alerts_escalated": 0}
    assert len(db.scalars(select(Alert).where(Alert.event_id == event.id)).all()) == 1


def test_event_idempotency_key_reuses_event(client, seeded, db):
    headers = _login(client, "admin1", "admin123")
    payload = {
        "elder_id": seeded["elder"].id,
        "camera_id": 1,
        "idempotency_key": "stream:demo:0001",
        "model_confidence": 0.8,
        "detected_at": "2026-12-30T10:00:00",
    }
    first = client.post("/api/v1/events", headers=headers, json=payload)
    assert first.status_code == 201, first.text
    second = client.post("/api/v1/events", headers=headers, json=payload)
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]

    events = client.get("/api/v1/events", headers=headers).json()
    assert len(events) == 1
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(EventIdempotencyKey)) == 1
    assert db.scalar(select(func.count()).select_from(VoiceConfirmation)) == 1

    payload["idempotency_key"] = "stream:demo:0002"
    third = client.post("/api/v1/events", headers=headers, json=payload)
    assert third.status_code == 201
    assert third.json()["id"] != first.json()["id"]
    assert len(client.get("/api/v1/events", headers=headers).json()) == 2

    payload["idempotency_key"] = "x" * 129
    too_long = client.post("/api/v1/events", headers=headers, json=payload)
    assert too_long.status_code == 422


def test_auth_and_role_permissions(client, seeded):
    # 未登录访问受保护接口
    assert client.get("/api/v1/events").status_code == 401
    # 错误密码
    assert client.post(
        "/api/v1/auth/login", json={"username": "admin1", "password": "wrong"}
    ).status_code == 401

    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    me = client.get("/api/v1/auth/me", headers=family_headers)
    assert me.status_code == 200
    assert me.json()["role"] == "FAMILY"

    # 家属不能创建设备报警事件
    denied = client.post(
        "/api/v1/events",
        headers=family_headers,
        json={"elder_id": seeded["elder"].id},
    )
    assert denied.status_code == 403
    assert denied.json()["code"] == "FORBIDDEN_ROLE"

    # 管理员可以查看老人列表
    elders = client.get("/api/v1/elders", headers=admin_headers)
    assert elders.status_code == 200
    assert elders.json()[0]["name"] == "测试老人"


def test_local_ui_assets_served(client):
    page = client.get("/")
    assert page.status_code == 200
    assert "居家老人跌倒检测与呼救响应系统" in page.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "async function refreshAll" in script.text
