#!/usr/bin/env python3
"""
BenchCraft Demo Seed Data Reset Tool
Removes synthetic seed submissions so maintainers can replace them with real model runs.
Safe by default: runs in --dry-run mode unless --apply is explicitly passed.
Zero heavy dependencies: Python 3.11+ stdlib & PyYAML only.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ranking_engine import generate_leaderboard  # noqa: E402
from schema import load_yaml_safe  # noqa: E402

ROOT = SCRIPT_DIR.parent


def plan_demo_reset(root: Path, drop_sample_tasks: bool = False) -> dict[str, Any]:
    subs_root = root / "submissions"
    artifacts_root = root / "web" / "public" / "artifacts"
    registry_file = root / "models" / "registry.yaml"
    tasks_root = root / "tasks"

    submission_dirs: list[Path] = []
    if subs_root.exists():
        for task_sub in sorted(p for p in subs_root.iterdir() if p.is_dir()):
            submission_dirs.append(task_sub)

    artifact_dirs: list[Path] = []
    if artifacts_root.exists():
        for p in sorted(artifacts_root.iterdir()):
            if p.is_dir():
                artifact_dirs.append(p)

    task_dirs: list[Path] = []
    if drop_sample_tasks and tasks_root.exists():
        for p in sorted(p for p in tasks_root.iterdir() if p.is_dir()):
            task_dirs.append(p)

    reg_data = load_yaml_safe(registry_file)
    cur_flag = bool(reg_data.get("is_demo_dataset", False)) if isinstance(reg_data, dict) else False

    return {
        "root": root,
        "registry_file": registry_file,
        "current_is_demo_dataset": cur_flag,
        "submission_dirs": submission_dirs,
        "artifact_dirs": artifact_dirs,
        "task_dirs": task_dirs,
    }


def apply_demo_reset(
    root: Path,
    *,
    apply: bool = False,
    rebuild: bool = True,
    drop_sample_tasks: bool = False,
) -> dict[str, Any]:
    plan = plan_demo_reset(root=root, drop_sample_tasks=drop_sample_tasks)
    if not apply:
        return {**plan, "applied": False}

    for sd in plan["submission_dirs"]:
        if sd.exists():
            shutil.rmtree(sd)
    subs_root = root / "submissions"
    subs_root.mkdir(parents=True, exist_ok=True)
    (subs_root / ".gitkeep").write_text("", encoding="utf-8")

    for ad in plan["artifact_dirs"]:
        if ad.exists():
            shutil.rmtree(ad)

    if drop_sample_tasks:
        for td in plan["task_dirs"]:
            if td.exists():
                shutil.rmtree(td)

    reg_file: Path = plan["registry_file"]
    reg_data = load_yaml_safe(reg_file)
    if not isinstance(reg_data, dict):
        reg_data = {"models": []}
    ordered = {"is_demo_dataset": False, **{k: v for k, v in reg_data.items() if k != "is_demo_dataset"}}
    reg_file.write_text(
        yaml.safe_dump(ordered, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    if rebuild:
        generate_leaderboard(root=root, dry_run=False)

    return {**plan, "applied": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reset BenchCraft synthetic seed data")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root directory")
    parser.add_argument("--dry-run", action="store_true", help="Preview changes without deleting files")
    parser.add_argument("--apply", action="store_true", help="Actually delete seed submissions and set is_demo_dataset=false")
    parser.add_argument("--no-rebuild", action="store_true", help="Skip regenerating leaderboard.json after reset")
    parser.add_argument("--drop-sample-tasks", action="store_true", help="Also delete all directories under tasks/")
    args = parser.parse_args(argv)

    do_apply = bool(args.apply and not args.dry_run)
    res = apply_demo_reset(
        root=args.root.resolve(),
        apply=do_apply,
        rebuild=not args.no_rebuild,
        drop_sample_tasks=args.drop_sample_tasks,
    )

    mode = "APPLIED" if res["applied"] else "DRY-RUN"
    print(f"[{mode}] BenchCraft Demo Data Reset")
    print(f"  - is_demo_dataset: {res['current_is_demo_dataset']} -> False")
    print(f"  - submissions task folders to remove: {len(res['submission_dirs'])}")
    print(f"  - public/artifacts folders to clean: {len(res['artifact_dirs'])}")
    if not res["applied"]:
        print("  Re-run with `--apply` to execute removal and rebuild clean leaderboard.json.")
    else:
        print("  Cleanup complete. Add real runs under submissions/ and re-run ranking_engine.py.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
