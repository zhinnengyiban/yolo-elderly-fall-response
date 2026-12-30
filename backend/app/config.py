"""系统运行参数。可通过环境变量调整语音与告警超时。"""

from __future__ import annotations

import os

VOICE_RESPONSE_TIMEOUT_SECONDS = int(os.getenv("FALL_VOICE_TIMEOUT_SECONDS", "15"))
FAMILY_ACK_TIMEOUT_SECONDS = int(os.getenv("FALL_FAMILY_ACK_TIMEOUT_SECONDS", "60"))
SCHEDULER_SESSION_HEARTBEAT_TIMEOUT_SECONDS = int(
    os.getenv("FALL_SESSION_HEARTBEAT_TIMEOUT_SECONDS", "30")
)
SCHEDULER_INTERVAL_SECONDS = float(os.getenv("FALL_SCHEDULER_INTERVAL_SECONDS", "2"))
SCHEDULER_ENABLED = os.getenv("FALL_SCHEDULER_ENABLED", "1").strip().lower() not in {"0", "false", "no"}
