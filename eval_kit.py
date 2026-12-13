"""libs/eval_kit.py — AI 与 Agent A/B 评测配对对齐及确定性置信区间原语（仅依赖标准库与 libs.core）。

提供：
1. ``align_eval_cases``：按用例 ID 与评测协议严格配对基线与候选结果，显式暴露缺失、重复键与协议失配；
2. ``paired_delta_interval``：固定随机种子的配对自助法（paired bootstrap）均值差分与置信区间估计。
"""
from __future__ import annotations

import math
import random
from typing import Any, Sequence

from libs.core.errors import InputInvalidError


def _finite_score(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _index_eval_records(
    records: Sequence[dict[str, Any]],
    *,
    key_field: str,
    label: str,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
        raise InputInvalidError(f"{label} must be a sequence of record dicts")
    indexed: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise InputInvalidError(f"{label}[{idx}] must be a dict")
        raw_key = rec.get(key_field)
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise InputInvalidError(f"{label}[{idx}] missing non-empty key field {key_field!r}")
        key = raw_key.strip()
        if key in indexed:
            duplicates.add(key)
        else:
            indexed[key] = rec
    for dup in duplicates:
        indexed.pop(dup, None)
    return indexed, sorted(duplicates)


def align_eval_cases(
    baseline: Sequence[dict[str, Any]],
    candidate: Sequence[dict[str, Any]],
    *,
    expected_keys: Sequence[str] | None = None,
    key_field: str = "case_id",
    score_field: str = "score",
    protocol_fields: Sequence[str] = ("dataset_version", "protocol"),
) -> dict[str, Any]:
    """按用例 ID 与评测协议严格配对 A/B 评测记录，缺失分值绝不静默补 0。

    输入：基线与候选评测记录序列；可选 ``expected_keys``（完整评测集 ID 列表）与需要严格一致的
    ``protocol_fields``。任何一侧存在重复键、缺失样本、协议字段不一致或非有限分值时，
    均单独列出且不混入 ``pairs``。
    输出：``{pairs, missing, missing_scores, duplicate_keys, mismatched, coverage}``。
    副作用：无（纯计算，不访问文件、网络或模型）。
    """
    base_map, base_dups = _index_eval_records(baseline, key_field=key_field, label="baseline")
    cand_map, cand_dups = _index_eval_records(candidate, key_field=key_field, label="candidate")

    dup_union = set(base_dups) | set(cand_dups)
    expected_set = {str(k).strip() for k in (expected_keys or ()) if str(k).strip()}
    universe = sorted((set(base_map) | set(cand_map) | expected_set) - dup_union)

    pairs: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    missing_scores: list[dict[str, Any]] = []
    mismatched: list[dict[str, Any]] = []

    for key in universe:
        b = base_map.get(key)
        c = cand_map.get(key)
        if b is None or c is None:
            missing_in: list[str] = []
            if b is None:
                missing_in.append("baseline")
            if c is None:
                missing_in.append("candidate")
            missing.append({"case_id": key, "missing_in": missing_in})
            continue

        proto_diffs: list[dict[str, Any]] = []
        for field in protocol_fields:
            if field in b or field in c:
                if b.get(field) != c.get(field):
                    proto_diffs.append(
                        {"field": field, "baseline": b.get(field), "candidate": c.get(field)}
                    )
        if proto_diffs:
            mismatched.append({"case_id": key, "differences": proto_diffs})
            continue

        b_score = _finite_score(b.get(score_field))
        c_score = _finite_score(c.get(score_field))
        if b_score is None or c_score is None:
            missing_score_in: list[str] = []
            if b_score is None:
                missing_score_in.append("baseline")
            if c_score is None:
                missing_score_in.append("candidate")
            missing_scores.append({"case_id": key, "missing_in": missing_score_in})
            continue

        pairs.append(
            {
                "case_id": key,
                "baseline_score": b_score,
                "candidate_score": c_score,
                "delta": round(c_score - b_score, 6),
            }
        )

    expected_count = len(expected_set) if expected_set else len(universe) + len(dup_union)
    coverage_ratio = round(len(pairs) / expected_count, 4) if expected_count > 0 else None
    is_complete = (
        expected_count > 0
        and not missing
        and not missing_scores
        and not mismatched
        and not base_dups
        and not cand_dups
    )
    return {
        "pairs": pairs,
        "missing": missing,
        "missing_scores": missing_scores,
        "duplicate_keys": {"baseline": base_dups, "candidate": cand_dups},
        "mismatched": mismatched,
        "coverage": {
            "expected_count": expected_count,
            "paired_count": len(pairs),
            "coverage_ratio": coverage_ratio,
            "is_complete": is_complete,
        },
    }


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    weight = pos - lo
    return sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight


def paired_delta_interval(
    pairs: Sequence[dict[str, Any]],
    *,
    seed: int = 0,
    resamples: int = 2000,
    confidence: float = 0.95,
    min_pairs: int = 5,
) -> dict[str, Any]:
    """对配对评测样本计算平均差分（candidate - baseline）与固定种子配对 bootstrap 置信区间。

    参考 SciPy ``stats.bootstrap(..., paired=True)`` 语义：每次重采样抽取同一批样本对索引，
    不独立重采样两组。样本数小于 ``min_pairs`` 时保守返回 ``verdict="insufficient_data"``。

    输入：``align_eval_cases()["pairs"]`` 或含 ``baseline_score``/``candidate_score``（或 ``delta``）的字典列表。
    输出：``{n, delta, interval, confidence, resamples, seed, wins, verdict, diagnostics}``。
    副作用：无（纯计算，固定 ``seed`` 下结果完全可复现）。
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise InputInvalidError(f"seed must be an integer, got: {seed!r}")
    if isinstance(resamples, bool) or not isinstance(resamples, int) or resamples < 100:
        raise InputInvalidError(f"resamples must be an integer >= 100, got: {resamples!r}")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not (0 < float(confidence) < 1):
        raise InputInvalidError(f"confidence must be in (0, 1), got: {confidence!r}")
    if isinstance(min_pairs, bool) or not isinstance(min_pairs, int) or min_pairs < 1:
        raise InputInvalidError(f"min_pairs must be an integer >= 1, got: {min_pairs!r}")

    deltas: list[float] = []
    cand_wins = 0
    base_wins = 0
    ties = 0

    for idx, pair in enumerate(pairs):
        if not isinstance(pair, dict):
            raise InputInvalidError(f"pairs[{idx}] must be a dict")
        if "baseline_score" in pair and "candidate_score" in pair:
            b = _finite_score(pair["baseline_score"])
            c = _finite_score(pair["candidate_score"])
            if b is None or c is None:
                raise InputInvalidError(f"pairs[{idx}] contains non-finite baseline/candidate score")
            d = c - b
        elif "delta" in pair:
            d_val = _finite_score(pair["delta"])
            if d_val is None:
                raise InputInvalidError(f"pairs[{idx}] contains non-finite delta")
            d = d_val
        else:
            raise InputInvalidError(
                f"pairs[{idx}] must contain ('baseline_score', 'candidate_score') or 'delta'"
            )
        deltas.append(d)
        if d > 0:
            cand_wins += 1
        elif d < 0:
            base_wins += 1
        else:
            ties += 1

    n = len(deltas)
    if n == 0:
        return {
            "n": 0,
            "delta": None,
            "interval": None,
            "confidence": float(confidence),
            "resamples": resamples,
            "seed": seed,
            "wins": {"candidate": 0, "baseline": 0, "ties": 0},
            "verdict": "insufficient_data",
            "diagnostics": ["no_valid_pairs"],
        }

    mean_delta = sum(deltas) / n
    diagnostics: list[str] = []
    if n < min_pairs:
        diagnostics.append(f"small_sample: n={n} < min_pairs={min_pairs}")
    if min(deltas) == max(deltas):
        diagnostics.append("zero_variance")
        ci_low = mean_delta
        ci_high = mean_delta
    else:
        rng = random.Random(seed)
        boot_means: list[float] = []
        for _ in range(resamples):
            total = 0.0
            for _ in range(n):
                total += deltas[rng.randrange(n)]
            boot_means.append(total / n)
        boot_means.sort()
        alpha = (1.0 - float(confidence)) / 2.0
        ci_low = _percentile(boot_means, alpha)
        ci_high = _percentile(boot_means, 1.0 - alpha)

    if n < min_pairs:
        verdict = "insufficient_data"
    elif ci_low > 0:
        verdict = "candidate_better"
    elif ci_high < 0:
        verdict = "baseline_better"
    else:
        verdict = "inconclusive"

    return {
        "n": n,
        "delta": round(mean_delta, 6),
        "interval": [round(ci_low, 6), round(ci_high, 6)],
        "confidence": float(confidence),
        "resamples": resamples,
        "seed": seed,
        "wins": {"candidate": cand_wins, "baseline": base_wins, "ties": ties},
        "verdict": verdict,
        "diagnostics": diagnostics,
    }


__all__ = [
    "align_eval_cases",
    "paired_delta_interval",
]
