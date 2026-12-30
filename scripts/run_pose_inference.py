#!/usr/bin/env python3
"""用 YOLO-Pose 对 UR Fall 视频做离线姿态推理。

UR Fall 的 cam0 mp4 是左侧深度图、右侧 RGB 图并排的 640×240 画面，
默认只裁右侧 RGB 半边送入模型，坐标都在裁剪后的 RGB 图上。

输出 JSON Lines，一行一帧：
    {"video":"fall-01-cam0.mp4","frame_index":0,"time_s":0.0,"detections":[...]}

依赖在项目独立虚拟环境中安装：ultralytics、torch、opencv-python-headless。
本脚本只是训练/推理实验入口；正式数据与训练管理仍以 ODPlatform 扩展为准。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import cv2

DEFAULT_WEIGHTS = "models/pretrained/yolo11n-pose.pt"


def sha256_file(path: Path) -> str:
    """计算大文件 SHA-256，分块读取避免一次性占内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def video_files(videos_dir: Path, manifest: Path | None) -> list[Path]:
    """按清单或目录给出需要推理的视频。"""
    if manifest is not None:
        if not manifest.is_file():
            raise FileNotFoundError(f"清单不存在：{manifest}")
        with manifest.open(encoding="utf-8-sig", newline="") as handle:
            names = [row["file"] for row in csv.DictReader(handle) if row.get("file")]
        files = [videos_dir / name for name in names]
        missing = [path for path in files if not path.is_file()]
        if missing:
            raise FileNotFoundError(f"清单中的视频不存在：{missing[:3]}")
        return files
    if not videos_dir.is_dir():
        raise FileNotFoundError(f"视频目录不存在：{videos_dir}")
    files = sorted(videos_dir.glob("*.mp4"))
    if not files:
        raise FileNotFoundError(f"目录里没有 mp4：{videos_dir}")
    return files


def crop_frame(frame: Any, mode: str) -> tuple[Any, list[int]]:
    """按模式裁剪画面，返回裁剪图和 [x0, y0, x1, y1]。"""
    height, width = frame.shape[:2]
    if mode == "full":
        return frame, [0, 0, width, height]
    if mode == "right-half":
        x0 = width // 2
        return frame[:, x0:], [x0, 0, width, height]
    raise ValueError(f"未知裁剪模式：{mode}")


def detection_rows(result: Any) -> list[dict[str, Any]]:
    """把 Ultralytics 结果转成可 JSON 序列化的检测列表。"""
    boxes = result.boxes
    keypoints = result.keypoints
    if boxes is None or len(boxes) == 0:
        return []
    xyxy = boxes.xyxy.cpu().numpy()
    confidences = boxes.conf.cpu().numpy()
    xy = keypoints.xy.cpu().numpy() if keypoints is not None and keypoints.xy is not None else None
    kpt_conf = (
        keypoints.conf.cpu().numpy()
        if keypoints is not None and keypoints.conf is not None
        else None
    )
    rows: list[dict[str, Any]] = []
    for index in range(len(boxes)):
        row: dict[str, Any] = {
            "bbox": [round(float(value), 2) for value in xyxy[index]],
            "confidence": round(float(confidences[index]), 4),
            "keypoints": [],
        }
        if xy is not None and index < len(xy):
            points = xy[index]
            confs = kpt_conf[index] if kpt_conf is not None and index < len(kpt_conf) else None
            for point_index in range(len(points)):
                x, y = float(points[point_index][0]), float(points[point_index][1])
                c = float(confs[point_index]) if confs is not None else 0.0
                row["keypoints"].append([round(x, 2), round(y, 2), round(c, 4)])
        rows.append(row)
    return rows


