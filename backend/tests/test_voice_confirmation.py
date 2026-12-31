"""真实语音确认接口测试：短语映射、提示窗口延长和语音结果提交。"""

from __future__ import annotations

from datetime import datetime

from app.services import voice_confirmation
from app.services.voice_confirmation import (
    VoiceDialogResult,
    classify_voice_transcript,
    load_voice_config,
)


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _create_event(client, headers: dict[str, str], elder_id: int) -> dict:
    response = client.post(
        "/api/v1/events",
        headers=headers,
        json={"elder_id": elder_id, "model_confidence": 0.9, "rule_version": "voice-test"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _detail(client, headers: dict[str, str], event_id: int) -> dict:
    response = client.get(f"/api/v1/events/{event_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_voice_phrase_mapping_and_confidence():
    config = load_voice_config()
    assert classify_voice_transcript("救命", 0.95, config)[0] == "HELP"
    assert classify_voice_transcript("我没事。", 0.95, config)[0] == "SAFE"
    assert classify_voice_transcript("我没事", 0.1, config)[0] is None
    assert "置信度" in classify_voice_transcript("我没事", 0.1, config)[1]
    assert classify_voice_transcript("今天天气不错", 0.95, config)[0] is None
    assert "有效回答" in classify_voice_transcript("今天天气不错", 0.95, config)[1]
    assert classify_voice_transcript(None, None, config)[0] is None
    assert {item["response_type"] for item in config["phrases"]} == {"SAFE", "HELP"}


def test_voice_confirmation_submits_help_and_safe(client, seeded, monkeypatch):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")

    monkeypatch.setattr(
        voice_confirmation, "run_voice_dialog", lambda: VoiceDialogResult(True, "救命", 0.98)
    )
    help_event = _create_event(client, admin_headers, seeded["elder"].id)
    helped = client.post(
        f"/api/v1/events/{help_event['id']}/voice-confirm", headers=admin_headers
    )
    assert helped.status_code == 200, helped.text
    helped_body = helped.json()
    assert helped_body["understood"] is True
    assert helped_body["response_type"] == "HELP"
    assert helped_body["transcript"] == "救命"
    assert helped_body["event"]["status"] == "ALARMING"
    assert helped_body["alert"]["level"] == "FAMILY"
    detail = _detail(client, admin_headers, help_event["id"])
    assert detail["voice_confirmation"]["response_type"] == "HELP"
    assert detail["voice_confirmation"]["transcript"] == "救命"
    answered_again = client.post(
        f"/api/v1/events/{help_event['id']}/voice-confirm", headers=admin_headers
    )
    assert answered_again.status_code == 409
    assert answered_again.json()["code"] == "INVALID_EVENT_STATUS"

    monkeypatch.setattr(
        voice_confirmation, "run_voice_dialog", lambda: VoiceDialogResult(True, "我没事", 0.99)
    )
    safe_event = _create_event(client, admin_headers, seeded["elder"].id)
    safe = client.post(
        f"/api/v1/events/{safe_event['id']}/voice-confirm", headers=admin_headers
    )
    assert safe.status_code == 200, safe.text
    safe_body = safe.json()
    assert safe_body["understood"] is True
    assert safe_body["response_type"] == "SAFE"
    assert safe_body["event"]["status"] == "DOWNGRADED"
    assert safe_body["alert"] is None
    assert client.post(
        f"/api/v1/events/{safe_event['id']}/voice-confirm", headers=family_headers
    ).status_code == 403


def test_voice_confirmation_no_speech_extends_deadline(client, seeded, monkeypatch):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")
    event = _create_event(client, admin_headers, seeded["elder"].id)
    initial = _detail(client, admin_headers, event["id"])["voice_confirmation"]["deadline_at"]
    initial_deadline = datetime.fromisoformat(initial)

    monkeypatch.setattr(
        voice_confirmation, "run_voice_dialog", lambda: VoiceDialogResult(False, None, None)
    )
    no_speech = client.post(
        f"/api/v1/events/{event['id']}/voice-confirm", headers=admin_headers
    )
    assert no_speech.status_code == 200, no_speech.text
    assert no_speech.json()["understood"] is False
    assert no_speech.json()["response_type"] is None
    assert "没有听到" in no_speech.json()["message"]
    detail = _detail(client, admin_headers, event["id"])
    assert detail["status"] == "AWAITING_RESPONSE"
    assert datetime.fromisoformat(detail["voice_confirmation"]["deadline_at"]) > initial_deadline

    monkeypatch.setattr(
        voice_confirmation,
        "run_voice_dialog",
        lambda: VoiceDialogResult(True, "今天天气不错", 0.9),
    )
    unknown = client.post(
        f"/api/v1/events/{event['id']}/voice-confirm", headers=admin_headers
    )
    assert unknown.status_code == 200
    assert unknown.json()["understood"] is False
    assert unknown.json()["transcript"] == "今天天气不错"
    assert "有效回答" in unknown.json()["message"]
    assert _detail(client, admin_headers, event["id"])["status"] == "AWAITING_RESPONSE"

    monkeypatch.setattr(
        voice_confirmation, "run_voice_dialog", lambda: VoiceDialogResult(True, "救命", 0.05)
    )
    low = client.post(f"/api/v1/events/{event['id']}/voice-confirm", headers=admin_headers)
    assert low.status_code == 200
    assert low.json()["understood"] is False
    assert "置信度" in low.json()["message"]
    assert _detail(client, admin_headers, event["id"])["status"] == "AWAITING_RESPONSE"

    assert client.post(
        f"/api/v1/events/{event['id']}/voice-confirm", headers=family_headers
    ).status_code == 403
