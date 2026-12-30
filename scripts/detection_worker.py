#!/usr/bin/env python3
"""离线视频检测工作进程：YOLO-Pose → 跌倒规则 → 保存截图 → 调用后端事件接口。

用法示例（项目根目录）：
    .venv\\Scripts\\python.exe scripts\\detection_worker.py ^
        --video ..\\ODPlatform\\data\\raw\\urfall\\fall-01-cam0.mp4 ^
        --elder-id 1 --camera-id 1 --api-url http://127.0.0.1:8010

当前只处理视频文件，实时摄像头流后续接入同一套规则和事件创建逻辑。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import httpx

# 运行本脚本时 scripts/ 目录会在 sys.path 首位
from fall_rule import RuleConfig, analyze_video_records
from run_pose_inference import crop_frame, detection_rows

DEFAULT_WEIGHTS = "models/pretrained/yolo11n-pose.pt"
DEFAULT_EVIDENCE_DIR = Path(__file__).resolve().parents[1] / "backend" / "data" / "evidence"
DEFAULT_RULE_VERSION = "fall-rule-v1"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="离线视频跌倒检测并创建后端事件")
    parser.add_argument("--video", required=True, type=Path, help="输入视频文件")
    parser.add_argument("--elder-id", required=True, type=int, help="事件关联的老人档案 ID")
    parser.add_argument("--camera-id", type=int, default=None, help="摄像头 ID")
    parser.add_argument("--weights", default=DEFAULT_WEIGHTS, help="YOLO-Pose 权重")
    parser.add_argument("--stride", type=int, default=3, help="每多少帧处理一次，默认 3")
    parser.add_argument("--conf", type=float, default=0.15, help="人体检测置信度阈值，默认 0.15")
    parser.add_argument(
        "--crop",
        choices=("right-half", "full"),
        default="right-half",
        help="UR Fall cam0 默认裁右侧 RGB 半边",
    )
    parser.add_argument(
        "--api-url",
        default=None,
        help="后端地址，例如 http://127.0.0.1:8010；不提供则只检测不创建事件",
    )
    parser.add_argument("--api-username", default=None, help="调用后端时登录的用户名（需要 ADMIN 角色）")
    parser.add_argument("--api-password", default=None, help="调用后端时登录的密码")
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        default=DEFAULT_EVIDENCE_DIR,
        help="报警截图保存目录",
    )
    parser.add_argument("--save-jsonl", type=Path, default=None, help="可选：保存本次姿态推理 JSONL")
    parser.add_argument("--no-snapshot", action="store_true", help="不保存报警截图")
    return parser.parse_args()


def collect_pose_records(
    video_path: Path,
    model: Any,
    device: str,
    stride: int,
    conf: float,
    crop: str,
) -> tuple[list[dict[str, Any]], dict[str, float | int]]:
    """逐帧推理视频，返回与 run_pose_inference 同格式的记录。"""
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise RuntimeError(f"无法打开视频：{video_path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    records: list[dict[str, Any]] = []
    frame_index = 0
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        if frame_index % stride == 0:
            cropped, _ = crop_frame(frame, crop)
            result = model.predict(cropped, conf=conf, verbose=False, device=device)[0]
            records.append(
                {
                    "video": video_path.name,
                    "frame_index": frame_index,
                    "time_s": round(frame_index / fps, 4) if fps > 0 else 0.0,
                    "detections": detection_rows(result),
                }
            )
        frame_index += 1
    capture.release()
    return records, {
        "fps": fps,
        "frame_count": frame_count,
        "width": width,
        "height": height,
        "processed_frames": len(records),
    }


def save_snapshot(video_path: Path, time_s: float, fps: float, crop: str, output_path: Path) -> bool:
    """在报警时间附近读取一帧并保存裁剪后的 RGB 截图。"""
    if fps <= 0:
        return False
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        return False
    try:
        target_frame = max(0, int(round(time_s * fps)))
        capture.set(cv2.CAP_PROP_POS_FRAMES, target_frame)
        ok, frame = capture.read()
        if not ok:
            return False
        cropped, _ = crop_frame(frame, crop)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        return bool(cv2.imwrite(str(output_path), cropped))
    finally:
        capture.release()


def build_event_payload(
    *,
    elder_id: int,
    camera_id: int | None,
    confidence: float | None,
    rule_version: str,
    snapshot_path: Path | None,
) -> dict[str, Any]:
    """构造调用 POST /api/v1/events 的请求体。"""
    return {
        "elder_id": elder_id,
        "camera_id": camera_id,
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "model_confidence": confidence,
        "rule_version": rule_version,
        "snapshot_path": snapshot_path.as_posix() if snapshot_path is not None else None,
        "still_duration_ms": 800,
    }


def main() -> int:
    args = parse_args()
    video_path = args.video
    if not video_path.is_file():
        print(f"错误：视频不存在：{video_path}", file=sys.stderr)
        return 1
    weights = Path(args.weights)
    if not weights.is_file():
        print(f"错误：模型权重不存在：{weights}", file=sys.stderr)
        return 1
    if args.stride <= 0:
        print("错误：--stride 必须大于 0", file=sys.stderr)
        return 2

    os.environ.setdefault("YOLO_CONFIG_DIR", str(DEFAULT_EVIDENCE_DIR.parent / ".ultralytics"))
    import torch
    from ultralytics import YOLO

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    model = YOLO(str(weights))
    print(f"处理视频：{video_path.name}（设备 {device}，每 {args.stride} 帧取 1 帧）")
    records, info = collect_pose_records(
        video_path, model, device, args.stride, args.conf, args.crop
    )
    if args.save_jsonl is not None:
        args.save_jsonl.parent.mkdir(parents=True, exist_ok=True)
        with args.save_jsonl.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"姿态记录：{args.save_jsonl}")
    if not records:
        print("没有可处理的帧")
        return 1

    config = RuleConfig(frame_height=float(info["height"] or 240))
    result = analyze_video_records(records, config)
    print(f"处理 {len(records)} 帧，跟踪 {result.track_count} 条轨迹")
    if result.alarm_time_s is None:
        print("结果：未触发跌倒报警")
        return 0
    print(f"结果：触发跌倒报警，视频内时刻 {result.alarm_time_s:.2f} 秒，轨迹 {result.alarm_track_id}")

    nearest = max(
        (record for record in records if record["time_s"] <= result.alarm_time_s),
        key=lambda item: item["time_s"],
        default=records[0],
    )
    confidence = max((item["confidence"] for item in nearest["detections"]), default=None)

    snapshot_path: Path | None = None
    if not args.no_snapshot:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        snapshot_path = args.evidence_dir / f"{video_path.stem}-{stamp}.jpg"
        if save_snapshot(video_path, result.alarm_time_s, float(info["fps"]), args.crop, snapshot_path):
            print(f"证据截图：{snapshot_path}")
        else:
            print("警告：证据截图保存失败", file=sys.stderr)
            snapshot_path = None

    if args.api_url is None:
        print("未提供 --api-url，不创建后端事件")
        return 0
    if not args.api_username or not args.api_password:
        print("错误：提供 --api-url 时必须同时提供 --api-username 和 --api-password", file=sys.stderr)
        return 2
    payload = build_event_payload(
        elder_id=args.elder_id,
        camera_id=args.camera_id,
        confidence=confidence,
        rule_version=DEFAULT_RULE_VERSION,
        snapshot_path=snapshot_path,
    )
    try:
        base_url = args.api_url.rstrip("/")
        with httpx.Client(base_url=base_url, timeout=15.0) as client:
            login = client.post(
                "/api/v1/auth/login",
                json={"username": args.api_username, "password": args.api_password},
            )
            login.raise_for_status()
            token = login.json()["access_token"]
            response = client.post(
                "/api/v1/events",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"错误：创建后端事件失败：{exc}", file=sys.stderr)
        return 1
    event = response.json()
    print(f"后端事件已创建：id={event['id']} status={event['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
