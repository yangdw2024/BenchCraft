#!/usr/bin/env python3
"""
BenchCraft Issue-to-PR Parser & Validator
Parses GitHub Issue Form markdown bodies (submission / new-task / task-review),
validates against schema.py in a temporary overlay, and materializes standardized
PR files (or prints a dry-run preview).
Zero heavy dependencies: Python 3.11+ stdlib & PyYAML only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from schema import (  # noqa: E402
    GITHUB_HANDLE_RE,
    MODEL_ID_RE,
    TASK_ID_RE,
    SchemaError,
    validate_models_registry,
    validate_submission,
    validate_task,
    validate_task_review_file,
)

ROOT = SCRIPT_DIR.parent


def parse_issue_form_markdown(body: str) -> dict[str, str]:
    """Extract `### Label` -> trimmed value pairs from a GitHub Issue Form body."""
    sections: dict[str, str] = {}
    current_key: str | None = None
    buf: list[str] = []
    for line in body.splitlines():
        m = re.match(r"^###\s+(.+?)\s*$", line)
        if m:
            if current_key is not None:
                sections[current_key] = "\n".join(buf).strip()
            current_key = m.group(1)
            buf = []
        else:
            if current_key is not None:
                buf.append(line)
    if current_key is not None:
        sections[current_key] = "\n".join(buf).strip()
    return sections


def _strip_code_fence(text: str) -> str:
    s = text.strip()
    m = re.match(r"^```[a-zA-Z0-9_-]*\s*\n([\s\S]*?)\n```\s*$", s)
    return m.group(1).strip() if m else s


def _find_section(sections: dict[str, str], *keywords: str) -> str:
    for key, val in sections.items():
        low = key.lower()
        if any(kw.lower() in low for kw in keywords):
            return val
    return ""


def _safe_handle(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", raw.strip().lstrip("@"))
    if not GITHUB_HANDLE_RE.match(cleaned):
        raise SchemaError(f"Invalid GitHub handle: {raw!r}")
    return cleaned


def detect_issue_kind(labels: list[str], title: str, sections: dict[str, str]) -> str:
    low_labels = {lbl.strip().lower() for lbl in labels}
    if "submission" in low_labels:
        return "submission"
    if "new-task" in low_labels:
        return "new-task"
    if "task-review" in low_labels:
        return "task-review"
    low_title = title.lower()
    if "[submission]" in low_title or _find_section(sections, "submission.yaml"):
        return "submission"
    if "[new task]" in low_title or _find_section(sections, "task.yaml"):
        return "new-task"
    if "[task review]" in low_title or _find_section(sections, "真实性", "realism"):
        return "task-review"
    raise SchemaError("Unable to determine issue type (expected label: submission | new-task | task-review)")


def build_planned_files(
    root: Path,
    kind: str,
    sections: dict[str, str],
    author: str,
    today: str,
) -> tuple[dict[Path, str], str, str]:
    """
    Build {relative_path: content} map, PR branch suffix, and PR title.
    Validates everything inside an isolated temp overlay against the real repository.
    """
    handle = _safe_handle(author)
    models_reg = validate_models_registry(root / "models" / "registry.yaml")
    tasks_dir = root / "tasks"
    tasks_map: dict[str, dict[str, Any]] = {}
    if tasks_dir.exists():
        for td in sorted(p for p in tasks_dir.iterdir() if p.is_dir()):
            t = validate_task(td)
            tasks_map[t["id"]] = t

    planned: dict[Path, str] = {}

    if kind == "submission":
        sub_yaml_raw = _strip_code_fence(_find_section(sections, "submission.yaml"))
        if not sub_yaml_raw:
            raise SchemaError("Missing submission.yaml section in issue body")
        sub_data = yaml.safe_load(sub_yaml_raw)
        if not isinstance(sub_data, dict):
            raise SchemaError("submission.yaml must be a YAML mapping")

        tid = str(_find_section(sections, "考题 ID", "Task ID") or sub_data.get("task_id", "")).strip()
        mid = str(_find_section(sections, "模型 ID", "Model ID") or sub_data.get("model_id", "")).strip()
        mode = str(_find_section(sections, "执行赛道", "Execution Track") or sub_data.get("execution", {}).get("mode", "")).strip()

        if not TASK_ID_RE.match(tid) or tid not in tasks_map:
            raise SchemaError(f"Unknown or invalid task_id: {tid!r}")
        if not MODEL_ID_RE.match(mid) or mid not in models_reg:
            raise SchemaError(f"Unknown or invalid model_id: {mid!r}")

        sub_data["task_id"] = tid
        sub_data["model_id"] = mid
        sub_data["tester"] = handle
        sub_data.setdefault("submitted_at", today)
        if isinstance(sub_data.get("execution"), dict) and mode:
            sub_data["execution"]["mode"] = mode
        # Force auto_pass_rate to 0.0 until pr-verify.yml sandbox measures it
        if isinstance(sub_data.get("scores"), dict):
            sub_data["scores"]["auto_pass_rate"] = 0.0

        artifact_src = _strip_code_fence(_find_section(sections, "产物文件源码", "artifact"))
        if not artifact_src:
            raise SchemaError("Missing artifact source code in issue body")

        sub_id = f"{today}-{mid}-{handle}"
        base_rel = Path("submissions") / tid / sub_id
        # Avoid overwrite if same-day multiple submissions exist
        suffix_idx = 2
        while (root / base_rel).exists():
            sub_id = f"{today}-{mid}-{handle}-{suffix_idx}"
            base_rel = Path("submissions") / tid / sub_id
            suffix_idx += 1

        entrypoint = tasks_map[tid].get("artifact_entrypoint") or "solution.txt"
        yaml_text = yaml.safe_dump(sub_data, allow_unicode=True, sort_keys=False)
        planned[base_rel / "submission.yaml"] = yaml_text
        planned[base_rel / "artifact" / entrypoint] = artifact_src + ("\n" if not artifact_src.endswith("\n") else "")

        with tempfile.TemporaryDirectory(prefix="benchcraft_i2p_") as tmp:
            t_sub_dir = Path(tmp) / tid / sub_id
            for rel, content in planned.items():
                dst = Path(tmp) / rel.relative_to("submissions")
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(content, encoding="utf-8")
            validate_submission(t_sub_dir, tasks_map, models_reg)

        return planned, f"submission-{tid}-{mid}", f"feat(submission): {mid} on {tid} by @{handle}"

    if kind == "new-task":
        tid = _find_section(sections, "考题唯一 ID", "Slug", "task_id").strip()
        if not TASK_ID_RE.match(tid):
            raise SchemaError(f"Invalid new task_id slug: {tid!r}")
        if tid in tasks_map:
            raise SchemaError(f"Task {tid!r} already exists")

        task_yaml_raw = _strip_code_fence(_find_section(sections, "task.yaml"))
        prompt_md = _strip_code_fence(_find_section(sections, "标准化提示词", "prompt.md"))
        tests_notes = _find_section(sections, "自动化测试", "tests/")
        if not task_yaml_raw or not prompt_md:
            raise SchemaError("New task issue must include both task.yaml and prompt.md")

        task_data = yaml.safe_load(task_yaml_raw)
        if not isinstance(task_data, dict):
            raise SchemaError("task.yaml must be a YAML mapping")
        task_data["id"] = tid
        task_data["author"] = handle
        task_data["tier"] = "sandbox"
        task_data.setdefault("created_at", today)

        base_rel = Path("tasks") / tid
        planned[base_rel / "task.yaml"] = yaml.safe_dump(task_data, allow_unicode=True, sort_keys=False)
        planned[base_rel / "prompt.md"] = prompt_md + ("\n" if not prompt_md.endswith("\n") else "")
        planned[base_rel / "tests" / "test_placeholder_smoke.py"] = (
            f'"""Auto-scaffolded test stub from Issue by @{handle}.\n\nNotes:\n{tests_notes}\n"""\n\n'
            "def test_stub_requires_real_cases():\n    assert True\n"
        )

        with tempfile.TemporaryDirectory(prefix="benchcraft_i2p_") as tmp:
            t_dir = Path(tmp) / tid
            for rel, content in planned.items():
                dst = Path(tmp) / rel.relative_to("tasks")
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_text(content, encoding="utf-8")
            validate_task(t_dir)

        return planned, f"task-{tid}", f"feat(task): propose {tid} by @{handle}"

    if kind == "task-review":
        tid = _find_section(sections, "考题 ID", "Task ID").strip()
        if not TASK_ID_RE.match(tid) or tid not in tasks_map:
            raise SchemaError(f"Unknown or invalid task_id: {tid!r}")

        def _score(name_a: str, name_b: str) -> int:
            raw = _find_section(sections, name_a, name_b)
            try:
                val = int(float(raw.strip().split()[0]))
            except Exception as exc:
                raise SchemaError(f"Invalid score for {name_a}: {raw!r}") from exc
            if not (1 <= val <= 5):
                raise SchemaError(f"Score for {name_a} must be 1..5, got {val}")
            return val

        review_data = {
            "task_id": tid,
            "reviewer": handle,
            "reviewed_at": today,
            "realism": _score("真实性", "realism"),
            "clarity": _score("清晰度", "clarity"),
            "anti_memorization": _score("防背题", "anti_memorization"),
            "comment": _find_section(sections, "评语", "comment")[:500],
        }
        filename = f"{today}-{handle}.yaml"
        rel_path = Path("tasks") / tid / "reviews" / filename
        yaml_text = yaml.safe_dump(review_data, allow_unicode=True, sort_keys=False)
        planned[rel_path] = yaml_text

        with tempfile.TemporaryDirectory(prefix="benchcraft_i2p_") as tmp:
            rf = Path(tmp) / filename
            rf.write_text(yaml_text, encoding="utf-8")
            validate_task_review_file(rf, tid)

        return planned, f"review-{tid}-{handle}", f"docs(review): {tid} review by @{handle}"

    raise SchemaError(f"Unsupported issue kind: {kind}")


SAMPLE_ISSUES: dict[str, dict[str, Any]] = {
    "submission": {
        "title": "[Submission] deepseek-v3-2 on t001-mini-markdown-zero-dep",
        "author": "dryrun_tester",
        "labels": ["submission", "triage"],
        "body": """### 考题 ID (Task ID)

