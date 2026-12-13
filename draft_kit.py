"""libs/draft_kit.py — Planner（策划 / draft）领域标准能力库（仅依赖 libs.core）。

提供：日期解析、幂等排期键、平台发布节奏与断更天数统计、
滞留草稿检测、无冲突空档推荐、七维选题加权评分、
离线农历公历换算（1900-2100）与定时发布队列状态机。
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from libs.core.errors import InputInvalidError
from libs.core.io import read_json, write_json
from libs.core.text import clean_text

VALID_SCHEDULE_STATUSES = ("idea", "draft", "scheduled", "published", "cancelled")
QUEUE_STATUSES = ("pending", "done", "failed", "skipped")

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


# --- 离线农历 ↔ 公历换算（1900-2100，纯标准库）---------------------------------

_LUNAR_INFO: tuple[int, ...] = (
    0x04bd8, 0x04ae0, 0x0a570, 0x054d5, 0x0d260, 0x0d950, 0x16554, 0x056a0, 0x09ad0, 0x055d2,
    0x04ae0, 0x0a5b6, 0x0a4d0, 0x0d250, 0x1d255, 0x0b540, 0x0d6a0, 0x0ada2, 0x095b0, 0x14977,
    0x04970, 0x0a4b0, 0x0b4b5, 0x06a50, 0x06d40, 0x1ab54, 0x02b60, 0x09570, 0x052f2, 0x04970,
    0x06566, 0x0d4a0, 0x0ea50, 0x06e95, 0x05ad0, 0x02b60, 0x186e3, 0x092e0, 0x1c8d7, 0x0c950,
    0x0d4a0, 0x1d8a6, 0x0b550, 0x056a0, 0x1a5b4, 0x025d0, 0x092d0, 0x0d2b2, 0x0a950, 0x0b557,
    0x06ca0, 0x0b550, 0x15355, 0x04da0, 0x0a5b0, 0x14573, 0x052b0, 0x0a9a8, 0x0e950, 0x06aa0,
    0x0aea6, 0x0ab50, 0x04b60, 0x0aae4, 0x0a570, 0x05260, 0x0f263, 0x0d950, 0x05b57, 0x056a0,
    0x096d0, 0x04dd5, 0x04ad0, 0x0a4d0, 0x0d4d4, 0x0d250, 0x0d558, 0x0b540, 0x0b6a0, 0x195a6,
    0x095b0, 0x049b0, 0x0a974, 0x0a4b0, 0x0b27a, 0x06a50, 0x06d40, 0x0af46, 0x0ab60, 0x09570,
    0x04af5, 0x04970, 0x064b0, 0x074a3, 0x0ea50, 0x06b58, 0x055c0, 0x0ab60, 0x096d5, 0x092e0,
    0x0c960, 0x0d954, 0x0d4a0, 0x0da50, 0x07552, 0x056a0, 0x0abb7, 0x025d0, 0x092d0, 0x0cab5,
    0x0a950, 0x0b4a0, 0x0baa4, 0x0ad50, 0x055d9, 0x04ba0, 0x0a5b0, 0x15176, 0x052b0, 0x0a930,
    0x07954, 0x06aa0, 0x0ad50, 0x05b52, 0x04b60, 0x0a6e6, 0x0a4e0, 0x0d260, 0x0ea65, 0x0d530,
    0x05aa0, 0x076a3, 0x096d0, 0x04afb, 0x04ad0, 0x0a4d0, 0x1d0b6, 0x0d250, 0x0d520, 0x0dd45,
    0x0b5a0, 0x056d0, 0x055b2, 0x049b0, 0x0a577, 0x0a4b0, 0x0aa50, 0x1b255, 0x06d20, 0x0ada0,
    0x14b63, 0x09370, 0x049f8, 0x04970, 0x064b0, 0x168a6, 0x0ea50, 0x06b20, 0x1a6c4, 0x0aae0,
    0x0a2e0, 0x0d2e3, 0x0c960, 0x0d557, 0x0d4a0, 0x0da50, 0x05d55, 0x056a0, 0x0a6d0, 0x055d4,
    0x052d0, 0x0a9b8, 0x0a950, 0x0b4a0, 0x0b6a6, 0x0ad50, 0x055a0, 0x0aba4, 0x0a5b0, 0x052b0,
    0x0b273, 0x06930, 0x07337, 0x06aa0, 0x0ad50, 0x14b55, 0x04b60, 0x0a570, 0x054e4, 0x0d160,
    0x0e968, 0x0d520, 0x0daa0, 0x16aa6, 0x056d0, 0x04ae0, 0x0a9d4, 0x0a2d0, 0x0d150, 0x0f252,
    0x0d520,
)
_LUNAR_BASE_YEAR = 1900
_LUNAR_MAX_YEAR = 2100
_LUNAR_BASE_DATE = date(1900, 1, 31)

LUNAR_FESTIVALS: dict[str, tuple[int, int, int] | None] = {
    "春节": (1, 1, 0),
    "元宵": (1, 15, 0),
    "龙抬头": (2, 2, 0),
    "端午": (5, 5, 0),
    "七夕": (7, 7, 0),
    "中元": (7, 15, 0),
    "中秋": (8, 15, 0),
    "重阳": (9, 9, 0),
    "腊八": (12, 8, -1),
    "小年": (12, 23, -1),
    "除夕": None,
}


def _lunar_info(year: int) -> int:
    if type(year) is not int or not _LUNAR_BASE_YEAR <= year <= _LUNAR_MAX_YEAR:
        raise InputInvalidError(
            f"lunar year must be an integer within {_LUNAR_BASE_YEAR}-{_LUNAR_MAX_YEAR}, got {year!r}"
        )
    return _LUNAR_INFO[year - _LUNAR_BASE_YEAR]


def _lunar_leap_month(year: int) -> int:
    return _lunar_info(year) & 0xF


def _lunar_leap_days(year: int) -> int:
    if _lunar_leap_month(year):
        return 30 if (_lunar_info(year) & 0x10000) else 29
    return 0


def _lunar_month_days(year: int, month: int) -> int:
    return 30 if (_lunar_info(year) & (0x10000 >> month)) else 29


def _lunar_year_days(year: int) -> int:
    return sum(_lunar_month_days(year, m) for m in range(1, 13)) + _lunar_leap_days(year)


def _lunar_months_of(year: int) -> list[tuple[int, bool, int]]:
    leap = _lunar_leap_month(year)
    seq: list[tuple[int, bool, int]] = []
    for m in range(1, 13):
        seq.append((m, False, _lunar_month_days(year, m)))
        if m == leap:
            seq.append((m, True, _lunar_leap_days(year)))
    return seq


def lunar_to_solar(year: int, month: int, day: int, *, is_leap: bool = False) -> date:
    """将 1900-2100 范围内的农历日期换算为公历 ``date``，纯计算无 I/O。"""
    _lunar_info(year)
    if type(month) is not int or not 1 <= month <= 12:
        raise InputInvalidError(f"lunar month must be 1..12, got {month!r}")
    if type(day) is not int or day < 1:
        raise InputInvalidError(f"lunar day must be a positive integer, got {day!r}")
    if is_leap and _lunar_leap_month(year) != month:
        raise InputInvalidError(f"lunar year {year} does not have leap month {month}")
    offset = sum(_lunar_year_days(y) for y in range(_LUNAR_BASE_YEAR, year))
    for m, lp, days_in_month in _lunar_months_of(year):
        if m == month and lp == is_leap:
            if not 1 <= day <= days_in_month:
                raise InputInvalidError(
                    f"lunar {year}-{'leap' if lp else ''}{m} has {days_in_month} days, got {day}"
                )
            return _LUNAR_BASE_DATE + timedelta(days=offset + day - 1)
        offset += days_in_month
    raise InputInvalidError(f"invalid lunar date: {year}-{month}-{day} (is_leap={is_leap})")


def solar_to_lunar(solar_date: date) -> tuple[int, int, int, bool]:
    """将公历 ``date``（1900-01-31 至 2100-12-31）换算为 ``(年, 月, 日, 是否闰月)``。"""
    if not isinstance(solar_date, date) or isinstance(solar_date, datetime):
        raise InputInvalidError("solar_date must be a datetime.date instance")
    if solar_date < _LUNAR_BASE_DATE or solar_date > date(_LUNAR_MAX_YEAR, 12, 31):
        raise InputInvalidError(f"solar_date out of supported range: {solar_date}")
    offset = (solar_date - _LUNAR_BASE_DATE).days
    year = _LUNAR_BASE_YEAR
    while year <= _LUNAR_MAX_YEAR:
        yd = _lunar_year_days(year)
        if offset < yd:
            break
        offset -= yd
        year += 1
    for m, lp, days_in_month in _lunar_months_of(year):
        if offset < days_in_month:
            return (year, m, offset + 1, lp)
        offset -= days_in_month
    raise InputInvalidError(f"failed to convert solar_date: {solar_date}")


def lunar_festival_date(name: str, solar_year: int) -> date:
    """计算常见中国传统农历节日（``LUNAR_FESTIVALS``）在指定公历年的公历日期。"""
    if not isinstance(name, str) or name not in LUNAR_FESTIVALS:
        raise InputInvalidError(f"unknown lunar festival: {name!r}")
    if name == "除夕":
        return lunar_to_solar(solar_year, 1, 1) - timedelta(days=1)
    spec = LUNAR_FESTIVALS[name]
    assert spec is not None
    month, day, year_offset = spec
    return lunar_to_solar(solar_year + year_offset, month, day)


# --- 定时发布队列状态机（基于原子 JSON 持久化）-----------------------------------

def _parse_queue_datetime(raw: datetime | str) -> datetime:
    if isinstance(raw, datetime):
        return raw.replace(tzinfo=None)
    if not isinstance(raw, str):
        raise InputInvalidError("publish_at must be a datetime or ISO-like string")
    text = raw.strip().replace("/", "-").replace("T", " ")
    if not text:
        raise InputInvalidError("publish_at cannot be empty")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise InputInvalidError(f"invalid publish_at format: {raw!r}; expected YYYY-MM-DD[ HH:MM[:SS]]")


class PublishQueue:
    """基于本地 JSON 的定时发布队列（入队、按显式时刻筛选到期项、状态流转）。

    副作用：通过 ``libs.core.write_json`` 原子读写调用方指定的 ``path``；不执行外部发布或读取系统时钟。
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"items": [], "next_id": 1}
        data = read_json(self.path)
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise InputInvalidError(f"corrupt publish queue file: {self.path}")
        if type(data.get("next_id")) is not int or data["next_id"] < 1:
            data["next_id"] = max((int(it.get("id", 0)) for it in data["items"]), default=0) + 1
        return data

    def _save(self, data: dict[str, Any]) -> None:
        write_json(self.path, data)

    def add(
        self,
        publish_at: datetime | str,
        platform: str,
        content: str,
        *,
        title: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """新增一条待发布排期项并原子落盘。"""
        dt = _parse_queue_datetime(publish_at)
        plat = clean_text(platform)
        body = clean_text(content)
        if not plat or not body:
            raise InputInvalidError("platform and content must be non-empty")
        data = self._load()
        item = {
            "id": data["next_id"],
            "publish_at": dt.strftime("%Y-%m-%d %H:%M"),
            "platform": plat,
            "content": body,
            "title": clean_text(title),
            "status": "pending",
            "note": clean_text(note),
        }
        data["items"].append(item)
        data["next_id"] += 1
        self._save(data)
        return dict(item)

    def list_items(
        self,
        *,
        status: str | None = None,
        platform: str | None = None,
    ) -> list[dict[str, Any]]:
        """按 ``(publish_at, id)`` 升序返回队列条目，可按状态或平台过滤。"""
        if status is not None and status not in QUEUE_STATUSES:
            raise InputInvalidError(f"unknown queue status: {status!r}")
        data = self._load()
        items = list(data["items"])
        if status is not None:
            items = [it for it in items if it.get("status") == status]
        if platform is not None:
            plat = clean_text(platform)
            items = [it for it in items if it.get("platform") == plat]
        items.sort(key=lambda it: (str(it.get("publish_at", "")), int(it.get("id", 0))))
        return [dict(it) for it in items]

    def due_items(self, now: datetime | str) -> list[dict[str, Any]]:
        """筛选 ``status == 'pending'`` 且 ``publish_at <= now`` 的到期条目（不修改文件）。"""
        now_dt = _parse_queue_datetime(now)
        due: list[dict[str, Any]] = []
        for it in self.list_items(status="pending"):
            if _parse_queue_datetime(it["publish_at"]) <= now_dt:
                due.append(it)
        return due

    def mark(self, item_id: int, status: str, *, note: str | None = None) -> dict[str, Any]:
        """更新指定条目的状态（``pending`` / ``done`` / ``failed`` / ``skipped``）并原子落盘。"""
        if type(item_id) is not int or item_id < 1:
            raise InputInvalidError("item_id must be a positive integer")
        if status not in QUEUE_STATUSES:
            raise InputInvalidError(f"unknown queue status: {status!r}")
        data = self._load()
        for it in data["items"]:
            if it.get("id") == item_id:
                it["status"] = status
                if note is not None:
                    it["note"] = clean_text(note)
                self._save(data)
                return dict(it)
        raise InputInvalidError(f"queue item not found: {item_id}")
