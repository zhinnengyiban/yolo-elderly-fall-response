"""前端摄像头启停接口测试：进程管理、状态展示、权限和异常兜底。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.services import detection_control
from app.services.auth import decode_access_token


class FakeProcess:
    """替代真实 Popen：记录启动参数，等待时模拟工作进程正常退出。"""

    def __init__(self, command: list[str], **kwargs: object) -> None:
        self.command = command
        self.kwargs = kwargs
        self.returncode: int | None = None
        self.stop_observed = False
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        env = self.kwargs.get("env", {})
        stop_file = env.get("FALL_DETECTION_STOP_FILE")
        if stop_file:
            self.stop_observed = Path(str(stop_file)).exists()
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


class StubbornProcess(FakeProcess):
    """收到停止标记后不退出，用于验证后端超时强制结束。"""

    def wait(self, timeout: float | None = None) -> int:
        if not self.terminated:
            raise subprocess.TimeoutExpired(self.command, timeout)
        self.returncode = -15
        return self.returncode


@pytest.fixture(autouse=True)
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(detection_control, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(detection_control, "CONTROL_DIR", tmp_path / "control")
    detection_control._managed.clear()
    detection_control._last_errors.clear()
    detection_control._preview_frames.clear()
    try:
        yield
    finally:
        for managed in list(detection_control._managed.values()):
            managed.process.terminate()
        detection_control._managed.clear()
        detection_control._last_errors.clear()
        detection_control._preview_frames.clear()


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _create_camera(client, headers: dict[str, str], elder_id: int, **overrides: object) -> dict:
    payload = {
        "elder_id": elder_id,
        "name": "客厅摄像头",
        "room_type": "LIVING_ROOM",
        "stream_url": "0",
        "status": "OFFLINE",
    }
    payload.update(overrides)
    response = client.post("/api/v1/cameras", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _camera(client, headers: dict[str, str], camera_id: int) -> dict:
    cameras = client.get("/api/v1/cameras", headers=headers).json()
    return next(item for item in cameras if item["id"] == camera_id)


def test_start_and_stop_managed_detection_process(client, seeded, monkeypatch):
    admin_headers = _login(client, "admin1", "admin123")
    camera = _create_camera(client, admin_headers, seeded["elder"].id)
    camera_id = camera["id"]
    assert camera["detection_state"] == "STOPPED"
    assert "detection_error" not in camera or camera["detection_error"] is None

    created: list[FakeProcess] = []

    def fake_popen(command: list[str], **kwargs: object) -> FakeProcess:
        process = FakeProcess(command, **kwargs)
        created.append(process)
        return process

    monkeypatch.setattr(detection_control.subprocess, "Popen", fake_popen)
    started = client.post(f"/api/v1/cameras/{camera_id}/detection/start", headers=admin_headers)
    assert started.status_code == 202, started.text
    payload = started.json()
    assert payload["detection_state"] == "STARTING"
    assert payload["detection_session_id"] is None
    assert len(created) == 1
    command = created[0].command
    assert command[0].endswith("python.exe") or command[0].endswith("python")
    assert command[1].replace("\\", "/").endswith("scripts/detection_worker.py")
    assert command[command.index("--camera-id") + 1] == str(camera_id)
    assert command[command.index("--api-url") + 1].startswith("http://")
    env = created[0].kwargs["env"]
    token = env["FALL_DETECTION_API_TOKEN"]
    assert token not in " ".join(command)
    assert decode_access_token(token) == seeded["admin"].id
    assert Path(env["FALL_DETECTION_STOP_FILE"]).parent.is_dir()

    duplicate = client.post(f"/api/v1/cameras/{camera_id}/detection/start", headers=admin_headers)
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "CAMERA_ALREADY_RUNNING"

    session = client.post(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        json={"camera_id": camera_id, "source_type": "CAMERA", "source_path": "camera-0"},
    )
    assert session.status_code == 201, session.text
    session_id = session.json()["id"]
    running = _camera(client, admin_headers, camera_id)
    assert running["status"] == "ONLINE"
    assert running["detection_state"] == "RUNNING"
    assert running["detection_session_id"] == session_id
    preview_bytes = b"\xff\xd8\xff\xe0fake-jpeg"
    uploaded = client.post(
        f"/api/v1/cameras/{camera_id}/preview-frame",
        headers={**admin_headers, "Content-Type": "image/jpeg"},
        content=preview_bytes,
    )
    assert uploaded.status_code == 204
    preview = client.get(f"/api/v1/cameras/{camera_id}/preview-frame", headers=admin_headers)
    assert preview.status_code == 200
    assert preview.content == preview_bytes
    assert preview.headers["content-type"].startswith("image/jpeg")
    assert preview.headers["cache-control"] == "no-store"

    stopped = client.post(f"/api/v1/cameras/{camera_id}/detection/stop", headers=admin_headers)
    assert stopped.status_code == 200, stopped.text
    stopped_camera = stopped.json()
    assert stopped_camera["detection_state"] == "STOPPED"
    assert stopped_camera["status"] == "OFFLINE"
    assert created[0].stop_observed is True
    assert not Path(env["FALL_DETECTION_STOP_FILE"]).exists()
    unavailable = client.get(
        f"/api/v1/cameras/{camera_id}/preview-frame", headers=admin_headers
    )
    assert unavailable.status_code == 404
    assert unavailable.json()["code"] == "PREVIEW_NOT_AVAILABLE"

    sessions = client.get(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        params={"camera_id": camera_id},
    ).json()
    assert [item["status"] for item in sessions] == ["STOPPED"]
    assert "后端收尾" in (sessions[0]["error_message"] or "")
    logs = list((detection_control.LOG_DIR).glob("detection-camera-*.log"))
    assert len(logs) == 1
    assert "启动摄像头" in logs[0].read_text(encoding="utf-8")


def test_external_session_blocks_control_and_requires_admin(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    camera = _create_camera(client, admin_headers, seeded["elder"].id)
    camera_id = camera["id"]

    session = client.post(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        json={"camera_id": camera_id, "source_type": "CAMERA", "source_path": "camera-0"},
    ).json()
    external = _camera(client, admin_headers, camera_id)
    assert external["detection_state"] == "EXTERNAL"
    assert external["detection_session_id"] == session["id"]

    start = client.post(f"/api/v1/cameras/{camera_id}/detection/start", headers=admin_headers)
    assert start.status_code == 409
    assert start.json()["code"] == "CAMERA_ALREADY_RUNNING"
    stop = client.post(f"/api/v1/cameras/{camera_id}/detection/stop", headers=admin_headers)
    assert stop.status_code == 409
    assert stop.json()["code"] == "EXTERNAL_DETECTION_RUNNING"

    for action in ("start", "stop"):
        denied = client.post(
            f"/api/v1/cameras/{camera_id}/detection/{action}", headers=family_headers
        )
        assert denied.status_code == 403
    missing = client.post("/api/v1/cameras/99999/detection/start", headers=admin_headers)
    assert missing.status_code == 404


def test_start_validation_and_failure_is_visible(client, seeded, monkeypatch):
    admin_headers = _login(client, "admin1", "admin123")
    no_stream = _create_camera(
        client, admin_headers, seeded["elder"].id, name="未配置视频源", stream_url=None
    )
    no_stream_start = client.post(
        f"/api/v1/cameras/{no_stream['id']}/detection/start", headers=admin_headers
    )
    assert no_stream_start.status_code == 409
    assert no_stream_start.json()["code"] == "CAMERA_STREAM_NOT_CONFIGURED"

    disabled = _create_camera(client, admin_headers, seeded["elder"].id, name="停用摄像头")
    client.patch(
        f"/api/v1/cameras/{disabled['id']}",
        headers=admin_headers,
        json={"status": "DISABLED"},
    )
    disabled_start = client.post(
        f"/api/v1/cameras/{disabled['id']}/detection/start", headers=admin_headers
    )
    assert disabled_start.status_code == 409
    assert disabled_start.json()["code"] == "CAMERA_DISABLED"

    camera = _create_camera(client, admin_headers, seeded["elder"].id)
    camera_id = camera["id"]

    def broken_popen(command: list[str], **kwargs: object) -> FakeProcess:
        raise OSError("camera busy")

    monkeypatch.setattr(detection_control.subprocess, "Popen", broken_popen)
    failed = client.post(f"/api/v1/cameras/{camera_id}/detection/start", headers=admin_headers)
    assert failed.status_code == 500
    assert failed.json()["code"] == "DETECTION_START_FAILED"
    failed_camera = _camera(client, admin_headers, camera_id)
    assert failed_camera["detection_state"] == "FAILED"
    assert "camera busy" in failed_camera["detection_error"]

    def working_popen(command: list[str], **kwargs: object) -> FakeProcess:
        return FakeProcess(command, **kwargs)

    monkeypatch.setattr(detection_control.subprocess, "Popen", working_popen)
    recovered = client.post(f"/api/v1/cameras/{camera_id}/detection/start", headers=admin_headers)
    assert recovered.status_code == 202, recovered.text
    assert recovered.json()["detection_state"] == "STARTING"
    stopped = client.post(f"/api/v1/cameras/{camera_id}/detection/stop", headers=admin_headers)
    assert stopped.status_code == 200, stopped.text


def test_stop_force_terminates_unresponsive_worker(client, seeded, monkeypatch):
    admin_headers = _login(client, "admin1", "admin123")
    camera = _create_camera(client, admin_headers, seeded["elder"].id)
    camera_id = camera["id"]
    created: list[StubbornProcess] = []

    def stubborn_popen(command: list[str], **kwargs: object) -> StubbornProcess:
        process = StubbornProcess(command, **kwargs)
        created.append(process)
        return process

    monkeypatch.setattr(detection_control.subprocess, "Popen", stubborn_popen)
    monkeypatch.setattr(detection_control, "DETECTION_STOP_TIMEOUT_SECONDS", 0.01)
    assert client.post(
        f"/api/v1/cameras/{camera_id}/detection/start", headers=admin_headers
    ).status_code == 202
    session = client.post(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        json={"camera_id": camera_id, "source_type": "CAMERA", "source_path": "camera-0"},
    ).json()

    stopped = client.post(f"/api/v1/cameras/{camera_id}/detection/stop", headers=admin_headers)
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["detection_state"] == "STOPPED"
    assert created[0].terminated is True
    assert created[0].killed is False
    sessions = client.get(
        "/api/v1/detection-sessions",
        headers=admin_headers,
        params={"camera_id": camera_id},
    ).json()
    assert sessions[0]["id"] == session["id"]
    assert sessions[0]["status"] == "STOPPED"
    assert "强制结束" in (sessions[0]["error_message"] or "")


def test_preview_upload_validation_and_permissions(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    camera = _create_camera(client, admin_headers, seeded["elder"].id)
    camera_id = camera["id"]

    missing = client.get(f"/api/v1/cameras/{camera_id}/preview-frame", headers=admin_headers)
    assert missing.status_code == 404
    assert missing.json()["code"] == "PREVIEW_NOT_AVAILABLE"

    wrong_type = client.post(
        f"/api/v1/cameras/{camera_id}/preview-frame",
        headers={**admin_headers, "Content-Type": "text/plain"},
        content=b"not-an-image",
    )
    assert wrong_type.status_code == 415
    assert wrong_type.json()["code"] == "INVALID_PREVIEW_FORMAT"

    invalid_jpeg = client.post(
        f"/api/v1/cameras/{camera_id}/preview-frame",
        headers={**admin_headers, "Content-Type": "image/jpeg"},
        content=b"not-a-jpeg",
    )
    assert invalid_jpeg.status_code == 400
    assert invalid_jpeg.json()["code"] == "INVALID_PREVIEW_FRAME"

    frame = b"\xff\xd8\xff\xe0preview-ok"
    assert client.post(
        f"/api/v1/cameras/{camera_id}/preview-frame",
        headers={**admin_headers, "Content-Type": "image/jpeg"},
        content=frame,
    ).status_code == 204
    assert client.get(
        f"/api/v1/cameras/{camera_id}/preview-frame", headers=family_headers
    ).status_code == 403
    assert client.post(
        f"/api/v1/cameras/{camera_id}/preview-frame",
        headers={**family_headers, "Content-Type": "image/jpeg"},
        content=frame,
    ).status_code == 403
    assert client.get(
        "/api/v1/cameras/99999/preview-frame", headers=admin_headers
    ).status_code == 404
