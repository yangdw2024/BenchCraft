#!/usr/bin/env python3
"""
BenchCraft Schema & Integrity Validator
Zero heavy dependencies: Python 3.11+ stdlib + PyYAML only.
"""
from __future__ import annotations

import hashlib
import math
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
RELEASED_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
TASK_ID_RE = re.compile(r"^t\d{3}-[a-z0-9]+(?:-[a-z0-9]+)*$")
GITHUB_HANDLE_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9_-]{0,37}[a-zA-Z0-9])?$")
CRITERIA_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
SUB_ID_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-z0-9-]+-[a-zA-Z0-9_-]+(?:-[0-9]+)?$")
REVIEW_FILENAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-[a-zA-Z0-9_-]+\.yaml$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SENSITIVE_METADATA_RE = re.compile(
    r"(sk-[A-Za-z0-9]{10,}|ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]+|Bearer\s+\S+|127\.0\.0\.1|localhost:\d+|[A-Za-z]:\\)",
    re.IGNORECASE,
)

CATEGORIES = frozenset({"core-algorithm", "frontend-ui", "bugfix", "port", "fullstack"})
LANGUAGES = frozenset({"python", "typescript", "rust", "html-single", "multi"})
TIERS = frozenset({"sandbox", "verified", "core", "saturated"})
ARTIFACT_TYPES = frozenset({"code", "html-single"})
RUNTIMES = frozenset({"python3.11", "node20", "rust-stable", "multi"})
EXECUTION_MODES = frozenset({"1-shot", "multi-turn", "agentic"})

COMMAND_ALLOWLIST = frozenset({"pytest", "python", "python3", "node", "npx", "cargo"})
SHELL_INJECTION_TOKENS = (";", "&&", "||", "|", "`", "$(", ">", "<")

MAX_ARTIFACT_FILE_BYTES = 512 * 1024
MAX_ARTIFACT_TOTAL_BYTES = 2 * 1024 * 1024
BANNED_ARTIFACT_EXTS = frozenset({".exe", ".dll", ".so", ".dylib", ".bin", ".pyc"})

DEFAULT_PALETTE = (
    "#F59E0B",
    "#3B82F6",
    "#10B981",
    "#6366F1",
    "#8B5CF6",
    "#14B8A6",
    "#0EA5E9",
    "#F43F5E",
)


class SchemaError(ValueError):
    """Raised when a BenchCraft data file violates SPEC.md rules."""


def load_yaml_safe(path: Path) -> Any:
    if not path.exists() or not path.is_file():
        raise SchemaError(f"Missing required YAML file: {path}")
    try:
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise SchemaError(f"Invalid YAML in {path}: {exc}") from exc


def _is_bool(val: Any) -> bool:
    return isinstance(val, bool)


def _is_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _validate_iso_date(val: Any, field: str) -> str:
    if not isinstance(val, str):
        raise SchemaError(f"{field} must be a YYYY-MM-DD string")
    try:
        date.fromisoformat(val)
    except ValueError as exc:
        raise SchemaError(f"{field} must be a valid YYYY-MM-DD date, got {val!r}") from exc
    return val


def validate_safe_relpath(relpath: Any, field: str) -> str:
    if not isinstance(relpath, str) or not relpath.strip():
        raise SchemaError(f"{field} must be a non-empty relative path")
    if relpath.startswith("/") or relpath.startswith("\\") or "\\" in relpath:
        raise SchemaError(f"{field} must be a POSIX-style relative path without leading slash: {relpath!r}")
    if ":" in relpath:
        raise SchemaError(f"{field} must not contain drive letters or schemes: {relpath!r}")
    parts = relpath.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise SchemaError(f"{field} contains unsafe path segment: {relpath!r}")
    return relpath


