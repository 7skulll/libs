"""libs/draft_kit.py — Planner（策划 / draft）领域标准能力库（仅依赖 libs.core）。

提供：日期解析、幂等排期键、平台发布节奏与断更天数统计、
滞留草稿检测、无冲突空档推荐与七维选题加权评分。
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, timedelta
from typing import Any

from libs.core.text import clean_text

VALID_SCHEDULE_STATUSES = ("idea", "draft", "scheduled", "published", "cancelled")

DEFAULT_TOPIC_WEIGHTS: dict[str, float] = {
    "audience_fit": 0.20,
    "timeliness": 0.15,
    "differentiation": 0.15,
    "conversion_potential": 0.15,
    "production_feasibility": 0.15,
    "platform_fit": 0.10,
    "evergreen_value": 0.10,
}


def parse_iso_date(raw: Any) -> date | None:
    """解析 YYYY-MM-DD 或 ISO-8601 字符串为 date；无法解析返回 None。"""
    text = clean_text(raw)
    if not text:
        return None
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1))
    except ValueError:
        return None


def schedule_key(platform: str, date_str: str, title: str) -> str:
    """基于 platform + date + title 生成确定性排期幂等键（sched_<12hex>）。"""
    norm = "|".join(
        [
            clean_text(platform).lower(),
            clean_text(date_str),
            re.sub(r"\s+", "", clean_text(title).lower()),
        ]
    )
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:12]
    return f"sched_{digest}"


def compute_platform_cadence(
    items: list[dict[str, Any]],
    platforms: list[str],
    anchor_date: date,
    window_days: int = 14,
) -> list[dict[str, Any]]:
    """计算各平台最近发布日、断更天数、未来窗口已排期数与草稿积压数。"""
    window_end = anchor_date + timedelta(days=window_days)
    all_platforms = list(dict.fromkeys(list(platforms) + [it["platform"] for it in items if it.get("platform")]))

    summary: list[dict[str, Any]] = []
    for plat in all_platforms:
        plat_items = [it for it in items if it.get("platform") == plat]
        pub_dates = [
            d
            for it in plat_items
            if it.get("status") == "published" and (d := parse_iso_date(it.get("date"))) is not None
        ]
        last_pub = max(pub_dates) if pub_dates else None
        gap_days = (anchor_date - last_pub).days if last_pub is not None else None

        upcoming_scheduled = sum(
            1
            for it in plat_items
            if it.get("status") == "scheduled"
            and (d := parse_iso_date(it.get("date"))) is not None
            and anchor_date <= d <= window_end
        )
        draft_backlog = sum(1 for it in plat_items if it.get("status") in ("idea", "draft"))

        summary.append(
            {
                "platform": plat,
                "last_published_date": last_pub.isoformat() if last_pub else None,
                "days_since_last_publish": gap_days,
                "upcoming_scheduled_count": upcoming_scheduled,
                "draft_backlog_count": draft_backlog,
            }
        )
    return summary


def detect_stalled_items(
    items: list[dict[str, Any]],
    anchor_date: date,
    stale_days: int = 7,
) -> list[dict[str, Any]]:
    """识别滞留超过 stale_days 天或已过期的未发布排期项。"""
    stalled: list[dict[str, Any]] = []
    for it in items:
        if it.get("status") not in ("idea", "draft", "scheduled"):
            continue
        d = parse_iso_date(it.get("date"))
        if d is None:
            continue
        overdue = (anchor_date - d).days
        if overdue >= stale_days or (it.get("status") == "scheduled" and overdue > 0):
            stalled.append(
                {
                    "id": it["id"],
                    "title": it["title"],
                    "platform": it["platform"],
                    "date": it["date"],
                    "status": it["status"],
                    "overdue_days": overdue,
                }
            )
    stalled.sort(key=lambda x: (-x["overdue_days"], x["date"], x["id"]))
    return stalled


def recommend_open_slots(
    items: list[dict[str, Any]],
    platforms: list[str],
    anchor_date: date,
    window_days: int = 14,
    max_slots_per_platform: int | None = 3,
    *,
    include_anchor: bool = False,
) -> list[dict[str, str]]:
    """按平台输入顺序返回空档，各平台按日期升序。

    窗口由 window_days 个连续日期组成，默认从次日开始；include_anchor
    为真时从锚点当日开始。已发布和已排期的记录按日期部分占用空档。
    max_slots_per_platform 为 None 时返回全部空档。窗口或非空上限
    小于等于零时返回空列表。不修改输入。
    """
    if window_days <= 0 or (max_slots_per_platform is not None and max_slots_per_platform <= 0):
        return []

    occupied = {
        (it.get("platform"), parse_iso_date(it.get("date")))
        for it in items
        if it.get("status") in ("scheduled", "published")
    }
    slots: list[dict[str, str]] = []
    first_offset = 0 if include_anchor else 1
    for plat in platforms:
        picked = 0
        for offset in range(first_offset, first_offset + window_days):
            candidate = anchor_date + timedelta(days=offset)
            if (plat, candidate) not in occupied:
                slots.append({"platform": plat, "date": candidate.isoformat()})
                picked += 1
                if max_slots_per_platform is not None and picked >= max_slots_per_platform:
                    break
    return slots


def score_topic_seven_dims(
    scores: dict[str, float],
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """按七维权重计算选题总分（0-100）与分档（S/A/B/C）。"""
    w = dict(DEFAULT_TOPIC_WEIGHTS)
    if weights:
        w.update(weights)
    total_w = sum(w.values()) or 1.0
    weighted = sum((float(scores.get(k, 0.0)) * (wt / total_w)) for k, wt in w.items())
    total_score = round(weighted * 10.0 if weighted <= 10.0 else weighted, 2)
    if total_score >= 85:
        tier = "S"
    elif total_score >= 70:
        tier = "A"
    elif total_score >= 55:
        tier = "B"
    else:
        tier = "C"
    return {"total_score": total_score, "tier": tier}
