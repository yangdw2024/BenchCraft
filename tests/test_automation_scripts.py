from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import issue_to_pr  # noqa: E402
import ranking_engine  # noqa: E402
import reset_demo_data  # noqa: E402
import schema  # noqa: E402
import verify_pr  # noqa: E402
import weekly_maintenance  # noqa: E402

from test_engine_and_schema import _make_mini_repo, _write_yaml  # noqa: E402


def test_sparse_matrix_and_bridge_model_elo(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path, with_submissions=False)
    # Add a 4th model and a 3rd core task; model-beta bridges task1 & task2
    reg_file = repo / "models" / "registry.yaml"
    reg = yaml.safe_load(reg_file.read_text(encoding="utf-8"))
    reg["models"].append({
        "id": "model-delta",
        "name": "Model Delta",
        "provider": "DeltaAI",
        "open_weights": True,
        "research_preview": False,
        "released": "2026-11",
        "est_cost_per_1m_tokens_usd": 0.1,
        "api_available": True,
    })
    _write_yaml(reg_file, reg)

    # Set t003 to verified so we have 3 eligible tasks with sparse overlap
    t3 = yaml.safe_load((repo / "tasks" / "t003-sat-task" / "task.yaml").read_text(encoding="utf-8"))
    t3["tier"] = "verified"
    _write_yaml(repo / "tasks" / "t003-sat-task" / "task.yaml", t3)

    # t001: alpha(1.0) > beta(0.5); t002: beta(1.0) > gamma(0.5); t003: only delta (ignored!)
    specs = [
        ("t001-sum-task", "2026-11-26-model-alpha-alice", "model-alpha", "alice", 1.0, 5.0),
        ("t001-sum-task", "2026-11-26-model-beta-bob", "model-beta", "bob", 0.5, 3.0),
        ("t002-str-task", "2026-11-26-model-beta-bob", "model-beta", "bob", 1.0, 4.5),
        ("t002-str-task", "2026-11-26-model-gamma-carol", "model-gamma", "carol", 0.5, 3.0),
        ("t003-sat-task", "2026-11-26-model-delta-alice", "model-delta", "alice", 1.0, 5.0),
    ]
    for tid, sid, mid, tester, rate, rub in specs:
        sdir = repo / "submissions" / tid / sid
        _write_yaml(
            sdir / "submission.yaml",
            {
                "task_id": tid,
                "model_id": mid,
                "tester": tester,
                "submitted_at": "2026-11-26",
                "execution": {"mode": "1-shot", "turns": 1, "est_cost_usd": 0.05, "agent_harness": None},
                "eval_metadata": {
                    "exact_model_id": mid,
                    "model_snapshot": "2026-11-26",
                    "temperature": 0.0,
                    "thinking_budget": "default",
                    "evaluated_at": "2026-11-26",
                    "environment": "Python 3.11 / Linux-x64",
                    "reproduce_command": f"python scripts/run_real_eval.py --model {mid} --task {tid}",
                },
                "scores": {"auto_pass_rate": rate, "rubric_scores": {"clarity": rub, "safety": rub}},
                "task_review": {"realism": 5, "clarity": 5, "anti_memorization": 5, "comment": "Good sparse benchmark."},
            },
        )
        (sdir / "artifact").mkdir(parents=True, exist_ok=True)
        (sdir / "artifact" / "sol.py").write_text("def solve(x): return x * 2\n", encoding="utf-8")

    payload = ranking_engine.generate_leaderboard(root=repo, dry_run=True)
    board = {r["model_id"]: r for r in payload["models_leaderboard"]["1-shot"]["overall"]}
    assert set(board.keys()) == {"model-alpha", "model-beta", "model-gamma"}
    assert board["model-alpha"]["elo"] > board["model-beta"]["elo"] > board["model-gamma"]["elo"]
    assert board["model-beta"]["tasks_covered"] == 2
    assert board["model-alpha"]["tasks_covered"] == 1
    assert "model-delta" not in board  # single-model task cannot produce pairwise comparisons