def validate_command(cmd: Any, field: str = "auto_test.command") -> list[str]:
    if not isinstance(cmd, str) or not cmd.strip():
        raise SchemaError(f"{field} must be a non-empty string")
    for token in SHELL_INJECTION_TOKENS:
        if token in cmd:
            raise SchemaError(f"{field} contains disallowed shell token {token!r}: {cmd!r}")
    if "\n" in cmd or "\r" in cmd:
        raise SchemaError(f"{field} must be single-line")
    parts = cmd.strip().split()
    if parts[0] not in COMMAND_ALLOWLIST:
        raise SchemaError(f"{field} executable {parts[0]!r} is not in allowlist {sorted(COMMAND_ALLOWLIST)}")
    return parts


def default_brand_color(model_id: str) -> str:
    digest = hashlib.sha256(model_id.encode("utf-8")).digest()
    return DEFAULT_PALETTE[digest[0] % len(DEFAULT_PALETTE)]


def default_monogram(name: str) -> str:
    words = [w for w in re.split(r"[\s_-]+", name.strip()) if w]
    if not words:
        return "M"
    if len(words) == 1:
        return words[0][:2].upper()
    return (words[0][0] + words[1][0]).upper()[:3]


def read_is_demo_dataset(path: Path) -> bool:
    if not path.exists():
        return False
    raw = load_yaml_safe(path)
    if not isinstance(raw, dict):
        return False
    val = raw.get("is_demo_dataset", False)
    return bool(val) if isinstance(val, bool) else False


def validate_models_registry(path: Path) -> dict[str, dict[str, Any]]:
    raw = load_yaml_safe(path)
    if not isinstance(raw, dict):
        raise SchemaError(f"{path} must be a YAML mapping")
    allowed_top = {"models", "is_demo_dataset"}
    extra = set(raw.keys()) - allowed_top
    if extra or "models" not in raw:
        raise SchemaError(f"{path} has invalid top-level keys {sorted(raw.keys())}; expected 'models' (optional 'is_demo_dataset')")
    if "is_demo_dataset" in raw and not _is_bool(raw["is_demo_dataset"]):
        raise SchemaError(f"{path} 'is_demo_dataset' must be a boolean")
    models_list = raw["models"]
    if not isinstance(models_list, list) or not models_list:
        raise SchemaError(f"{path} 'models' must be a non-empty list")

    registry: dict[str, dict[str, Any]] = {}
    for idx, entry in enumerate(models_list):
        ctx = f"{path}#models[{idx}]"
        if not isinstance(entry, dict):
            raise SchemaError(f"{ctx} must be a mapping")
        required = {
            "id",
            "name",
            "provider",
            "open_weights",
            "research_preview",
            "released",
            "est_cost_per_1m_tokens_usd",
            "api_available",
        }
        missing = required - set(entry.keys())
        if missing:
            raise SchemaError(f"{ctx} missing required fields: {sorted(missing)}")

        mid = entry["id"]
        if not isinstance(mid, str) or not MODEL_ID_RE.match(mid):
            raise SchemaError(f"{ctx}.id invalid: {mid!r}")
        if mid in registry:
            raise SchemaError(f"Duplicate model id in {path}: {mid!r}")

        for sfield, max_len in (("name", 80), ("provider", 60)):
            val = entry[sfield]
            if not isinstance(val, str) or not (1 <= len(val.strip()) <= max_len):
                raise SchemaError(f"{ctx}.{sfield} must be 1..{max_len} chars")

        for bfield in ("open_weights", "research_preview", "api_available"):
            if not _is_bool(entry[bfield]):
                raise SchemaError(f"{ctx}.{bfield} must be a boolean")

        released = entry["released"]
        if not isinstance(released, str) or not RELEASED_RE.match(released):
            raise SchemaError(f"{ctx}.released must match YYYY-MM, got {released!r}")

        cost = entry["est_cost_per_1m_tokens_usd"]
        if cost is not None and (not _is_number(cost) or float(cost) < 0.0):
            raise SchemaError(f"{ctx}.est_cost_per_1m_tokens_usd must be null or >= 0")

        color = entry.get("brand_color")
        if color is not None:
            if not isinstance(color, str) or not HEX_COLOR_RE.match(color):
                raise SchemaError(f"{ctx}.brand_color must be #RRGGBB hex, got {color!r}")
        else:
            color = default_brand_color(mid)

        mono = entry.get("monogram")
        if mono is not None:
            if not isinstance(mono, str) or not (1 <= len(mono.strip()) <= 3):
                raise SchemaError(f"{ctx}.monogram must be 1..3 chars")
        else:
            mono = default_monogram(entry["name"])

        normalized = dict(entry)
        normalized["brand_color"] = color
        normalized["monogram"] = mono
        registry[mid] = normalized

    return registry


