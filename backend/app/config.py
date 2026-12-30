"""系统运行参数。可通过环境变量调整语音与告警超时。"""

from __future__ import annotations

import os

VOICE_RESPONSE_TIMEOUT_SECONDS = int(os.getenv("FALL_VOICE_TIMEOUT_SECONDS", "15"))
FAMILY_ACK_TIMEOUT_SECONDS = int(os.getenv("FALL_FAMILY_ACK_TIMEOUT_SECONDS", "60"))