def test_score_stuffing_median_and_broken_task_penalty(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path, with_submissions=False)
    # Stuff 10 submissions for model-beta on t001 with 1 high outlier and 9 low (0.5)
    for idx in range(10):
        rate = 1.0 if idx == 0 else 0.5
        rub = 5.0 if idx == 0 else 2.5
        sid = f"2026-11-26-model-beta-tester{idx}"
        sdir = repo / "submissions" / "t001-sum-task" / sid
        _write_yaml(
            sdir / "submission.yaml",
            {
                "task_id": "t001-sum-task",
                "model_id": "model-beta",
                "tester": f"tester{idx}",
                "submitted_at": "2026-11-26",
                "execution": {"mode": "1-shot", "turns": 1, "est_cost_usd": 0.01, "agent_harness": None},
                "eval_metadata": {
                    "exact_model_id": "model-beta",
                    "model_snapshot": "2026-11-26",
                    "temperature": 0.0,
                    "thinking_budget": "default",
                    "evaluated_at": "2026-11-26",
                    "environment": "Python 3.11 / Linux-x64",
                    "reproduce_command": "python scripts/run_real_eval.py --model model-beta --task t001-sum-task",
                },
                "scores": {"auto_pass_rate": rate, "rubric_scores": {"clarity": rub, "safety": rub}},
                "task_review": {"realism": 4, "clarity": 4, "anti_memorization": 4, "comment": "Repeated run test."},
            },
        )
        (sdir / "artifact").mkdir(parents=True, exist_ok=True)
        (sdir / "artifact" / "sol.py").write_text("def solve(x): return 0\n", encoding="utf-8")

    # model-alpha submits once with 1.0 / 5.0 -> must still beat stuffed model-beta
    sdir_a = repo / "submissions" / "t001-sum-task" / "2026-11-26-model-alpha-alice"
    _write_yaml(
        sdir_a / "submission.yaml",
        {
            "task_id": "t001-sum-task",
            "model_id": "model-alpha",
            "tester": "alice",
            "submitted_at": "2026-11-26",
            "execution": {"mode": "1-shot", "turns": 1, "est_cost_usd": 0.2, "agent_harness": None},
            "eval_metadata": {
                "exact_model_id": "model-alpha",
                "model_snapshot": "2026-11-26",
                "temperature": 0.0,
                "thinking_budget": "default",
                "evaluated_at": "2026-11-26",
                "environment": "Python 3.11 / Linux-x64",
                "reproduce_command": "python scripts/run_real_eval.py --model model-alpha --task t001-sum-task",
            },
            "scores": {"auto_pass_rate": 1.0, "rubric_scores": {"clarity": 5.0, "safety": 5.0}},
            "task_review": {"realism": 5, "clarity": 5, "anti_memorization": 5, "comment": "Clean single pass."},
        },
    )
    (sdir_a / "artifact").mkdir(parents=True, exist_ok=True)
    (sdir_a / "artifact" / "sol.py").write_text("def solve(x): return x * 2\n", encoding="utf-8")

    # Broken task t002: all 3 models score 0.0 / 0.0 -> mean < 5.0 -> discrimination == 0.0
    for mid in ("model-alpha", "model-beta", "model-gamma"):
        sdir_b = repo / "submissions" / "t002-str-task" / f"2026-11-26-{mid}-alice"
        _write_yaml(
            sdir_b / "submission.yaml",
            {
                "task_id": "t002-str-task",
                "model_id": mid,
                "tester": "alice",
                "submitted_at": "2026-11-26",
                "execution": {"mode": "1-shot", "turns": 1, "est_cost_usd": 0.05, "agent_harness": None},
                "eval_metadata": {
                    "exact_model_id": mid,
                    "model_snapshot": "2026-11-26",
                    "temperature": 0.0,
                    "thinking_budget": "default",
                    "evaluated_at": "2026-11-26",
                    "environment": "Python 3.11 / Linux-x64",
                    "reproduce_command": f"python scripts/run_real_eval.py --model {mid} --task t002-str-task",
                },
                "scores": {"auto_pass_rate": 0.0, "rubric_scores": {"clarity": 0.0, "safety": 0.0}},
                "task_review": {"realism": 2, "clarity": 1, "anti_memorization": 3, "comment": "Broken spec."},
            },
        )
        (sdir_b / "artifact").mkdir(parents=True, exist_ok=True)
        (sdir_b / "artifact" / "sol.py").write_text("def solve(x): return 0\n", encoding="utf-8")

    payload = ranking_engine.generate_leaderboard(root=repo, dry_run=True)
    one_shot = payload["models_leaderboard"]["1-shot"]["overall"]
    assert one_shot[0]["model_id"] == "model-alpha"
    assert one_shot[0]["elo"] > one_shot[1]["elo"]
    assert one_shot[1]["is_pareto_frontier"] is True
    assert one_shot[0]["is_pareto_frontier"] is True

    t_map = {t["id"]: t for t in payload["tasks_leaderboard"]}
    assert t_map["t002-str-task"]["discrimination_score"] == 0.0