def _check_safe_tree(directory: Path, label: str) -> list[Path]:
    if not directory.exists() or not directory.is_dir():
        raise SchemaError(f"Missing directory {label}: {directory}")
    files: list[Path] = []
    root_resolved = directory.resolve()
    for p in sorted(directory.rglob("*")):
        if p.is_symlink():
            raise SchemaError(f"Symlink forbidden in {label}: {p}")
        try:
            p.resolve().relative_to(root_resolved)
        except ValueError as exc:
            raise SchemaError(f"Path traversal detected in {label}: {p}") from exc
        if p.is_file():
            files.append(p)
    return files


def validate_artifact_dir(artifact_dir: Path) -> list[Path]:
    files = _check_safe_tree(artifact_dir, "artifact/")
    # Ignore __pycache__ / .DS_Store if accidentally present, though should not exist
    valid_files = [f for f in files if "__pycache__" not in f.parts and f.name != ".DS_Store"]
    if not valid_files:
        raise SchemaError(f"artifact/ directory must contain at least 1 file: {artifact_dir}")
    total_bytes = 0
    for f in valid_files:
        if f.suffix.lower() in BANNED_ARTIFACT_EXTS:
            raise SchemaError(f"Banned binary/compiled artifact extension {f.suffix!r}: {f}")
        size = f.stat().st_size
        if size > MAX_ARTIFACT_FILE_BYTES:
            raise SchemaError(f"Artifact file exceeds 512 KB limit ({size} bytes): {f}")
        total_bytes += size
    if total_bytes > MAX_ARTIFACT_TOTAL_BYTES:
        raise SchemaError(f"Artifact directory exceeds 2 MB total limit ({total_bytes} bytes): {artifact_dir}")
    return valid_files


