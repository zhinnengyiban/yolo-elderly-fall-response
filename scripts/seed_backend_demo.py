#!/usr/bin/env python3
"""初始化后端演示数据：账号、两位老人、监护关系与摄像头点位。

用法（在项目根目录）：
    .venv\\Scripts\\python.exe scripts\\seed_backend_demo.py

脚本可以重复执行：已有账号会重置演示密码，老人、监护关系和摄像头按名称补齐。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.database import DATABASE_URL, SessionLocal, init_db  # noqa: E402
from app.models import Camera, Contact, Elder, ElderGuardian, User  # noqa: E402
from app.services.auth import hash_password  # noqa: E402


def main() -> int:
    init_db()
    with SessionLocal() as db:
        users = [
            ("family1", "演示家属一", "FAMILY", "family123"),
            ("community1", "演示社区人员", "COMMUNITY", "community123"),
            ("admin1", "演示管理员", "ADMIN", "admin123"),
            ("family2", "演示家属二", "FAMILY", "family123"),
        ]
        users_by_name: dict[str, User] = {}
        for username, display_name, role, password in users:
            existing = db.scalar(select(User).where(User.username == username))
            if existing is None:
                existing = User(
                    username=username,
                    display_name=display_name,
                    role=role,
                    password_hash=hash_password(password),
                )
                db.add(existing)
            else:
                # 演示脚本每次重置演示账号密码，方便重新登录
                existing.password_hash = hash_password(password)
                existing.role = role
                existing.display_name = display_name
                existing.is_active = 1
            users_by_name[username] = existing

        elder_specs = [("演示老人", "UNKNOWN"), ("演示老人二", "UNKNOWN")]
        elders: dict[str, Elder] = {}
        for name, gender in elder_specs:
            elder = db.scalar(select(Elder).where(Elder.name == name))
            if elder is None:
                elder = Elder(name=name, gender=gender)
                db.add(elder)
            elders[name] = elder
        db.flush()

        guardian_specs = [
            ("演示老人", "family1", "子女", 1),
            ("演示老人二", "family2", "子女", 1),
        ]
        for elder_name, username, relation, is_primary in guardian_specs:
            elder = elders[elder_name]
            user = users_by_name[username]
            link = db.scalar(
                select(ElderGuardian).where(
                    ElderGuardian.elder_id == elder.id,
                    ElderGuardian.user_id == user.id,
                )
            )
            if link is None:
                db.add(
                    ElderGuardian(
                        elder_id=elder.id,
                        user_id=user.id,
                        relation=relation,
                        is_primary=is_primary,
                    )
                )
            else:
                link.relation = relation
                link.is_primary = is_primary

        camera_specs = [
            ("演示老人", "客厅摄像头", "LIVING_ROOM"),
            ("演示老人二", "卧室摄像头", "BEDROOM"),
        ]
        for elder_name, name, room_type in camera_specs:
            elder = elders[elder_name]
            camera = db.scalar(
                select(Camera).where(Camera.elder_id == elder.id, Camera.name == name)
            )
            if camera is None:
                db.add(
                    Camera(
                        elder_id=elder.id,
                        name=name,
                        room_type=room_type,
                        stream_url=None,
                        status="OFFLINE",
                    )
                )

        contact_specs = [
            ("演示老人", "演示家属一", "13800000001", "子女", 1),
            ("演示老人二", "演示家属二", "13800000002", "子女", 1),
        ]
        for elder_name, name, phone, relation, priority in contact_specs:
            elder = elders[elder_name]
            contact = db.scalar(
                select(Contact).where(Contact.elder_id == elder.id, Contact.name == name)
            )
            if contact is None:
                db.add(
                    Contact(
                        elder_id=elder.id,
                        name=name,
                        phone=phone,
                        relation=relation,
                        priority=priority,
                        notify_channel="IN_APP",
                        is_active=1,
                    )
                )
            else:
                contact.phone = phone
                contact.relation = relation
                contact.priority = priority
                contact.notify_channel = "IN_APP"
                contact.is_active = 1

        db.commit()
        print("演示数据已准备：")
        for user in db.scalars(select(User).order_by(User.id)).all():
            print(f"  用户 id={user.id} username={user.username} role={user.role} name={user.display_name}")
        for elder in db.scalars(select(Elder).order_by(Elder.id)).all():
            print(f"  老人 id={elder.id} name={elder.name}")
        for link, user in db.execute(
            select(ElderGuardian, User)
            .join(User, User.id == ElderGuardian.user_id)
            .order_by(ElderGuardian.id)
        ).all():
            print(f"  监护关系：老人 id={link.elder_id} ← 用户 {user.username}（{link.relation or '未填写'}）")
        for camera in db.scalars(select(Camera).order_by(Camera.id)).all():
            print(
                f"  摄像头 id={camera.id} name={camera.name} elder_id={camera.elder_id} "
                f"room_type={camera.room_type} status={camera.status}"
            )
        for contact in db.scalars(select(Contact).order_by(Contact.id)).all():
            print(
                f"  联系人 id={contact.id} elder_id={contact.elder_id} "
                f"name={contact.name} phone={contact.phone} priority={contact.priority}"
            )
    print("演示账号：family1/family123，family2/family123，community1/community123，admin1/admin123")
    print(f"数据库：{DATABASE_URL}（默认文件不进入 Git）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
