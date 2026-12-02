#!/usr/bin/env python3
"""
BenchCraft Dual Ranking Engine & Static Exporter
Reads models/, tasks/, submissions/ -> outputs:
  - web/src/data/leaderboard.json
  - web/public/artifacts/<task_id>/<sub_id>/...
  - web/public/starters/<task_id>-starter.zip
Zero heavy dependencies: Python 3.11+ stdlib & PyYAML only.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import statistics
import subprocess
import sys
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from schema import CATEGORIES, read_is_demo_dataset, validate_ecosystem_directory, validate_repository  # noqa: E402

ROOT = SCRIPT_DIR.parent
TRACKS = ("1-shot", "multi-turn", "agentic")
CATEGORY_KEYS = ("overall", "core-algorithm", "frontend-ui", "bugfix", "port", "fullstack")
MIN_MODELS_FOR_VERIFIED = 3
MIN_TESTERS_FOR_VERIFIED = 3
SATURATION_MEAN_THRESHOLD = 95.0
FIXED_ZIP_DT = (2026, 1, 1, 0, 0, 0)


def compute_submission_score(sub: dict[str, Any], task: dict[str, Any]) -> float:
    """Compute 0-100 composite score for a single submission."""
    auto_w = float(task.get("auto_test", {}).get("weight", 0.7))
    rubric_w = float(task.get("rubric", {}).get("weight", 0.3))

    auto_score = float(sub["scores"]["auto_pass_rate"]) * 100.0
    rubric_vals = [float(v) for v in sub["scores"].get("rubric_scores", {}).values()]
    rubric_score = (statistics.mean(rubric_vals) / 5.0 * 100.0) if rubric_vals else auto_score

    return round(auto_w * auto_score + rubric_w * rubric_score, 2)


def _build_score_histogram(model_medians: list[float]) -> list[dict[str, Any]]:
    buckets = [
        ("0-20", 0.0, 20.0),
        ("20-40", 20.0, 40.0),
        ("40-60", 40.0, 60.0),
        ("60-80", 60.0, 80.0),
        ("80-100", 80.0, 100.01),
    ]
    counts = []
    for label, lo, hi in buckets:
        if label == "80-100":
            c = sum(1 for v in model_medians if lo <= v <= 100.0)
        else:
            c = sum(1 for v in model_medians if lo <= v < hi)
        counts.append({"bucket": label, "count": c})
    return counts


def evaluate_tasks(
    tasks: dict[str, dict[str, Any]],
    submissions: list[dict[str, Any]],
    models_reg: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Score every task on Discrimination (40%) + Tester Quality Rating (60%)."""
    subs_by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for sub in submissions:
        subs_by_task[sub["task_id"]].append(sub)

    task_stats: dict[str, dict[str, Any]] = {}
    for task_id in sorted(tasks.keys()):
        task = tasks[task_id]
        tsubs = subs_by_task.get(task_id, [])
        unique_models: dict[str, list[float]] = defaultdict(list)
        unique_testers: set[str] = set()
        review_scores: list[float] = []
        reviews_list: list[dict[str, Any]] = []
        scored_subs: list[dict[str, Any]] = []

        for s in tsubs:
            score = compute_submission_score(s, task)
            unique_models[s["model_id"]].append(score)
            unique_testers.add(s["tester"])
            rev = s.get("task_review")
            if rev:
                review_scores.append(
                    (float(rev["realism"]) + float(rev["clarity"]) + float(rev["anti_memorization"])) / 3.0
                )
                reviews_list.append({
                    "sub_id": s["sub_id"],
                    "model_id": s["model_id"],
                    "model_name": models_reg.get(s["model_id"], {}).get("name", s["model_id"]),
                    "tester": s["tester"],
                    "submitted_at": s["submitted_at"],
                    "mode": s["execution"]["mode"],
                    "realism": float(rev["realism"]),
                    "clarity": float(rev["clarity"]),
                    "anti_memorization": float(rev["anti_memorization"]),
                    "comment": rev.get("comment", ""),
                })
            scored_subs.append({
                "sub_id": s["sub_id"],
                "model_id": s["model_id"],
                "model_name": models_reg.get(s["model_id"], {}).get("name", s["model_id"]),
                "mode": s["execution"]["mode"],
                "tester": s["tester"],
                "auto_pass_rate": float(s["scores"]["auto_pass_rate"]),
                "composite": score,
            })

        for cr in task.get("community_reviews", []):
            review_scores.append(
                (float(cr["realism"]) + float(cr["clarity"]) + float(cr["anti_memorization"])) / 3.0
            )
            reviews_list.append({
                "sub_id": f"review-{cr['reviewed_at']}-{cr['reviewer']}",
                "model_id": "community-review",
                "model_name": "Community Review",
                "tester": cr["reviewer"],
                "submitted_at": cr["reviewed_at"],
                "mode": "1-shot",
                "realism": float(cr["realism"]),
                "clarity": float(cr["clarity"]),
                "anti_memorization": float(cr["anti_memorization"]),
                "comment": cr.get("comment", ""),
            })

        model_medians = [statistics.median(v) for v in unique_models.values()]
        mean_score = statistics.mean(model_medians) if model_medians else 0.0
        stdev_score = statistics.stdev(model_medians) if len(model_medians) >= 2 else 0.0

        spread_norm = min(1.0, stdev_score / 25.0)
        saturation_penalty = 1.0 - max(0.0, (mean_score - 90.0) / 10.0)
        broken_penalty = 0.0 if mean_score < 5.0 and len(model_medians) >= 3 else 1.0
        discrimination_5 = round(5.0 * spread_norm * saturation_penalty * broken_penalty, 2)

        tester_rating_5 = round(statistics.mean(review_scores), 2) if review_scores else 0.0
        quality_5 = round(0.60 * tester_rating_5 + 0.40 * discrimination_5, 2)

        suggested_tier = task.get("tier", "sandbox")
        if len(model_medians) >= MIN_MODELS_FOR_VERIFIED and mean_score >= SATURATION_MEAN_THRESHOLD:
            suggested_tier = "saturated"
        elif (
            suggested_tier == "sandbox"
            and len(unique_models) >= MIN_MODELS_FOR_VERIFIED
            and len(unique_testers) >= MIN_TESTERS_FOR_VERIFIED
            and quality_5 >= 4.0
        ):
            suggested_tier = "verified"

        top_subs = sorted(scored_subs, key=lambda x: (-x["composite"], x["sub_id"]))[:5]

        task_stats[task_id] = {
            "id": task_id,
            "title": task["title"],
            "category": task["category"],
            "language": task["language"],
            "author": task["author"],
            "created_at": task["created_at"],
            "tier": task.get("tier", "sandbox"),
            "suggested_tier": suggested_tier,
            "artifact_type": task.get("artifact_type", "code"),
            "artifact_entrypoint": task.get("artifact_entrypoint"),
            "samples": len(tsubs),
            "models_tested": len(unique_models),
            "tester_count": len(unique_testers),
            "mean_score": round(mean_score, 1),
            "stdev_score": round(stdev_score, 1),
            "discrimination_score": discrimination_5,
            "tester_rating": tester_rating_5,
            "quality_score": quality_5,
            "elo_weight": round(
                (quality_5 / 5.0) * (1.2 if task.get("tier") == "core" else 1.0), 3
            ),
            "score_histogram": _build_score_histogram(model_medians),
            "starter_zip_path": f"starters/{task_id}-starter.zip",
            "prompt_md": task["prompt_md"],
            "auto_test": {
                "command": task["auto_test"]["command"],
                "timeout_seconds": int(task["auto_test"]["timeout_seconds"]),
                "weight": float(task["auto_test"]["weight"]),
                "runtime": task["auto_test"].get("runtime"),
            },
            "rubric": task["rubric"],
            "reviews": reviews_list,
            "top_submissions": top_subs,
        }
    return task_stats


