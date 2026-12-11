"""libs/review_kit.py — Reviewer（复盘 / review）领域标准能力库（仅依赖标准库/libs.core）。

提供：安全统计原语（safe_div / mean / median / coverage / pct_change）、
互动综合分、Top N% 爆款划分、多维 Lift 归因表与画像增量候选提取。
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Literal, Sequence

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
    """安全除法：分母为 0 或任一参数为 None 时返回 default。"""
    if numerator is None or denominator is None or denominator == 0:
        return default
    return numerator / denominator


def clean_numbers(values: Iterable[float | None]) -> list[float]:
    """过滤 None / bool / NaN，返回可计算浮点数列表。"""
    out: list[float] = []
    for v in values:
        if isinstance(v, (int, float)) and not isinstance(v, bool) and not math.isnan(v):
            out.append(float(v))
    return out


def mean(values: Iterable[float | None]) -> float | None:
    """忽略缺失值的算术均值；无有效样本返回 None。"""
    xs = clean_numbers(values)
    r = safe_div(sum(xs), len(xs))
    return round(r, 4) if r is not None else None


def median(values: Iterable[float | None]) -> float | None:
    """忽略缺失值的中位数；无有效样本返回 None。"""
    xs = sorted(clean_numbers(values))
    n = len(xs)
    if n == 0:
        return None
    mid = n // 2
    val = xs[mid] if n % 2 == 1 else (xs[mid - 1] + xs[mid]) / 2.0
    return round(val, 4)


def coverage(values: Sequence[float | None]) -> float | None:
    """计算指标有效值覆盖率（0~1）。"""
    if not values:
        return None
    r = safe_div(len(clean_numbers(values)), len(values))
    return round(r, 4) if r is not None else None


def pct_change(current: float | None, previous: float | None) -> float | None:
    """计算环比/同比变化百分比；基数为 0/None 返回 None。"""
    if current is None or previous is None or previous == 0:
        return None
    return round(((current - previous) / previous) * 100.0, 2)


def engagement_score(
    record: dict[str, Any],
    weights: dict[str, float] | None = None,
) -> float | None:
    """计算加权互动综合分；全部数值指标缺失时返回 None。"""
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


def engagement_rate(
    interactions: float | None,
    denominator: float | None,
    *,
    as_percent: bool = False,
) -> float | None:
    """用调用方选择的触达、曝光或播放量计算互动率。

    任一输入缺失、非有限或为负，或者分母为零时返回 None。
    默认返回比例，as_percent=True 时返回百分数。结果不舍入。
    """
    if interactions is None or denominator is None:
        return None
    if not math.isfinite(interactions) or not math.isfinite(denominator):
        return None
    if interactions < 0 or denominator <= 0:
        return None
    return interactions / denominator * (100 if as_percent else 1)


def split_top_group(
    scored_records: list[dict[str, Any]],
    top_ratio: float = 0.2,
    *,
    rounding: Literal["ceil", "nearest"] = "ceil",
    preserve_input_ties: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float]:
    """按 _score 降序划分为 Top 组、普通组及 Top 最低分。

    默认用向上取整计算 Top 条数；nearest 使用 Python round（半数取偶）。
    有记录时至少取一条。同分默认按 ID 和标题排序，启用 preserve_input_ties
    时保持同分记录的输入顺序。不修改输入。
    """
    if rounding not in ("ceil", "nearest"):
        raise ValueError(f"unsupported rounding mode: {rounding!r}")
    if not scored_records:
        return [], [], 0.0
    if preserve_input_ties:
        ordered = sorted(scored_records, key=lambda record: -float(record["_score"]))
    else:
        ordered = sorted(
            scored_records,
            key=lambda r: (-float(r["_score"]), str(r.get("id", "")), str(r.get("title", ""))),
        )
    target = len(ordered) * top_ratio
    top_n = max(1, round(target) if rounding == "nearest" else math.ceil(target))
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
    """计算各维度取值的均值、爆款率和相对全局均值的 Lift。

    支持单值与列表标签，同一条记录对同一取值只计一次。
    """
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
            for key in dict.fromkeys(str(value).strip() for value in vals):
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
    """将显著高/低 Lift 维度提取为可回流到账号画像的 reinforce / avoid 信号。"""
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