t001-mini-markdown-zero-dep

### 模型 ID (Model ID，须存在于 models/registry.yaml)

deepseek-v3-2

### 执行赛道 (Execution Track)

1-shot

### submission.yaml 内容

```yaml
task_id: t001-mini-markdown-zero-dep
model_id: deepseek-v3-2
tester: dryrun_tester
submitted_at: "2026-11-26"
execution:
  mode: "1-shot"
  turns: 1
  est_cost_usd: 0.02
  agent_harness: null
eval_metadata:
  exact_model_id: "deepseek-v3-2"
  model_snapshot: "2026-11-26"
  temperature: 0.0
  thinking_budget: "default"
  evaluated_at: "2026-11-26"
  environment: "Python 3.11 / Linux-x64"
  reproduce_command: "python scripts/run_real_eval.py --model deepseek-v3-2 --task t001-mini-markdown-zero-dep"
scores:
  auto_pass_rate: 0.0
  rubric_scores:
    code_clarity: 4.5
    edge_resilience: 4.5
task_review:
  realism: 5
  clarity: 5
  anti_memorization: 5
  comment: "Dry-run test submission payload."
```

### 产物文件源码 / 仓库链接

```python
def render_markdown(text: str) -> str:
    return f"<p>{text}</p>"
```
""",
    },
    "new-task": {
        "title": "[New Task] t099-dryrun-sample: Dry-Run Sample Task",
        "author": "dryrun_author",
        "labels": ["new-task", "sandbox"],
        "body": """### 考题唯一 ID (Slug)

