"""跌倒规则模块的最小单元测试（标准库 unittest，无额外依赖）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from fall_rule import (  # noqa: E402
    Feature,
    RuleConfig,
    bbox_iou,
    detect_fall_in_track,
    filter_nested_detections,
    track_video,
)


def _feature(head: float | None, aspect: float, torso: float | None = 5.0) -> Feature:
    return Feature(head_y_rel=head, aspect=aspect, torso_angle=torso, confidence=0.9)


class BBoxTests(unittest.TestCase):
    def test_iou_identical_and_disjoint(self) -> None:
        box = (0.0, 0.0, 10.0, 10.0)
        self.assertAlmostEqual(bbox_iou(box, box), 1.0)
        self.assertEqual(bbox_iou(box, (20.0, 20.0, 30.0, 30.0)), 0.0)

    def test_filter_nested_drops_partial_box(self) -> None:
        detections = [
            {"bbox": [100, 50, 200, 220], "confidence": 0.8, "keypoints": []},
            {"bbox": [150, 80, 190, 140], "confidence": 0.9, "keypoints": []},
        ]
        kept = filter_nested_detections(detections)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["bbox"], [100, 50, 200, 220])

    def test_track_two_separate_people(self) -> None:
        records = []
        for frame, time_s in ((0, 0.0), (3, 0.1), (6, 0.2)):
            records.append(
                {
                    "video": "demo.mp4",
                    "frame_index": frame,
                    "time_s": time_s,
                    "detections": [
                        {"bbox": [20, 40, 80, 200], "confidence": 0.9, "keypoints": [[0, 0, 0]] * 17},
                        {"bbox": [200, 40, 250, 200], "confidence": 0.9, "keypoints": [[0, 0, 0]] * 17},
                    ],
                }
            )
        tracks = track_video(records)
        self.assertEqual(len(tracks), 2)
        self.assertEqual(sorted(len(track.observations) for track in tracks), [3, 3])


class RuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = RuleConfig()

    def test_fast_collapse_triggers_with_sustain(self) -> None:
        series = []
        for index in range(5):
            series.append((index * 0.1, _feature(0.22, 0.40)))
        series.extend(
            [
                (1.0, _feature(0.35, 0.55)),
                (1.1, _feature(0.50, 0.80)),
                (1.2, _feature(0.65, 1.25)),
                (1.3, _feature(0.80, 1.50)),
            ]
        )
        for index in range(5, 10):
            series.append((index * 0.1 + 1.3, _feature(0.85, 1.65)))
        alarm = detect_fall_in_track(series, self.config)
        self.assertIsNotNone(alarm)
        self.assertAlmostEqual(alarm, 2.0, places=3)

    def test_slow_lie_down_does_not_trigger(self) -> None:
        series = []
        for index in range(20):
            time_s = index * 0.2
            head = 0.22 + 0.03 * index
            aspect = 0.4 + 0.06 * index
            series.append((time_s, _feature(min(head, 0.85), min(aspect, 1.5))))
        self.assertIsNone(detect_fall_in_track(series, self.config))

    def test_missing_head_after_fast_drop_still_triggers(self) -> None:
        series = [(0.0, _feature(0.22, 0.4)), (0.2, _feature(0.22, 0.4)), (0.4, _feature(0.25, 0.4))]
        series.extend(
            [
                (0.8, _feature(0.55, 1.0)),
                (1.0, _feature(0.75, 1.2)),
                (1.1, _feature(0.82, 1.4)),
                (1.2, _feature(None, 1.55)),
                (1.3, _feature(None, 1.6)),
                (1.4, _feature(None, 1.6)),
                (1.5, _feature(None, 1.6)),
                (1.9, _feature(None, 1.7)),
            ]
        )
        self.assertIsNotNone(detect_fall_in_track(series, self.config))

    def test_collapse_without_head_drop_does_not_trigger(self) -> None:
        series = [(index * 0.1, _feature(0.8, 1.6)) for index in range(20)]
        self.assertIsNone(detect_fall_in_track(series, self.config))


if __name__ == "__main__":
    unittest.main()
