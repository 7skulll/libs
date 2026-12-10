"""libs/review_kit.py — Reviewer（复盘 / review）领域底层统计零件库。

继承 Easel social_stats.py 确定性统计约定：
- 安全除法 safe_div 除 0 返回 None
- None 代表数据缺失，不伪造 0，并在覆盖率 coverage 中显式体现
- 纯函数，无 I/O、无副作用
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

DEFAULT_ENGAGEMENT_WEIGHTS: dict[str, float] = {
    "views": 0.01,
    "likes": 1.0,
    "collects": 2.0,
    "comments": 3.0,
    "shares": 4.0,
}

METRIC_KEYS = ("views", "likes", "collects", "comments", "shares")


def safe_div(
    numerator: float | None,
    denominator: float | None,
    default: float | None = None,
) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return default
    return numerator / denominator


def clean_numbers(values: Iterable[float | None]) -> list[float]:
    out: list[float] = []
    for v in values:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isnan(v):
            out.append(float(v))
    return out


def mean(values: Iterable[float | None]) -> float | None:
    xs = clean_numbers(values)
    r = safe_div(sum(xs), len(xs))
    return round(r, 4) if r is not None else None


def median(values: Iterable[float | None]) -> float | None:
    xs = sorted(clean_numbers(values))
    n = len(xs)
    if n == 0:
        return None
    mid = n // 2
    val = xs[mid] if n % 2 == 1 else (xs[mid - 1] + xs[mid]) / 2.0
    return round(val, 4)


def coverage(values: Sequence[float | None]) -> float | None:
    if not values:
        return None
    r = safe_div(len(clean_numbers(values)), len(values))
    return round(r, 4) if r is not None else None


def pct_change(current: float | None, previous: float | None) -> float | None:
    if current is None or previous is None or previous == 0:
        return None
    return round(((current - previous) / previous) * 100.0, 2)


def engagement_score(
    record: dict[str, Any],
    weights: dict[str, float] | None = None,
) -> float | None:
    """Compute weighted engagement score; returns None if all metric keys are missing."""
    w = dict(DEFAULT_ENGAGEMENT_WEIGHTS)
    if weights:
        w.update(weights)
    present = False
    total = 0.0
    for k, wt in w.items():
        val = record.get(k)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and not math.isnan(val):
            present = True
            total += float(val) * float(wt)
    return round(total, 4) if present else None


def split_top_group(
    scored_records: list[dict[str, Any]],
    top_ratio: float = 0.2,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    """Deterministically split records by `_score` into (top_group, normal_group, threshold)."""
    if not scored_records:
        return [], [], 0.0
    ordered = sorted(
        scored_records,
        key=lambda r: (-float(r["_score"]), str(r.get("id", "")), str(r.get("title", ""))),
    )
    top_n = max(1, math.ceil(len(ordered) * top_ratio))
    top_group = ordered[:top_n]
    normal_group = ordered[top_n:]
    threshold = float(top_group[-1]["_score"])
    return top_group, normal_group, round(threshold, 4)


def dimension_lift_table(
    scored_records: list[dict[str, Any]],
    dimensions: list[str],
    top_ids: set[str],
    min_group_size: int = 2,
) -> list[dict[str, Any]]:
    """Compute per-dimension value performance and lift against overall mean score."""
    overall_mean = mean(r["_score"] for r in scored_records)
    overall_top_rate = safe_div(len(top_ids), len(scored_records)) or 0.0
    rows: list[dict[str, Any]] = []

    for dim in dimensions:
        buckets: dict[str, list[dict[str, Any]]] = {}
        for rec in scored_records:
            val = rec.get(dim)
            if val is None or val == "":
                continue
            vals = val if isinstance(val, list) else [val]
            for v in vals:
                key = str(v).strip()
                if key:
                    buckets.setdefault(key, []).append(rec)

        for val_name, group in sorted(buckets.items()):
            if len(group) < min_group_size:
                continue
            grp_mean = mean(r["_score"] for r in group)
            top_hits = sum(1 for r in group if r["id"] in top_ids)
            top_rate = safe_div(top_hits, len(group)) or 0.0
            lift = safe_div(grp_mean, overall_mean)
            rows.append(
                {
                    "dimension": dim,
                    "value": val_name,
                    "sample_size": len(group),
                    "mean_score": grp_mean,
                    "median_score": median(r["_score"] for r in group),
                    "top_hit_count": top_hits,
                    "top_hit_rate": round(top_rate, 4),
                    "score_lift": round(lift, 4) if lift is not None else None,
                    "top_rate_delta": round(top_rate - overall_top_rate, 4),
                }
            )

    rows.sort(
        key=lambda r: (
            -(r["score_lift"] if r["score_lift"] is not None else -1.0),
            -r["sample_size"],
            r["dimension"],
            r["value"],
        )
    )
    return rows


def extract_profile_deltas(
    lift_rows: list[dict[str, Any]],
    source_ref: str,
    fetched_at: str,
    reinforce_lift: float = 1.25,
    avoid_lift: float = 0.75,
) -> list[dict[str, Any]]:
    """Turn high/low lift dimension patterns into structured profile-memory delta candidates."""
    deltas: list[dict[str, Any]] = []
    for row in lift_rows:
        lift = row.get("score_lift")
        if lift is None:
            continue
        if lift >= reinforce_lift:
            action = "reinforce"
            rationale = (
                f"{row['dimension']}={row['value']} 表现显著高于均值 "
                f"(lift={lift}x, n={row['sample_size']}, top_rate={row['top_hit_rate']})"
            )
        elif lift <= avoid_lift:
            action = "avoid"
            rationale = (
                f"{row['dimension']}={row['value']} 表现显著低于均值 "
                f"(lift={lift}x, n={row['sample_size']}, top_rate={row['top_hit_rate']})"
            )
        else:
            continue

        deltas.append(
            {
                "action": action,
                "target_file": "memory.md" if action == "reinforce" else "preferences.md",
                "dimension": row["dimension"],
                "value": row["value"],
                "score_lift": lift,
                "sample_size": row["sample_size"],
                "rationale": rationale,
                "source": {
                    "ref": source_ref,
                    "fetched_at": fetched_at,
                },
            }
        )
    return deltas
