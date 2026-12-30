"""管理员账号、老人档案和紧急联系人接口测试。"""

from __future__ import annotations


def _login(client, username: str, password: str) -> dict[str, str]:
    response = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_user_management_and_self_protection(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")

    created = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={
            "username": "family3",
            "display_name": "新家属",
            "role": "FAMILY",
            "password": "newpass123",
            "phone": "13900000003",
        },
    )
    assert created.status_code == 201, created.text
    created_user = created.json()
    user_id = created_user["id"]
    assert created_user["username"] == "family3"
    assert created_user["phone"] == "13900000003"
    assert "password" not in created_user

    new_headers = _login(client, "family3", "newpass123")
    assert client.get("/api/v1/elders", headers=new_headers).json() == []
    assert client.get("/api/v1/dashboard/summary", headers=new_headers).json()["events_total"] == 0

    duplicate = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={
            "username": "family3",
            "display_name": "重复账号",
            "role": "FAMILY",
            "password": "newpass123",
        },
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "USERNAME_TAKEN"

    updated = client.patch(
        f"/api/v1/users/{user_id}",
        headers=admin_headers,
        json={"display_name": "改名家属", "password": "another123", "phone": None},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["display_name"] == "改名家属"
    assert updated.json()["phone"] is None
    assert client.post(
        "/api/v1/auth/login", json={"username": "family3", "password": "newpass123"}
    ).status_code == 401
    updated_headers = _login(client, "family3", "another123")

    disabled = client.patch(
        f"/api/v1/users/{user_id}", headers=admin_headers, json={"is_active": 0}
    )
    assert disabled.status_code == 200
    disabled_login = client.post(
        "/api/v1/auth/login", json={"username": "family3", "password": "another123"}
    )
    assert disabled_login.status_code == 403
    assert disabled_login.json()["code"] == "USER_DISABLED"
    assert client.get("/api/v1/auth/me", headers=updated_headers).status_code == 401

    # 管理员不能停用自己或修改自己的角色
    self_role = client.patch(
        f"/api/v1/users/{seeded['admin'].id}",
        headers=admin_headers,
        json={"role": "FAMILY"},
    )
    assert self_role.status_code == 409
    assert self_role.json()["code"] == "CANNOT_MODIFY_SELF_ADMIN"
    self_disable = client.patch(
        f"/api/v1/users/{seeded['admin'].id}",
        headers=admin_headers,
        json={"is_active": 0},
    )
    assert self_disable.status_code == 409

    denied = client.post(
        "/api/v1/users",
        headers=family_headers,
        json={
            "username": "illegal1",
            "display_name": "越权",
            "role": "ADMIN",
            "password": "illegal123",
        },
    )
    assert denied.status_code == 403


def test_elder_contact_and_onboarding_flow(client, seeded):
    admin_headers = _login(client, "admin1", "admin123")
    family_headers = _login(client, "family1", "family123")

    created_elder = client.post(
        "/api/v1/elders",
        headers=admin_headers,
        json={
            "name": "新入住老人",
            "gender": "FEMALE",
            "address": "测试路 1 号",
            "living_type": "ALONE",
        },
    )
    assert created_elder.status_code == 201, created_elder.text
    elder = created_elder.json()
    elder_id = elder["id"]
    assert elder["name"] == "新入住老人"
    assert elder["address"] == "测试路 1 号"
    assert elder["living_type"] == "ALONE"
    assert elder_id not in {item["id"] for item in client.get("/api/v1/elders", headers=family_headers).json()}
    assert client.post(
        "/api/v1/elders", headers=family_headers, json={"name": "越权建档"}
    ).status_code == 403

    updated = client.patch(
        f"/api/v1/elders/{elder_id}",
        headers=admin_headers,
        json={"name": "新入住老人（已改名）", "address": "测试路 2 号"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "新入住老人（已改名）"
    assert updated.json()["address"] == "测试路 2 号"

    second_contact = client.post(
        f"/api/v1/elders/{elder_id}/contacts",
        headers=admin_headers,
        json={
            "name": "第二联系人",
            "phone": "13900000012",
            "relation": "邻居",
            "priority": 2,
            "notify_channel": "SMS",
        },
    )
    assert second_contact.status_code == 201, second_contact.text
    first_contact = client.post(
        f"/api/v1/elders/{elder_id}/contacts",
        headers=admin_headers,
        json={
            "name": "第一联系人",
            "phone": "13900000011",
            "relation": "子女",
            "priority": 1,
        },
    )
    assert first_contact.status_code == 201
    contacts = client.get(
        f"/api/v1/elders/{elder_id}/contacts", headers=admin_headers
    ).json()
    assert [item["name"] for item in contacts] == ["第一联系人", "第二联系人"]
    assert contacts[1]["notify_channel"] == "SMS"

    bad_phone = client.post(
        f"/api/v1/elders/{elder_id}/contacts",
        headers=admin_headers,
        json={"name": "电话过短", "phone": "123"},
    )
    assert bad_phone.status_code == 422
    denied_contacts = client.get(
        f"/api/v1/elders/{elder_id}/contacts", headers=family_headers
    )
    assert denied_contacts.status_code == 403

    updated_contact = client.patch(
        f"/api/v1/contacts/{second_contact.json()['id']}",
        headers=admin_headers,
        json={"priority": 0, "is_active": 1},
    )
    assert updated_contact.status_code == 422
    updated_contact = client.patch(
        f"/api/v1/contacts/{second_contact.json()['id']}",
        headers=admin_headers,
        json={"priority": 1, "relation": "社区志愿者"},
    )
    assert updated_contact.status_code == 200, updated_contact.text
    assert updated_contact.json()["relation"] == "社区志愿者"
    assert client.patch(
        f"/api/v1/contacts/{second_contact.json()['id']}",
        headers=family_headers,
        json={"is_active": 0},
    ).status_code == 403

    new_user = client.post(
        "/api/v1/users",
        headers=admin_headers,
        json={
            "username": "family4",
            "display_name": "新家属",
            "role": "FAMILY",
            "password": "family4123",
        },
    )
    assert new_user.status_code == 201
    new_user_id = new_user.json()["id"]
    new_family_headers = _login(client, "family4", "family4123")
    contacted = client.post(
        f"/api/v1/elders/{elder_id}/guardians",
        headers=admin_headers,
        json={"user_id": new_user_id, "relation": "子女", "is_primary": True},
    )
    assert contacted.status_code == 201
    assert {item["id"] for item in client.get("/api/v1/elders", headers=new_family_headers).json()} == {
        elder_id
    }

    event = client.post(
        "/api/v1/events",
        headers=admin_headers,
        json={"elder_id": elder_id, "model_confidence": 0.91},
    )
    assert event.status_code == 201, event.text
    new_events = client.get("/api/v1/events", headers=new_family_headers).json()
    assert [item["elder_id"] for item in new_events] == [elder_id]
