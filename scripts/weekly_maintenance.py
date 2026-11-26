#!/usr/bin/env python3
"""
BenchCraft Weekly Maintenance Reporter
Checks tasks for Sandbox -> Verified promotions and Saturated (>95%) retirements,
and outputs an actionable Markdown summary Issue body for maintainer 1-click review.
Zero heavy dependencies: Python 3.11+ stdlib & PyYAML only.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ranking_engine import generate_leaderboard  # noqa: E402

ROOT = SCRIPT_DIR.parent


def build_maintenance_report(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    suggestions: list[dict[str, Any]] = payload.get("maintenance_suggestions", [])
    promotions = [s for s in suggestions if s["suggested_tier"] == "verified"]
    retirements = [s for s in suggestions if s["suggested_tier"] == "saturated"]
    others = [s for s in suggestions if s["suggested_tier"] not in {"verified", "saturated"}]

    lines = [
        "## BenchCraft 每周考题生命周期巡检报告 (Weekly Maintenance)",
        "",
        f"- 巡检考题总数：**{payload['summary']['total_tasks']}**",
        f"- 有效实测交卷总数：**{payload['summary']['total_submissions']}**",
        f"- 待确认状态变更：**{len(suggestions)}** 项（晋升 Verified: {len(promotions)}，退役 Saturated: {len(retirements)}）",
        "",
    ]

    if not suggestions:
        lines.append("本周所有考题生命周期状态均与实测数据一致，无需人工变更。")
    else:
        if promotions:
            lines.extend([
                "### 1. 建议晋升至 `verified` 认证池 (Sandbox → Verified)",
                "",
                "| Task ID | 考题名称 | 模型数 | 实测者数 | 综合质量分 | 建议动作 |",
                "| :--- | :--- | :---: | :---: | :---: | :--- |",
            ])
            for s in promotions:
                lines.append(
                    f"| `{s['task_id']}` | {s['title']} | {s['models_tested']} | {s['tester_count']} | "
                    f"{s['quality_score']:.2f} | 将 `tasks/{s['task_id']}/task.yaml` 中 `tier` 改为 `verified` |"
                )
            lines.append("")

        if retirements:
            lines.extend([
                "### 2. 建议标记为 `saturated` 已打穿退役 (Mean Score ≥ 95%)",
                "",
                "| Task ID | 考题名称 | 模型数 | 均分 | 当前 Tier | 建议动作 |",
                "| :--- | :--- | :---: | :---: | :---: | :--- |",
            ])
            for s in retirements:
                lines.append(
                    f"| `{s['task_id']}` | {s['title']} | {s['models_tested']} | {s['mean_score']:.1f}% | "
                    f"`{s['current_tier']}` | 将 `tasks/{s['task_id']}/task.yaml` 中 `tier` 改为 `saturated` |"
                )
            lines.append("")

        if others:
            lines.extend(["### 3. 其他状态建议", ""])
            for s in others:
                lines.append(f"- `{s['task_id']}`: {s['reason']}")

    return "\n".join(lines).rstrip() + "\n", suggestions


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BenchCraft Weekly Maintenance Checker")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root directory")
    parser.add_argument("--output", type=Path, default=None, help="Write Markdown report to file")
    parser.add_argument("--github-output", type=Path, default=None, help="Append action_required & suggestion_count")
    parser.add_argument("--dry-run", action="store_true", help="Run in memory without writing external files")
    args = parser.parse_args(argv)

    payload = generate_leaderboard(root=args.root.resolve(), dry_run=True)
    report, suggestions = build_maintenance_report(payload)

    if args.output and not args.dry_run:
        args.output.write_text(report, encoding="utf-8")

    if args.github_output and not args.dry_run:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"action_required={'true' if suggestions else 'false'}\n")
            fh.write(f"suggestion_count={len(suggestions)}\n")

    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(f"{prefix}Weekly maintenance checked {payload['summary']['total_tasks']} tasks: {len(suggestions)} suggestion(s).")
    if args.dry_run or not args.output:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
