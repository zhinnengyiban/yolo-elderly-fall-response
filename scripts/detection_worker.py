#!/usr/bin/env python3
"""跌倒检测工作进程：离线视频或实时摄像头/RTSP 流。

离线模式（原有）：
    .venv\\Scripts\\python.exe scripts\\detection_worker.py ^
        --video ..\\ODPlatform\\data\\raw\\urfall\\fall-01-cam0.mp4 ^
        --elder-id 1 --camera-id 1 --api-url http://127.0.0.1:8010 ^
        --api-username admin1 --api-password admin123

流式模式（摄像头编号、RTSP/HTTP 地址或本地视频模拟流）：
    .venv\\Scripts\\python.exe scripts\\detection_worker.py ^
        --stream-source 0 --crop full ^
        --elder-id 1 --camera-id 1 --api-url http://127.0.0.1:8010 ^
        --api-username admin1 --api-password admin123

按摄像头档案运行（自动解析所属老人和视频源，并同步在线状态）：
    .venv\\Scripts\\python.exe scripts\\detection_worker.py ^
        --camera-id 1 --crop full ^
        --api-url http://127.0.0.1:8010 ^
        --api-username admin1 --api-password admin123

流式模式对最近 15 秒的采样姿态做增量判定；确认报警后清空缓冲，并在冷却期内忽略重复报警。
每次创建事件都带唯一幂等键，网络重试复用同一个键，后端不会重复创建事件。
摄像头档案模式会登记检测会话并周期性发送心跳；正常结束或异常退出时结束会话。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import cv2
import httpx

# 运行本脚本时 scripts/ 目录会在 sys.path 首位
from fall_rule import RuleConfig, analyze_video_records
from run_pose_inference import crop_frame, detection_rows
from stream_rule import StreamAlarm, StreamAlarmTracker
from worker_config import apply_camera_profile, should_fetch_camera_profile, validate_args

DEFAULT_WEIGHTS = "models/pretrained/yolo11n-pose.pt"
DEFAULT_EVIDENCE_DIR = Path(__file__).resolve().parents[1] / "backend" / "data" / "evidence"
DEFAULT_RULE_VERSION = "fall-rule-v1"
STREAM_BUFFER_SECONDS = 15.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="跌倒检测工作进程：离线视频或实时摄像头/RTSP 流")
    source_group = parser.add_mutually_exclusive_group(required=False)
    source_group.add_argument("--video", type=Path, help="离线输入视频文件（整段分析）")
    source_group.add_argument(
        "--stream-source",
        help="流式输入：摄像头编号（如 0）、RTSP/HTTP 地址，或本地视频文件；用 --camera-id 时可省略",
    )
    parser.add_argument(
        "--elder-id",
        type=int,
        default=None,
        help="事件关联的老人档案 ID；流式模式可用 --camera-id 从摄像头档案解析",
    )
    parser.add_argument(
        "--camera-id",
        type=int,
        default=None,
        help="摄像头档案 ID；流式模式提供 --api-url 时读取老人/视频源并同步在线状态",
    )
    parser.add_argument("--weights", default=DEFAULT_WEIGHTS, help="YOLO-Pose 权重")
    parser.add_argument("--stride", type=int, default=3, help="每多少帧处理一次，默认 3")
    parser.add_argument("--conf", type=float, default=0.15, help="人体检测置信度阈值，默认 0.15")
    parser.add_argument(
        "--crop",
        choices=("right-half", "full"),
        default="right-half",
        help="UR Fall cam0 默认裁右侧 RGB 半边；普通摄像头通常用 full",
    )
    parser.add_argument(
        "--cooldown-seconds",
        type=float,
        default=60.0,
        help="流式模式确认报警后的冷却秒数，期间忽略重复跌倒报警，默认 60",
    )
    parser.add_argument(
        "--reconnect-seconds",
        type=float,
        default=3.0,
        help="流式实时源读取失败后的重连等待秒数，默认 3",
    )
    parser.add_argument(
        "--heartbeat-interval-seconds",
        type=float,
        default=10.0,
        help="检测会话心跳间隔秒数，默认 10（应小于后端心跳超时，默认 30 秒）",
    )
    parser.add_argument(
        "--duration-seconds",
        type=float,
        default=None,
        help="流式模式运行多少秒后正常结束，便于真实摄像头短时测试；不设置则一直运行到流结束",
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
    parser.add_argument("--save-jsonl", type=Path, default=None, help="可选：仅离线模式保存本次姿态推理 JSONL")
    parser.add_argument("--no-snapshot", action="store_true", help="不保存报警截图")
    return parser.parse_args()


def load_model(args: argparse.Namespace) -> tuple[Any, str]:
    """加载 YOLO-Pose 权重，返回模型和推理设备。"""
    os.environ.setdefault("YOLO_CONFIG_DIR", str(DEFAULT_EVIDENCE_DIR.parent / ".ultralytics"))
    import torch
    from ultralytics import YOLO

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    return YOLO(str(args.weights)), device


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
    """离线模式：在报警时间附近读取一帧并保存裁剪后的 RGB 截图。"""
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
    session_id: int | None,
    confidence: float | None,
    rule_version: str,
    snapshot_path: Path | None,
    idempotency_key: str,
) -> dict[str, Any]:
    """构造调用 POST /api/v1/events 的请求体。"""
    return {
        "elder_id": elder_id,
        "camera_id": camera_id,
        "session_id": session_id,
        "idempotency_key": idempotency_key,
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "model_confidence": confidence,
        "rule_version": rule_version,
        "snapshot_path": snapshot_path.as_posix() if snapshot_path is not None else None,
        "still_duration_ms": 800,
    }


def backend_login(client: httpx.Client, args: argparse.Namespace) -> str:
    """使用管理员账号换取后端访问令牌。"""
    response = client.post(
        "/api/v1/auth/login",
        json={"username": args.api_username, "password": args.api_password},
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


def backend_auth_headers(client: httpx.Client, args: argparse.Namespace) -> dict[str, str]:
    """优先使用后端传入的工作进程令牌，否则仍用账号密码登录。"""
    token = getattr(args, "api_token", None)
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {"Authorization": f"Bearer {backend_login(client, args)}"}


def stop_requested() -> bool:
    """后端通过停止标记文件通知工作进程优雅退出。"""
    stop_file = os.getenv("FALL_DETECTION_STOP_FILE")
    if not stop_file:
        return False
    try:
        return Path(stop_file).exists()
    except OSError:
        return False


def http_error_detail(exc: httpx.HTTPError) -> str:
    """提取 HTTP 错误响应前 300 字，便于排查参数和权限问题。"""
    response = getattr(exc, "response", None)
    return f"；响应：{response.text[:300]}" if response is not None else ""


def fetch_camera_profile(args: argparse.Namespace) -> dict[str, Any] | None:
    """登录后端并读取指定摄像头档案（管理员可获得 stream_url）。"""
    if args.api_url is None:
        print("错误：读取摄像头档案需要 --api-url", file=sys.stderr)
        return None
    try:
        with httpx.Client(base_url=args.api_url.rstrip("/"), timeout=15.0) as client:
            headers = backend_auth_headers(client, args)
            response = client.get(
                "/api/v1/cameras",
                headers=headers,
            )
            response.raise_for_status()
            cameras = response.json()
    except httpx.HTTPError as exc:
        print(
            f"错误：读取摄像头档案失败：{exc}{http_error_detail(exc)}",
            file=sys.stderr,
        )
        return None
    for camera in cameras:
        if isinstance(camera, dict) and camera.get("id") == args.camera_id:
            return camera
    print(f"错误：摄像头档案 {args.camera_id} 不存在", file=sys.stderr)
    return None


def update_camera_status(args: argparse.Namespace, status: str) -> bool:
    """更新摄像头档案的在线状态；失败只警告，不中断检测。"""
    if args.api_url is None or args.camera_id is None:
        return False
    try:
        with httpx.Client(base_url=args.api_url.rstrip("/"), timeout=15.0) as client:
            headers = backend_auth_headers(client, args)
            response = client.patch(
                f"/api/v1/cameras/{args.camera_id}",
                json={"status": status},
                headers=headers,
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        print(
            f"警告：更新摄像头状态为 {status} 失败：{exc}{http_error_detail(exc)}",
            file=sys.stderr,
        )
        return False
    print(f"摄像头档案 {args.camera_id} 状态：{status}")
    return True


def create_detection_session(
    args: argparse.Namespace,
    source_type: str,
    source_path: str | None,
) -> int | None:
    """为当前摄像头登记检测会话，返回会话 ID。"""
    if args.api_url is None or args.camera_id is None:
        return None
    try:
        with httpx.Client(base_url=args.api_url.rstrip("/"), timeout=15.0) as client:
            headers = backend_auth_headers(client, args)
            response = client.post(
                "/api/v1/detection-sessions",
                json={
                    "camera_id": args.camera_id,
                    "source_type": source_type,
                    "source_path": source_path,
                },
                headers=headers,
            )
            response.raise_for_status()
            return int(response.json()["id"])
    except httpx.HTTPError as exc:
        print(
            f"警告：创建检测会话失败：{exc}{http_error_detail(exc)}",
            file=sys.stderr,
        )
        return None


def heartbeat_detection_session(
    args: argparse.Namespace,
    session_id: int,
    fps: float | None,
    avg_inference_ms: float | None,
) -> bool:
    """发送一次检测会话心跳；失败只告警，不中断检测。"""
    if args.api_url is None:
        return False
    payload: dict[str, Any] = {}
    if fps is not None:
        payload["fps"] = round(fps, 3)
    if avg_inference_ms is not None:
        payload["avg_inference_ms"] = round(avg_inference_ms, 3)
    try:
        with httpx.Client(base_url=args.api_url.rstrip("/"), timeout=15.0) as client:
            headers = backend_auth_headers(client, args)
            response = client.post(
                f"/api/v1/detection-sessions/{session_id}/heartbeat",
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
            return True
    except httpx.HTTPError as exc:
        print(
            f"警告：检测会话心跳失败：{exc}{http_error_detail(exc)}",
            file=sys.stderr,
        )
        return False


def finish_detection_session(
    args: argparse.Namespace,
    session_id: int,
    status: str,
    fps: float | None,
    avg_inference_ms: float | None,
    error_message: str | None = None,
) -> bool:
    """结束检测会话并上报最终状态/指标；失败由后端心跳超时恢复兜底。"""
    if args.api_url is None:
        return False
    payload: dict[str, Any] = {"status": status}
    if fps is not None:
        payload["fps"] = round(fps, 3)
    if avg_inference_ms is not None:
        payload["avg_inference_ms"] = round(avg_inference_ms, 3)
    if error_message:
        payload["error_message"] = error_message[:500]
    try:
        with httpx.Client(base_url=args.api_url.rstrip("/"), timeout=15.0) as client:
            headers = backend_auth_headers(client, args)
            response = client.post(
                f"/api/v1/detection-sessions/{session_id}/stop",
                json=payload,
                headers=headers,
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        print(
            f"警告：结束检测会话失败：{exc}{http_error_detail(exc)}",
            file=sys.stderr,
        )
        return False
    print(f"检测会话 {session_id} 已结束：{status}")
    return True


def send_event(
    args: argparse.Namespace,
    payload: dict[str, Any],
    *,
    attempts: int = 1,
    retry_delay_s: float = 1.0,
) -> dict[str, Any] | None:
    """登录后端并创建事件；失败时用同一个幂等键重试。"""
    if args.api_url is None:
        return None
    base_url = args.api_url.rstrip("/")
    for attempt in range(1, attempts + 1):
        try:
            with httpx.Client(base_url=base_url, timeout=15.0) as client:
                headers = backend_auth_headers(client, args)
                response = client.post(
                    "/api/v1/events",
                    json=payload,
                    headers=headers,
                )
                response.raise_for_status()
                return response.json()
        except httpx.HTTPError as exc:
            print(
                f"错误：创建后端事件失败（第 {attempt}/{attempts} 次）：{exc}{http_error_detail(exc)}",
                file=sys.stderr,
            )
            if attempt < attempts:
                time.sleep(retry_delay_s * attempt)
    return None


def parse_stream_source(value: str) -> int | str:
    """把纯数字字符串解释为摄像头编号，其余保持为路径/URL。"""
    text = value.strip()
    return int(text) if text.isdigit() else text


def is_live_source(source: int | str) -> bool:
    """判断是否为持续实时源（摄像头编号或网络流）。"""
    if isinstance(source, int):
        return True
    return str(source).lower().startswith(("rtsp://", "http://", "https://"))


def safe_source_label(source: int | str) -> str:
    """用于日志和截图文件名的安全来源标签，避免把 URL 里的账号口令带出来。"""
    if isinstance(source, int):
        return f"camera-{source}"
    text = str(source)
    parsed = urlsplit(text)
    if parsed.scheme.lower() in {"rtsp", "http", "https"}:
        host = parsed.hostname or "stream"
        port = f"-{parsed.port}" if parsed.port else ""
        label = f"{parsed.scheme.lower()}-{host}{port}"
    else:
        label = Path(text).stem or "stream"
    safe = "".join(char if char.isalnum() or char in "-_." else "-" for char in label)
    return safe.strip("-.") or "stream"


class LivePreviewUploader:
    """把摄像头的最新画面压缩成 JPEG 上传给后端，供管理员页面查看。"""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.enabled = bool(
            getattr(args, "preview_enabled", False)
            and getattr(args, "api_url", None)
            and getattr(args, "camera_id", None)
            and getattr(args, "api_token", None)
        )
        self.interval = float(
            os.getenv("FALL_DETECTION_PREVIEW_INTERVAL_SECONDS", "0.2") or "0.2"
        )
        self.interval = max(self.interval, 0.05)
        self.last_sent = 0.0
        self.last_warning = 0.0
        self.client: httpx.Client | None = None
        if self.enabled:
            self.client = httpx.Client(
                base_url=str(args.api_url).rstrip("/"),
                timeout=1.5,
                headers={"Authorization": f"Bearer {args.api_token}"},
            )
            print(f"实时画面：每 {self.interval:g} 秒上传一帧到后端")

    def maybe_send(self, frame: Any) -> None:
        if not self.enabled or self.client is None:
            return
        now = time.monotonic()
        if now - self.last_sent < self.interval:
            return
        self.last_sent = now
        try:
            preview_frame = frame
            height, width = frame.shape[:2]
            if width > 640:
                resized_height = max(1, int(height * 640 / width))
                preview_frame = cv2.resize(
                    frame, (640, resized_height), interpolation=cv2.INTER_AREA
                )
            ok, encoded = cv2.imencode(
                ".jpg", preview_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70]
            )
            if not ok:
                return
            response = self.client.post(
                f"/api/v1/cameras/{self.args.camera_id}/preview-frame",
                content=encoded.tobytes(),
                headers={"Content-Type": "image/jpeg"},
            )
            if response.status_code == 401:
                print("警告：实时画面令牌无效，已停止上传", file=sys.stderr)
                self.enabled = False
                return
            response.raise_for_status()
        except Exception as exc:  # 预览失败不应中断检测
            if time.monotonic() - self.last_warning > 10:
                print(f"警告：实时画面上传失败：{exc}", file=sys.stderr)
                self.last_warning = time.monotonic()

    def should_send(self) -> bool:
        if not self.enabled or self.client is None:
            return False
        return time.monotonic() - self.last_sent >= self.interval

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None


def open_capture(source: int | str) -> cv2.VideoCapture:
    """打开视频源并尽量减小缓冲。"""
    if isinstance(source, int) and sys.platform.startswith("win"):
        capture = cv2.VideoCapture(source, cv2.CAP_DSHOW)
        if not capture.isOpened():
            capture.release()
            capture = cv2.VideoCapture(source)
    else:
        capture = cv2.VideoCapture(source)
    if capture.isOpened():
        capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return capture


def handle_stream_alarm(
    args: argparse.Namespace,
    alarm: StreamAlarm,
    cropped_frame: Any,
    detections: list[dict[str, Any]],
    source_label: str,
) -> bool:
    """保存流式报警截图并创建后端事件，返回是否创建成功。"""
    print(
        f"结果：触发跌倒报警，流内时刻 {alarm.alarm_time_s:.2f} 秒"
        f"（确认于 {alarm.confirmed_time_s:.2f} 秒），轨迹 {alarm.track_id}"
    )
    confidence = max(
        (float(item.get("confidence", 0.0)) for item in detections),
        default=None,
    )
    snapshot_path: Path | None = None
    if not args.no_snapshot:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        snapshot_path = args.evidence_dir / f"{source_label}-{stamp}-{uuid.uuid4().hex[:6]}.jpg"
        try:
            args.evidence_dir.mkdir(parents=True, exist_ok=True)
            saved = cv2.imwrite(str(snapshot_path), cropped_frame)
        except Exception as exc:  # OpenCV 写入失败时继续报警，不让截图问题阻断事件
            print(f"警告：证据截图保存异常：{exc}", file=sys.stderr)
            saved = False
        if saved:
            print(f"证据截图：{snapshot_path}")
        else:
            print("警告：证据截图保存失败", file=sys.stderr)
            snapshot_path = None

    if args.api_url is None:
        return False
    payload = build_event_payload(
        elder_id=args.elder_id,
        camera_id=args.camera_id,
        session_id=getattr(args, "session_id", None),
        confidence=confidence,
        rule_version=DEFAULT_RULE_VERSION,
        snapshot_path=snapshot_path,
        idempotency_key=uuid.uuid4().hex,
    )
    event = send_event(args, payload, attempts=3)
    if event is None:
        print("警告：后端事件创建失败，继续监听视频源", file=sys.stderr)
        return False
    print(f"后端事件已创建：id={event['id']} status={event['status']}")
    return True


def run_offline(args: argparse.Namespace, model: Any, device: str) -> int:
    video_path = args.video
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
    payload = build_event_payload(
        elder_id=args.elder_id,
        camera_id=args.camera_id,
        session_id=None,
        confidence=confidence,
        rule_version=DEFAULT_RULE_VERSION,
        snapshot_path=snapshot_path,
        idempotency_key=uuid.uuid4().hex,
    )
    event = send_event(args, payload, attempts=2)
    if event is None:
        return 1
    print(f"后端事件已创建：id={event['id']} status={event['status']}")
    return 0


def run_stream(args: argparse.Namespace, model: Any, device: str) -> int:
    source = parse_stream_source(args.stream_source)
    live = is_live_source(source)
    label = safe_source_label(source)
    capture = open_capture(source)
    if not capture.isOpened():
        capture.release()
        print(f"错误：无法打开流式视频源：{label}", file=sys.stderr)
        return 1

    fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    if fps <= 0:
        fps = 30.0
    print(f"流式检测：{label}（{'实时源' if live else '文件模拟流'}，设备 {device}，每 {args.stride} 帧取 1 帧）")
    print(f"冷却时间 {args.cooldown_seconds:g} 秒，缓冲窗口 {STREAM_BUFFER_SECONDS:g} 秒")
    if args.api_url is None:
        print("未提供 --api-url，仅检测不创建后端事件")
    camera_profile = getattr(args, "camera_profile", None)
    tracker: StreamAlarmTracker | None = None
    frame_index = 0
    processed_frames = 0
    detected_frames = 0
    alarm_count = 0
    reconnects = 0
    inference_ms_total = 0.0
    started = time.monotonic()
    last_heartbeat = started
    session_id: int | None = None
    exit_status = "STOPPED"
    exit_error: str | None = None
    args.session_id = None
    preview = LivePreviewUploader(args)

    def progress_metrics() -> tuple[float, float | None]:
        elapsed = max(time.monotonic() - started, 1e-6)
        fps_value = processed_frames / elapsed if processed_frames else 0.0
        avg_ms = inference_ms_total / processed_frames if processed_frames else None
        return fps_value, avg_ms

    def maybe_heartbeat() -> None:
        nonlocal last_heartbeat
        if session_id is None:
            return
        if time.monotonic() - last_heartbeat < args.heartbeat_interval_seconds:
            return
        fps_value, avg_ms = progress_metrics()
        heartbeat_detection_session(args, session_id, fps_value, avg_ms)
        last_heartbeat = time.monotonic()

    try:
        if camera_profile is not None:
            source_type = "CAMERA" if live else "VIDEO_FILE"
            source_path = safe_source_label(source) if live else str(source)
            session_id = create_detection_session(args, source_type, source_path)
            if session_id is None:
                # 会话登记失败时仍尽量同步摄像头在线状态
                update_camera_status(args, "ONLINE")
            else:
                args.session_id = session_id
                print(f"检测会话已登记：id={session_id}")

        while True:
            if stop_requested():
                print("收到停止请求，停止流式检测")
                break
            if (
                args.duration_seconds is not None
                and time.monotonic() - started >= args.duration_seconds
            ):
                print(f"已达到运行时长上限 {args.duration_seconds:g} 秒，停止流式检测")
                break
            ok, frame = capture.read()
            if not ok:
                if not live:
                    break
                maybe_heartbeat()
                reconnects += 1
                print(f"流读取失败，{args.reconnect_seconds:g} 秒后重连（第 {reconnects} 次）", file=sys.stderr)
                capture.release()
                time.sleep(args.reconnect_seconds)
                if stop_requested():
                    break
                capture = open_capture(source)
                if not capture.isOpened():
                    print("警告：重连后视频源仍不可用", file=sys.stderr)
                continue

            if frame_index % args.stride == 0:
                if tracker is None:
                    tracker = StreamAlarmTracker(
                        RuleConfig(frame_height=float(frame.shape[0] or 240)),
                        buffer_seconds=STREAM_BUFFER_SECONDS,
                        cooldown_seconds=args.cooldown_seconds,
                    )
                cropped, _ = crop_frame(frame, args.crop)
                inference_started = time.monotonic()
                result = model.predict(cropped, conf=args.conf, verbose=False, device=device)[0]
                inference_ms_total += (time.monotonic() - inference_started) * 1000.0
                detections = detection_rows(result)
                if preview.should_send():
                    preview.maybe_send(result.plot())
                if detections:
                    detected_frames += 1
                time_s = time.monotonic() - started if live else frame_index / fps
                record = {
                    "video": label,
                    "frame_index": frame_index,
                    "time_s": round(time_s, 4),
                    "detections": detections,
                }
                processed_frames += 1
                suppressed_before = tracker.suppressed_count
                alarm = tracker.add_record(record)
                if tracker.suppressed_count > suppressed_before:
                    print(
                        f"[{record['time_s']:.2f}s] 冷却期内忽略重复跌倒报警"
                        f"（冷却 {args.cooldown_seconds:g} 秒）"
                    )
                if alarm is not None:
                    alarm_count += 1
                    handle_stream_alarm(args, alarm, cropped, detections, label)
                maybe_heartbeat()
            frame_index += 1
    except KeyboardInterrupt:
        print("收到中断，停止流式检测")
    except Exception as exc:
        exit_status = "FAILED"
        exit_error = str(exc)
        raise
    finally:
        capture.release()
        preview.close()
        final_fps, final_avg = progress_metrics()
        if session_id is not None:
            finish_detection_session(
                args,
                session_id,
                exit_status,
                final_fps,
                final_avg,
                exit_error,
            )
        elif camera_profile is not None:
            update_camera_status(args, "OFFLINE")

    elapsed_total = max(time.monotonic() - started, 1e-6)
    average_ms = inference_ms_total / processed_frames if processed_frames else None
    print(
        f"流式检测结束：处理 {processed_frames} 个采样帧（{detected_frames} 帧检出人体），"
        f"产生 {alarm_count} 次报警"
        + (f"，重连 {reconnects} 次" if reconnects else "")
        + (f"；平均推理 {average_ms:.1f} ms/帧" if average_ms is not None else "")
        + f"；运行 {elapsed_total:.1f} 秒"
    )
    return 0


def main() -> int:
    args = parse_args()
    args.api_token = os.getenv("FALL_DETECTION_API_TOKEN") or None
    args.preview_enabled = os.getenv("FALL_DETECTION_PREVIEW_ENABLED", "0").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    args.evidence_dir = args.evidence_dir.resolve()
    args.camera_profile = None
    problem = validate_args(args)
    if problem is not None:
        return problem
    if should_fetch_camera_profile(args):
        profile = fetch_camera_profile(args)
        if profile is None:
            return 1
        if not apply_camera_profile(args, profile):
            return 1
        args.camera_profile = profile
    if args.video is None and (args.elder_id is None or not args.stream_source):
        print(
            "错误：无法确定所属老人或流地址，请检查 --camera-id/--elder-id/--stream-source",
            file=sys.stderr,
        )
        return 2
    if args.video is None and stop_requested():
        print("收到停止请求，未启动流式检测")
        return 0
    model, device = load_model(args)
    if args.video is None and stop_requested():
        print("收到停止请求，未启动流式检测")
        return 0
    if args.video is not None:
        return run_offline(args, model, device)
    return run_stream(args, model, device)


if __name__ == "__main__":
    sys.exit(main())
