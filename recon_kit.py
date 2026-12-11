"""libs/recon_kit.py — Recon（侦察）领域标准能力库（仅依赖 libs.core）。

提供：带退避重试的 HTTP 抓取、订阅解析、多格式/中文相对时间转 UTC、热度数值解析、
关键词匹配、指纹去重与标准线索卡（Lead Card）构造。
"""
from __future__ import annotations

import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Any, TypedDict
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree as ET

from libs.core.errors import BudgetExceededError, InputInvalidError, SourceUnavailableError
from libs.core.text import clean_text, fingerprint, normalize_url

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}

_CN_TZ = timezone(timedelta(hours=8))
_ATOM = "{http://www.w3.org/2005/Atom}"
_RSS1 = "{http://purl.org/rss/1.0/}"
_RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_DC = "{http://purl.org/dc/elements/1.1/}"
_RSS_CONTENT = "{http://purl.org/rss/1.0/modules/content/}"
_RSS_SLASH = "{http://purl.org/rss/1.0/modules/slash/}"
_XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"


class _FeedFields(TypedDict):
    id: str | None
    title: str
    url: str
    published_at: str | None


class _FeedItem(_FeedFields, total=False):
    summary: str
    heat_text: str


def _feed_text(node: ET.Element | None) -> str:
    return unescape("".join(node.itertext())).strip() if node is not None else ""


def _feed_url(base: str, value: str) -> str:
    if not value or "\\" in value or any(char.isspace() or ord(char) < 32 for char in value):
        return ""
    try:
        url = urljoin(base, value)
        parts = urlsplit(url)
        if (
            parts.scheme in ("http", "https")
            and parts.hostname
            and parts.port != 0
            and parts.username is None
        ):
            return url
    except ValueError:
        pass
    return ""


def _feed_date(value: str) -> str | None:
    try:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            parsed = parsedate_to_datetime(value)
        return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if parsed.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


# Adapted from Easel's easel/trends/rss.py. See NOTICE.
def parse_feed(
    raw: bytes, source_url: str, *, limit: int = 500, include_metadata: bool = False
) -> list[_FeedItem]:
    """解析 RSS 2.0、RSS 1.0/RDF 或 Atom 的 XML 字节，不请求网络或读取时钟。

    用绝对 HTTP(S) source_url 和 xml:base 解析相对链接。按文档顺序
    返回最多 limit 条有标题的记录，不去重。无有效链接时 url 为空字符串，
    无源 ID 或无带时区的发布时间时相应字段为 None。时间统一为 UTC。
    include_metadata=True 时额外返回纯文本 summary 和 heat_text，
    源内容缺失时返回空字符串。
    limit 必须在 0–500 之间。无效输入抛 InputInvalidError，超出大小
    或结构上限抛 BudgetExceededError。
    """
    if not isinstance(raw, bytes):
        raise InputInvalidError("feed XML must be bytes")
    if not isinstance(source_url, str) or not _feed_url("", source_url):
        raise InputInvalidError("feed source URL must be an absolute HTTP(S) URL")
    if type(limit) is not int or not 0 <= limit <= 500:
        raise InputInvalidError("feed limit must be an integer between 0 and 500")
    if len(raw) > 2 * 1024 * 1024:
        raise BudgetExceededError("feed exceeds 2 MiB")
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", raw.replace(b"\x00", b""), re.I):
        raise InputInvalidError("feed contains a DTD or entity declaration")
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, ValueError, LookupError) as exc:
        raise InputInvalidError(f"invalid feed XML: {exc}") from exc

    stack, count = [(root, 0)], 0
    while stack:
        element, depth = stack.pop()
        count += 1
        if count > 12_000 or depth > 32:
            raise BudgetExceededError("feed exceeds the XML node or depth limit")
        stack.extend((child, depth + 1) for child in element)

    base = _feed_url(source_url, root.get(_XML_BASE, "")) or source_url
    if root.tag == _ATOM + "feed":
        entries, prefix = root.findall(_ATOM + "entry"), _ATOM
    elif root.tag == _RDF + "RDF" and root.find(_RSS1 + "channel") is not None:
        entries, prefix = root.findall(_RSS1 + "item"), _RSS1
    elif root.tag == "rss" and (channel := root.find("channel")) is not None:
        base = _feed_url(base, channel.get(_XML_BASE, "")) or base
        entries, prefix = channel.findall("item"), ""
    else:
        raise InputInvalidError("expected an RSS or Atom feed")

    items: list[_FeedItem] = []
    for entry in entries:
        if len(items) >= limit:
            break
        title = _feed_text(entry.find(prefix + "title"))
        if not title:
            continue
        entry_base = _feed_url(base, entry.get(_XML_BASE, "")) or base
        if prefix == _ATOM:
            link = ""
            for node in entry.findall(_ATOM + "link"):
                if node.get("rel", "alternate") == "alternate":
                    link_base = _feed_url(entry_base, node.get(_XML_BASE, "")) or entry_base
                    link = _feed_url(link_base, node.get("href", ""))
                    if link:
                        break
            identifier = _feed_text(entry.find(_ATOM + "id"))
            date_text = _feed_text(entry.find(_ATOM + "published")) or _feed_text(
                entry.find(_ATOM + "updated")
            )
        else:
            link = _feed_url(entry_base, _feed_text(entry.find(prefix + "link")))
            guid = entry.find("guid")
            identifier = _feed_text(guid) or entry.get(_RDF + "about", "")
            if not link and guid is not None and guid.get("isPermaLink", "true").lower() != "false":
                link = _feed_url("", identifier)
            date_text = _feed_text(entry.find("pubDate")) or _feed_text(entry.find(_DC + "date"))
        item: _FeedItem = {
            "id": identifier or None,
            "title": title,
            "url": link,
            "published_at": _feed_date(date_text),
        }
        if include_metadata:
            if prefix == _ATOM:
                summary = _feed_text(entry.find(_ATOM + "summary")) or _feed_text(
                    entry.find(_ATOM + "content")
                )
            else:
                summary = _feed_text(entry.find(_RSS_CONTENT + "encoded")) or _feed_text(
                    entry.find(prefix + "description")
                )
            comments = _feed_text(entry.find(_RSS_SLASH + "comments"))
            item["summary"] = clean_text(summary, max_len=320)
            item["heat_text"] = f"{comments} comments" if comments else ""
        items.append(item)
    return items