def fit_weighted_elo(
    task_model_scores: dict[str, dict[str, float]],
    task_weights: dict[str, float],
    iterations: int = 80,
    lr: float = 16.0,
) -> dict[str, float]:
    """
    Iterative Bradley-Terry / pairwise Elo over sparse task-model matrix.
    Uses soft logistic outcome S_ab = 1 / (1 + exp(-(score_a - score_b) / 10)).
    """
    models = sorted({m for scores in task_model_scores.values() for m in scores})
    if not models:
        return {}

    ratings = {m: 1100.0 for m in models}
    for _ in range(iterations):
        deltas: dict[str, float] = defaultdict(float)
        counts: dict[str, float] = defaultdict(float)
        for tid in sorted(task_model_scores.keys()):
            scores = task_model_scores[tid]
            w = max(0.1, task_weights.get(tid, 1.0))
            m_list = sorted(scores.keys())
            for i in range(len(m_list)):
                for j in range(i + 1, len(m_list)):
                    ma, mb = m_list[i], m_list[j]
                    sa, sb = scores[ma], scores[mb]
                    actual_a = 1.0 / (1.0 + math.exp(-(sa - sb) / 10.0))
                    expected_a = 1.0 / (1.0 + 10.0 ** ((ratings[mb] - ratings[ma]) / 400.0))
                    diff = w * (actual_a - expected_a)
                    deltas[ma] += diff
                    deltas[mb] -= diff
                    counts[ma] += w
                    counts[mb] += w

        for m in models:
            if counts[m] > 0:
                ratings[m] += lr * (deltas[m] / counts[m])

        mean_r = statistics.mean(ratings.values())
        for m in models:
            ratings[m] = ratings[m] - mean_r + 1100.0

    return ratings


