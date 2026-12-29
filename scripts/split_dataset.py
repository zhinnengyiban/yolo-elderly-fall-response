#!/usr/bin/env python3
"""按来源分组划分数据集，防止同一受试者或同一段视频跨集合造成数据泄漏。

用法：
    python scripts/split_dataset.py ../datasets/events/manifest.csv \
        --out-dir ../datasets/splits --train 0.7 --val 0.15 --test 0.15 --seed 42

分组键默认使用 subject + scene，可用 --group-cols 修改。
输出 split_train.csv / split_val.csv / split_test.csv 以及 split_summary.txt。
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
from collections import defaultdict
from pathlib import Path

DEFAULT_GROUP_COLUMNS = ("subject", "scene")


def load_rows(manifest: Path) -> tuple[list[dict[str, str]], list[str]]:
    with manifest.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        rows = [row for row in reader if any((value or "").strip() for value in row.values())]
    return rows, fieldnames


def group_key(row: dict[str, str], columns: tuple[str, ...]) -> str:
    values = [(row.get(column) or "").strip() for column in columns]
    if not any(values):
        raise ValueError("分组列为空，无法确定分组")
    # 用不可见分隔符拼接，避免 subject 和 scene 拼接后歧义
    return "\x1f".join(values)


def allocate_groups(
    grouped: dict[str, list[dict[str, str]]],
    ratios: dict[str, float],
    seed: int,
) -> dict[str, list[str]]:
    """按行数尽量贴近目标比例分配分组，分组本身不可拆分。"""
    total_rows = sum(len(rows) for rows in grouped.values())
    targets = {split: total_rows * ratio for split, ratio in ratios.items()}

    # 大组优先分配，减少尾部碎片导致的比例失衡
    keys = sorted(grouped, key=lambda key: (-len(grouped[key]), key))
    random.Random(seed).shuffle(keys)
    keys.sort(key=lambda key: -len(grouped[key]))

    allocated: dict[str, list[str]] = {split: [] for split in ratios}
    counts: dict[str, int] = {split: 0 for split in ratios}

    for key in keys:
        size = len(grouped[key])
        # 选择当前与目标差距最大的集合
        split = max(ratios, key=lambda name: targets[name] - counts[name] - size / 2)
        allocated[split].append(key)
        counts[split] += size

    return allocated


def write_split(path: Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按来源分组划分数据集")
    parser.add_argument("manifest", type=Path, help="manifest.csv 路径")
    parser.add_argument("--out-dir", type=Path, required=True, help="划分结果输出目录")
    parser.add_argument("--train", type=float, default=0.7)
    parser.add_argument("--val", type=float, default=0.15)
    parser.add_argument("--test", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--group-cols",
        default=",".join(DEFAULT_GROUP_COLUMNS),
        help="分组列，逗号分隔，默认 subject,scene",
    )
    args = parser.parse_args(argv)

    ratios = {"train": args.train, "val": args.val, "test": args.test}
    if any(ratio < 0 for ratio in ratios.values()):
        print("错误：比例不能为负数", file=sys.stderr)
        return 2
    if abs(sum(ratios.values()) - 1.0) > 1e-6:
        print(f"错误：比例之和应为 1，实际 {sum(ratios.values()):.4f}", file=sys.stderr)
        return 2

    if not args.manifest.is_file():
        print(f"错误：清单不存在 {args.manifest}", file=sys.stderr)
        return 2

    rows, fieldnames = load_rows(args.manifest)
    if not rows:
        print("错误：清单没有数据行", file=sys.stderr)
        return 2

    columns = tuple(part.strip() for part in args.group_cols.split(",") if part.strip())
    if not columns:
        print("错误：--group-cols 不能为空", file=sys.stderr)
        return 2
    missing = [column for column in columns if column not in fieldnames]
    if missing:
        print(f"错误：清单缺少分组列 {missing}", file=sys.stderr)
        return 2

    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for index, row in enumerate(rows, start=2):
        try:
            key = group_key(row, columns)
        except ValueError as exc:
            print(f"错误：第 {index} 行{exc}", file=sys.stderr)
            return 2
        grouped[key].append(row)

    allocated = allocate_groups(dict(grouped), ratios, args.seed)

    # 校验：每个分组只出现一次，且覆盖全部数据
    seen: dict[str, str] = {}
    for split, keys in allocated.items():
        for key in keys:
            if key in seen:
                print(f"内部错误：分组重复分配到 {seen[key]} 与 {split}", file=sys.stderr)
                return 3
            seen[key] = split
    if len(seen) != len(grouped):
        print("内部错误：存在未分配的分组", file=sys.stderr)
        return 3

    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary_lines: list[str] = []
    summary_lines.append(f"清单文件：{args.manifest}")
    summary_lines.append(f"分组列：{', '.join(columns)}")
    summary_lines.append(f"随机种子：{args.seed}")
    summary_lines.append(f"分组总数：{len(grouped)}")
    summary_lines.append(f"片段总数：{len(rows)}")
    summary_lines.append("")

    print(f"分组总数：{len(grouped)}")
    print(f"片段总数：{len(rows)}")

    for split in ("train", "val", "test"):
        keys = allocated[split]
        split_rows = [row for key in keys for row in grouped[key]]
        ratio = len(split_rows) / len(rows) if rows else 0.0
        split_rows.sort(key=lambda row: (row.get("clip_id") or ""))
        write_split(args.out_dir / f"split_{split}.csv", split_rows, fieldnames)

        line = f"{split}: {len(split_rows)} 段（{ratio:.1%}），{len(keys)} 个分组，目标 {ratios[split]:.0%}"
        print(line)
        summary_lines.append(line)

    fall_counts = {}
    for split in ("train", "val", "test"):
        split_rows = [row for key in allocated[split] for row in grouped[key]]
        fall_counts[split] = sum(1 for row in split_rows if (row.get("label") or "").upper() == "FALL")
    summary_lines.append("")
    summary_lines.append("FALL 片段分布：")
    for split in ("train", "val", "test"):
        summary_lines.append(f"  {split}: {fall_counts[split]}")
        print(f"  {split} 的 FALL 片段：{fall_counts[split]}")

    if min(ratios.values()) > 0 and any(count == 0 for count in fall_counts.values()):
        print("\n警告：有集合不含 FALL 片段，无法在该集合上评估跌倒召回率")
        summary_lines.append("")
        summary_lines.append("警告：有集合不含 FALL 片段，无法在该集合上评估跌倒召回率")

    (args.out_dir / "split_summary.txt").write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    print(f"\n划分结果已写入 {args.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
