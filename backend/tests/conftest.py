"""后端测试夹具：内存 SQLite、数据库会话和 FastAPI 测试客户端。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))
os.environ.setdefault("FALL_SCHEDULER_ENABLED", "0")
os.environ["FALL_AUTO_VOICE_ENABLED"] = "0"
os.environ.pop("FALL_NOTIFY_WEBHOOK_URL", None)

from app import models  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services.auth import hash_password  # noqa: E402


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def seeded(db):
    family = models.User(
        username="family1", display_name="家属", role="FAMILY", password_hash=hash_password("family123")
    )
    family2 = models.User(
        username="family2", display_name="家属二", role="FAMILY", password_hash=hash_password("family123")
    )
    community = models.User(
        username="community1",
        display_name="社区人员",
        role="COMMUNITY",
        password_hash=hash_password("community123"),
    )
    admin = models.User(
        username="admin1", display_name="管理员", role="ADMIN", password_hash=hash_password("admin123")
    )
    elder = models.Elder(name="测试老人")
    elder2 = models.Elder(name="测试老人二")
    db.add_all([family, family2, community, admin, elder, elder2])
    db.flush()
    guardian = models.ElderGuardian(
        elder_id=elder.id, user_id=family.id, relation="子女", is_primary=1
    )
    guardian2 = models.ElderGuardian(
        elder_id=elder2.id, user_id=family2.id, relation="子女", is_primary=1
    )
    db.add_all([guardian, guardian2])
    db.commit()
    for item in (family, family2, community, admin, elder, elder2, guardian, guardian2):
        db.refresh(item)
    return {
        "family": family,
        "family2": family2,
        "community": community,
        "admin": admin,
        "elder": elder,
        "elder2": elder2,
        "guardian": guardian,
        "guardian2": guardian2,
    }


@pytest.fixture
def client(db):
    def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    test_client = TestClient(app)
    try:
        yield test_client
    finally:
        test_client.close()
        app.dependency_overrides.clear()