def _rank_slice(
    models_reg: dict[str, dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    task_stats: dict[str, dict[str, Any]],
    track_subs: list[dict[str, Any]],
    category_filter: str,
    rng: random.Random,
    n_bootstrap: int = 100,
) -> list[dict[str, Any]]:
    eligible_tiers = {"verified", "core"}
    matrix_raw: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    model_samples: dict[str, int] = defaultdict(int)
    model_costs: dict[str, list[float]] = defaultdict(list)
    model_cat_raw: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    model_best_sub: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)

    for s in track_subs:
        tid = s["task_id"]
        if tid not in tasks:
            continue
        task = tasks[tid]
        if task.get("tier") not in eligible_tiers:
            continue

        comp = compute_submission_score(s, task)
        mid = s["model_id"]
        # Track category scores across all eligible tasks in this track (for Radar Chart)
        model_cat_raw[mid][task["category"]].append(comp)

        if category_filter != "overall" and task["category"] != category_filter:
            continue

        matrix_raw[tid][mid].append(comp)
        model_samples[mid] += 1
        if s["execution"].get("est_cost_usd") is not None:
            model_costs[mid].append(float(s["execution"]["est_cost_usd"]))

        r_vals = [float(v) for v in s["scores"]["rubric_scores"].values()]
        r_avg = round(statistics.mean(r_vals), 2) if r_vals else 0.0
        prev = model_best_sub[mid].get(tid)
        if prev is None or comp > prev["composite"]:
            model_best_sub[mid][tid] = {
                "task_id": tid,
                "task_title": task["title"],
                "category": task["category"],
                "sub_id": s["sub_id"],
                "auto_pass_rate": float(s["scores"]["auto_pass_rate"]),
                "rubric_avg": r_avg,
                "composite": comp,
            }

    task_model_scores = {
        tid: {mid: statistics.median(sc) for mid, sc in m_dict.items()}
        for tid, m_dict in matrix_raw.items()
        if len(m_dict) >= 2
    }
    if not task_model_scores:
        return []

    task_weights = {tid: task_stats[tid]["elo_weight"] for tid in task_model_scores}
    base_elo = fit_weighted_elo(task_model_scores, task_weights)
    if not base_elo:
        return []

    tids = sorted(task_model_scores.keys())
    boot_elos: dict[str, list[float]] = defaultdict(list)
    boot_ranks: dict[str, list[int]] = defaultdict(list)

    for _ in range(n_bootstrap):
        sampled_tids = [rng.choice(tids) for _ in range(len(tids))]
        boot_matrix = {f"{t}_{idx}": task_model_scores[t] for idx, t in enumerate(sampled_tids)}
        boot_weights = {f"{t}_{idx}": task_weights[t] for idx, t in enumerate(sampled_tids)}
        b_elo = fit_weighted_elo(boot_matrix, boot_weights, iterations=40)
        ordered = sorted(b_elo.items(), key=lambda x: (-x[1], x[0]))
        for rank_idx, (mid, val) in enumerate(ordered, start=1):
            boot_elos[mid].append(val)
            boot_ranks[mid].append(rank_idx)

    leaderboard: list[dict[str, Any]] = []
    for mid, elo_val in sorted(base_elo.items(), key=lambda x: (-x[1], x[0])):
        meta = models_reg.get(mid, {"id": mid, "name": mid})
        b_vals = sorted(boot_elos.get(mid, [elo_val]))
        b_rnks = sorted(boot_ranks.get(mid, [1]))
        ci_half = round((b_vals[int(len(b_vals) * 0.975)] - b_vals[int(len(b_vals) * 0.025)]) / 2)
        tasks_covered = sum(1 for scores in task_model_scores.values() if mid in scores)
        cat_scores = {
            cat: round(statistics.mean(vals), 1)
            for cat, vals in sorted(model_cat_raw.get(mid, {}).items())
            if vals
        }
        breakdown = [model_best_sub[mid][tid] for tid in sorted(model_best_sub.get(mid, {}).keys())]

        avg_cost = round(statistics.mean(model_costs[mid]), 3) if model_costs[mid] else None
        leaderboard.append({
            "model_id": mid,
            "name": meta.get("name", mid),
            "provider": meta.get("provider", "Unknown"),
            "brand_color": meta.get("brand_color", "#6366F1"),
            "monogram": meta.get("monogram", mid[:2].upper()),
            "open_weights": bool(meta.get("open_weights", False)),
            "research_preview": bool(meta.get("research_preview", False)),
            "released": meta.get("released", "N/A"),
            "api_available": bool(meta.get("api_available", True)),
            "elo": round(elo_val),
            "elo_ci": ci_half,
            "rank_min": b_rnks[int(len(b_rnks) * 0.05)],
            "rank_max": b_rnks[int(len(b_rnks) * 0.95)],
            "samples": model_samples[mid],
            "tasks_covered": tasks_covered,
            "provisional": tasks_covered < 5,
            "avg_task_cost_usd": avg_cost,
            "is_pareto_frontier": False,
            "category_scores": cat_scores,
            "task_breakdown": breakdown,
        })

    # Compute Pareto-optimal frontier (lower cost, higher Elo) across paid models
    paid_sorted = sorted(
        (r for r in leaderboard if r["avg_task_cost_usd"] is not None and r["avg_task_cost_usd"] > 0),
        key=lambda r: (r["avg_task_cost_usd"], -r["elo"], r["model_id"]),
    )
    best_elo = -math.inf
    for row in paid_sorted:
        if row["elo"] > best_elo:
            row["is_pareto_frontier"] = True
            best_elo = row["elo"]

    return leaderboard