def parse_datetime(raw: Any, anchor: datetime | None = None) -> datetime | None:
    """解析 RFC 2822、ISO-8601、常见中文日期及相对时间（如「3小时前」）为 UTC datetime。

    Example:
        dt = parse_datetime("2小时前", anchor=parse_as_of("2026-12-10T03:00:00Z"))
    """
    text = clean_text(raw)
    if not text:
        return None
    text = re.sub(r"^[^\w\d\u4e00-\u9fff]+", "", text).strip()
    if not text:
        return None

    now = (anchor or datetime.now(timezone.utc)).astimezone(_CN_TZ)

    if text in ("刚刚", "刚才"):
        return now.astimezone(timezone.utc)
    if m := re.fullmatch(r"(\d+)\s*分钟前", text):
        return (now - timedelta(minutes=int(m.group(1)))).astimezone(timezone.utc)
    if m := re.fullmatch(r"(\d+)\s*小时前", text):
        return (now - timedelta(hours=int(m.group(1)))).astimezone(timezone.utc)
    if m := re.fullmatch(r"(\d+)\s*天前", text):
        return (now - timedelta(days=int(m.group(1)))).astimezone(timezone.utc)
    if m := re.fullmatch(r"(今天|昨天)\s*(\d{1,2}):(\d{2})", text):
        base = now if m.group(1) == "今天" else now - timedelta(days=1)
        dt = base.replace(hour=int(m.group(2)), minute=int(m.group(3)), second=0, microsecond=0)
        return dt.astimezone(timezone.utc)

    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_CN_TZ)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass

    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=_CN_TZ).astimezone(timezone.utc)
        except ValueError:
            continue

    return None


def parse_heat_score(raw: Any) -> int | None:
    """将「128万 / 3.2亿 / 42 comments」等热度文本解析为整数分值。"""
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
    """大小写不敏感、对中文友好的关键词命中列表。"""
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
    """带退避重试与字节上限的 HTTP(S) 抓取；失败抛出 SourceUnavailableError（绝不静默吞错）。

    Example:
        raw = fetch_url_bytes("https://sspai.com/feed", timeout=10.0)
    """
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
                    raise SourceUnavailableError(f"response exceeds {max_bytes} bytes: {url}")
                return data
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))

    raise SourceUnavailableError(f"fetch failed for {url}: {last_exc}")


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
    """构造标准线索卡（Lead Card）；标题为空或占位符时返回 None。"""
    clean_title = clean_text(title, max_len=240)
    if not clean_title:
        return None
    norm_url = normalize_url(url)
    clean_heat = clean_text(heat_text, max_len=64)
    return {
        "id": fingerprint(clean_title, norm_url, prefix="lead"),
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


def dedupe_leads(leads: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """按规范化 URL 与小写标题做确定性去重，返回 (去重后列表, 去重条数)。"""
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