t099-dryrun-sample

### task.yaml 配置

```yaml
id: t099-dryrun-sample
title: "Dry-run sample zero-dependency parser task"
author: dryrun_author
created_at: "2026-11-26"
category: core-algorithm
language: python
tier: sandbox
auto_test:
  command: "pytest tests/"
  timeout_seconds: 20
  weight: 0.7
rubric:
  weight: 0.3
  criteria:
    - id: code_clarity
      label: "可读性"
      description: "结构清晰无冗余"
```

### 标准化提示词 (prompt.md)

```markdown
# Dry-Run Sample Task
Implement a zero-dependency parser in Python 3.11+ passing all boundary tests.
```

### 自动化测试套件说明 (tests/)

Covers empty string, escaped delimiters, and large input performance.
""",
    },
    "task-review": {
        "title": "[Task Review] t001-mini-markdown-zero-dep",
        "author": "dryrun_reviewer",
        "labels": ["task-review", "triage"],
        "body": """### 考题 ID (Task ID)

t001-mini-markdown-zero-dep

### 真实性 (Realism, 1-5)

5

### 清晰度 (Clarity, 1-5)

5

### 防背题 (Anti-Memorization, 1-5)

5

### 评语 (Comment)

边界覆盖完整，对解析器状态机考察非常到位。
""",
    },
}


def run_issue_to_pr(
    root: Path,
    title: str,
    body: str,
    author: str,
    labels: list[str],
    dry_run: bool = False,
    today: str | None = None,
) -> dict[str, Any]:
    day = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    sections = parse_issue_form_markdown(body)
    kind = detect_issue_kind(labels, title, sections)
    planned, branch_suffix, pr_title = build_planned_files(
        root=root,
        kind=kind,
        sections=sections,
        author=author,
        today=day,
    )

    written: list[str] = []
    for rel, content in sorted(planned.items()):
        rel_str = rel.as_posix()
        written.append(rel_str)
        if not dry_run:
            abs_path = root / rel
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            abs_path.write_text(content, encoding="utf-8")

    return {
        "kind": kind,
        "branch_suffix": branch_suffix,
        "pr_title": pr_title,
        "files": written,
        "dry_run": dry_run,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BenchCraft Issue-to-PR Converter")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root")
    parser.add_argument("--issue-json", type=Path, default=None, help="JSON file with title/body/author/labels")
    parser.add_argument("--sample", choices=sorted(SAMPLE_ISSUES.keys()), default=None, help="Use built-in sample for local dry-run")
    parser.add_argument("--dry-run", action="store_true", help="Validate and print plan without writing files")
    parser.add_argument("--github-output", type=Path, default=None, help="Write branch_suffix, pr_title, files_count")
    args = parser.parse_args(argv)

    if args.sample:
        sample = SAMPLE_ISSUES[args.sample]
        title = sample["title"]
        body = sample["body"]
        author = sample["author"]
        labels = sample["labels"]
    elif args.issue_json:
        payload = json.loads(args.issue_json.read_text(encoding="utf-8"))
        title = str(payload.get("title", ""))
        body = str(payload.get("body", ""))
        author = str(payload.get("author", ""))
        labels = [str(x) for x in payload.get("labels", [])]
    else:
        title = os.environ.get("ISSUE_TITLE", "")
        body = os.environ.get("ISSUE_BODY", "")
        author = os.environ.get("ISSUE_AUTHOR", "")
        labels_raw = os.environ.get("ISSUE_LABELS_JSON", "[]")
        labels = [str(x) for x in json.loads(labels_raw)]

    try:
        res = run_issue_to_pr(
            root=args.root.resolve(),
            title=title,
            body=body,
            author=author,
            labels=labels,
            dry_run=args.dry_run,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"kind={res['kind']}\n")
            fh.write(f"branch_suffix={res['branch_suffix']}\n")
            fh.write(f"pr_title={res['pr_title']}\n")
            fh.write(f"files_count={len(res['files'])}\n")

    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(f"{prefix}Issue parsed as {res['kind']} -> PR '{res['pr_title']}' ({len(res['files'])} files: {res['files']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