def compute_dir_sha256(directory: Path) -> str:
    h = hashlib.sha256()
    root_resolved = directory.resolve()
    for p in sorted(directory.rglob("*")):
        if "__pycache__" in p.parts:
            continue
        if p.is_file() and not p.is_symlink():
            rel = p.resolve().relative_to(root_resolved).as_posix()
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            h.update(p.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


def validate_task(task_dir: Path) -> dict[str, Any]:
    task_file = task_dir / "task.yaml"
    data = load_yaml_safe(task_file)
    if not isinstance(data, dict):
        raise SchemaError(f"{task_file} must be a YAML mapping")

    required = {
        "id",
        "title",
        "author",
        "created_at",
        "category",
        "language",
        "tier",
        "auto_test",
        "rubric",
    }
    missing = required - set(data.keys())
    if missing:
        raise SchemaError(f"{task_file} missing required fields: {sorted(missing)}")

    tid = data["id"]
    if not isinstance(tid, str) or not TASK_ID_RE.match(tid):
        raise SchemaError(f"{task_file}.id invalid: {tid!r}")
    if tid != task_dir.name:
        raise SchemaError(f"Task directory name {task_dir.name!r} must equal task.yaml id {tid!r}")

    title = data["title"]
    if not isinstance(title, str) or not (5 <= len(title.strip()) <= 120):
        raise SchemaError(f"{task_file}.title must be 5..120 chars")

    author = data["author"]
    if not isinstance(author, str) or not GITHUB_HANDLE_RE.match(author):
        raise SchemaError(f"{task_file}.author invalid GitHub handle: {author!r}")

    _validate_iso_date(data["created_at"], f"{task_file}.created_at")

    if data["category"] not in CATEGORIES:
        raise SchemaError(f"{task_file}.category invalid: {data['category']!r}")
    if data["language"] not in LANGUAGES:
        raise SchemaError(f"{task_file}.language invalid: {data['language']!r}")
    if data["tier"] not in TIERS:
        raise SchemaError(f"{task_file}.tier invalid: {data['tier']!r}")

    art_type = data.get("artifact_type")
    if art_type is None:
        art_type = "html-single" if data["language"] == "html-single" else "code"
    elif art_type not in ARTIFACT_TYPES:
        raise SchemaError(f"{task_file}.artifact_type invalid: {art_type!r}")

    art_entry = data.get("artifact_entrypoint")
    if art_entry is not None:
        validate_safe_relpath(art_entry, f"{task_file}.artifact_entrypoint")

    auto_test = data["auto_test"]
    if not isinstance(auto_test, dict):
        raise SchemaError(f"{task_file}.auto_test must be a mapping")
    for k in ("command", "timeout_seconds", "weight"):
        if k not in auto_test:
            raise SchemaError(f"{task_file}.auto_test missing {k!r}")
    validate_command(auto_test["command"], f"{task_file}.auto_test.command")
    if not _is_int(auto_test["timeout_seconds"]) or not (5 <= auto_test["timeout_seconds"] <= 300):
        raise SchemaError(f"{task_file}.auto_test.timeout_seconds must be int in 5..300")
    if not _is_number(auto_test["weight"]) or not (0.0 <= float(auto_test["weight"]) <= 1.0):
        raise SchemaError(f"{task_file}.auto_test.weight must be in 0.0..1.0")
    runtime = auto_test.get("runtime")
    if runtime is not None and runtime not in RUNTIMES:
        raise SchemaError(f"{task_file}.auto_test.runtime invalid: {runtime!r}")

    rubric = data["rubric"]
    if not isinstance(rubric, dict):
        raise SchemaError(f"{task_file}.rubric must be a mapping")
    for k in ("weight", "criteria"):
        if k not in rubric:
            raise SchemaError(f"{task_file}.rubric missing {k!r}")
    if not _is_number(rubric["weight"]) or not (0.0 <= float(rubric["weight"]) <= 1.0):
        raise SchemaError(f"{task_file}.rubric.weight must be in 0.0..1.0")
    if abs(float(auto_test["weight"]) + float(rubric["weight"]) - 1.0) > 1e-6:
        raise SchemaError(
            f"{task_file}: auto_test.weight + rubric.weight must equal 1.0 "
            f"(got {auto_test['weight']} + {rubric['weight']})"
        )

    criteria = rubric["criteria"]
    if not isinstance(criteria, list) or not (1 <= len(criteria) <= 8):
        raise SchemaError(f"{task_file}.rubric.criteria must have 1..8 items")
    seen_cids: set[str] = set()
    for idx, crit in enumerate(criteria):
        if not isinstance(crit, dict):
            raise SchemaError(f"{task_file}.rubric.criteria[{idx}] must be a mapping")
        cid = crit.get("id")
        if not isinstance(cid, str) or not CRITERIA_ID_RE.match(cid):
            raise SchemaError(f"{task_file}.rubric.criteria[{idx}].id invalid: {cid!r}")
        if cid in seen_cids:
            raise SchemaError(f"{task_file}: duplicate rubric criteria id {cid!r}")
        seen_cids.add(cid)
        label = crit.get("label")
        desc = crit.get("description")
        if not isinstance(label, str) or not (1 <= len(label.strip()) <= 60):
            raise SchemaError(f"{task_file}.rubric.criteria[{idx}].label must be 1..60 chars")
        if not isinstance(desc, str) or not (1 <= len(desc.strip()) <= 300):
            raise SchemaError(f"{task_file}.rubric.criteria[{idx}].description must be 1..300 chars")

    # Companion files check
    prompt_file = task_dir / "prompt.md"
    if not prompt_file.exists() or not prompt_file.is_file():
        raise SchemaError(f"Missing prompt.md in {task_dir}")
    prompt_text = prompt_file.read_text(encoding="utf-8")
    if len(prompt_text.strip()) < 50:
        raise SchemaError(f"prompt.md in {task_dir} must be at least 50 characters")

    test_files = _check_safe_tree(task_dir / "tests", f"{tid}/tests")
    test_files = [f for f in test_files if "__pycache__" not in f.parts]
    if not test_files:
        raise SchemaError(f"tests/ directory in {task_dir} must contain at least 1 test file")

    starter_dir = task_dir / "starter"
    if starter_dir.exists():
        _check_safe_tree(starter_dir, f"{tid}/starter")

    ref_dir = task_dir / "reference_solution"
    has_ref = False
    if ref_dir.exists():
        validate_artifact_dir(ref_dir)
        has_ref = True

    community_reviews: list[dict[str, Any]] = []
    reviews_dir = task_dir / "reviews"
    if reviews_dir.exists():
        review_files = _check_safe_tree(reviews_dir, f"{tid}/reviews")
        for rf in review_files:
            community_reviews.append(validate_task_review_file(rf, tid))

    normalized = dict(data)
    normalized["artifact_type"] = art_type
    normalized["prompt_md"] = prompt_text
    normalized["tests_sha256"] = compute_dir_sha256(task_dir / "tests")
    normalized["community_reviews"] = community_reviews
    normalized["has_reference_solution"] = has_ref
    return normalized


def validate_task_review_file(review_file: Path, expected_task_id: str) -> dict[str, Any]:
    if not REVIEW_FILENAME_RE.match(review_file.name):
        raise SchemaError(
            f"Review filename {review_file.name!r} must match YYYY-MM-DD-<reviewer>.yaml"
        )
    data = load_yaml_safe(review_file)
    if not isinstance(data, dict):
        raise SchemaError(f"{review_file} must be a YAML mapping")
    required = {"task_id", "reviewer", "reviewed_at", "realism", "clarity", "anti_memorization", "comment"}
    missing = required - set(data.keys())
    if missing:
        raise SchemaError(f"{review_file} missing required fields: {sorted(missing)}")
    if data["task_id"] != expected_task_id:
        raise SchemaError(f"{review_file}.task_id {data['task_id']!r} must equal {expected_task_id!r}")
    reviewer = data["reviewer"]
    if not isinstance(reviewer, str) or not GITHUB_HANDLE_RE.match(reviewer):
        raise SchemaError(f"{review_file}.reviewer invalid GitHub handle: {reviewer!r}")
    _validate_iso_date(data["reviewed_at"], f"{review_file}.reviewed_at")
    for k in ("realism", "clarity", "anti_memorization"):
        val = data.get(k)
        if not _is_number(val) or not (1.0 <= float(val) <= 5.0):
            raise SchemaError(f"{review_file}.{k} must be in 1..5")
    comment = data.get("comment")
    if not isinstance(comment, str) or len(comment) > 500:
        raise SchemaError(f"{review_file}.comment must be a string (0..500 chars)")
    return dict(data)


def validate_submission(
    sub_dir: Path,
    tasks_map: dict[str, dict[str, Any]],
    models_map: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    sub_file = sub_dir / "submission.yaml"
    data = load_yaml_safe(sub_file)
    if not isinstance(data, dict):
        raise SchemaError(f"{sub_file} must be a YAML mapping")

    required = {"task_id", "model_id", "tester", "submitted_at", "execution", "eval_metadata", "scores", "task_review"}
    missing = required - set(data.keys())
    if missing:
        raise SchemaError(f"{sub_file} missing required fields: {sorted(missing)}")

    parent_task_id = sub_dir.parent.name
    sub_id = sub_dir.name
    if not SUB_ID_RE.match(sub_id):
        raise SchemaError(f"Submission directory name {sub_id!r} violates naming rule")

    tid = data["task_id"]
    if tid != parent_task_id:
        raise SchemaError(f"{sub_file}.task_id {tid!r} must equal parent folder {parent_task_id!r}")
    if tid not in tasks_map:
        raise SchemaError(f"{sub_file}.task_id {tid!r} does not exist in tasks/")

    mid = data["model_id"]
    if mid not in models_map:
        raise SchemaError(f"{sub_file}.model_id {mid!r} does not exist in models/registry.yaml")

    tester = data["tester"]
    if not isinstance(tester, str) or not GITHUB_HANDLE_RE.match(tester):
        raise SchemaError(f"{sub_file}.tester invalid GitHub handle: {tester!r}")

    _validate_iso_date(data["submitted_at"], f"{sub_file}.submitted_at")

    exe = data["execution"]
    if not isinstance(exe, dict):
        raise SchemaError(f"{sub_file}.execution must be a mapping")
    for k in ("mode", "turns", "est_cost_usd", "agent_harness"):
        if k not in exe:
            raise SchemaError(f"{sub_file}.execution missing {k!r}")
    mode = exe["mode"]
    if mode not in EXECUTION_MODES:
        raise SchemaError(f"{sub_file}.execution.mode invalid: {mode!r}")
    turns = exe["turns"]
    if not _is_int(turns) or turns < 1:
        raise SchemaError(f"{sub_file}.execution.turns must be int >= 1")
    if mode == "1-shot" and turns != 1:
        raise SchemaError(f"{sub_file}: execution.mode == '1-shot' requires turns == 1 (got {turns})")
    cost = exe["est_cost_usd"]
    if cost is not None and (not _is_number(cost) or float(cost) < 0.0):
        raise SchemaError(f"{sub_file}.execution.est_cost_usd must be null or >= 0.0")
    harness = exe["agent_harness"]
    if mode == "1-shot" and harness is not None:
        raise SchemaError(f"{sub_file}: execution.mode == '1-shot' requires agent_harness == null")
    if harness is not None and (not isinstance(harness, str) or not (1 <= len(harness.strip()) <= 60)):
        raise SchemaError(f"{sub_file}.execution.agent_harness must be null or 1..60 chars")

    em = data["eval_metadata"]
    if not isinstance(em, dict):
        raise SchemaError(f"{sub_file}.eval_metadata must be a mapping")
    em_required = {
        "exact_model_id",
        "model_snapshot",
        "temperature",
        "thinking_budget",
        "evaluated_at",
        "environment",
        "reproduce_command",
    }
    em_missing = em_required - set(em.keys())
    if em_missing:
        raise SchemaError(f"{sub_file}.eval_metadata missing required fields: {sorted(em_missing)}")
    if not isinstance(em["exact_model_id"], str) or not (1 <= len(em["exact_model_id"].strip()) <= 120):
        raise SchemaError(f"{sub_file}.eval_metadata.exact_model_id must be 1..120 chars")
    if not isinstance(em["model_snapshot"], str) or not (4 <= len(em["model_snapshot"].strip()) <= 40):
        raise SchemaError(f"{sub_file}.eval_metadata.model_snapshot must be 4..40 chars")
    temp = em["temperature"]
    if temp is not None and (not _is_number(temp) or not (0.0 <= float(temp) <= 2.0)):
        raise SchemaError(f"{sub_file}.eval_metadata.temperature must be null or in 0.0..2.0")
    tb = em["thinking_budget"]
    if tb is not None:
        if _is_int(tb):
            if tb < 0:
                raise SchemaError(f"{sub_file}.eval_metadata.thinking_budget int must be >= 0")
        elif not isinstance(tb, str) or not (1 <= len(tb.strip()) <= 40):
            raise SchemaError(f"{sub_file}.eval_metadata.thinking_budget must be null, int >= 0, or 1..40 char string")
    _validate_iso_date(em["evaluated_at"], f"{sub_file}.eval_metadata.evaluated_at")
    for sfield, lo_len, hi_len in (("environment", 3, 200), ("reproduce_command", 5, 300)):
        sval = em[sfield]
        if not isinstance(sval, str) or not (lo_len <= len(sval.strip()) <= hi_len):
            raise SchemaError(f"{sub_file}.eval_metadata.{sfield} must be {lo_len}..{hi_len} chars")
        if SENSITIVE_METADATA_RE.search(sval):
            raise SchemaError(f"{sub_file}.eval_metadata.{sfield} contains forbidden secret, local address, or machine path")

    scores = data["scores"]
    if not isinstance(scores, dict):
        raise SchemaError(f"{sub_file}.scores must be a mapping")
    if "auto_pass_rate" not in scores or "rubric_scores" not in scores:
        raise SchemaError(f"{sub_file}.scores must contain 'auto_pass_rate' and 'rubric_scores'")
    apr = scores["auto_pass_rate"]
    if not _is_number(apr) or not (0.0 <= float(apr) <= 1.0):
        raise SchemaError(f"{sub_file}.scores.auto_pass_rate must be in 0.0..1.0")

    expected_criteria = {c["id"] for c in tasks_map[tid]["rubric"]["criteria"]}
    r_scores = scores["rubric_scores"]
    if not isinstance(r_scores, dict) or set(r_scores.keys()) != expected_criteria:
        raise SchemaError(
            f"{sub_file}.scores.rubric_scores keys {sorted(r_scores.keys()) if isinstance(r_scores, dict) else r_scores} "
            f"must match task rubric criteria {sorted(expected_criteria)}"
        )
    for k, v in r_scores.items():
        if not _is_number(v) or not (0.0 <= float(v) <= 5.0):
            raise SchemaError(f"{sub_file}.scores.rubric_scores[{k!r}] must be in 0.0..5.0")

    rev = data["task_review"]
    if not isinstance(rev, dict):
        raise SchemaError(f"{sub_file}.task_review must be a mapping")
    for k in ("realism", "clarity", "anti_memorization"):
        val = rev.get(k)
        if not _is_number(val) or not (1.0 <= float(val) <= 5.0):
            raise SchemaError(f"{sub_file}.task_review.{k} must be in 1..5")
    comment = rev.get("comment")
    if not isinstance(comment, str) or len(comment) > 500:
        raise SchemaError(f"{sub_file}.task_review.comment must be a string (0..500 chars)")

    if "verification" in data and data["verification"] is not None:
        ver = data["verification"]
        if not isinstance(ver, dict):
            raise SchemaError(f"{sub_file}.verification must be a mapping")
        if not _is_bool(ver.get("ci_verified")):
            raise SchemaError(f"{sub_file}.verification.ci_verified must be bool")
        sha = ver.get("tests_sha256")
        if not isinstance(sha, str) or not SHA256_RE.match(sha):
            raise SchemaError(f"{sub_file}.verification.tests_sha256 must be 64-hex")
        if not _is_int(ver.get("passed_tests")) or ver["passed_tests"] < 0:
            raise SchemaError(f"{sub_file}.verification.passed_tests must be int >= 0")
        if not _is_int(ver.get("total_tests")) or ver["total_tests"] < 1:
            raise SchemaError(f"{sub_file}.verification.total_tests must be int >= 1")
        if "test_cases" in ver and ver["test_cases"] is not None:
            if not isinstance(ver["test_cases"], list):
                raise SchemaError(f"{sub_file}.verification.test_cases must be a list")
            for idx, tc in enumerate(ver["test_cases"]):
                if not isinstance(tc, dict) or not isinstance(tc.get("name"), str) or not _is_bool(tc.get("passed")):
                    raise SchemaError(f"{sub_file}.verification.test_cases[{idx}] invalid")

    artifact_files = validate_artifact_dir(sub_dir / "artifact")

    normalized = dict(data)
    normalized["sub_id"] = sub_id
    normalized["sub_dir"] = sub_dir
    normalized["artifact_files"] = [
        f.relative_to(sub_dir / "artifact").as_posix() for f in artifact_files
    ]
    return normalized


def validate_repository(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    models_reg = validate_models_registry(root / "models" / "registry.yaml")
    tasks_dir = root / "tasks"
    if not tasks_dir.exists():
        raise SchemaError(f"Missing tasks directory: {tasks_dir}")
    tasks_map: dict[str, dict[str, Any]] = {}
    for task_dir in sorted(p for p in tasks_dir.iterdir() if p.is_dir()):
        t = validate_task(task_dir)
        tasks_map[t["id"]] = t

    subs_dir = root / "submissions"
    submissions: list[dict[str, Any]] = []
    if subs_dir.exists():
        for task_sub_dir in sorted(p for p in subs_dir.iterdir() if p.is_dir()):
            for sub_dir in sorted(p for p in task_sub_dir.iterdir() if p.is_dir()):
                submissions.append(validate_submission(sub_dir, tasks_map, models_reg))

    return models_reg, tasks_map, submissions


ECOSYSTEM_KINDS = {"benchmark", "aggregator"}
ECOSYSTEM_DATA_ACCESS = {"open-dataset", "public-api", "web-leaderboard", "openai-compatible-api"}
ECOSYSTEM_REGIONS = {"global", "cn-friendly"}
ECOSYSTEM_PRICING = {"free", "freemium", "pay-as-you-go"}


def validate_ecosystem_directory(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"updated_at": "", "entries": []}
    data = load_yaml_safe(path)
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise SchemaError(f"{path} must be a mapping with an 'entries' list")
    updated_at = str(data.get("updated_at") or "")
    if updated_at:
        _validate_iso_date(updated_at, f"{path}.updated_at")
    seen: set[str] = set()
    entries: list[dict[str, Any]] = []
    for idx, item in enumerate(data["entries"]):
        if not isinstance(item, dict):
            raise SchemaError(f"{path}.entries[{idx}] must be a mapping")
        eid = item.get("id")
        if not isinstance(eid, str) or not re.match(r"^[a-z0-9][a-z0-9-]{1,60}$", eid):
            raise SchemaError(f"{path}.entries[{idx}].id invalid: {eid!r}")
        if eid in seen:
            raise SchemaError(f"Duplicate ecosystem entry id: {eid}")
        seen.add(eid)
        kind = item.get("kind")
        if kind not in ECOSYSTEM_KINDS:
            raise SchemaError(f"{path}.entries[{idx}].kind invalid: {kind!r}")
        url = item.get("url")
        if not isinstance(url, str) or not url.startswith(("https://", "http://")):
            raise SchemaError(f"{path}.entries[{idx}].url must be http(s) URL")
        data_access = item.get("data_access")
        if data_access not in ECOSYSTEM_DATA_ACCESS:
            raise SchemaError(f"{path}.entries[{idx}].data_access invalid: {data_access!r}")
        region = item.get("region")
        if region not in ECOSYSTEM_REGIONS:
            raise SchemaError(f"{path}.entries[{idx}].region invalid: {region!r}")
        pricing = item.get("pricing")
        if pricing not in ECOSYSTEM_PRICING:
            raise SchemaError(f"{path}.entries[{idx}].pricing invalid: {pricing!r}")
        for req_key in ("name", "tagline", "methodology", "benchcraft_note"):
            if not isinstance(item.get(req_key), str) or not item[req_key].strip():
                raise SchemaError(f"{path}.entries[{idx}].{req_key} must be non-empty string")
        tags = item.get("tags")
        if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags):
            raise SchemaError(f"{path}.entries[{idx}].tags must be list of strings")
        entries.append({
            "id": eid,
            "name": item["name"].strip(),
            "kind": kind,
            "url": url.strip(),
            "tagline": item["tagline"].strip(),
            "methodology": item["methodology"].strip(),
            "data_access": data_access,
            "region": region,
            "pricing": pricing,
            "tags": [t.strip() for t in tags],
            "benchcraft_note": item["benchcraft_note"].strip(),
        })
    return {"updated_at": updated_at, "entries": entries}
