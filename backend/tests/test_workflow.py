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
    assert result == {
        "voice_timeouts": 0,
        "alerts_escalated": 0,
        "sessions_expired": 0,
        "notifications_sent": 0,
        "notifications_retrying": 0,
        "notifications_failed": 0,
    }
    db.expire_all()
    assert db.get(FallEvent, event.id).status == "AWAITING_RESPONSE"

    # 截止时间之后，后台扫描自动标记无应答并创建家属告警
    result = run_timeout_scan(db, now=t0 + timedelta(seconds=16))
    assert result == {
        "voice_timeouts": 1,
        "alerts_escalated": 0,
        "sessions_expired": 0,
        "notifications_sent": 0,
        "notifications_retrying": 0,
        "notifications_failed": 0,
    }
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
    assert result == {
        "voice_timeouts": 0,
        "alerts_escalated": 1,
        "sessions_expired": 0,
        "notifications_sent": 0,
        "notifications_retrying": 0,
        "notifications_failed": 0,
    }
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
    assert result == {
        "voice_timeouts": 0,
        "alerts_escalated": 0,
        "sessions_expired": 0,
        "notifications_sent": 0,
        "notifications_retrying": 0,
        "notifications_failed": 0,
    }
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


def test_camera_and_guardian_management(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    family2_headers = _login(client, "family2", "family123")
    community_headers = _login(client, "community1", "community123")
    elder = seeded["elder"]
    elder2 = seeded["elder2"]

    stream_url = "rtsp://demo:secret@192.0.2.10:554/stream1"
    created = client.post(
        "/api/v1/cameras",
        headers=admin_headers,
        json={
            "elder_id": elder.id,
            "name": "客厅摄像头",
            "room_type": "LIVING_ROOM",
            "stream_url": stream_url,
            "privacy_masked": 1,
            "status": "OFFLINE",
        },
    )
    assert created.status_code == 201, created.text
    camera = created.json()
    camera_id = camera["id"]
    assert camera["stream_url"] == stream_url
    assert camera["privacy_masked"] == 1

    # 家属只能看到已绑定老人的摄像头，且拿不到 RTSP 地址
    family_cameras = client.get("/api/v1/cameras", headers=family_headers).json()
    assert [item["id"] for item in family_cameras] == [camera_id]
    assert family_cameras[0]["stream_url"] is None
    assert client.get("/api/v1/cameras", headers=family2_headers).json() == []
    community_cameras = client.get("/api/v1/cameras", headers=community_headers).json()
    assert [item["id"] for item in community_cameras] == [camera_id]
    assert community_cameras[0]["stream_url"] is None

    denied_create = client.post(
        "/api/v1/cameras",
        headers=family_headers,
        json={"elder_id": elder.id, "name": "越权摄像头"},
    )
    assert denied_create.status_code == 403
    assert denied_create.json()["code"] == "FORBIDDEN_ROLE"

    denied_elder = client.get(f"/api/v1/elders/{elder.id}", headers=family2_headers)
    assert denied_elder.status_code == 403
    assert denied_elder.json()["code"] == "FORBIDDEN_DATA"

    # 管理员为老人一增加第二监护关系后，family2 可以访问老人一
    added = client.post(
        f"/api/v1/elders/{elder.id}/guardians",
        headers=admin_headers,
        json={"user_id": seeded["family2"].id, "relation": "其他亲属", "is_primary": False},
    )
    assert added.status_code == 201, added.text
    assert added.json()["username"] == "family2"
    assert [item["id"] for item in client.get("/api/v1/cameras", headers=family2_headers).json()] == [
        camera_id
    ]
    family2_elders = client.get("/api/v1/elders", headers=family2_headers).json()
    assert {item["id"] for item in family2_elders} == {elder.id, elder2.id}

    guardians = client.get(
        f"/api/v1/elders/{elder.id}/guardians", headers=admin_headers
    ).json()
    assert {item["username"] for item in guardians} == {"family1", "family2"}
    assert client.get(
        f"/api/v1/elders/{elder.id}/guardians", headers=family_headers
    ).status_code == 403

    patched = client.patch(
        f"/api/v1/cameras/{camera_id}",
        headers=admin_headers,
        json={"name": "客厅主摄像头", "status": "ONLINE"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "客厅主摄像头"
    assert patched.json()["status"] == "ONLINE"
    assert patched.json()["stream_url"] == stream_url
    denied_patch = client.patch(
        f"/api/v1/cameras/{camera_id}",
        headers=family_headers,
        json={"name": "越权修改"},
    )
    assert denied_patch.status_code == 403

    removed = client.delete(
        f"/api/v1/elders/{elder.id}/guardians/{seeded['family2'].id}",
        headers=admin_headers,
    )
    assert removed.status_code == 204
    assert client.get("/api/v1/cameras", headers=family2_headers).json() == []
    assert [item["id"] for item in client.get("/api/v1/elders", headers=family2_headers).json()] == [
        elder2.id
    ]

    second_camera = client.post(
        "/api/v1/cameras",
        headers=admin_headers,
        json={"elder_id": elder2.id, "name": "卧室摄像头", "room_type": "BEDROOM"},
    )
    assert second_camera.status_code == 201
    assert [item["id"] for item in client.get("/api/v1/cameras", headers=family_headers).json()] == [
        camera_id
    ]
    assert [item["id"] for item in client.get("/api/v1/cameras", headers=family2_headers).json()] == [
        second_camera.json()["id"]
    ]
    filtered = client.get(
        "/api/v1/cameras", params={"elder_id": elder2.id}, headers=family2_headers
    ).json()
    assert [item["name"] for item in filtered] == ["卧室摄像头"]

    wrong_role = client.post(
        f"/api/v1/elders/{elder.id}/guardians",
        headers=admin_headers,
        json={"user_id": seeded["community"].id},
    )
    assert wrong_role.status_code == 403
    assert wrong_role.json()["code"] == "FORBIDDEN_ROLE"

    users = client.get("/api/v1/users", headers=admin_headers)
    assert users.status_code == 200
    assert {"admin1", "family1", "family2", "community1"} <= {
        item["username"] for item in users.json()
    }
    assert client.get("/api/v1/users", headers=family_headers).status_code == 403


def test_family_data_isolation(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    family2_headers = _login(client, "family2", "family123")
    community_headers = _login(client, "community1", "community123")

    event1 = _create_event(client, seeded["elder"].id)
    event2 = _create_event(client, seeded["elder2"].id)

    assert [item["id"] for item in client.get("/api/v1/events", headers=family_headers).json()] == [
        event1["id"]
    ]
    assert [item["id"] for item in client.get("/api/v1/events", headers=family2_headers).json()] == [
        event2["id"]
    ]
    assert len(client.get("/api/v1/events", headers=community_headers).json()) == 2
    assert len(client.get("/api/v1/events", headers=admin_headers).json()) == 2

    denied_detail = client.get(f"/api/v1/events/{event2['id']}", headers=family_headers)
    assert denied_detail.status_code == 403
    assert denied_detail.json()["code"] == "FORBIDDEN_DATA"
    denied_snapshot = client.get(
        f"/api/v1/events/{event2['id']}/snapshot", headers=family_headers
    )
    assert denied_snapshot.status_code == 403

    voice1 = client.post(
        f"/api/v1/events/{event1['id']}/voice-response",
        headers=admin_headers,
        json={"response_type": "HELP"},
    ).json()
    voice2 = client.post(
        f"/api/v1/events/{event2['id']}/voice-response",
        headers=admin_headers,
        json={"response_type": "HELP"},
    ).json()
    alert1_id = voice1["alert"]["id"]
    alert2_id = voice2["alert"]["id"]

    denied_ack = client.post(f"/api/v1/alerts/{alert2_id}/acknowledge", headers=family_headers)
    assert denied_ack.status_code == 403
    assert denied_ack.json()["code"] == "FORBIDDEN_DATA"
    ack1 = client.post(f"/api/v1/alerts/{alert1_id}/acknowledge", headers=family_headers)
    assert ack1.status_code == 200
    ack2 = client.post(f"/api/v1/alerts/{alert2_id}/acknowledge", headers=admin_headers)
    assert ack2.status_code == 200
    order1_id = ack1.json()["work_order"]["id"]
    order2_id = ack2.json()["work_order"]["id"]

    orders = client.get("/api/v1/work-orders", headers=family_headers).json()
    assert [item["id"] for item in orders] == [order1_id]
    denied_order = client.post(
        f"/api/v1/work-orders/{order2_id}/accept", headers=family_headers
    )
    assert denied_order.status_code == 403
    assert denied_order.json()["code"] == "FORBIDDEN_DATA"

    denied_review = client.post(
        f"/api/v1/events/{event2['id']}/review",
        headers=family_headers,
        json={"verdict": "TRUE_FALL"},
    )
    assert denied_review.status_code == 403
    assert denied_review.json()["code"] == "FORBIDDEN_DATA"

    summary1 = client.get("/api/v1/dashboard/summary", headers=family_headers).json()
    assert summary1["events_total"] == 1
    assert summary1["alerts_total"] == 1
    assert summary1["work_orders_total"] == 1
    summary_admin = client.get("/api/v1/dashboard/summary", headers=admin_headers).json()
    assert summary_admin["events_total"] == 2
    assert summary_admin["alerts_total"] == 2
    assert summary_admin["work_orders_total"] == 2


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
    assert 'id="view-tabs"' in page.text
    assert 'id="manage-view"' in page.text
    assert 'id="manage-tab-people"' in page.text
    assert 'id="camera-form"' in page.text
    assert 'id="camera-preview-canvas"' in page.text
    assert 'id="camera-preview-select"' in page.text
    assert 'id="guardian-form"' in page.text
    assert 'id="user-form"' in page.text
    assert 'id="elder-form"' in page.text
    assert 'id="contact-form"' in page.text
    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "async function refreshAll" in script.text
    assert "async function loadManageData" in script.text
    assert "async function refreshCameraList" in script.text
    assert "async function refreshLivePreview" in script.text
    assert "async function pollEventChanges" in script.text
    assert "async function handleCameraSubmit" in script.text
    assert "start-camera-detection" in script.text
    assert "stop-camera-detection" in script.text
    assert "voice-confirm" in script.text
    assert "markPreviewInterrupted" in script.text
    assert "async function handleGuardianSubmit" in script.text
    assert "async function handleUserSubmit" in script.text
    assert "async function handleElderSubmit" in script.text
    assert "async function handleContactSubmit" in script.text