def rank_models_by_track(
    models_reg: dict[str, dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    task_stats: dict[str, dict[str, Any]],
    submissions: list[dict[str, Any]],
    n_bootstrap: int = 100,
) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Build track-isolated and category-isolated model leaderboards with bootstrap 95% CI."""
    results: dict[str, dict[str, list[dict[str, Any]]]] = {}
    rng = random.Random(42)

    for track in TRACKS:
        track_subs = [s for s in submissions if s["execution"]["mode"] == track]
        cat_map: dict[str, list[dict[str, Any]]] = {}
        for cat in CATEGORY_KEYS:
            cat_map[cat] = _rank_slice(
                models_reg=models_reg,
                tasks=tasks,
                task_stats=task_stats,
                track_subs=track_subs,
                category_filter=cat,
                rng=rng,
                n_bootstrap=n_bootstrap,
            )
        results[track] = cat_map
    return results


def build_contributors_leaderboard(
    tasks: dict[str, dict[str, Any]],
    task_stats: dict[str, dict[str, Any]],
    submissions: list[dict[str, Any]],
    models_reg: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    tier_base = {"core": 50, "verified": 30, "sandbox": 10, "saturated": 5}
    profiles: dict[str, dict[str, Any]] = {}

    def ensure_profile(handle: str) -> dict[str, Any]:
        if handle not in profiles:
            profiles[handle] = {
                "handle": handle,
                "author_points": 0,
                "tester_points": 0,
                "tasks_authored": [],
                "submissions_evaluated": [],
                "tracks_set": set(),
            }
        return profiles[handle]

    for tid in sorted(tasks.keys()):
        t = tasks[tid]
        ts = task_stats[tid]
        p = ensure_profile(t["author"])
        tier = t["tier"]
        pts = tier_base.get(tier, 10)
        if tier != "saturated":
            pts += round(float(ts["quality_score"]) * 5)
        p["author_points"] += pts
        p["tasks_authored"].append({
            "task_id": tid,
            "title": t["title"],
            "tier": tier,
            "quality_score": ts["quality_score"],
            "points": pts,
        })
        for cr in t.get("community_reviews", []):
            rp = ensure_profile(cr["reviewer"])
            rp["tester_points"] += 3

    for s in submissions:
        p = ensure_profile(s["tester"])
        tid = s["task_id"]
        task = tasks[tid]
        comp = compute_submission_score(s, task)
        comment = (s.get("task_review") or {}).get("comment", "")
        pts = 10 + (2 if len(comment.strip()) >= 15 else 0)
        p["tester_points"] += pts
        p["tracks_set"].add(s["execution"]["mode"])
        p["submissions_evaluated"].append({
            "task_id": tid,
            "task_title": task["title"],
            "sub_id": s["sub_id"],
            "model_id": s["model_id"],
            "model_name": models_reg.get(s["model_id"], {}).get("name", s["model_id"]),
            "mode": s["execution"]["mode"],
            "composite": comp,
            "submitted_at": s["submitted_at"],
        })

    board: list[dict[str, Any]] = []
    for handle, p in profiles.items():
        badges: list[str] = []
        authored_tiers = {t["tier"] for t in p["tasks_authored"]}
        if "core" in authored_tiers:
            badges.append("Core Architect")
        if authored_tiers & {"core", "verified"}:
            badges.append("Verified Author")
        if len(p["submissions_evaluated"]) >= 3:
            badges.append("Dedicated Tester")
        if len(p["tracks_set"]) >= 2:
            badges.append("Multi-Track Evaluator")

        total_pts = p["author_points"] + p["tester_points"]
        board.append({
            "handle": handle,
            "total_points": total_pts,
            "author_points": p["author_points"],
            "tester_points": p["tester_points"],
            "tasks_authored": p["tasks_authored"],
            "submissions_count": len(p["submissions_evaluated"]),
            "submissions_evaluated": p["submissions_evaluated"],
            "tracks_covered": sorted(p["tracks_set"]),
            "badges": badges,
        })

    return sorted(board, key=lambda x: (-x["total_points"], -x["submissions_count"], x["handle"]))


def export_artifacts_and_starters(
    root: Path,
    tasks: dict[str, dict[str, Any]],
    submissions: list[dict[str, Any]],
    models_reg: dict[str, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    artifacts_out = root / "web" / "public" / "artifacts"
    starters_out = root / "web" / "public" / "starters"

    if artifacts_out.exists():
        shutil.rmtree(artifacts_out)
    artifacts_out.mkdir(parents=True, exist_ok=True)

    if starters_out.exists():
        shutil.rmtree(starters_out)
    starters_out.mkdir(parents=True, exist_ok=True)

    # Pack deterministic starter ZIPs per task
    for tid in sorted(tasks.keys()):
        task_dir = root / "tasks" / tid
        zip_path = starters_out / f"{tid}-starter.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            files_to_pack: list[tuple[Path, str]] = [
                (task_dir / "task.yaml", f"{tid}/task.yaml"),
                (task_dir / "prompt.md", f"{tid}/prompt.md"),
            ]
            starter_dir = task_dir / "starter"
            if starter_dir.exists():
                for fp in sorted(starter_dir.rglob("*")):
                    if fp.is_file() and "__pycache__" not in fp.parts:
                        rel = fp.relative_to(starter_dir).as_posix()
                        files_to_pack.append((fp, f"{tid}/starter/{rel}"))
            for src_path, arc_name in files_to_pack:
                info = zipfile.ZipInfo(arc_name, date_time=FIXED_ZIP_DT)
                info.external_attr = 0o644 << 16
                zf.writestr(info, src_path.read_bytes())

    artifacts_index: dict[str, list[dict[str, Any]]] = {tid: [] for tid in sorted(tasks.keys())}

    for s in submissions:
        tid = s["task_id"]
        sub_id = s["sub_id"]
        task = tasks[tid]
        src_art = s["sub_dir"] / "artifact"
        dst_art = artifacts_out / tid / sub_id
        dst_art.mkdir(parents=True, exist_ok=True)

        exported_files: list[str] = []
        for rel in sorted(s["artifact_files"]):
            src_f = src_art / rel
            dst_f = dst_art / rel
            dst_f.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_f, dst_f)
            exported_files.append(rel)

        entrypoint = task.get("artifact_entrypoint")
        if not entrypoint or entrypoint not in exported_files:
            entrypoint = exported_files[0]

        ver = s.get("verification") or {}
        test_cases = ver.get("test_cases") or []

        artifacts_index[tid].append({
            "sub_id": sub_id,
            "model_id": s["model_id"],
            "model_name": models_reg.get(s["model_id"], {}).get("name", s["model_id"]),
            "tester": s["tester"],
            "submitted_at": s["submitted_at"],
            "mode": s["execution"]["mode"],
            "turns": int(s["execution"]["turns"]),
            "est_cost_usd": s["execution"].get("est_cost_usd"),
            "artifact_type": task.get("artifact_type", "code"),
            "entrypoint": entrypoint,
            "files": exported_files,
            "public_base_path": f"artifacts/{tid}/{sub_id}",
            "auto_pass_rate": float(s["scores"]["auto_pass_rate"]),
            "rubric_scores": {k: float(v) for k, v in s["scores"]["rubric_scores"].items()},
            "composite": compute_submission_score(s, task),
            "comment": (s.get("task_review") or {}).get("comment", ""),
            "eval_metadata": s.get("eval_metadata"),
            "test_cases": test_cases,
        })

    for tid in artifacts_index:
        artifacts_index[tid].sort(key=lambda x: (-x["composite"], x["sub_id"]))

    return artifacts_index


def _get_git_sha(root: Path) -> str:
    try:
        res = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "local"


def build_recent_activity(
    tasks: dict[str, dict[str, Any]],
    submissions: list[dict[str, Any]],
    models_reg: dict[str, dict[str, Any]],
    cutoff: date,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for tid in sorted(tasks.keys()):
        t = tasks[tid]
        if date.fromisoformat(t["created_at"]) >= cutoff:
            events.append({
                "type": "task",
                "date": t["created_at"],
                "task_id": tid,
                "task_title": t["title"],
                "actor": t["author"],
                "summary": f"新增 {t['tier']} 考题 ({t['category']} / {t['language']})",
            })
        for cr in t.get("community_reviews", []):
            if date.fromisoformat(cr["reviewed_at"]) >= cutoff:
                events.append({
                    "type": "review",
                    "date": cr["reviewed_at"],
                    "task_id": tid,
                    "task_title": t["title"],
                    "actor": cr["reviewer"],
                    "summary": cr.get("comment", "") or "提交了考题质量复核评价",
                })
    for s in submissions:
        if date.fromisoformat(s["submitted_at"]) >= cutoff:
            tid = s["task_id"]
            t = tasks[tid]
            comp = compute_submission_score(s, t)
            mname = models_reg.get(s["model_id"], {}).get("name", s["model_id"])
            events.append({
                "type": "submission",
                "date": s["submitted_at"],
                "task_id": tid,
                "task_title": t["title"],
                "actor": s["tester"],
                "model_id": s["model_id"],
                "model_name": mname,
                "mode": s["execution"]["mode"],
                "composite": comp,
                "summary": f"{mname} ({s['execution']['mode']}) 实测综合分 {comp:.1f}",
            })
    events.sort(key=lambda e: (e["date"], e["type"], e["task_id"], e["actor"]), reverse=True)
    return events


def build_maintenance_suggestions(task_stats: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    suggestions: list[dict[str, Any]] = []
    for tid in sorted(task_stats.keys()):
        ts = task_stats[tid]
        cur = ts["tier"]
        sug = ts["suggested_tier"]
        if cur == sug:
            continue
        if sug == "saturated":
            reason = f"均分达 {ts['mean_score']:.1f}% (>= 95.0%)，跨 {ts['models_tested']} 个模型已饱和，建议移出计分池"
        elif sug == "verified":
            reason = (
                f"已覆盖 {ts['models_tested']} 个模型、{ts['tester_count']} 位独立实测者，"
                f"质量分 {ts['quality_score']:.2f} (>= 4.00)，满足晋升 Verified 认证池条件"
            )
        else:
            reason = f"建议由 {cur} 调整为 {sug}"
        suggestions.append({
            "task_id": tid,
            "title": ts["title"],
            "current_tier": cur,
            "suggested_tier": sug,
            "reason": reason,
            "models_tested": ts["models_tested"],
            "tester_count": ts["tester_count"],
            "mean_score": ts["mean_score"],
            "quality_score": ts["quality_score"],
        })
    return suggestions


def generate_leaderboard(
    root: Path = ROOT,
    output_file: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    models_reg, tasks, submissions = validate_repository(root)
    task_stats = evaluate_tasks(tasks, submissions, models_reg)
    model_leaderboards = rank_models_by_track(models_reg, tasks, task_stats, submissions)
    contributors = build_contributors_leaderboard(tasks, task_stats, submissions, models_reg)
    if dry_run:
        artifacts_index = {tid: [] for tid in sorted(tasks.keys())}
    else:
        artifacts_index = export_artifacts_and_starters(root, tasks, submissions, models_reg)

    # Recent submissions within 30 days relative to latest submission date (deterministic)
    sub_dates = [date.fromisoformat(s["submitted_at"]) for s in submissions]
    ref_date = max(sub_dates) if sub_dates else date(2026, 11, 26)
    recent_cutoff = ref_date - timedelta(days=30)
    recent_30d = sum(1 for d in sub_dates if d >= recent_cutoff)
    recent_activity = build_recent_activity(tasks, submissions, models_reg, recent_cutoff)
    maintenance_suggestions = build_maintenance_suggestions(task_stats)
    ecosystem_directory = validate_ecosystem_directory(root / "resources" / "ecosystem.yaml")

    payload = {
        "schema_version": "1.0",
        "is_demo_dataset": read_is_demo_dataset(root / "models" / "registry.yaml"),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_sha": _get_git_sha(root),
        "summary": {
            "total_models": len(models_reg),
            "total_tasks": len(tasks),
            "verified_or_core_tasks": sum(
                1 for t in tasks.values() if t.get("tier") in {"verified", "core"}
            ),
            "total_submissions": len(submissions),
            "total_contributors": len(contributors),
            "recent_submissions_30d": recent_30d,
        },
        "models_registry": [models_reg[k] for k in sorted(models_reg.keys())],
        "models_leaderboard": model_leaderboards,
        "tasks_leaderboard": sorted(
            task_stats.values(),
            key=lambda x: (x["tier"] != "core", x["tier"] == "saturated", -x["quality_score"], x["id"]),
        ),
        "contributors_leaderboard": contributors,
        "artifacts_index": artifacts_index,
        "recent_activity_30d": recent_activity,
        "maintenance_suggestions": maintenance_suggestions,
        "ecosystem_directory": ecosystem_directory,
    }

    if not dry_run:
        target = output_file or (root / "web" / "src" / "data" / "leaderboard.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="BenchCraft Dual Ranking Engine")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root directory")
    parser.add_argument("--output", type=Path, default=None, help="Output JSON path")
    parser.add_argument("--dry-run", action="store_true", help="Compute and validate without writing output files")
    args = parser.parse_args()
    payload = generate_leaderboard(
        root=args.root.resolve(),
        output_file=args.output,
        dry_run=args.dry_run,
    )
    prefix = "[DRY-RUN] " if args.dry_run else ""
    print(
        f"{prefix}Generated leaderboard.json ({payload['summary']['total_tasks']} tasks, "
        f"{payload['summary']['total_submissions']} submissions, "
        f"{payload['summary']['total_contributors']} contributors, "
        f"{len(payload['maintenance_suggestions'])} maintenance suggestions)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
