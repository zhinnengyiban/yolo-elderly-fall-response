#!/usr/bin/env python3
"""在事件清单上评估多帧跌倒规则。

输入：
- scripts/run_pose_inference.py 生成的姿态 JSONL；
- 事件清单 CSV（至少包含 file、label、start_s、end_s，FALL 还需 fall_time_s）。

输出：
- rule_results.csv / rule_results.json：逐视频报警结果与延迟；
- 控制台打印事件级指标。

当前 UR Fall 事件清单是初稿，且没有人员独立划分，所以这里的分数是探索性基线，
不能直接当作模型泛化性能。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

from fall_rule import RuleConfig, analyze_video_records, load_pose_jsonl


def load_manifest(path: Path) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return {row["file"]: row for row in csv.DictReader(handle)}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="用事件清单评估多帧跌倒规则")
    parser.add_argument("--pose-jsonl", required=True, type=Path, help="姿态推理 JSONL")
    parser.add_argument("--manifest", required=True, type=Path, help="事件清单 CSV")
    parser.add_argument("--output-dir", required=True, type=Path, help="结果输出目录")
    parser.add_argument("--head-threshold", type=float, default=0.30, help="头部骤降阈值")
    parser.add_argument("--head-window", type=float, default=1.2, help="头部骤降回看窗口（秒）")
    parser.add_argument("--trigger-aspect", type=float, default=1.20, help="触发横向比阈值")
    parser.add_argument("--sustain-aspect", type=float, default=1.05, help="持续确认横向比阈值")
    parser.add_argument("--head-min", type=float, default=0.55, help="低位头部高度阈值")
    parser.add_argument("--sustain", type=float, default=0.8, help="持续确认时长（秒）")
    parser.add_argument("--memory", type=float, default=0.4, help="头部骤降记忆窗口（秒）")
    parser.add_argument("--frame-height", type=float, default=240.0, help="头部归一化画面高度")
    parser.add_argument("--verbose", action="store_true", help="打印每段视频的报警时间")
    return parser.parse_args()


def evaluate(args: argparse.Namespace) -> int:
    config = RuleConfig(
        head_rise_threshold=args.head_threshold,
        head_rise_window_s=args.head_window,
        trigger_aspect=args.trigger_aspect,
        sustain_aspect=args.sustain_aspect,
        head_min=args.head_min,
        sustain_s=args.sustain,
        drop_memory_s=args.memory,
        frame_height=args.frame_height,
    )
    manifest = load_manifest(args.manifest)
    pose = load_pose_jsonl(str(args.pose_jsonl))
    rows: list[dict[str, Any]] = []
    for video in sorted(manifest):
        if video not in pose:
            print(f"警告：清单中的 {video} 没有姿态结果，跳过", file=sys.stderr)
            continue
        result = analyze_video_records(pose[video], config)
        event = manifest[video]
        label = event["label"].strip()
        fall_time = float(event["fall_time_s"]) if event.get("fall_time_s") else None
        alarm = result.alarm_time_s
        latency = round(alarm - fall_time, 3) if alarm is not None and fall_time is not None else None
        triggered = alarm is not None
        correct = (label == "FALL" and triggered) or (label != "FALL" and not triggered)
        rows.append(
            {
                "video": video,
                "label": label,
                "alarm_time_s": alarm,
                "fall_time_s": fall_time,
                "latency_s": latency,
                "triggered": triggered,
                "correct": correct,
                "tracks": result.track_count,
                "alarm_track_id": result.alarm_track_id,
            }
        )
        if args.verbose:
            print(f"{video:20s} {label:9s} alarm={alarm} fall_time={fall_time} latency={latency}")

    falls = [row for row in rows if row["label"] == "FALL"]
    negatives = [row for row in rows if row["label"] != "FALL"]
    detected_falls = [row for row in falls if row["triggered"]]
    false_alarms = [row for row in negatives if row["triggered"]]
    latencies = [row["latency_s"] for row in detected_falls if row["latency_s"] is not None]
    metrics = {
        "config": {
            "head_threshold": args.head_threshold,
            "head_window": args.head_window,
            "trigger_aspect": args.trigger_aspect,
            "sustain_aspect": args.sustain_aspect,
            "head_min": args.head_min,
            "sustain": args.sustain,
            "memory": args.memory,
            "frame_height": args.frame_height,
        },
        "events": len(rows),
        "fall_total": len(falls),
        "fall_detected": len(detected_falls),
        "fall_recall": round(len(detected_falls) / len(falls), 4) if falls else None,
        "missed_falls": [row["video"] for row in falls if not row["triggered"]],
        "negative_total": len(negatives),
        "false_alarm_events": len(false_alarms),
        "false_alarm_rate": round(len(false_alarms) / len(negatives), 4) if negatives else None,
        "false_alarm_videos": [row["video"] for row in false_alarms],
        "mean_latency_s": round(sum(latencies) / len(latencies), 3) if latencies else None,
        "min_latency_s": min(latencies) if latencies else None,
        "max_latency_s": max(latencies) if latencies else None,
        "per_label": {},
        "exploratory_note": "同一数据集探索性调参，未独立验证/测试划分；不能作为泛化性能结论",
    }
    for label in sorted({row["label"] for row in rows}):
        level_rows = [row for row in rows if row["label"] == label]
        metrics["per_label"][label] = {
            "total": len(level_rows),
            "triggered": sum(1 for row in level_rows if row["triggered"]),
            "correct": sum(1 for row in level_rows if row["correct"]),
        }

    args.output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = args.output_dir / "rule_results.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else [])
        if rows:
            writer.writeheader()
            writer.writerows(rows)
    json_path = args.output_dir / "rule_metrics.json"
    json_path.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"事件级评估：{len(rows)} 段（探索性基线）")
    print(f"FALL：{len(detected_falls)}/{len(falls)}（召回率 {metrics['fall_recall']:.1%}）")
    if metrics["missed_falls"]:
        print("  漏报：" + ", ".join(metrics["missed_falls"]))
    print(f"负样本：{len(negatives)} 段，误报 {len(false_alarms)} 段（{metrics['false_alarm_rate']:.1%}）")
    if metrics["false_alarm_videos"]:
        print("  误报：" + ", ".join(metrics["false_alarm_videos"]))
    if latencies:
        print(
            f"报警延迟（相对首个倒地时刻）：平均 {metrics['mean_latency_s']:.2f} 秒，"
            f"范围 {metrics['min_latency_s']:.2f}～{metrics['max_latency_s']:.2f} 秒"
        )
    print(f"结果：{csv_path}")
    print(f"指标：{json_path}")
    return 0


if __name__ == "__main__":
    sys.exit(evaluate(parse_args()))
