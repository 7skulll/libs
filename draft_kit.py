"""libs/draft_kit.py — Planner（策划 / draft）领域底层零件库。

提供：日期解析、排期幂等键、平台发布节奏与断更缺口分析、
滞留草稿检测、空档推荐、以及七维选题加权评分工具。
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta
from typing import Any

from libs.recon_kit import clean_text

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
    """Parse YYYY-MM-DD or ISO-8601 datetime string into a date; returns None on failure."""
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
    """Deterministic idempotency key for a schedule entry."""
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
    """Compute posting cadence, gap days, and upcoming scheduled counts per platform."""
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
    """Find idea/draft/scheduled items whose target date is overdue beyond anchor_date."""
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
    max_slots_per_platform: int = 3,
) -> list[dict[str, str]]:
    """Suggest conflict-free open dates for each platform within [anchor_date, anchor_date + window_days]."""
    occupied = {
        (it.get("platform"), it.get("date"))
        for it in items
        if it.get("status") in ("scheduled", "published")
    }
    slots: list[dict[str, str]] = []
    for plat in platforms:
        picked = 0
        for offset in range(1, window_days + 1):
            candidate = (anchor_date + timedelta(days=offset)).isoformat()
            if (plat, candidate) not in occupied:
                slots.append({"platform": plat, "date": candidate})
                picked += 1
                if picked >= max_slots_per_platform:
                    break
    return slots


def score_topic_seven_dims(
    scores: dict[str, float],
    weights: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Compute weighted 7-dimension topic score (0-100 scale) and tier S/A/B/C."""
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
