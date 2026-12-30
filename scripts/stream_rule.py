#!/usr/bin/env python3
"""流式跌倒判定：对最近一段观测反复运行离线规则，并用冷却抑制重复报警。

这是纯标准库逻辑，不依赖 OpenCV 或 YOLO，便于单元测试。实时工作进程负责读帧、
推理和创建后端事件；本模块只决定“当前帧是否应该产生一次新报警”。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from fall_rule import RuleConfig, analyze_video_records


@dataclass(frozen=True)
class StreamAlarm:
    """一次新确认的流式报警。"""

    alarm_time_s: float
    confirmed_time_s: float
    track_id: int | None
    track_count: int


class StreamAlarmTracker:
    """增量接收采样检测记录，返回需要创建事件的报警。

    每次只保留最近 ``buffer_seconds`` 秒的观测，重新运行 ``analyze_video_records``。
    报警确认后清空缓冲；在 ``cooldown_seconds`` 内再次识别到跌倒时抑制并继续清空缓冲，
    避免同一次倒地每一帧都触发事件。
    """

    def __init__(
        self,
        config: RuleConfig | None = None,
        *,
        buffer_seconds: float = 15.0,
        cooldown_seconds: float = 60.0,
    ) -> None:
        if not math.isfinite(buffer_seconds) or buffer_seconds <= 0:
            raise ValueError("buffer_seconds 必须是大于 0 的有限数")
        if not math.isfinite(cooldown_seconds) or cooldown_seconds < 0:
            raise ValueError("cooldown_seconds 必须是非负有限数")
        self.config = config or RuleConfig()
        self.buffer_seconds = buffer_seconds
        self.cooldown_seconds = cooldown_seconds
        self._records: list[dict[str, Any]] = []
        self._last_time_s: float | None = None
        self._last_alarm_time_s: float | None = None
        self.suppressed_count = 0

    @property
    def record_count(self) -> int:
        """当前缓冲中的采样记录数。"""
        return len(self._records)

    @property
    def last_alarm_time_s(self) -> float | None:
        """最近一次真正产生报警的流时间（秒）。"""
        return self._last_alarm_time_s

    def add_record(self, record: dict[str, Any]) -> StreamAlarm | None:
        """加入一条带 time_s 和 detections 的记录，返回新报警或 None。"""
        time_s = float(record["time_s"])
        if not math.isfinite(time_s):
            raise ValueError("记录时间必须是有限数")
        if self._last_time_s is not None and time_s < self._last_time_s:
            raise ValueError("流式记录时间不能倒退")
        self._last_time_s = time_s

        self._records.append(record)
        cutoff = time_s - self.buffer_seconds
        self._records = [
            item for item in self._records if float(item["time_s"]) >= cutoff
        ]
        result = analyze_video_records(self._records, self.config)
        # 离线规则在读取到不完整尾部时，会在候选窗口尚未持续满时给未来报警时间；
        # 流式模式必须等真实流逝到该时间后才允许报警。
        if result.alarm_time_s is None or result.alarm_time_s > time_s:
            return None

        # 冷却期内再次识别到跌倒：清空缓冲，避免持续倒地反复进入候选窗口。
        if (
            self._last_alarm_time_s is not None
            and time_s - self._last_alarm_time_s < self.cooldown_seconds
        ):
            self.suppressed_count += 1
            self._records.clear()
            return None

        self._last_alarm_time_s = time_s
        self._records.clear()
        return StreamAlarm(
            alarm_time_s=result.alarm_time_s,
            confirmed_time_s=time_s,
            track_id=result.alarm_track_id,
            track_count=result.track_count,
        )
