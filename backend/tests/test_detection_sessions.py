"""检测会话创建、心跳、结束和超时恢复测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.models import Camera
from app.schemas import (
    DetectionSessionCreate,
    DetectionSessionHeartbeat,
    DetectionSessionStop,
)
from app.services.detection_sessions import (
    create_session,
    heartbeat_session,
    recover_stale_sessions,
    stop_session,
)


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_session_lifecycle_camera_status_and_access(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")

    camera = client.post(
        "/api/v1/cameras",
        headers=admin_headers,
        json={"elder_id": seeded["elder"].id, "name": "会话测试摄像头"},
    )
    assert camera.status_code == 201, camera.text
    camera_id = camera.json()["id"]

    created = client.post(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        json={
            "camera_id": camera_id,
            "source_type": "VIDEO_FILE",
            "source_path": "fall-01-cam0.mp4",
        },
    )
    assert created.status_code == 201, created.text
    session = created.json()
    session_id = session["id"]
    assert session["status"] == "RUNNING"
    assert session["heartbeat_at"] is not None
    assert session["source_type"] == "VIDEO_FILE"

    def camera_status() -> str:
        cameras = client.get("/api/v1/cameras", headers=admin_headers).json()
        return next(item for item in cameras if item["id"] == camera_id)["status"]

    assert camera_status() == "ONLINE"

    heartbeat = client.post(
        f"/api/v1/detection-sessions/{session_id}/heartbeat",
        headers=admin_headers,
        json={"fps": 9.8, "avg_inference_ms": 9.2},
    )
    assert heartbeat.status_code == 200, heartbeat.text
    assert heartbeat.json()["fps"] == 9.8
    assert heartbeat.json()["avg_inference_ms"] == 9.2

    event = client.post(
        "/api/v1/events",
        headers=admin_headers,
        json={
            "elder_id": seeded["elder"].id,
            "camera_id": camera_id,
            "session_id": session_id,
            "model_confidence": 0.8,
        },
    )
    assert event.status_code == 201, event.text
    assert event.json()["session_id"] == session_id

    stopped = client.post(
        f"/api/v1/detection-sessions/{session_id}/stop",
        headers=admin_headers,
        json={"status": "STOPPED", "fps": 9.7, "avg_inference_ms": 9.1},
    )
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["status"] == "STOPPED"
    assert stopped.json()["stopped_at"] is not None
    assert camera_status() == "OFFLINE"

    sessions = client.get(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        params={"camera_id": camera_id, "status": "STOPPED"},
    )
    assert sessions.status_code == 200
    assert [item["id"] for item in sessions.json()] == [session_id]

    assert client.post(
        f"/api/v1/detection-sessions/{session_id}/heartbeat",
        headers=admin_headers,
        json={},
    ).status_code == 409
    assert client.post(
        "/api/v1/detection-sessions",
        headers=family_headers,
        json={"camera_id": camera_id},
    ).status_code == 403
    assert client.get("/api/v1/detection-sessions", headers=family_headers).status_code == 403

    disabled_camera = client.post(
        "/api/v1/cameras",
        headers=admin_headers,
        json={"elder_id": seeded["elder"].id, "name": "停用摄像头"},
    ).json()["id"]
    client.patch(
        f"/api/v1/cameras/{disabled_camera}",
        headers=admin_headers,
        json={"status": "DISABLED"},
    )
    disabled_session = client.post(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        json={"camera_id": disabled_camera},
    )
    assert disabled_session.status_code == 409
    assert disabled_session.json()["code"] == "CAMERA_DISABLED"


def test_heartbeat_extends_liveness_and_stale_recovery(db, seeded):
    camera = Camera(elder_id=seeded["elder"].id, name="心跳测试摄像头", status="OFFLINE")
    db.add(camera)
    db.commit()
    db.refresh(camera)
    actor_id = seeded["admin"].id
    t0 = datetime(2026, 12, 31, 12, 0, 0)

    first = create_session(
        db,
        DetectionSessionCreate(camera_id=camera.id, source_type="VIDEO_FILE", source_path="demo.mp4"),
        actor_id,
        now=t0,
    )
    assert first.heartbeat_at == t0
    db.expire_all()
    assert db.get(Camera, camera.id).status == "ONLINE"

    heartbeat_session(
        db,
        first.id,
        DetectionSessionHeartbeat(fps=9.9, avg_inference_ms=9.0),
        actor_id,
        now=t0 + timedelta(seconds=25),
    )
    db.expire_all()
    first = db.get(type(first), first.id)
    assert first is not None
    assert first.heartbeat_at == t0 + timedelta(seconds=25)
    # 截止时间为 t0+20，但心跳在 t0+25，所以尚未超时
    assert recover_stale_sessions(db, now=t0 + timedelta(seconds=50), timeout_seconds=30) == []
    assert db.get(Camera, camera.id).status == "ONLINE"

    second = create_session(
        db,
        DetectionSessionCreate(camera_id=camera.id),
        actor_id,
        now=t0 + timedelta(seconds=55),
    )
    db.expire_all()
    recovered = recover_stale_sessions(db, now=t0 + timedelta(seconds=60), timeout_seconds=30)
    assert [item.id for item in recovered] == [first.id]
    assert recovered[0].status == "FAILED"
    assert "心跳超时" in (recovered[0].error_message or "")
    db.expire_all()
    assert db.get(type(first), first.id).status == "FAILED"
    assert db.get(type(second), second.id).status == "RUNNING"
    # 同一摄像头仍有活动会话时保持在线
    assert db.get(Camera, camera.id).status == "ONLINE"

    stopped = stop_session(
        db,
        second.id,
        DetectionSessionStop(status="STOPPED"),
        actor_id,
        now=t0 + timedelta(seconds=65),
    )
    assert stopped.status == "STOPPED"
    assert db.get(Camera, camera.id).status == "OFFLINE"
