"""流式跌倒跟踪与冷却逻辑的单元测试（标准库 unittest）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from fall_rule import RuleConfig  # noqa: E402
from stream_rule import StreamAlarmTracker  # noqa: E402


def _record(time_s: float, *, lying: bool) -> dict[str, Any]:
    """构造一个能触发规则的单人记录。关键点只保留鼻子，其他关键点不可见。"""
    if lying:
        bbox = [80, 180, 240, 230]
        nose_y = 200.0
    else:
        bbox = [100, 40, 140, 220]
        nose_y = 50.0
    keypoints: list[list[float]] = [[120.0, nose_y, 0.99]] + [[0.0, 0.0, 0.0]] * 16
    return {
        "video": "stream-test",
        "frame_index": int(round(time_s * 10)),
        "time_s": round(time_s, 4),
        "detections": [{"bbox": bbox, "confidence": 0.93, "keypoints": keypoints}],
    }


def _feed(
    tracker: StreamAlarmTracker,
    start_s: float,
    end_s: float,
    *,
    lying: bool,
    step_s: float = 0.1,
) -> list[Any]:
    alarms = []
    count = int(round((end_s - start_s) / step_s))
    for index in range(count + 1):
        alarm = tracker.add_record(_record(start_s + index * step_s, lying=lying))
        if alarm is not None:
            alarms.append(alarm)
    return alarms


class StreamTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tracker = StreamAlarmTracker(
            RuleConfig(),
            buffer_seconds=15.0,
            cooldown_seconds=5.0,
        )

    def test_fast_fall_triggers_once(self) -> None:
        self.assertEqual(_feed(self.tracker, 0.0, 0.3, lying=False), [])
        alarms = _feed(self.tracker, 0.4, 1.3, lying=True)
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0].track_id, 0)
        self.assertEqual(alarms[0].track_count, 1)
        self.assertAlmostEqual(alarms[0].confirmed_time_s, 1.2)
        self.assertAlmostEqual(alarms[0].alarm_time_s, 1.2)
        # 报警时清空缓冲，之后只保留新的倒地观测
        self.assertEqual(self.tracker.record_count, 1)

        # 缓冲清空后继续倒地不会再次触发
        self.assertEqual(_feed(self.tracker, 1.4, 1.9, lying=True), [])
        self.assertEqual(self.tracker.suppressed_count, 0)

    def test_fall_inside_cooldown_is_suppressed_and_counted(self) -> None:
        _feed(self.tracker, 0.0, 0.3, lying=False)
        self.assertEqual(len(_feed(self.tracker, 0.4, 1.3, lying=True)), 1)

        _feed(self.tracker, 1.5, 1.8, lying=False)
        self.assertEqual(_feed(self.tracker, 2.2, 3.5, lying=True), [])
        self.assertGreaterEqual(self.tracker.suppressed_count, 1)

    def test_new_fall_after_cooldown_triggers_again(self) -> None:
        _feed(self.tracker, 0.0, 0.3, lying=False)
        self.assertEqual(len(_feed(self.tracker, 0.4, 1.3, lying=True)), 1)
        _feed(self.tracker, 1.5, 1.8, lying=False)
        _feed(self.tracker, 2.2, 3.5, lying=True)
        _feed(self.tracker, 7.0, 7.3, lying=False)
        alarms = _feed(self.tracker, 7.4, 8.7, lying=True)
        self.assertEqual(len(alarms), 1)
        self.assertAlmostEqual(alarms[0].confirmed_time_s, 8.2)

    def test_tracker_keeps_buffer_bounded(self) -> None:
        self.tracker.buffer_seconds = 2.0
        for index in range(40):
            self.tracker.add_record(_record(index * 0.1, lying=True))
        self.assertLessEqual(self.tracker.record_count, 21)

    def test_non_increasing_time_is_rejected(self) -> None:
        self.tracker.add_record(_record(1.0, lying=True))
        with self.assertRaises(ValueError):
            self.tracker.add_record(_record(0.9, lying=True))

    def test_invalid_configuration_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            StreamAlarmTracker(buffer_seconds=0)
        with self.assertRaises(ValueError):
            StreamAlarmTracker(cooldown_seconds=-1)


if __name__ == "__main__":
    unittest.main()
