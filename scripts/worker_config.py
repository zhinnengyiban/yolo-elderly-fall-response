"""检测工作进程的参数校验与摄像头档案解析（只依赖标准库）。"""

from __future__ import annotations

import math
import sys
from argparse import Namespace
from pathlib import Path
from typing import Any


def validate_args(args: Namespace) -> int | None:
    """检查命令行参数；返回进程退出码，None 表示通过。"""
    if args.video is not None:
        if not Path(args.video).is_file():
            print(f"错误：视频不存在：{args.video}", file=sys.stderr)
            return 1
        if args.elder_id is None:
            print("错误：离线 --video 模式必须提供 --elder-id", file=sys.stderr)
            return 2
        if args.duration_seconds is not None:
            print("错误：--duration-seconds 只支持流式模式", file=sys.stderr)
            return 2
    else:
        if args.save_jsonl is not None:
            print("错误：--save-jsonl 只支持离线 --video 模式", file=sys.stderr)
            return 2
        if args.stream_source is None and args.camera_id is None:
            print("错误：请提供 --video、--stream-source 或 --camera-id", file=sys.stderr)
            return 2
        if args.camera_id is not None and args.api_url is None:
            if args.elder_id is None or args.stream_source is None:
                print(
                    "错误：未提供 --api-url 时，--camera-id 只能作为事件元数据，"
                    "必须同时提供 --elder-id 和 --stream-source",
                    file=sys.stderr,
                )
                return 2
        elif args.camera_id is None:
            if args.elder_id is None or args.stream_source is None:
                print(
                    "错误：流式模式需要同时提供 --elder-id 和 --stream-source，"
                    "或使用 --camera-id 和 --api-url 读取摄像头档案",
                    file=sys.stderr,
                )
                return 2
        if args.stream_source is not None and not str(args.stream_source).strip():
            print("错误：--stream-source 不能为空", file=sys.stderr)
            return 2

    if args.elder_id is not None and args.elder_id <= 0:
        print("错误：--elder-id 必须是正整数", file=sys.stderr)
        return 2
    if args.camera_id is not None and args.camera_id <= 0:
        print("错误：--camera-id 必须是正整数", file=sys.stderr)
        return 2
    if not Path(args.weights).is_file():
        print(f"错误：模型权重不存在：{args.weights}", file=sys.stderr)
        return 1
    if args.stride <= 0:
        print("错误：--stride 必须大于 0", file=sys.stderr)
        return 2
    if not math.isfinite(args.cooldown_seconds) or args.cooldown_seconds < 0:
        print("错误：--cooldown-seconds 必须是非负有限数", file=sys.stderr)
        return 2
    if not math.isfinite(args.reconnect_seconds) or args.reconnect_seconds <= 0:
        print("错误：--reconnect-seconds 必须是大于 0 的有限数", file=sys.stderr)
        return 2
    if not math.isfinite(args.heartbeat_interval_seconds) or args.heartbeat_interval_seconds <= 0:
        print("错误：--heartbeat-interval-seconds 必须是大于 0 的有限数", file=sys.stderr)
        return 2
    if args.duration_seconds is not None and (
        not math.isfinite(args.duration_seconds) or args.duration_seconds <= 0
    ):
        print("错误：--duration-seconds 必须是大于 0 的有限数", file=sys.stderr)
        return 2
    if args.api_url is not None:
        api_token = getattr(args, "api_token", None)
        if not api_token and (not args.api_username or not args.api_password):
            print(
                "错误：提供 --api-url 时必须提供 --api-username 和 --api-password，"
                "或由环境变量 FALL_DETECTION_API_TOKEN 提供工作进程令牌",
                file=sys.stderr,
            )
            return 2
        if not args.api_url.lower().startswith(("http://", "https://")):
            print("错误：--api-url 必须以 http:// 或 https:// 开头", file=sys.stderr)
            return 2
    return None


def should_fetch_camera_profile(args: Namespace) -> bool:
    """流式模式且同时提供摄像头 ID、后端地址时，需要读取摄像头档案。"""
    return args.video is None and args.camera_id is not None and args.api_url is not None


def apply_camera_profile(args: Namespace, profile: dict[str, Any]) -> bool:
    """把摄像头档案合并到命令行参数，返回是否允许启动。

    档案提供所属老人；视频源优先使用命令行显式覆盖值，否则使用档案中的流地址。
    停用摄像头、老人冲突和缺少可用视频源时返回 False。
    """
    status = str(profile.get("status", "OFFLINE"))
    if status == "DISABLED":
        print(f"错误：摄像头档案 {args.camera_id} 已停用，拒绝启动", file=sys.stderr)
        return False
    try:
        camera_elder = int(profile["elder_id"])
    except (KeyError, TypeError, ValueError):
        print(f"错误：摄像头档案 {args.camera_id} 缺少有效的所属老人", file=sys.stderr)
        return False
    if args.elder_id is not None and args.elder_id != camera_elder:
        print(
            f"错误：--elder-id {args.elder_id} 与摄像头档案所属老人 {camera_elder} 不一致",
            file=sys.stderr,
        )
        return False

    source_from_cli = args.stream_source is not None
    if not source_from_cli:
        source = str(profile.get("stream_url") or "").strip()
        if not source:
            print(
                f"错误：摄像头档案 {args.camera_id} 未配置视频源，"
                "请先维护 stream_url 或通过 --stream-source 覆盖",
                file=sys.stderr,
            )
            return False
    else:
        source = str(args.stream_source)

    args.elder_id = camera_elder
    if not source_from_cli:
        args.stream_source = source

    name = profile.get("name") or f"#{args.camera_id}"
    print(
        f"摄像头档案：id={args.camera_id} 名称={name} 所属老人={camera_elder} "
        f"状态={status}；视频源来自{'命令行' if source_from_cli else '摄像头档案'}"
    )
    return True
