"""libs/recon_kit.py — Recon（侦察）领域底层防踩坑零件库。

提供：HTTP 重试抓取、多格式时间归一化、HTML/CDATA 清洗、占位符过滤、
URL/标题指纹去重、关键词匹配、以及标准「线索卡」构造器。
"""
from __future__ import annotations

import hashlib
import html
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from libs.io_kit import InputInvalid, SourceUnavailable

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/xml, text/xml, text/html, */*;q=0.8",
}

PLACEHOLDERS = {"", "暂无", "无", "N/A", "n/a", "NA", "TODO", "-", "--", "null", "None"}
_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "from",
    "isappinstalled",
}
_CN_TZ = timezone(timedelta(hours=8))


def is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    return str(value).strip() in PLACEHOLDERS


def clean_text(raw: Any, max_len: int | None = None) -> str:
    """Strip CDATA, HTML tags, entities, and collapse whitespace."""
    if raw is None:
        return ""
    text = str(raw).strip()
    text = re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if text in PLACEHOLDERS:
        return ""
    if max_len is not None and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def format_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_as_of(as_of: str | None) -> datetime:
    """Parse an optional ISO-8601 as_of clock; defaults to current UTC time."""
    if not as_of:
        return datetime.now(timezone.utc)
    raw = str(as_of).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputInvalid(f"as_of must be ISO-8601 timestamp, got: {as_of!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_datetime(raw: Any, anchor: datetime | None = None) -> datetime | None:
    """Parse RFC 2822, ISO-8601, common CN date strings, or relative CN times into UTC."""
    text = clean_text(raw)
    if not text:
        return None
    # Strip warning icons injected by legacy scripts (e.g. "⚠️ 2026-...")
    text = re.sub(r"^[^\w\d\u4e00-\u9fff]+", "", text).strip()
    if not text:
        return None

    now = (anchor or datetime.now(timezone.utc)).astimezone(_CN_TZ)

    # 1. Relative Chinese timestamps
    if text in ("刚刚", "刚才"):
        return now.astimezone(timezone.utc)
    m = re.fullmatch(r"(\d+)\s*分钟前", text)
    if m:
        return (now - timedelta(minutes=int(m.group(1)))).astimezone(timezone.utc)
    m = re.fullmatch(r"(\d+)\s*小时前", text)
    if m:
        return (now - timedelta(hours=int(m.group(1)))).astimezone(timezone.utc)
    m = re.fullmatch(r"(\d+)\s*天前", text)
    if m:
        return (now - timedelta(days=int(m.group(1)))).astimezone(timezone.utc)
    m = re.fullmatch(r"(今天|昨天)\s*(\d{1,2}):(\d{2})", text)
    if m:
        base = now if m.group(1) == "今天" else now - timedelta(days=1)
        dt = base.replace(hour=int(m.group(2)), minute=int(m.group(3)), second=0, microsecond=0)
        return dt.astimezone(timezone.utc)

    # 2. ISO-8601
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_CN_TZ)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    # 3. RFC 2822 (RSS pubDate)
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass

    # 4. Common formats
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=_CN_TZ)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue

    return None


def normalize_url(url: Any) -> str:
    raw = clean_text(url)
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme not in ("http", "https"):
        return ""
    query_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    cleaned = urllib.parse.urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path,
            urllib.parse.urlencode(query_pairs),
            "",
        )
    )
    return cleaned


def fingerprint(title: str, url: str = "") -> str:
    """Deterministic lead ID derived from normalized URL (preferred) or title."""
    norm_url = normalize_url(url)
    key = norm_url if norm_url else re.sub(r"\s+", "", clean_text(title).lower())
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"lead_{digest}"


def parse_heat_score(raw: Any) -> int | None:
    text = clean_text(raw)
    if not text:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*([万亿wWkK])?", text)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit in ("万", "w"):
        num *= 10_000
    elif unit == "亿":
        num *= 100_000_000
    elif unit == "k":
        num *= 1_000
    return int(round(num))


def match_keywords(text: str, keywords: list[str] | None) -> list[str]:
    if not keywords:
        return []
    haystack = clean_text(text).lower()
    matched: list[str] = []
    for kw in keywords:
        k = kw.strip()
        if k and k.lower() in haystack and k not in matched:
            matched.append(k)
    return matched


def fetch_url_bytes(
    url: str,
    timeout: float = 12.0,
    retries: int = 2,
    max_bytes: int = 5_000_000,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Fetch HTTP(S) bytes with bounded retries; raises SourceUnavailable on failure."""
    req_headers = dict(DEFAULT_HEADERS)
    if headers:
        req_headers.update(headers)

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise SourceUnavailable(f"response exceeds {max_bytes} bytes: {url}")
                return data
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))

    raise SourceUnavailable(f"fetch failed for {url}: {last_exc}")


def build_lead_card(
    *,
    title: str,
    url: str,
    source_name: str,
    source_key: str,
    source_ref: str,
    fetched_at: str,
    summary: str = "",
    published_at: str | None = None,
    heat_text: str = "",
    platform: str = "",
    domain: str = "",
    keywords_matched: list[str] | None = None,
) -> dict[str, Any] | None:
    """Build a canonical Lead Card; returns None if title is empty/placeholder."""
    clean_title = clean_text(title, max_len=240)
    if not clean_title:
        return None
    norm_url = normalize_url(url)
    clean_heat = clean_text(heat_text, max_len=64)
    lead: dict[str, Any] = {
        "id": fingerprint(clean_title, norm_url),
        "title": clean_title,
        "url": norm_url,
        "summary": clean_text(summary, max_len=320),
        "published_at": published_at,
        "heat": {
            "text": clean_heat,
            "score": parse_heat_score(clean_heat),
        },
        "platform": platform or source_key,
        "domain": clean_text(domain, max_len=64),
        "keywords_matched": list(keywords_matched or []),
        "source": {
            "name": clean_text(source_name) or source_key,
            "key": source_key,
            "ref": source_ref,
            "fetched_at": fetched_at,
        },
    }
    return lead


def dedupe_leads(leads: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Deterministically deduplicate leads by normalized URL and lowercase title."""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    unique: list[dict[str, Any]] = []
    deduped = 0

    for lead in leads:
        url = lead.get("url", "")
        title_key = re.sub(r"\s+", "", str(lead.get("title", "")).lower())
        if (url and url in seen_urls) or (title_key and title_key in seen_titles):
            deduped += 1
            continue
        if url:
            seen_urls.add(url)
        if title_key:
            seen_titles.add(title_key)
        unique.append(lead)

    return unique, deduped
