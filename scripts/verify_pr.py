#!/usr/bin/env python3
"""
BenchCraft PR Verification & Sandbox Runner
- Anti-tamper guard for submissions vs tasks/tests/scripts
- Schema & artifact safety validation
- Isolated sandbox execution (--local-sandbox or --docker-sandbox)
- Objective auto_pass_rate verification & --lock overwrite
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from schema import (  # noqa: E402
    SchemaError,
    compute_dir_sha256,
    load_yaml_safe,
    validate_command,
    validate_models_registry,
    validate_submission,
    validate_task,
)

ROOT = SCRIPT_DIR.parent


def parse_status_lines(lines: list[str]) -> list[tuple[str, str]]:
    """Parse `git diff --name-status` lines into (status, normalized_path) pairs."""
    pairs: list[tuple[str, str]] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            status = parts[0].strip()
            for p in parts[1:]:
                pairs.append((status, p.replace("\\", "/").lstrip("./")))
        else:
            pairs.append(("M", line.replace("\\", "/").lstrip("./")))
    return pairs


def check_tamper_guard(
    changed_files: list[str],
    changed_statuses: list[tuple[str, str]] | None = None,
    pr_author: str | None = None,
    root: Path | None = None,
) -> list[str]:
    """
    Reject PRs that:
    1. Touch submissions/** AND modify protected tasks/tests, task.yaml, starter/, prompt.md, models/, scripts/, or .github/
    2. Delete or rename existing submission directories under submissions/**
    3. Modify another contributor's existing submission directory (when pr_author or multiple testers detected)
    """
    entries: list[tuple[str, str]] = (
        [(st, p.replace("\\", "/").lstrip("./")) for st, p in changed_statuses if p.strip()]
        if changed_statuses is not None
        else [("A", f.replace("\\", "/").lstrip("./")) for f in changed_files if f.strip()]
    )

    touches_sub = any(p.startswith("submissions/") for _, p in entries)
    if not touches_sub:
        return []

    forbidden: list[str] = []
    touched_sub_dirs: set[tuple[str, str]] = set()
    for status, path_str in entries:
        if (
            re.match(r"^tasks/[^/]+/(tests|starter)/", path_str)
            or re.match(r"^tasks/[^/]+/(task\.yaml|prompt\.md)$", path_str)
            or path_str == "models/registry.yaml"
            or path_str.startswith("scripts/")
            or path_str.startswith(".github/")
        ):
            forbidden.append(path_str)
            continue

        m_sub = re.match(r"^submissions/([^/]+)/([^/]+)/", path_str)
        if m_sub:
            tid, sub_id = m_sub.group(1), m_sub.group(2)
            touched_sub_dirs.add((tid, sub_id))
            if status.startswith(("D", "R")):
                forbidden.append(f"{status}:{path_str}")
            elif status.startswith("M") and root is not None:
                sub_yaml = root / "submissions" / tid / sub_id / "submission.yaml"
                if sub_yaml.is_file():
                    try:
                        sub_data = load_yaml_safe(sub_yaml)
                        owner = str(sub_data.get("tester", ""))
                        if pr_author and owner and owner != pr_author:
                            forbidden.append(f"other-user-submission:{path_str}")
                    except Exception:
                        forbidden.append(f"invalid-submission:{path_str}")

    if len(touched_sub_dirs) > 1 and root is not None:
        owners: set[str] = set()
        for tid, sub_id in sorted(touched_sub_dirs):
            sub_yaml = root / "submissions" / tid / sub_id / "submission.yaml"
            if sub_yaml.is_file():
                try:
                    sub_data = load_yaml_safe(sub_yaml)
                    if sub_data.get("tester"):
                        owners.add(str(sub_data["tester"]))
                except Exception:
                    pass
        if len(owners) > 1:
            forbidden.append(f"multiple-testers-modified:{sorted(owners)}")

    return forbidden


def _parse_junit_xml(xml_path: Path) -> tuple[int, int, list[dict[str, Any]]]:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    cases: list[dict[str, Any]] = []
    passed = 0
    total = 0
    for tc in root.iter("testcase"):
        name = tc.attrib.get("name", "unnamed")
        classname = tc.attrib.get("classname", "")
        full_name = f"{classname}::{name}" if classname else name
        duration_ms = round(float(tc.attrib.get("time", "0")) * 1000.0, 2)
        failure = tc.find("failure")
        error = tc.find("error")
        skipped = tc.find("skipped")
        if skipped is not None:
            continue
        total += 1
        if failure is None and error is None:
            passed += 1
            cases.append({"name": full_name, "passed": True, "duration_ms": duration_ms, "message": ""})
        else:
            node = failure if failure is not None else error
            msg = (node.attrib.get("message", "") if node is not None else "")[:300]
            cases.append({"name": full_name, "passed": False, "duration_ms": duration_ms, "message": msg})
    return passed, total, cases


def _parse_node_result(result_file: Path, stdout: str) -> tuple[int, int, list[dict[str, Any]]]:
    payload: dict[str, Any] | None = None
    if result_file.exists():
        payload = json.loads(result_file.read_text(encoding="utf-8"))
    else:
        for line in stdout.splitlines():
            if line.startswith("BENCHCRAFT_RESULT_JSON:"):
                payload = json.loads(line.split("BENCHCRAFT_RESULT_JSON:", 1)[1].strip())
                break
    if not payload or not isinstance(payload.get("test_cases"), list):
        raise RuntimeError("Node test runner did not emit BENCHCRAFT_RESULT_FILE or BENCHCRAFT_RESULT_JSON")
    cases = []
    for item in payload["test_cases"]:
        cases.append({
            "name": str(item.get("name", "case")),
            "passed": bool(item.get("passed", False)),
            "duration_ms": round(float(item.get("duration_ms", 0.0)), 2),
            "message": str(item.get("message", ""))[:300],
        })
    total = int(payload.get("total", len(cases)))
    passed = int(payload.get("passed", sum(1 for c in cases if c["passed"])))
    return passed, total, cases


def _copy_dir_contents(src: Path, dst: Path) -> None:
    for item in src.iterdir():
        if item.name == "__pycache__":
            continue
        target = dst / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(item, target)


def run_sandbox_tests(
    task: dict[str, Any],
    task_dir: Path,
    sub_dir: Path | None,
    use_docker: bool = False,
    network_none: bool = True,
    artifact_source_dir: Path | None = None,
    docker_image: str = "benchcraft-sandbox:latest",
) -> dict[str, Any]:
    cmd_parts = validate_command(task["auto_test"]["command"])
    timeout_s = int(task["auto_test"]["timeout_seconds"])
    art_src = artifact_source_dir if artifact_source_dir is not None else (sub_dir / "artifact")
    label = art_src.parent.name

    with tempfile.TemporaryDirectory(prefix="benchcraft_sandbox_") as tmp_str:
        work = Path(tmp_str)
        starter_dir = task_dir / "starter"
        if starter_dir.exists():
            _copy_dir_contents(starter_dir, work)
        _copy_dir_contents(art_src, work)
        shutil.copytree(task_dir / "tests", work / "tests", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))

        junit_path = work / ".benchcraft_junit.xml"
        node_result_path = work / ".benchcraft_node_result.json"

        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["BENCHCRAFT_RESULT_FILE"] = str(node_result_path)
        env["BENCHCRAFT_ENTRYPOINT"] = str(task.get("artifact_entrypoint") or "")

        exec_parts = list(cmd_parts)
        is_pytest = exec_parts[0] in ("pytest",) or (
            exec_parts[0] in ("python", "python3") and len(exec_parts) >= 3 and exec_parts[1] == "-m" and exec_parts[2] == "pytest"
        )
        if exec_parts[0] == "pytest":
            exec_parts = [sys.executable, "-m", "pytest", *exec_parts[1:]]
        elif exec_parts[0] in ("python", "python3"):
            exec_parts = [sys.executable, *exec_parts[1:]]

        per_test_timeout = 20 if task.get("language") == "rust" else 6
        if is_pytest:
            exec_parts.extend([f"--junitxml={junit_path}", "-q"])
            if os.name != "nt":
                try:
                    import pytest_timeout  # noqa: F401
                    exec_parts.extend([f"--timeout={per_test_timeout}", "--timeout-method=signal"])
                except ImportError:
                    pass

        if use_docker:
            image = docker_image
            out_dir = work / ".benchcraft_out"
            out_dir.mkdir(exist_ok=True)
            # Ensure non-root container user (sandbox) can traverse/read /workspace and write /out
            try:
                os.chmod(work, 0o755)
                for p in work.rglob("*"):
                    try:
                        if p.is_dir():
                            os.chmod(p, 0o755)
                        elif p.is_file():
                            os.chmod(p, 0o644)
                    except OSError:
                        pass
                os.chmod(out_dir, 0o777)
            except OSError:
                pass
            docker_cmd = [
                "docker",
                "run",
                "--rm",
                "--cpus=2",
                "--memory=1024m",
                "--pids-limit=128",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,exec,size=512m",
            ]
            if network_none:
                docker_cmd.append("--network=none")
            docker_cmd.extend([
                "-v", f"{work}:/workspace:ro",
                "-v", f"{out_dir}:/out:rw",
                "-w", "/workspace",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "-e", "PYTHONPATH=/workspace",
                "-e", "TMPDIR=/tmp",
                "-e", "HOME=/tmp",
                "-e", f"BENCHCRAFT_ENTRYPOINT={task.get('artifact_entrypoint') or ''}",
            ])
            if is_pytest:
                pytest_args = cmd_parts[3:] if cmd_parts[0] in ("python", "python3") else cmd_parts[1:]
                container_cmd = [
                    image,
                    "python",
                    "-m",
                    "pytest",
                    *pytest_args,
                    f"--timeout={per_test_timeout}",
                    "--timeout-method=signal",
                    "--junitxml=/out/junit.xml",
                    "-o",
                    "cache_dir=/tmp/pytest_cache",
                    "-q",
                ]
            else:
                docker_cmd.extend(["-e", "BENCHCRAFT_RESULT_FILE=/out/node_result.json"])
                container_cmd = [image, *cmd_parts]
            run_cmd = docker_cmd + container_cmd
            junit_path = out_dir / "junit.xml"
            node_result_path = out_dir / "node_result.json"
        else:
            run_cmd = exec_parts

        outer_timeout = max(timeout_s, 45) if (use_docker and is_pytest) else timeout_s
        try:
            proc = subprocess.run(
                run_cmd,
                cwd=str(work),
                env=env,
                capture_output=True,
                text=True,
                timeout=outer_timeout,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return {
                "passed_tests": 0,
                "total_tests": 1,
                "auto_pass_rate": 0.0,
                "test_cases": [
                    {
                        "name": "sandbox_timeout",
                        "passed": False,
                        "duration_ms": float(timeout_s * 1000),
                        "message": f"Execution timed out after {timeout_s}s",
                    }
                ],
                "tests_sha256": compute_dir_sha256(task_dir / "tests"),
                "returncode": 124,
            }

        if is_pytest:
            if not junit_path.exists():
                raise RuntimeError(
                    f"pytest did not produce junitxml (rc={proc.returncode}): {proc.stdout}\n{proc.stderr}"
                )
            passed, total, cases = _parse_junit_xml(junit_path)
        elif cmd_parts[0] in ("node", "npx"):
            passed, total, cases = _parse_node_result(node_result_path, proc.stdout)
        else:
            passed = 1 if proc.returncode == 0 else 0
            total = 1
            cases = [
                {
                    "name": " ".join(cmd_parts),
                    "passed": proc.returncode == 0,
                    "duration_ms": 0.0,
                    "message": (proc.stderr or proc.stdout)[:300],
                }
            ]

        if total <= 0:
            raise RuntimeError(f"Test runner executed 0 tests for {task['id']} / {label}")

        rate = round(passed / total, 4)
        return {
            "passed_tests": passed,
            "total_tests": total,
            "auto_pass_rate": rate,
            "test_cases": cases,
            "tests_sha256": compute_dir_sha256(task_dir / "tests"),
            "returncode": proc.returncode,
        }


def lock_submission_yaml(sub_dir: Path, measured: dict[str, Any]) -> None:
    sub_file = sub_dir / "submission.yaml"
    data = load_yaml_safe(sub_file)
    data["scores"]["auto_pass_rate"] = measured["auto_pass_rate"]
    data["verification"] = {
        "ci_verified": True,
        "verified_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tests_sha256": measured["tests_sha256"],
        "passed_tests": measured["passed_tests"],
        "total_tests": measured["total_tests"],
        "test_cases": measured["test_cases"],
    }
    sub_file.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def verify_all(
    root: Path,
    submission_filter: Path | None = None,
    use_docker: bool = False,
    network_none: bool = True,
    skip_sandbox: bool = False,
    lock: bool = False,
    dry_run: bool = False,
    verify_references: bool = False,
    docker_image: str = "benchcraft-sandbox:latest",
    changed_files: list[str] | None = None,
    changed_statuses: list[tuple[str, str]] | None = None,
    pr_author: str | None = None,
    report_path: Path | None = None,
) -> tuple[bool, list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    results: list[dict[str, Any]] = []

    if changed_files or changed_statuses:
        tampered = check_tamper_guard(
            changed_files or [],
            changed_statuses=changed_statuses,
            pr_author=pr_author,
            root=root,
        )
        if tampered:
            errors.append(f"Anti-tamper violation: submission PR modified protected paths: {tampered}")

    try:
        models_reg = validate_models_registry(root / "models" / "registry.yaml")
    except SchemaError as exc:
        return False, [], [str(exc)]

    tasks_dir = root / "tasks"
    tasks_map: dict[str, dict[str, Any]] = {}
    task_dirs: dict[str, Path] = {}
    if not tasks_dir.exists():
        return False, [], [f"Missing tasks directory: {tasks_dir}"]
    for td in sorted(p for p in tasks_dir.iterdir() if p.is_dir()):
        try:
            t = validate_task(td)
            tasks_map[t["id"]] = t
            task_dirs[t["id"]] = td
        except SchemaError as exc:
            errors.append(str(exc))

    sub_dirs: list[Path] = []
    if submission_filter is not None:
        sub_dirs = [submission_filter.resolve()]
    else:
        subs_root = root / "submissions"
        if subs_root.exists():
            for tsd in sorted(p for p in subs_root.iterdir() if p.is_dir()):
                for sd in sorted(p for p in tsd.iterdir() if p.is_dir()):
                    sub_dirs.append(sd)

    for sd in sub_dirs:
        try:
            sub = validate_submission(sd, tasks_map, models_reg)
        except SchemaError as exc:
            errors.append(str(exc))
            continue

        tid = sub["task_id"]
        task = tasks_map[tid]
        recorded_rate = float(sub["scores"]["auto_pass_rate"])
        entry: dict[str, Any] = {
            "task_id": tid,
            "sub_id": sub["sub_id"],
            "model_id": sub["model_id"],
            "mode": sub["execution"]["mode"],
            "recorded_rate": recorded_rate,
            "measured_rate": recorded_rate,
            "passed_tests": None,
            "total_tests": None,
            "status": "schema-ok",
        }

        if dry_run:
            entry["status"] = "dry-run-schema-ok"
        elif not skip_sandbox:
            try:
                measured = run_sandbox_tests(
                    task=task,
                    task_dir=task_dirs[tid],
                    sub_dir=sd,
                    use_docker=use_docker,
                    network_none=network_none,
                    docker_image=docker_image,
                )
                entry["measured_rate"] = measured["auto_pass_rate"]
                entry["passed_tests"] = measured["passed_tests"]
                entry["total_tests"] = measured["total_tests"]
                if lock:
                    lock_submission_yaml(sd, measured)
                    entry["status"] = "locked"
                else:
                    diff = abs(recorded_rate - measured["auto_pass_rate"])
                    if diff > 0.001:
                        entry["status"] = "rate-mismatch"
                        errors.append(
                            f"Pass-rate mismatch in {tid}/{sub['sub_id']}: "
                            f"yaml={recorded_rate:.4f}, measured={measured['auto_pass_rate']:.4f}"
                        )
                    else:
                        ver = sub.get("verification")
                        if ver and ver.get("tests_sha256") != measured["tests_sha256"]:
                            entry["status"] = "tests-hash-mismatch"
                            errors.append(f"tests_sha256 mismatch in {tid}/{sub['sub_id']}")
                        else:
                            entry["status"] = "verified"
            except Exception as exc:
                entry["status"] = "sandbox-error"
                errors.append(f"Sandbox error for {tid}/{sub['sub_id']}: {exc}")

        results.append(entry)

    ref_results: list[dict[str, Any]] = []
    if verify_references and not dry_run and not skip_sandbox:
        for tid in sorted(tasks_map.keys()):
            task = tasks_map[tid]
            ref_dir = task_dirs[tid] / "reference_solution"
            if not ref_dir.exists():
                continue
            try:
                measured = run_sandbox_tests(
                    task=task,
                    task_dir=task_dirs[tid],
                    sub_dir=None,
                    use_docker=use_docker,
                    network_none=network_none,
                    artifact_source_dir=ref_dir,
                    docker_image=docker_image,
                )
                ok_ref = measured["passed_tests"] == measured["total_tests"] and measured["auto_pass_rate"] == 1.0
                ref_results.append({
                    "task_id": tid,
                    "passed_tests": measured["passed_tests"],
                    "total_tests": measured["total_tests"],
                    "rate": measured["auto_pass_rate"],
                    "status": "passed-100%" if ok_ref else "reference-failed",
                })
                if not ok_ref:
                    errors.append(
                        f"Reference solution for {tid} did not pass 100%: "
                        f"{measured['passed_tests']}/{measured['total_tests']}"
                    )
            except Exception as exc:
                ref_results.append({
                    "task_id": tid,
                    "passed_tests": 0,
                    "total_tests": 0,
                    "rate": 0.0,
                    "status": "reference-error",
                })
                errors.append(f"Reference solution error for {tid}: {exc}")

    if report_path is not None:
        badge = "✅ PASSED" if len(errors) == 0 else "❌ FAILED"
        mode_note = "DRY-RUN (Schema + Tamper Guard)" if dry_run else ("Schema Only" if skip_sandbox else ("Docker Isolated Sandbox (--network=none)" if use_docker else "Local Sandbox"))
        lines = [
            f"## BenchCraft PR Verification Report — {badge}",
            "",
            f"- Verification mode: `{mode_note}`",
            f"- Submissions checked: **{len(results)}**",
            f"- Reference solutions checked: **{len(ref_results)}**",
            f"- Errors: **{len(errors)}**",
            "",
            "| Task | Submission | Model | Mode | Passed | Recorded | Measured | Status |",
            "| :--- | :--- | :--- | :--- | :---: | :---: | :---: | :--- |",
        ]
        for r in results:
            pt = f"{r['passed_tests']}/{r['total_tests']}" if r["total_tests"] else "-"
            lines.append(
                f"| `{r['task_id']}` | `{r['sub_id']}` | `{r['model_id']}` | `{r['mode']}` | "
                f"{pt} | {r['recorded_rate']:.2%} | {r['measured_rate']:.2%} | `{r['status']}` |"
            )
        if ref_results:
            lines.extend([
                "",
                "### Reference Solution Integrity (Must Pass 100%)",
                "",
                "| Task | Passed | Rate | Status |",
                "| :--- | :---: | :---: | :--- |",
            ])
            for rr in ref_results:
                lines.append(
                    f"| `{rr['task_id']}` | {rr['passed_tests']}/{rr['total_tests']} | {rr['rate']:.2%} | `{rr['status']}` |"
                )
        if errors:
            lines.extend(["", "### Failures", ""])
            for e in errors:
                lines.append(f"- {e}")
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return len(errors) == 0, results, errors


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="BenchCraft PR & Sandbox Verifier")
    p.add_argument("--root", type=Path, default=ROOT, help="Repository root path")
    p.add_argument("--all", action="store_true", help="Verify all tasks and submissions")
    p.add_argument("--submission", type=Path, default=None, help="Verify a single submission directory")
    p.add_argument("--local-sandbox", action="store_true", help="Run tests in local temporary sandbox")
    p.add_argument("--docker-sandbox", action="store_true", help="Run tests inside isolated Docker container")
    p.add_argument("--docker-image", default="benchcraft-sandbox:latest", help="Docker image for Python/Rust/multi sandboxes")
    p.add_argument("--network", default="none", help="Docker network mode (default: none)")
    p.add_argument("--skip-sandbox", action="store_true", help="Validate schema & integrity only")
    p.add_argument("--dry-run", action="store_true", help="Validate schema & tamper guard without executing tests or mutating files")
    p.add_argument("--verify-references", action="store_true", help="Verify every task reference_solution/ passes 100% of tests")
    p.add_argument("--lock", action="store_true", help="Overwrite auto_pass_rate & verification block from sandbox run")
    p.add_argument("--report", type=Path, default=None, help="Write Markdown PR report to file")
    p.add_argument("--changed-files", nargs="*", default=[], help="List of changed files for anti-tamper guard")
    p.add_argument("--changed-status-file", type=Path, default=None, help="File containing `git diff --name-status` output")
    p.add_argument("--pr-author", default=None, help="GitHub handle of PR author for cross-user protection")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.all and args.submission is None:
        args.all = True
    changed_statuses = None
    if args.changed_status_file is not None and args.changed_status_file.is_file():
        changed_statuses = parse_status_lines(
            args.changed_status_file.read_text(encoding="utf-8").splitlines()
        )
    ok, results, errors = verify_all(
        root=args.root.resolve(),
        submission_filter=args.submission,
        use_docker=args.docker_sandbox,
        network_none=(args.network == "none"),
        skip_sandbox=args.skip_sandbox,
        lock=(args.lock and not args.dry_run),
        dry_run=args.dry_run,
        verify_references=args.verify_references,
        docker_image=args.docker_image,
        changed_files=args.changed_files,
        changed_statuses=changed_statuses,
        pr_author=args.pr_author,
        report_path=args.report,
    )
    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(f"{prefix}Verified {len(results)} submission(s), {len(errors)} error(s).")
    for err in errors:
        print(f"ERROR: {err}", file=sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
