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

import ranking_engine  # noqa: E402
import schema  # noqa: E402
import verify_pr  # noqa: E402


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _make_mini_repo(tmp_path: Path, *, with_submissions: bool = True) -> Path:
    _write_yaml(
        tmp_path / "models" / "registry.yaml",
        {
            "models": [
                {
                    "id": "model-alpha",
                    "name": "Model Alpha",
                    "provider": "AlphaLab",
                    "open_weights": False,
                    "research_preview": False,
                    "released": "2026-10",
                    "est_cost_per_1m_tokens_usd": 5.0,
                    "api_available": True,
                },
                {
                    "id": "model-beta",
                    "name": "Model Beta",
                    "provider": "BetaOpen",
                    "open_weights": True,
                    "research_preview": False,
                    "released": "2026-09",
                    "est_cost_per_1m_tokens_usd": 0.5,
                    "api_available": True,
                },
                {
                    "id": "model-gamma",
                    "name": "Model Gamma",
                    "provider": "GammaAI",
                    "open_weights": True,
                    "research_preview": False,
                    "released": "2026-08",
                    "est_cost_per_1m_tokens_usd": None,
                    "api_available": False,
                },
            ]
        },
    )

    for tid, tier, cat in (
        ("t001-sum-task", "core", "core-algorithm"),
        ("t002-str-task", "verified", "bugfix"),
        ("t003-sat-task", "sandbox", "port"),
    ):
        tdir = tmp_path / "tasks" / tid
        _write_yaml(
            tdir / "task.yaml",
            {
                "id": tid,
                "title": f"Benchmark Task {tid}",
                "author": "author_one",
                "created_at": "2026-11-20",
                "category": cat,
                "language": "python",
                "tier": tier,
                "artifact_entrypoint": "sol.py",
                "auto_test": {
                    "command": "pytest tests/",
                    "timeout_seconds": 15,
                    "weight": 0.7,
                },
                "rubric": {
                    "weight": 0.3,
                    "criteria": [
                        {"id": "clarity", "label": "Clarity", "description": "Clean readable code"},
                        {"id": "safety", "label": "Safety", "description": "Handles invalid inputs"},
                    ],
                },
            },
        )
        (tdir / "prompt.md").write_text(
            "# Task Prompt\nImplement `solve(x)` in `sol.py` returning x * 2 for integers.\n" * 2,
            encoding="utf-8",
        )
        (tdir / "tests").mkdir(parents=True, exist_ok=True)
        (tdir / "tests" / "test_sol.py").write_text(
            "from sol import solve\n"
            "def test_pos(): assert solve(2) == 4\n"
            "def test_neg(): assert solve(-3) == -6\n",
            encoding="utf-8",
        )

    if with_submissions:
        specs = [
            ("t001-sum-task", "2026-11-26-model-alpha-alice", "model-alpha", "alice", "1-shot", 1.0, 5.0, "return x * 2"),
            ("t001-sum-task", "2026-11-26-model-beta-bob", "model-beta", "bob", "1-shot", 0.5, 3.0, "return 4 if x == 2 else 0"),
            ("t001-sum-task", "2026-11-26-model-gamma-carol", "model-gamma", "carol", "agentic", 1.0, 4.5, "return x * 2"),
            ("t002-str-task", "2026-11-26-model-alpha-alice", "model-alpha", "alice", "1-shot", 1.0, 4.5, "return x * 2"),
            ("t002-str-task", "2026-11-26-model-beta-bob", "model-beta", "bob", "1-shot", 0.5, 3.5, "return 4 if x == 2 else 0"),
            # Saturated check on t003: all 3 models get 1.0 + rubric 5.0 => composite 100.0
            ("t003-sat-task", "2026-11-26-model-alpha-alice", "model-alpha", "alice", "1-shot", 1.0, 5.0, "return x * 2"),
            ("t003-sat-task", "2026-11-26-model-beta-bob", "model-beta", "bob", "1-shot", 1.0, 5.0, "return x * 2"),
            ("t003-sat-task", "2026-11-26-model-gamma-carol", "model-gamma", "carol", "1-shot", 1.0, 5.0, "return x * 2"),
        ]
        for tid, sid, mid, tester, mode, rate, rub, body in specs:
            sdir = tmp_path / "submissions" / tid / sid
            _write_yaml(
                sdir / "submission.yaml",
                {
                    "task_id": tid,
                    "model_id": mid,
                    "tester": tester,
                    "submitted_at": "2026-11-26",
                    "execution": {
                        "mode": mode,
                        "turns": 1 if mode == "1-shot" else 4,
                        "est_cost_usd": 0.05,
                        "agent_harness": None if mode == "1-shot" else "claude-code",
                    },
                    "eval_metadata": {
                        "exact_model_id": mid,
                        "model_snapshot": "2026-11-26",
                        "temperature": 0.0,
                        "thinking_budget": "default",
                        "evaluated_at": "2026-11-26",
                        "environment": "Python 3.11 / Linux-x64",
                        "reproduce_command": f"python scripts/run_real_eval.py --model {mid} --task {tid} --temperature 0.0",
                    },
                    "scores": {
                        "auto_pass_rate": rate,
                        "rubric_scores": {"clarity": rub, "safety": rub},
                    },
                    "task_review": {
                        "realism": 5,
                        "clarity": 4,
                        "anti_memorization": 5,
                        "comment": "Strong edge coverage and clear spec for testing.",
                    },
                },
            )
            (sdir / "artifact").mkdir(parents=True, exist_ok=True)
            (sdir / "artifact" / "sol.py").write_text(f"def solve(x: int) -> int:\n    {body}\n", encoding="utf-8")

    return tmp_path


