"""libs/core/text.py — 通用文本清洗、占位符识别、UTC 时间与确定性指纹。"""
from __future__ import annotations

import hashlib
import html
import re
import urllib.parse
from datetime import datetime, timezone
from typing import Any

from libs.core.errors import InputInvalidError

PLACEHOLDERS = {"", "暂无", "无", "N/A", "n/a", "NA", "TODO", "-", "--", "null", "None"}
BOILERPLATE_TEXTS = {"点击查看原文>", "点击查看原文", "查看全文", "阅读原文"}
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


def is_placeholder(value: Any) -> bool:
    """判断字段值是否为空或常见占位符。"""
    if value is None:
        return True
    return str(value).strip() in PLACEHOLDERS


def clean_text(raw: Any, max_len: int | None = None) -> str:
    """剥离 CDATA、HTML 标签、HTML 实体与模板废话，折叠空白字符。

    Example:
        clean_text("<p>  AI 进展 </p>", max_len=120) -> "AI 进展"
    """
    if raw is None:
        return ""
    text = str(raw).strip()
    text = re.sub(r"^\s*<!\[CDATA\[|\]\]>\s*$", "", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if text in PLACEHOLDERS or text in BOILERPLATE_TEXTS:
        return ""
    if max_len is not None and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def format_utc(dt: datetime) -> str:
    """格式化为标准 ISO-8601 UTC 字符串（YYYY-MM-DDTHH:MM:SSZ）。"""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_as_of(as_of: str | None) -> datetime:
    """解析可选 ISO-8601 锚点时钟；为空时取当前 UTC 时间。"""
    if not as_of:
        return datetime.now(timezone.utc)
    raw = str(as_of).strip()
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputInvalidError(f"as_of must be ISO-8601 timestamp, got: {as_of!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_url(url: Any) -> str:
    """规范化 HTTP(S) URL 并移除常见追踪参数（utm_* / spm / from）。"""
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
    return urllib.parse.urlunsplit(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path,
            urllib.parse.urlencode(query_pairs),
            "",
        )
    )


def fingerprint(title: str, url: str = "", prefix: str = "lead") -> str:
    """基于规范化 URL（优先）或标题生成确定性 12 位指纹 ID。"""
    norm_url = normalize_url(url)
    key = norm_url if norm_url else re.sub(r"\s+", "", clean_text(title).lower())
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"