def run(args: argparse.Namespace) -> int:
    videos_dir = Path(args.videos_dir)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    weights = Path(args.weights)
    if not weights.is_file():
        raise FileNotFoundError(f"模型权重不存在：{weights}")
    os.environ.setdefault("YOLO_CONFIG_DIR", str((output.parent / ".ultralytics").resolve()))
    from ultralytics import YOLO

    files = video_files(videos_dir, Path(args.manifest) if args.manifest else None)
    if args.limit:
        files = files[: args.limit]

    model = YOLO(str(weights))
    import torch

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    started = time.perf_counter()
    summary: list[dict[str, Any]] = []
    total_frames = 0
    total_with_detection = 0
    inference_seconds = 0.0
    crop_box_example: list[int] | None = None

    with output.open("w", encoding="utf-8") as handle:
        for video_index, video_path in enumerate(files, start=1):
            capture = cv2.VideoCapture(str(video_path))
            if not capture.isOpened():
                capture.release()
                print(f"跳过无法打开的视频：{video_path.name}", file=sys.stderr)
                continue
            fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
            frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            crop_box = [width // 2, 0, width, height] if args.crop == "right-half" else [0, 0, width, height]
            if crop_box_example is None:
                crop_box_example = crop_box
            processed = 0
            detected = 0
            video_inference = 0.0
            frame_index = 0
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                if frame_index % args.stride != 0:
                    frame_index += 1
                    continue
                cropped, _ = crop_frame(frame, args.crop)
                inference_start = time.perf_counter()
                result = model.predict(cropped, conf=args.conf, verbose=False, device=device)[0]
                video_inference += time.perf_counter() - inference_start
                detections = detection_rows(result)
                processed += 1
                if detections:
                    detected += 1
                record = {
                    "video": video_path.name,
                    "frame_index": frame_index,
                    "time_s": round(frame_index / fps, 4) if fps > 0 else 0.0,
                    "detections": detections,
                }
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                frame_index += 1
            capture.release()
            total_frames += processed
            total_with_detection += detected
            inference_seconds += video_inference
            summary.append(
                {
                    "video": video_path.name,
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "frame_count": frame_count,
                    "processed_frames": processed,
                    "frames_with_detection": detected,
                    "inference_seconds": round(video_inference, 3),
                    "avg_ms_per_frame": round(video_inference / processed * 1000, 2) if processed else 0,
                }
            )
            if video_index % 10 == 0 or video_index == len(files):
                print(f"[{video_index}/{len(files)}] {video_path.name}: {detected}/{processed} 帧有人")

    meta = {
        "task": "pose_inference",
        "weights": weights.as_posix(),
        "weights_sha256": sha256_file(weights),
        "device": device,
        "videos_dir": videos_dir.as_posix(),
        "manifest": Path(args.manifest).as_posix() if args.manifest else None,
        "crop": args.crop,
        "crop_box_example": crop_box_example,
        "stride": args.stride,
        "confidence_threshold": args.conf,
        "videos": len(summary),
        "processed_frames": total_frames,
        "frames_with_detection": total_with_detection,
        "detection_frame_ratio": round(total_with_detection / total_frames, 4) if total_frames else 0.0,
        "avg_ms_per_frame": round(inference_seconds / total_frames * 1000, 2) if total_frames else 0.0,
        "elapsed_seconds": round(time.perf_counter() - started, 2),
        "per_video": summary,
    }
    meta_path = output.with_name(output.stem + ".summary.json")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"完成：{len(summary)} 段，处理 {total_frames} 帧，含检测 {total_with_detection} 帧")
    print(f"输出：{output}")
    print(f"汇总：{meta_path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="用 YOLO-Pose 对视频做离线姿态推理")
    parser.add_argument("--videos-dir", required=True, help="视频目录")
    parser.add_argument("--manifest", default=None, help="可选：只处理清单 CSV 中的 file 列视频")
    parser.add_argument("--output", required=True, help="输出 JSONL 路径")
    parser.add_argument("--weights", default=DEFAULT_WEIGHTS, help="YOLO-Pose 权重文件")
    parser.add_argument("--stride", type=int, default=3, help="每多少帧推理一次，默认 3")
    parser.add_argument("--conf", type=float, default=0.25, help="人体检测置信度阈值，默认 0.25")
    parser.add_argument(
        "--crop",
        choices=("right-half", "full"),
        default="right-half",
        help="UR Fall cam0 默认裁右侧 RGB 半边",
    )
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 段，0 表示全部")
    return parser


if __name__ == "__main__":
    args = build_parser().parse_args()
    if args.stride <= 0:
        print("错误：--stride 必须大于 0", file=sys.stderr)
        sys.exit(2)
    try:
        sys.exit(run(args))
    except (FileNotFoundError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        sys.exit(1)
