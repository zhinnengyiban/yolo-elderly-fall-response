#!/usr/bin/env python3
"""数据集校验脚本。

用法：
    python scripts/check_dataset.py pose ../datasets/pose
    python scripts/check_dataset.py events ../datasets/events/manifest.csv --clips-dir ../datasets/events/clips

只使用 Python 标准库，不依赖 ultralytics 或 opencv。
校验失败返回退出码 1，便于接入 CI 或提交前检查。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import sys
from collections import Counter
from pathlib import Path

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
KP_COUNT = 17
LABEL_FIELDS = 1 + 4 + KP_COUNT * 3
SPLITS = ("train", "val", "test")

EVENT_LABELS = {"FALL", "SIT", "BEND", "LIE_DOWN", "SQUAT", "WALK", "STAND", "ADL"}
EVENT_REQUIRED_COLUMNS = (
    "clip_id",
    "file",
    "subject",
    "scene",
    "label",
    "start_s",
    "end_s",
    "source",
    "license",
)

MAGIC_BYTES = {
    b"\xff\xd8\xff": "jpeg",
    b"\x89PNG\r\n\x1a\n": "png",
    b"BM": "bmp",
}


class Report:
    """收集错误和警告，最后统一输出。"""

    def __init__(self, max_errors: int = 30) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._max_errors = max_errors

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    @property
    def ok(self) -> bool:
        return not self.errors

    def dump(self) -> None:
        if self.errors:
            print(f"\n错误 {len(self.errors)} 条：")
            for message in self.errors[: self._max_errors]:
                print(f"  [ERROR] {message}")
            if len(self.errors) > self._max_errors:
                print(f"  ... 其余 {len(self.errors) - self._max_errors} 条已省略")
        if self.warnings:
            print(f"\n警告 {len(self.warnings)} 条：")
            for message in self.warnings[: self._max_errors]:
                print(f"  [WARN] {message}")
            if len(self.warnings) > self._max_errors:
                print(f"  ... 其余 {len(self.warnings) - self._max_errors} 条已省略")


def detect_image_type(path: Path) -> str | None:
    """通过文件头判断图片格式，返回 None 表示无法识别。"""
    try:
        with path.open("rb") as handle:
            head = handle.read(12)
    except OSError:
        return None
    for magic, name in MAGIC_BYTES.items():
        if head.startswith(magic):
            return name
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def parse_label_line(line: str, source: str) -> str | None:
    """校验一行 YOLO-Pose 标签，返回错误信息或 None。"""
    parts = line.split()
    if len(parts) != LABEL_FIELDS:
        return f"{source}: 字段数应为 {LABEL_FIELDS}，实际 {len(parts)}"

    try:
        values = [float(item) for item in parts]
    except ValueError:
        return f"{source}: 存在非数字字段"

    if int(values[0]) != 0:
        return f"{source}: 类别应为 0(person)，实际 {values[0]:g}"

    cx, cy, width, height = values[1:5]
    if not (0.0 < cx < 1.0 and 0.0 < cy < 1.0):
        return f"{source}: 框中心越界 cx={cx:.4f} cy={cy:.4f}"
    if not (0.0 < width <= 1.0 and 0.0 < height <= 1.0):
        return f"{source}: 框宽高必须在 (0, 1]，实际 w={width:.4f} h={height:.4f}"
    if cx - width / 2 < -0.01 or cx + width / 2 > 1.01:
        return f"{source}: 框横向超出图像范围"
    if cy - height / 2 < -0.01 or cy + height / 2 > 1.01:
        return f"{source}: 框纵向超出图像范围"

    keypoints = values[5:]
    for index in range(KP_COUNT):
        x, y, visibility = keypoints[index * 3 : index * 3 + 3]
        if visibility not in (0.0, 1.0, 2.0):
            return f"{source}: 关键点 {index} 可见性非法 v={visibility:g}"
        if visibility > 0 and not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            return f"{source}: 关键点 {index} 坐标越界 ({x:.4f}, {y:.4f})"
    return None


def check_pose(pose_dir: Path, report: Report, check_hash: bool = True) -> None:
    images_root = pose_dir / "images"
    labels_root = pose_dir / "labels"
    if not images_root.is_dir():
        report.error(f"缺少目录：{images_root}")
        return

    split_stems: dict[str, set[str]] = {}
    split_hashes: dict[str, dict[str, str]] = {}
    total_images = 0
    total_instances = 0
    total_keypoints = 0

    for split in SPLITS:
        image_dir = images_root / split
        label_dir = labels_root / split
        if not image_dir.is_dir():
            report.warn(f"未找到 {image_dir}，跳过该集合")
            continue

        image_files = sorted(
            item for item in image_dir.iterdir() if item.is_file() and item.suffix.lower() in IMAGE_SUFFIXES
        )
        stems = {item.stem for item in image_files}
        split_stems[split] = stems
        total_images += len(image_files)

        label_files = (
            sorted(item for item in label_dir.iterdir() if item.is_file() and item.suffix == ".txt")
            if label_dir.is_dir()
            else []
        )
        label_stems = {item.stem for item in label_files}

        if not label_dir.is_dir():
            report.error(f"缺少目录：{label_dir}")

        for stem in sorted(stems - label_stems):
            report.error(f"{split}: 图片缺少标签 {stem}")
        for stem in sorted(label_stems - stems):
            report.error(f"{split}: 标签缺少图片 {stem}")

        hashes: dict[str, str] = {}
        for image in image_files:
            if detect_image_type(image) is None:
                report.error(f"{split}: 图片格式无法识别或已损坏 {image.name}")
            if check_hash:
                digest = hashlib.sha256(image.read_bytes()).hexdigest()
                hashes.setdefault(digest, image.name)

        if check_hash:
            split_hashes[split] = hashes

        for label in label_files:
            lines = [line for line in label.read_text(encoding="utf-8").splitlines() if line.strip()]
            if not lines:
                report.error(f"{split}: 标签为空 {label.name}")
                continue
            total_instances += len(lines)
            for line_number, line in enumerate(lines, start=1):
                error = parse_label_line(line, f"{split}/{label.name}:{line_number}")
                if error:
                    report.error(error)
                    continue
                values = [float(item) for item in line.split()][5:]
                total_keypoints += sum(1 for value in values[2::3] if value > 0)

    # 跨集合重名：同名文件可能来自同一段视频，存在泄漏风险
    for first in SPLITS:
        for second in SPLITS:
            if first >= second or first not in split_stems or second not in split_stems:
                continue
            overlap = split_stems[first] & split_stems[second]
            if overlap:
                sample = sorted(overlap)[:3]
                report.warn(
                    f"{first} 与 {second} 存在 {len(overlap)} 个同名文件（{', '.join(sample)}），"
                    "请确认不是同一来源的重复截帧"
                )

    if check_hash:
        all_hashes: dict[str, tuple[str, str]] = {}
        for split, hashes in split_hashes.items():
            for digest, name in hashes.items():
                if digest in all_hashes:
                    other_split, other_name = all_hashes[digest]
                    report.error(
                        f"内容完全相同的图片出现在 {other_split}/{other_name} 与 {split}/{name}，"
                        "会造成数据泄漏"
                    )
                else:
                    all_hashes[digest] = (split, name)

    if total_images == 0:
        report.error("没有找到任何图片")

    print(f"图片总数：{total_images}")
    print(f"标注实例数：{total_instances}")
    print(f"有效关键点数：{total_keypoints}")
    for split in SPLITS:
        if split in split_stems:
            print(f"  {split}: {len(split_stems[split])} 张")


def parse_float(raw: str, field: str, report: Report, row_name: str) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        report.error(f"{row_name}: 字段 {field} 不是数字：{raw!r}")
        return None


def check_events(manifest_path: Path, clips_dir: Path | None, report: Report) -> None:
    if not manifest_path.is_file():
        report.error(f"清单文件不存在：{manifest_path}")
        return

    with manifest_path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        missing = [column for column in EVENT_REQUIRED_COLUMNS if column not in fieldnames]
        if missing:
            report.error(f"清单缺少必需列：{', '.join(missing)}")
            return
        rows = list(reader)

    if not rows:
        report.error("清单没有任何数据行")
        return

    seen_ids: Counter[str] = Counter()
    label_counts: Counter[str] = Counter()
    subjects: set[str] = set()
    groups: set[tuple[str, str]] = set()

    for index, row in enumerate(rows, start=2):
        clip_id = (row.get("clip_id") or "").strip()
        row_name = f"第 {index} 行({clip_id or '无编号'})"

        if not clip_id:
            report.error(f"{row_name}: clip_id 不能为空")
        else:
            seen_ids[clip_id] += 1

        for column in ("subject", "scene", "source", "license"):
            if not (row.get(column) or "").strip():
                report.error(f"{row_name}: 字段 {column} 不能为空")

        label = (row.get("label") or "").strip().upper()
        if label not in EVENT_LABELS:
            report.error(f"{row_name}: 非法 label {label!r}，允许值 {sorted(EVENT_LABELS)}")
        else:
            label_counts[label] += 1

        if (row.get("subject") or "").strip():
            subjects.add(row["subject"].strip())
        if (row.get("subject") or "").strip() and (row.get("scene") or "").strip():
            groups.add((row["subject"].strip(), row["scene"].strip()))

        start = parse_float(row.get("start_s", ""), "start_s", report, row_name)
        end = parse_float(row.get("end_s", ""), "end_s", report, row_name)
        if start is not None and start < 0:
            report.error(f"{row_name}: start_s 不能为负数")
        if start is not None and end is not None:
            if end <= start:
                report.error(f"{row_name}: end_s({end}) 必须大于 start_s({start})")

        raw_fall = (row.get("fall_time_s") or "").strip()
        if label == "FALL":
            if not raw_fall:
                report.error(f"{row_name}: FALL 必须填写 fall_time_s")
            else:
                fall = parse_float(raw_fall, "fall_time_s", report, row_name)
                if fall is not None and start is not None and end is not None:
                    if not (start <= fall <= end):
                        report.error(
                            f"{row_name}: fall_time_s({fall}) 不在片段区间 [{start}, {end}] 内"
                        )
        elif raw_fall:
            report.warn(f"{row_name}: 非 FALL 片段填写了 fall_time_s，将被忽略")

        file_name = (row.get("file") or "").strip()
        if not file_name:
            report.error(f"{row_name}: file 不能为空")
        elif clips_dir is not None and not (clips_dir / file_name).is_file():
            report.error(f"{row_name}: 片段文件不存在 {clips_dir / file_name}")

    duplicates = [clip_id for clip_id, count in seen_ids.items() if count > 1]
    for clip_id in duplicates:
        report.error(f"clip_id 重复：{clip_id}")

    fall_count = label_counts.get("FALL", 0)
    negative_count = len(rows) - fall_count
    if fall_count == 0:
        report.error("没有任何 FALL 片段")
    elif negative_count < fall_count / 2:
        report.warn(
            f"负样本仅 {negative_count} 段，少于跌倒片段 {fall_count} 段的一半，"
            "误报率统计会非常不可靠"
        )

    print(f"片段总数：{len(rows)}")
    print(f"受试者数：{len(subjects)}")
    print(f"受试者-场景组合数：{len(groups)}")
    print("类别分布：")
    for label in sorted(label_counts):
        print(f"  {label}: {label_counts[label]}")
    if clips_dir is None:
        print("提示：未提供 --clips-dir，未校验文件是否存在")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校验跌倒检测项目的数据集")
    subparsers = parser.add_subparsers(dest="command", required=True)

    pose = subparsers.add_parser("pose", help="校验 YOLO-Pose 图片与标签")
    pose.add_argument("pose_dir", type=Path, help="datasets/pose 目录")
    pose.add_argument("--max-errors", type=int, default=30, help="最多打印多少条错误")
    pose.add_argument("--no-hash", action="store_true", help="跳过内容哈希查重，加快速度")

    events = subparsers.add_parser("events", help="校验事件清单 manifest.csv")
    events.add_argument("manifest", type=Path, help="manifest.csv 路径")
    events.add_argument("--clips-dir", type=Path, default=None, help="片段所在目录")
    events.add_argument("--max-errors", type=int, default=30, help="最多打印多少条错误")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = Report(max_errors=args.max_errors)

    if args.command == "pose":
        print(f"校验姿态数据集：{args.pose_dir}")
        check_pose(args.pose_dir, report, check_hash=not args.no_hash)
    else:
        print(f"校验事件清单：{args.manifest}")
        check_events(args.manifest, args.clips_dir, report)

    report.dump()
    if report.ok:
        print("\n校验通过" + ("（有警告）" if report.warnings else ""))
        return 0

    print("\n校验失败")
    return 1


if __name__ == "__main__":
    sys.exit(main())
