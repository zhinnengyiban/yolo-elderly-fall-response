"""账号认证：PBKDF2 密码哈希与 JWT 访问令牌。"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import User
from app.services.common import ServiceError

PBKDF2_ITERATIONS = 120_000
JWT_SECRET = os.getenv("FALL_JWT_SECRET", "dev-only-change-me-please-set-FALL_JWT_SECRET-at-least-32-bytes")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("FALL_TOKEN_EXPIRE_MINUTES", "480"))


def hash_password(password: str, *, iterations: int = PBKDF2_ITERATIONS) -> str:
    """生成 PBKDF2-HMAC-SHA256 密码哈希，格式：算法$迭代次数$盐$哈希。"""
    if not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("ascii"), iterations
    ).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """验证明文密码与保存的 PBKDF2 哈希是否一致。"""
    if not password or not stored_hash:
        return False
    try:
        algorithm, iterations_text, salt, expected = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(iterations_text)
    except (ValueError, TypeError):
        return False
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("ascii"), iterations
    ).hex()
    return hmac.compare_digest(digest, expected)


def authenticate_user(db: Session, username: str, password: str) -> User:
    """校验用户名和密码，失败时返回统一的 401，不泄露用户是否存在。"""
    user = db.scalar(select(User).where(User.username == username))
    if user is None or not verify_password(password, user.password_hash):
        raise ServiceError("用户名或密码错误", 401, "INVALID_CREDENTIALS")
    if not user.is_active:
        raise ServiceError("账号已停用", 403, "USER_DISABLED")
    return user


def create_access_token(user: User, *, expire_minutes: int | None = None) -> str:
    """签发带用户 ID、用户名、角色的 JWT；可为后台检测进程签发较长有效期令牌。"""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "iat": now,
        "exp": now + timedelta(
            minutes=ACCESS_TOKEN_EXPIRE_MINUTES if expire_minutes is None else expire_minutes
        ),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> int:
    """解码 JWT 并返回用户 ID；令牌无效或过期时返回 401 业务错误。"""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        raise ServiceError("登录已过期或令牌无效", 401, "INVALID_TOKEN") from None
