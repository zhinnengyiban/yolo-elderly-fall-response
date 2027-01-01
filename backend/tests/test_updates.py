"""事件页轻量版本接口：权限、数据和变化检测测试。"""

from __future__ import annotations


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _version(client, headers: dict[str, str]) -> str:
    response = client.get("/api/v1/updates/version", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["version"]


def test_update_version_changes_for_visible_events_only(client, seeded):
    admin = _login(client, "admin1", "admin123")
    family1 = _login(client, "family1", "family123")
    family2 = _login(client, "family2", "family123")
    community = _login(client, "community1", "community123")
    assert client.get("/api/v1/updates/version").status_code == 401

    admin_before = _version(client, admin)
    family1_before = _version(client, family1)
    family2_before = _version(client, family2)
    community_before = _version(client, community)

    created = client.post(
        "/api/v1/events",
        headers=admin,
        json={"elder_id": seeded["elder"].id, "model_confidence": 0.9},
    )
    assert created.status_code == 201, created.text
    event_id = created.json()["id"]
    assert _version(client, admin) != admin_before
    assert _version(client, community) != community_before
    family1_after_event = _version(client, family1)
    assert family1_after_event != family1_before
    assert _version(client, family2) == family2_before

    helped = client.post(
        f"/api/v1/events/{event_id}/voice-response",
        headers=admin,
        json={"response_type": "HELP", "transcript": "救命"},
    )
    assert helped.status_code == 200, helped.text
    assert _version(client, family1) != family1_after_event
    assert _version(client, family2) == family2_before