def test_zero_heavy_dependencies_in_scripts_and_requirements() -> None:
    reqs = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    for banned in ("numpy", "pandas", "scipy", "pydantic", "fastapi", "flask", "django"):
        assert banned not in reqs
    for py_file in (ROOT / "scripts").glob("*.py"):
        src = py_file.read_text(encoding="utf-8").lower()
        for banned in ("import numpy", "import pandas", "import scipy", "import pydantic"):
            assert banned not in src


def test_validate_models_registry_success_and_duplicate_id(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    reg = schema.validate_models_registry(repo / "models" / "registry.yaml")
    assert set(reg.keys()) == {"model-alpha", "model-beta", "model-gamma"}

    dup = yaml.safe_load((repo / "models" / "registry.yaml").read_text(encoding="utf-8"))
    dup["models"].append(dict(dup["models"][0]))
    _write_yaml(repo / "models" / "registry.yaml", dup)
    with pytest.raises(schema.SchemaError, match="Duplicate model id"):
        schema.validate_models_registry(repo / "models" / "registry.yaml")


def test_task_weight_sum_must_equal_one(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    tfile = repo / "tasks" / "t001-sum-task" / "task.yaml"
    data = yaml.safe_load(tfile.read_text(encoding="utf-8"))
    data["rubric"]["weight"] = 0.5
    _write_yaml(tfile, data)
    with pytest.raises(schema.SchemaError, match="must equal 1.0"):
        schema.validate_task(repo / "tasks" / "t001-sum-task")


def test_task_command_injection_blocked(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    tfile = repo / "tasks" / "t001-sum-task" / "task.yaml"
    data = yaml.safe_load(tfile.read_text(encoding="utf-8"))
    data["auto_test"]["command"] = "pytest tests/ && rm -rf /"
    _write_yaml(tfile, data)
    with pytest.raises(schema.SchemaError, match="disallowed shell token"):
        schema.validate_task(repo / "tasks" / "t001-sum-task")


def test_task_disallowed_executable_blocked(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    tfile = repo / "tasks" / "t001-sum-task" / "task.yaml"
    data = yaml.safe_load(tfile.read_text(encoding="utf-8"))
    data["auto_test"]["command"] = "bash tests/run.sh"
    _write_yaml(tfile, data)
    with pytest.raises(schema.SchemaError, match="allowlist"):
        schema.validate_task(repo / "tasks" / "t001-sum-task")


def test_task_dir_id_mismatch_rejected(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    tfile = repo / "tasks" / "t001-sum-task" / "task.yaml"
    data = yaml.safe_load(tfile.read_text(encoding="utf-8"))
    data["id"] = "t999-other-id"
    _write_yaml(tfile, data)
    with pytest.raises(schema.SchemaError, match="must equal task.yaml id"):
        schema.validate_task(repo / "tasks" / "t001-sum-task")


def test_submission_one_shot_turns_and_harness_enforced(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    reg = schema.validate_models_registry(repo / "models" / "registry.yaml")
    tmap = {"t001-sum-task": schema.validate_task(repo / "tasks" / "t001-sum-task")}

    sdir = repo / "submissions" / "t001-sum-task" / "2026-11-26-model-alpha-alice"
    sfile = sdir / "submission.yaml"
    data = yaml.safe_load(sfile.read_text(encoding="utf-8"))
    data["execution"]["turns"] = 2
    _write_yaml(sfile, data)
    with pytest.raises(schema.SchemaError, match="requires turns == 1"):
        schema.validate_submission(sdir, tmap, reg)

    data["execution"]["turns"] = 1
    data["execution"]["agent_harness"] = "cursor"
    _write_yaml(sfile, data)
    with pytest.raises(schema.SchemaError, match="requires agent_harness == null"):
        schema.validate_submission(sdir, tmap, reg)


def test_submission_rubric_keys_must_match_task(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    reg = schema.validate_models_registry(repo / "models" / "registry.yaml")
    tmap = {"t001-sum-task": schema.validate_task(repo / "tasks" / "t001-sum-task")}
    sdir = repo / "submissions" / "t001-sum-task" / "2026-11-26-model-alpha-alice"
    sfile = sdir / "submission.yaml"
    data = yaml.safe_load(sfile.read_text(encoding="utf-8"))
    data["scores"]["rubric_scores"] = {"wrong_key": 4.0}
    _write_yaml(sfile, data)
    with pytest.raises(schema.SchemaError, match="must match task rubric criteria"):
        schema.validate_submission(sdir, tmap, reg)


def test_artifact_size_limit_and_banned_extension(tmp_path: Path) -> None:
    art = tmp_path / "artifact"
    art.mkdir()
    (art / "evil.exe").write_bytes(b"MZ")
    with pytest.raises(schema.SchemaError, match="Banned binary"):
        schema.validate_artifact_dir(art)

    (art / "evil.exe").unlink()
    (art / "huge.txt").write_bytes(b"a" * (512 * 1024 + 10))
    with pytest.raises(schema.SchemaError, match="exceeds 512 KB"):
        schema.validate_artifact_dir(art)


def test_path_traversal_rejected() -> None:
    with pytest.raises(schema.SchemaError):
        schema.validate_safe_relpath("../secret.py", "artifact_entrypoint")
    with pytest.raises(schema.SchemaError):
        schema.validate_safe_relpath("/etc/passwd", "artifact_entrypoint")


def test_ranking_engine_elo_monotonicity_track_isolation_and_saturation(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    payload = ranking_engine.generate_leaderboard(root=repo)

    one_shot = payload["models_leaderboard"]["1-shot"]["overall"]
    assert [m["model_id"] for m in one_shot] == ["model-alpha", "model-beta"]
    assert one_shot[0]["elo"] > one_shot[1]["elo"]
    assert one_shot[0]["rank_min"] <= one_shot[0]["rank_max"]
    assert "core-algorithm" in one_shot[0]["category_scores"]
    # model-gamma only submitted on agentic (1 task), not mixed into 1-shot
    assert all(m["model_id"] != "model-gamma" for m in one_shot)

    # Category-isolated slice only includes t001
    core_alg = payload["models_leaderboard"]["1-shot"]["core-algorithm"]
    assert len(core_alg) == 2
    assert core_alg[0]["tasks_covered"] == 1

    # Saturation auto-suggestion for t003
    t_map = {t["id"]: t for t in payload["tasks_leaderboard"]}
    assert t_map["t003-sat-task"]["mean_score"] == 100.0
    assert t_map["t003-sat-task"]["suggested_tier"] == "saturated"
    assert sum(b["count"] for b in t_map["t001-sum-task"]["score_histogram"]) == 3


def test_ranking_engine_determinism(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    p1 = ranking_engine.generate_leaderboard(root=repo)
    p2 = ranking_engine.generate_leaderboard(root=repo)
    p1.pop("generated_at")
    p2.pop("generated_at")
    assert json.dumps(p1, sort_keys=True) == json.dumps(p2, sort_keys=True)


def test_contributors_points_and_badges(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    payload = ranking_engine.generate_leaderboard(root=repo)
    c_map = {c["handle"]: c for c in payload["contributors_leaderboard"]}
    assert "Core Architect" in c_map["author_one"]["badges"]
    assert "Verified Author" in c_map["author_one"]["badges"]
    # alice submitted 3 times across t001/t002/t003 with 15+ char comments -> 3 * 12 = 36 pts
    assert c_map["alice"]["tester_points"] == 36
    assert "Dedicated Tester" in c_map["alice"]["badges"]


def test_artifacts_and_starter_zip_exported(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    payload = ranking_engine.generate_leaderboard(root=repo)
    for tid, items in payload["artifacts_index"].items():
        for item in items:
            pub_dir = repo / "web" / "public" / item["public_base_path"]
            assert (pub_dir / item["entrypoint"]).is_file()
    for t in payload["tasks_leaderboard"]:
        assert (repo / "web" / "public" / t["starter_zip_path"]).is_file()


def test_verify_pr_tamper_guard() -> None:
    forbidden = verify_pr.check_tamper_guard([
        "submissions/t001/sub1/submission.yaml",
        "tasks/t001/tests/test_a.py",
    ])
    assert forbidden == ["tasks/t001/tests/test_a.py"]
    assert verify_pr.check_tamper_guard(["tasks/t002/tests/test_a.py"]) == []


def test_verify_pr_local_sandbox_passes_and_detects_mismatch_and_locks(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    ok, results, errors = verify_pr.verify_all(root=repo, skip_sandbox=False)
    assert ok, errors
    assert len(results) == 8

    # Corrupt model-beta rate to lie (claim 1.0 when real pass rate is 0.5)
    sfile = repo / "submissions" / "t001-sum-task" / "2026-11-26-model-beta-bob" / "submission.yaml"
    data = yaml.safe_load(sfile.read_text(encoding="utf-8"))
    data["scores"]["auto_pass_rate"] = 1.0
    _write_yaml(sfile, data)

    ok2, _, errs2 = verify_pr.verify_all(root=repo, skip_sandbox=False, lock=False)
    assert not ok2
    assert any("Pass-rate mismatch" in e for e in errs2)

    # Now --lock restores real 0.5 and populates verification.test_cases
    ok3, _, errs3 = verify_pr.verify_all(root=repo, skip_sandbox=False, lock=True)
    assert ok3, errs3
    locked = yaml.safe_load(sfile.read_text(encoding="utf-8"))
    assert locked["scores"]["auto_pass_rate"] == 0.5
    assert locked["verification"]["ci_verified"] is True
    assert locked["verification"]["total_tests"] == 2
    assert len(locked["verification"]["test_cases"]) == 2


def test_github_workflows_and_issue_templates_valid_yaml() -> None:
    wf_pr = yaml.safe_load((ROOT / ".github" / "workflows" / "pr-verify.yml").read_text(encoding="utf-8"))
    wf_deploy = yaml.safe_load((ROOT / ".github" / "workflows" / "build-deploy.yml").read_text(encoding="utf-8"))
    assert "--network=none" in json.dumps(wf_pr)
    on_block = wf_deploy.get("on") or wf_deploy.get(True) or {}
    assert "schedule" in on_block
    assert "deploy-pages" in json.dumps(wf_deploy)

    for tpl in ("submit-result.yml", "new-task.yml"):
        parsed = yaml.safe_load((ROOT / ".github" / "ISSUE_TEMPLATE" / tpl).read_text(encoding="utf-8"))
        assert "body" in parsed and len(parsed["body"]) >= 3


def test_invalid_released_date_rejected(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    reg_file = repo / "models" / "registry.yaml"
    data = yaml.safe_load(reg_file.read_text(encoding="utf-8"))
    data["models"][0]["released"] = "2026-13"
    _write_yaml(reg_file, data)
    with pytest.raises(schema.SchemaError, match="YYYY-MM"):
        schema.validate_models_registry(reg_file)


def test_rubric_score_out_of_range_rejected(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    reg = schema.validate_models_registry(repo / "models" / "registry.yaml")
    tmap = {"t001-sum-task": schema.validate_task(repo / "tasks" / "t001-sum-task")}
    sdir = repo / "submissions" / "t001-sum-task" / "2026-11-26-model-alpha-alice"
    sfile = sdir / "submission.yaml"
    data = yaml.safe_load(sfile.read_text(encoding="utf-8"))
    data["scores"]["rubric_scores"]["clarity"] = 5.5
    _write_yaml(sfile, data)
    with pytest.raises(schema.SchemaError, match="0.0..5.0"):
        schema.validate_submission(sdir, tmap, reg)


def test_missing_prompt_rejected(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    (repo / "tasks" / "t001-sum-task" / "prompt.md").unlink()
    with pytest.raises(schema.SchemaError, match="Missing prompt.md"):
        schema.validate_task(repo / "tasks" / "t001-sum-task")


def test_sandbox_to_verified_promotion_suggestion(tmp_path: Path) -> None:
    repo = _make_mini_repo(tmp_path)
    # t003 is sandbox with 3 distinct models & 3 distinct testers & quality >= 4.0,
    # if scores weren't >=95 it would suggest verified; verify with t002 set to sandbox
    tfile = repo / "tasks" / "t002-str-task" / "task.yaml"
    data = yaml.safe_load(tfile.read_text(encoding="utf-8"))
    data["tier"] = "sandbox"
    _write_yaml(tfile, data)
    # Add 3rd model + 3rd tester on t002 with realistic non-saturated score
    sdir = repo / "submissions" / "t002-str-task" / "2026-11-26-model-gamma-carol"
    _write_yaml(
        sdir / "submission.yaml",
        {
            "task_id": "t002-str-task",
            "model_id": "model-gamma",
            "tester": "carol",
            "submitted_at": "2026-11-26",
            "execution": {"mode": "1-shot", "turns": 1, "est_cost_usd": 0.02, "agent_harness": None},
            "eval_metadata": {
                "exact_model_id": "model-gamma-2026-11",
                "model_snapshot": "2026-11",
                "temperature": 0.0,
                "thinking_budget": "default",
                "evaluated_at": "2026-11-26",
                "environment": "Python 3.12 / pytest",
                "reproduce_command": "python scripts/verify_pr.py --all --local-sandbox",
            },
            "scores": {"auto_pass_rate": 0.5, "rubric_scores": {"clarity": 4.0, "safety": 4.0}},
            "task_review": {"realism": 5, "clarity": 5, "anti_memorization": 5, "comment": "Great diagnostic task."},
        },
    )
    (sdir / "artifact").mkdir(parents=True, exist_ok=True)
    (sdir / "artifact" / "sol.py").write_text("def solve(x): return 4 if x == 2 else 0\n", encoding="utf-8")
    payload = ranking_engine.generate_leaderboard(root=repo)
    t_map = {t["id"]: t for t in payload["tasks_leaderboard"]}
    assert t_map["t002-str-task"]["suggested_tier"] == "verified"

