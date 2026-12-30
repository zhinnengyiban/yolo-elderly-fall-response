#!/usr/bin/env python3
"""初始化后端演示数据：创建家属、社区人员、管理员和一位老人。

用法（在项目根目录）：
    .venv\\Scripts\\python.exe scripts\\seed_backend_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.database import DATABASE_URL, SessionLocal, init_db  # noqa: E402
from app.models import Elder, User  # noqa: E402


def main() -> int:
    init_db()
    with SessionLocal() as db:
        users = [
            ("family1", "演示家属", "FAMILY"),
            ("community1", "演示社区人员", "COMMUNITY"),
            ("admin1", "演示管理员", "ADMIN"),
        ]
        for username, display_name, role in users:
            existing = db.scalar(select(User).where(User.username == username))
            if existing is None:
                db.add(
                    User(
                        username=username,
                        display_name=display_name,
                        role=role,
                        password_hash="",  # 认证接口尚未实现，演示数据不用于登录
                    )
                )
        elder = db.scalar(select(Elder).where(Elder.name == "演示老人"))
        if elder is None:
            elder = Elder(name="演示老人", gender="UNKNOWN")
            db.add(elder)
        db.commit()
        db.refresh(elder)
        print("演示数据已准备：")
        for user in db.scalars(select(User).order_by(User.id)).all():
            print(f"  用户 id={user.id} username={user.username} role={user.role} name={user.display_name}")
        print(f"  老人 id={elder.id} name={elder.name}")
    print(f"数据库：{DATABASE_URL}（默认文件不进入 Git）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
