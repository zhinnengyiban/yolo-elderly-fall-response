#!/usr/bin/env python3
"""基于 YOLO-Pose 姿态关键点的多帧跌倒判定规则。

规则分四层：
1. 过滤被大框包住的重复/局部检测，按中心点和 IoU 做简单跟踪；
2. 从关键点计算头部归一化高度、躯干倾角、人体框宽高比；
3. 检测到头部在短时间窗口内快速下降后，要求短时间内出现横向倒地姿态；
4. 倒地姿态持续一段时间后才报警，避免坐下、弯腰、慢慢躺下误报。

该模块只依赖 Python 标准库，不直接运行 YOLO 模型；输入是离线姿态 JSONL
或运行系统按帧传入的检测结果。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

# COCO-17 关键点下标
NOSE = 0
LEFT_EYE = 1
RIGHT_EYE = 2
LEFT_EAR = 3
RIGHT_EAR = 4
LEFT_SHOULDER = 5
RIGHT_SHOULDER = 6
LEFT_HIP = 11
RIGHT_HIP = 12


@dataclass(frozen=True)
class RuleConfig:
    """跌倒规则参数，默认值来自 UR Fall 探索性原型。

    Attributes:
        head_rise_threshold: 头部归一化高度在窗口内的最小上升量。
        head_rise_window_s: 计算头部上升量的回看时间窗口（秒）。
        trigger_aspect: 触发候选事件所需的最小宽高比。
        sustain_aspect: 持续确认阶段允许的最小宽高比。
        head_min: 头部处于低位的归一化高度阈值。
        sustain_s: 触发后需要保持倒地姿态的时长（秒）。
        drop_memory_s: 头部骤降后多久内出现倒地姿态仍算同一动作（秒）。
        head_missing_aspect_extra: 头部关键点缺失时额外的宽高比要求。
        torso_support_min: 躺地持续阶段的躯干倾角辅助阈值（度）。
        collision_ratio: 持续窗口内至少多少比例的观测满足倒地姿态。
        min_window_samples: 持续窗口内至少需要多少帧观测。
        frame_height: 头部高度归一化所用画面高度（像素）。
    """

    head_rise_threshold: float = 0.30
    head_rise_window_s: float = 1.2
    trigger_aspect: float = 1.20
    sustain_aspect: float = 1.05
    head_min: float = 0.55
    sustain_s: float = 0.8
    drop_memory_s: float = 0.4
    head_missing_aspect_extra: float = 0.15
    torso_support_min: float = 60.0
    collision_ratio: float = 0.6
    min_window_samples: int = 2
    frame_height: float = 240.0


@dataclass(frozen=True)
class Feature:
    """一帧人体检测的姿态特征。"""

    head_y_rel: float | None
    aspect: float | None
    torso_angle: float | None
    confidence: float
    height_rel: float | None = None


@dataclass
class Track:
    """一个人的跟踪轨迹，按时间保存观测。"""

    track_id: int
    observations: list[tuple[float, Feature, tuple[float, float, float, float]]]
    last_bbox: tuple[float, float, float, float]
    last_time: float


@dataclass(frozen=True)
class VideoRuleResult:
    """一段视频的规则判定结果。"""

    video: str
    alarm_time_s: float | None
    track_count: int
    alarm_track_id: int | None


def bbox_area(bbox: tuple[float, float, float, float]) -> float:
    """人体框面积（像素²）。"""
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def bbox_center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
    """人体框中心点。"""
    return ((bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0)


def bbox_iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """两个人体框的交并比。"""
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = bbox_area(a) + bbox_area(b) - intersection
    return intersection / union if union > 0 else 0.0


def _contains(point: tuple[float, float], bbox: tuple[float, float, float, float]) -> bool:
    return bbox[0] <= point[0] <= bbox[2] and bbox[1] <= point[1] <= bbox[3]


def filter_nested_detections(detections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """去掉被更大人体框包含、面积小很多的重复或局部检测。"""
    kept: list[dict[str, Any]] = []
    for index, item in enumerate(detections):
        bbox = tuple(float(x) for x in item["bbox"])
        area = bbox_area(bbox)
        center = bbox_center(bbox)
        redundant = False
        for other_index, other in enumerate(detections):
            if index == other_index:
                continue
            other_bbox = tuple(float(x) for x in other["bbox"])
            other_area = bbox_area(other_bbox)
            if other_area > area and _contains(center, other_bbox) and area < 0.6 * other_area:
                redundant = True
                break
        if not redundant:
            kept.append(item)
    return kept


def _head_y_rel(keypoints: list[list[float]], frame_height: float) -> float | None:
    """取可见头部关键点（鼻、眼、耳）的加权平均 y，归一化到 0~1。"""
    points = []
    for index in (NOSE, LEFT_EYE, RIGHT_EYE, LEFT_EAR, RIGHT_EAR):
        x, y, confidence = keypoints[index]
        if confidence > 0.2:
            points.append((y, confidence))
    if not points:
        return None
    weighted = sum(y * confidence for y, confidence in points) / sum(c for _, c in points)
    return weighted / frame_height if frame_height > 0 else None


def _torso_angle(keypoints: list[list[float]]) -> float | None:
    """肩中点到髋中点连线与竖直方向的夹角（度），0 为竖直，90 为水平。"""
    left_shoulder = keypoints[LEFT_SHOULDER]
    right_shoulder = keypoints[RIGHT_SHOULDER]
    left_hip = keypoints[LEFT_HIP]
    right_hip = keypoints[RIGHT_HIP]
    if min(left_shoulder[2], right_shoulder[2], left_hip[2], right_hip[2]) < 0.2:
        return None
    shoulder_x = (left_shoulder[0] + right_shoulder[0]) / 2.0
    shoulder_y = (left_shoulder[1] + right_shoulder[1]) / 2.0
    hip_x = (left_hip[0] + right_hip[0]) / 2.0
    hip_y = (left_hip[1] + right_hip[1]) / 2.0
    dx = abs(hip_x - shoulder_x)
    dy = abs(hip_y - shoulder_y)
    if dx == 0 and dy == 0:
        return None
    return math.degrees(math.atan2(dx, dy))


def extract_feature(detection: dict[str, Any], frame_height: float = 240.0) -> Feature:
    """从一个检测结果计算头部高度、宽高比、躯干倾角等特征。"""
    bbox = tuple(float(x) for x in detection["bbox"])
    x1, y1, x2, y2 = bbox
    width = max(0.0, x2 - x1)
    height = max(0.0, y2 - y1)
    aspect = width / height if height > 0 else None
    keypoints = detection.get("keypoints") or []
    if len(keypoints) < 17:
        return Feature(None, aspect, None, float(detection.get("confidence", 0.0)), height / frame_height if frame_height else None)
    head = _head_y_rel(keypoints, frame_height)
    torso = _torso_angle(keypoints)
    return Feature(head, aspect, torso, float(detection.get("confidence", 0.0)), height / frame_height if frame_height else None)


def track_video(
    records: list[dict[str, Any]],
    config: RuleConfig | None = None,
    max_gap_s: float = 1.0,
    max_center_ratio: float = 0.55,
) -> list[Track]:
    """对一段视频的逐帧检测做简单多目标跟踪。

    使用 IoU 和中心点距离匹配；被大框包含的局部重复框先过滤掉。
    没有使用卡尔曼滤波，数据为 10 fps 左右的离线采样帧，足够支撑原型。
    """
    cfg = config or RuleConfig()
    tracks: list[Track] = []
    active: list[Track] = []
    next_id = 0

    for record in sorted(records, key=lambda item: item["frame_index"]):
        time_s = float(record["time_s"])
        detections = filter_nested_detections(record.get("detections") or [])
        active = [track for track in active if time_s - track.last_time <= max_gap_s]

        used: set[int] = set()
        for track in active:
            best_index: int | None = None
            best_score = -1.0
            track_bbox = track.last_bbox
            track_center = bbox_center(track_bbox)
            track_diagonal = max(10.0, math.hypot(track_bbox[2] - track_bbox[0], track_bbox[3] - track_bbox[1]))
            for index, detection in enumerate(detections):
                if index in used:
                    continue
                bbox = tuple(float(x) for x in detection["bbox"])
                overlap = bbox_iou(track_bbox, bbox)
                center = bbox_center(bbox)
                distance = math.hypot(track_center[0] - center[0], track_center[1] - center[1])
                if overlap >= 0.05 or distance <= max_center_ratio * track_diagonal:
                    score = overlap + max(0.0, 1.0 - distance / track_diagonal)
                    if score > best_score:
                        best_score = score
                        best_index = index
            if best_index is not None:
                used.add(best_index)
                detection = detections[best_index]
                bbox = tuple(float(x) for x in detection["bbox"])
                track.observations.append((time_s, extract_feature(detection, cfg.frame_height), bbox))
                track.last_bbox = bbox
                track.last_time = time_s

        for index, detection in enumerate(detections):
            if index in used:
                continue
            bbox = tuple(float(x) for x in detection["bbox"])
            track = Track(
                track_id=next_id,
                observations=[(time_s, extract_feature(detection, cfg.frame_height), bbox)],
                last_bbox=bbox,
                last_time=time_s,
            )
            tracks.append(track)
            active.append(track)
            next_id += 1
    return tracks


def _is_trigger_collapse(feature: Feature, config: RuleConfig) -> bool:
    """快速下降后是否已经呈现横向倒地的触发姿态。"""
    if feature.aspect is None or feature.aspect < config.trigger_aspect:
        return False
    if feature.head_y_rel is None:
        return feature.aspect >= config.trigger_aspect + config.head_missing_aspect_extra
    return feature.head_y_rel >= config.head_min


def _is_sustain_collapse(feature: Feature, config: RuleConfig) -> bool:
    """持续阶段是否仍可视为倒地，允许头部缺失时用强横向证据。"""
    if feature.aspect is None or feature.aspect < config.sustain_aspect:
        return False
    if feature.head_y_rel is not None and feature.head_y_rel >= config.head_min:
        return True
    if feature.head_y_rel is None and feature.aspect >= config.sustain_aspect + config.head_missing_aspect_extra:
        return True
    return bool(
        feature.head_y_rel is not None
        and feature.head_y_rel >= 0.6
        and feature.torso_angle is not None
        and feature.torso_angle >= config.torso_support_min
        and feature.aspect >= 0.9
    )


def detect_fall_in_track(series: list[tuple[float, Feature]], config: RuleConfig | None = None) -> float | None:
    """在一个人的轨迹上运行跌倒状态机，返回首次确认报警的时间（秒）。

    先记录头部骤降发生的时间；在记忆窗口内出现横向倒地姿态时创建一个候选窗口，
    持续 0.8 秒后若窗口中多数观测仍是倒地姿态，则报警。候选确认失败会继续向后搜索，
    不会因为一次无效候选就放弃整条轨迹。
    """
    cfg = config or RuleConfig()
    candidate_time: float | None = None
    candidate_window: list[tuple[float, Feature]] = []
    last_head_drop: float | None = None

    def confirmed(window: list[tuple[float, Feature]]) -> bool:
        if len(window) < cfg.min_window_samples:
            return False
        collapsed = sum(1 for _, feature in window if _is_sustain_collapse(feature, cfg))
        needed = max(cfg.min_window_samples, int(len(window) * cfg.collision_ratio))
        return collapsed >= needed

    for time_s, feature in series:
        if feature.head_y_rel is not None:
            heads = [
                item.head_y_rel
                for moment, item in series
                if time_s - cfg.head_rise_window_s <= moment <= time_s
                and item.head_y_rel is not None
            ]
            if heads and feature.head_y_rel - min(heads) >= cfg.head_rise_threshold:
                last_head_drop = time_s

        if candidate_time is None:
            recent_drop = last_head_drop is not None and time_s - last_head_drop <= cfg.drop_memory_s
            if recent_drop and _is_trigger_collapse(feature, cfg):
                candidate_time = time_s
                candidate_window = [(time_s, feature)]
            continue

        candidate_window.append((time_s, feature))
        if time_s > candidate_time + cfg.sustain_s + 1e-9:
            if confirmed(candidate_window):
                return round(candidate_time + cfg.sustain_s, 3)
            candidate_time = None
            candidate_window = []

    if candidate_time is not None and confirmed(candidate_window):
        return round(candidate_time + cfg.sustain_s, 3)
    return None


def analyze_video_records(records: list[dict[str, Any]], config: RuleConfig | None = None) -> VideoRuleResult:
    """分析一段视频的全部帧，返回是否触发及首次报警时间。"""
    cfg = config or RuleConfig()
    if not records:
        return VideoRuleResult(video="", alarm_time_s=None, track_count=0, alarm_track_id=None)
    video = str(records[0].get("video", ""))
    tracks = track_video(records, cfg)
    for track in tracks:
        series = [(time_s, feature) for time_s, feature, _ in track.observations]
        alarm = detect_fall_in_track(series, cfg)
        if alarm is not None:
            return VideoRuleResult(video=video, alarm_time_s=alarm, track_count=len(tracks), alarm_track_id=track.track_id)
    return VideoRuleResult(video=video, alarm_time_s=None, track_count=len(tracks), alarm_track_id=None)


def load_pose_jsonl(path: str) -> dict[str, list[dict[str, Any]]]:
    """读取姿态推理 JSONL，按视频名分组。"""
    import json
    from pathlib import Path

    grouped: dict[str, list[dict[str, Any]]] = {}
    with Path(path).open(encoding="utf-8") as handle:
        for line in handle:
            if not line.strip():
                continue
            record = json.loads(line)
            grouped.setdefault(record["video"], []).append(record)
    for records in grouped.values():
        records.sort(key=lambda item: item["frame_index"])
    return grouped