def test_maintenance_suggestions_and_weekly_script_dry_run(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    payload = ranking_engine.generate_leaderboard(root=repo, dry_run=True)
    sug_map = {s["task_id"]: s for s in payload["maintenance_suggestions"]}
    assert "t003-sat-task" in sug_map
    assert sug_map["t003-sat-task"]["suggested_tier"] == "saturated"
    assert len(payload["recent_activity_30d"]) >= 8

    report, suggestions = weekly_maintenance.build_maintenance_report(payload)
    assert "t003-sat-task" in report
    assert len(suggestions) >= 1
    assert weekly_maintenance.main(["--root", str(repo), "--dry-run"]) == 0


def test_cross_user_tamper_guard_and_status_file(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    # Modifying alice's submission as bob -> REJECTED
    bad_statuses = [("M", "submissions/t001-sum-task/2026-11-26-model-alpha-alice/submission.yaml")]
    forbidden = verify_pr.check_tamper_guard([], changed_statuses=bad_statuses, pr_author="bob", root=repo)
    assert any("other-user-submission" in f for f in forbidden)

    # Deleting a submission -> REJECTED
    del_statuses = [("D", "submissions/t001-sum-task/2026-11-26-model-alpha-alice/submission.yaml")]
    assert verify_pr.check_tamper_guard([], changed_statuses=del_statuses, pr_author="alice", root=repo)

    # Pure addition of a new submission -> ALLOWED
    add_statuses = [("A", "submissions/t001-sum-task/2026-11-26-model-beta-dave/submission.yaml")]
    assert verify_pr.check_tamper_guard([], changed_statuses=add_statuses, pr_author="dave", root=repo) == []


def test_community_reviews_directory_validation_and_aggregation(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    rev_file = repo / "tasks" / "t001-sum-task" / "reviews" / "2026-11-26-reviewer_one.yaml"
    _write_yaml(
        rev_file,
        {
            "task_id": "t001-sum-task",
            "reviewer": "reviewer_one",
            "reviewed_at": "2026-11-26",
            "realism": 5,
            "clarity": 5,
            "anti_memorization": 5,
            "comment": "Community review verifies high quality.",
        },
    )
    payload = ranking_engine.generate_leaderboard(root=repo, dry_run=True)
    t1 = next(t for t in payload["tasks_leaderboard"] if t["id"] == "t001-sum-task")
    assert any(r["tester"] == "reviewer_one" for r in t1["reviews"])
    assert any(e["type"] == "review" and e["actor"] == "reviewer_one" for e in payload["recent_activity_30d"])


def test_issue_to_pr_dry_run_all_three_templates(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    # 1. Submission
    s1 = issue_to_pr.SAMPLE_ISSUES["submission"]
    # Point to model-alpha and existing t001-sum-task inside mini repo
    body_sub = s1["body"].replace("t001-mini-markdown-zero-dep", "t001-sum-task").replace("deepseek-v3-2", "model-alpha").replace("code_clarity", "clarity").replace("edge_resilience", "safety")
    res1 = issue_to_pr.run_issue_to_pr(
        root=repo, title=s1["title"], body=body_sub, author="new_tester", labels=s1["labels"], dry_run=True
    )
    assert res1["kind"] == "submission"
    assert len(res1["files"]) == 2
    assert not (repo / res1["files"][0]).exists()  # dry-run did not write

    # 2. New task
    s2 = issue_to_pr.SAMPLE_ISSUES["new-task"]
    res2 = issue_to_pr.run_issue_to_pr(
        root=repo, title=s2["title"], body=s2["body"], author="task_maker", labels=s2["labels"], dry_run=True
    )
    assert res2["kind"] == "new-task"
    assert any(f.endswith("task.yaml") for f in res2["files"])

    # 3. Task review
    s3 = issue_to_pr.SAMPLE_ISSUES["task-review"]
    res3 = issue_to_pr.run_issue_to_pr(
        root=repo, title=s3["title"], body=s3["body"].replace("t001-mini-markdown-zero-dep", "t001-sum-task"), author="rev_user", labels=s3["labels"], dry_run=True
    )
    assert res3["kind"] == "task-review"
    assert any("/reviews/" in f for f in res3["files"])

    # Invalid task_id path traversal rejected
    with pytest.raises(schema.SchemaError):
        issue_to_pr.run_issue_to_pr(
            root=repo,
            title="[Task Review]",
            body=s3["body"].replace("t001-mini-markdown-zero-dep", "../etc"),
            author="rev_user",
            labels=s3["labels"],
            dry_run=True,
        )


def test_all_four_workflows_security_and_syntax_audit() -> None:
    expected_workflows = {
        "pr-verify.yml",
        "issue-to-pr.yml",
        "weekly-maintenance.yml",
        "build-deploy.yml",
    }
    wf_dir = ROOT / ".github" / "workflows"
    found = {p.name for p in wf_dir.glob("*.yml")}
    assert expected_workflows.issubset(found)

    unsafe_interpolations = (
        "github.event.issue.body",
        "github.event.issue.title",
        "github.event.pull_request.title",
        "github.event.pull_request.body",
    )

    for name in expected_workflows:
        raw = (wf_dir / name).read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
        assert isinstance(data, dict)
        assert "permissions" in data, f"{name} missing top-level least-privilege permissions"
        on_cfg = data.get("on") or data.get(True) or {}
        assert "pull_request_target" not in on_cfg, f"{name} must never use pull_request_target"

        for job in data.get("jobs", {}).values():
            for step in job.get("steps", []):
                run_cmd = step.get("run", "")
                if run_cmd:
                    for bad in unsafe_interpolations:
                        assert bad not in run_cmd, f"Unsafe expression {bad} inside run: in {name}"

    pr_raw = (wf_dir / "pr-verify.yml").read_text(encoding="utf-8")
    assert "--network=none" in pr_raw
    assert "docker/setup-buildx-action" in pr_raw
    assert "cache-from: type=gha" in pr_raw
    assert "GITHUB_STEP_SUMMARY" in pr_raw
    pr_wf = yaml.safe_load(pr_raw)
    comment_steps = [
        st for st in pr_wf["jobs"]["verify"]["steps"]
        if "createComment" in str(st.get("with", {}).get("script", ""))
    ]
    assert len(comment_steps) == 1 and comment_steps[0].get("continue-on-error") is True

    dockerfile_raw = (ROOT / "scripts" / "Dockerfile.sandbox").read_text(encoding="utf-8")
    for required_tool in ("node:20", "rustc", "pytest"):
        assert required_tool in dockerfile_raw

    deploy_raw = (wf_dir / "build-deploy.yml").read_text(encoding="utf-8")
    assert "github.event.repository.name" not in deploy_raw
    assert "VITE_REPO_SLUG" in deploy_raw
    deploy_wf = yaml.safe_load(deploy_raw)
    deploy_on = deploy_wf.get("on") or deploy_wf.get(True) or {}
    assert any(s.get("cron") == "0 0 * * *" for s in deploy_on["schedule"])

    # Also validate all 3 issue templates
    tpl_dir = ROOT / ".github" / "ISSUE_TEMPLATE"
    for tpl in ("submit-result.yml", "new-task.yml", "review-task.yml"):
        parsed = yaml.safe_load((tpl_dir / tpl).read_text(encoding="utf-8"))
        assert isinstance(parsed, dict) and parsed.get("body")


def test_verify_references_positive_and_negative(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path, with_submissions=True)
    ref_dir = repo / "tasks" / "t001-sum-task" / "reference_solution"
    ref_dir.mkdir(parents=True, exist_ok=True)
    (ref_dir / "sol.py").write_text("def solve(x):\n    return x * 2\n", encoding="utf-8")

    ok, _results, errors = verify_pr.verify_all(
        root=repo,
        use_docker=False,
        network_none=True,
        verify_references=True,
    )
    assert ok is True, f"Expected passing reference_solution, got errors={errors}"

    # Break the reference solution and confirm --verify-references catches it
    (ref_dir / "sol.py").write_text("def solve(x):\n    return x + 1\n", encoding="utf-8")
    ok_bad, _results_bad, errors_bad = verify_pr.verify_all(
        root=repo,
        use_docker=False,
        network_none=True,
        verify_references=True,
    )
    assert ok_bad is False
    assert any("Reference solution for t001-sum-task did not pass 100%" in err for err in errors_bad)


def test_reset_demo_data_dry_run_and_apply(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path, with_submissions=True)
    reg_file = repo / "models" / "registry.yaml"
    reg = yaml.safe_load(reg_file.read_text(encoding="utf-8"))
    reg["is_demo_dataset"] = True
    _write_yaml(reg_file, reg)

    ranking_engine.generate_leaderboard(root=repo, dry_run=False)
    assert schema.read_is_demo_dataset(reg_file) is True
    assert (repo / "web" / "public" / "artifacts" / "t001-sum-task").exists()

    # Dry run must preserve all submissions and flag
    assert reset_demo_data.main(["--root", str(repo), "--dry-run"]) == 0
    assert schema.read_is_demo_dataset(reg_file) is True
    assert (repo / "submissions" / "t001-sum-task").exists()

    # Apply clears submissions + artifacts, flips flag to false, and rebuilds clean JSON
    assert reset_demo_data.main(["--root", str(repo), "--apply"]) == 0
    assert schema.read_is_demo_dataset(reg_file) is False
    assert (repo / "submissions" / ".gitkeep").is_file()
    assert not (repo / "submissions" / "t001-sum-task").exists()
    assert not (repo / "web" / "public" / "artifacts" / "t001-sum-task").exists()
    rebuilt = json.loads((repo / "web" / "src" / "data" / "leaderboard.json").read_text(encoding="utf-8"))
    assert rebuilt["is_demo_dataset"] is False
    assert rebuilt["summary"]["total_submissions"] == 0


def test_eval_metadata_required_and_blocks_secrets(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path, with_submissions=True)
    models = schema.validate_models_registry(repo / "models" / "registry.yaml")
    t1 = schema.validate_task(repo / "tasks" / "t001-sum-task")
    sub_dir = repo / "submissions" / "t001-sum-task" / "2026-11-26-model-alpha-alice"
    sub_file = sub_dir / "submission.yaml"
    data = yaml.safe_load(sub_file.read_text(encoding="utf-8"))

    # Leaked API key in reproduce_command must be rejected
    bad_key = dict(data)
    bad_key["eval_metadata"] = dict(data["eval_metadata"], reproduce_command="curl -H 'Authorization: Bearer sk-1234567890abcdef'")
    _write_yaml(sub_file, bad_key)
    with pytest.raises(schema.SchemaError, match="forbidden secret"):
        schema.validate_submission(sub_dir, {"t001-sum-task": t1}, models)

    # Leaked local loopback address must be rejected
    bad_ip = dict(data)
    bad_ip["eval_metadata"] = dict(data["eval_metadata"], reproduce_command="python run.py --base http://127.0.0.1:9999/v1")
    _write_yaml(sub_file, bad_ip)
    with pytest.raises(schema.SchemaError, match="forbidden secret"):
        schema.validate_submission(sub_dir, {"t001-sum-task": t1}, models)

    # Missing eval_metadata must be rejected
    no_meta = {k: v for k, v in data.items() if k != "eval_metadata"}
    _write_yaml(sub_file, no_meta)
    with pytest.raises(schema.SchemaError, match="eval_metadata"):
        schema.validate_submission(sub_dir, {"t001-sum-task": t1}, models)



