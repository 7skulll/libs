"""libs/recon_kit.py — Recon（侦察）领域标准能力库（仅依赖 libs.core）。

提供：带退避重试的 HTTP 抓取、多格式/中文相对时间转 UTC、热度数值解析、
RSS/Atom 解析与中转源机构校验、热榜 JSON 统一解析、排名爬坡分与跨平台共振计算、
原稿级出处归并与权威佐证核验、关键词匹配、指纹去重与标准线索卡（Lead Card）构造。
"""
from __future__ import annotations

import hashlib
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Any, Sequence, TypedDict

from libs.core.errors import BudgetExceededError, InputInvalidError, SourceUnavailableError
from libs.core.text import (
    canonical_link_key,
    clean_text,
    fingerprint,
    format_utc,
    host_identity,
    normalize_url,
)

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
        url = urllib.parse.urljoin(base, value)
        parts = urllib.parse.urlsplit(url)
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


# ---------------------------------------------------------------------------
# RSS / Atom XML 解析与中转源发布机构校验
# ---------------------------------------------------------------------------

def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[1].lower() if "}" in tag else tag.lower()


def _xml_child_text(elem: ET.Element, *names: str) -> str:
    wanted = {name.lower() for name in names}
    for child in elem:
        if _xml_local_name(child.tag) in wanted:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _xml_atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in entry:
        if _xml_local_name(child.tag) == "link":
            href = (child.attrib.get("href") or "").strip()
            rel = (child.attrib.get("rel") or "alternate").lower()
            if href:
                if rel == "alternate":
                    return href
                if not fallback:
                    fallback = href
            elif child.text and child.text.strip() and not fallback:
                fallback = child.text.strip()
    return fallback


def _xml_canonical_origin_url(elem: ET.Element) -> str:
    for child in elem:
        name = _xml_local_name(child.tag)
        if name == "source":
            url = (child.attrib.get("url") or "").strip()
            if url.startswith(("http://", "https://")):
                return normalize_url(url)
        elif name == "link":
            rel = (child.attrib.get("rel") or "").lower()
            href = (child.attrib.get("href") or "").strip()
            if rel in ("via", "canonical", "original") and href.startswith(("http://", "https://")):
                return normalize_url(href)
        elif name in ("origlink", "original_url", "canonical"):
            text = "".join(child.itertext()).strip()
            if text.startswith(("http://", "https://")):
                return normalize_url(text)
    return ""


def _parse_utc_iso(raw: Any) -> str | None:
    dt = parse_datetime(raw)
    return format_utc(dt) if dt is not None else None


def parse_feed_xml(
    xml_text: str,
    *,
    publisher_domain: str | None = None,
    max_title_len: int = 240,
    max_summary_len: int = 360,
) -> list[dict[str, Any]]:
    """解析 RSS 2.0、Atom 或 RDF/RSS 1.0 XML 为标准条目字典列表。

    输入：
        - ``xml_text``：XML 原文字符串。
        - ``publisher_domain``：可选发布机构域名（如 ``"cctv.com"``）；配置后仅保留
          ``canonical_origin_url``（优先）或 ``url`` 归属该域名的条目，用于屏蔽中转源混入的第三方稿件。
    输出：条目列表，每条含 ``external_id``、``title``、``original_url``、``url``、
        ``canonical_origin_url``、``summary``、``author``、``published_at``（UTC ISO-8601 或 ``None``）。
    副作用：无（纯计算）。
    失败：响应为 HTML（常见于 WAF/登录页拦截）抛 ``SourceUnavailableError``；XML 语法错误抛 ``InputInvalidError``。
    """
    cleaned_xml = (xml_text or "").lstrip("\ufeff \t\r\n")
    head = cleaned_xml[:200].lower()
    if head.startswith("<!doctype html") or head.startswith("<html"):
        raise SourceUnavailableError(
            "feed response is HTML instead of RSS/Atom (likely blocked by WAF or login page)"
        )
    if not cleaned_xml:
        raise InputInvalidError("feed XML is empty")
    try:
        root = ET.fromstring(cleaned_xml)
    except ET.ParseError as exc:
        raise InputInvalidError(f"invalid RSS/Atom XML: {exc}") from exc

    expected_host = host_identity(publisher_domain) if publisher_domain else ""
    root_tag = _xml_local_name(root.tag)
    items: list[dict[str, Any]] = []

    def _matches_publisher(norm_url: str, canonical_origin: str) -> bool:
        if not expected_host:
            return True
        if canonical_origin:
            return host_identity(canonical_origin) == expected_host
        return host_identity(norm_url) == expected_host

    if root_tag == "feed":
        for entry in root:
            if _xml_local_name(entry.tag) != "entry":
                continue
            title = clean_text(_xml_child_text(entry, "title"), max_len=max_title_len)
            link = _xml_atom_link(entry)
            external_id = _xml_child_text(entry, "id")
            summary = clean_text(_xml_child_text(entry, "summary", "content"), max_len=max_summary_len)
            published = _parse_utc_iso(_xml_child_text(entry, "published", "updated", "date"))
            author = ""
            for child in entry:
                if _xml_local_name(child.tag) == "author":
                    author = clean_text(
                        _xml_child_text(child, "name") or "".join(child.itertext()),
                        max_len=80,
                    )
                    break
            if not link and external_id.startswith(("http://", "https://")):
                link = external_id
            if not title and not link:
                continue
            norm_url = normalize_url(link) if link else (f"atom:{external_id}" if external_id else "")
            canonical_origin = _xml_canonical_origin_url(entry)
            if not _matches_publisher(norm_url, canonical_origin):
                continue
            items.append(
                {
                    "external_id": external_id,
                    "title": title or link,
                    "original_url": link or norm_url,
                    "url": norm_url,
                    "canonical_origin_url": canonical_origin,
                    "summary": summary,
                    "author": author,
                    "published_at": published,
                }
            )
        return items

    for elem in root.iter():
        if _xml_local_name(elem.tag) != "item":
            continue
        title = clean_text(_xml_child_text(elem, "title"), max_len=max_title_len)
        link = _xml_child_text(elem, "link")
        external_id = _xml_child_text(elem, "guid", "id")
        summary = clean_text(
            _xml_child_text(elem, "description", "encoded", "summary"),
            max_len=max_summary_len,
        )
        author = clean_text(_xml_child_text(elem, "author", "creator"), max_len=80)
        published = _parse_utc_iso(
            _xml_child_text(elem, "pubdate", "date", "published", "updated")
        )
        if not link and external_id.startswith(("http://", "https://")):
            link = external_id
        if not title and not link:
            continue
        norm_url = normalize_url(link) if link else (f"rss:{external_id}" if external_id else "")
        canonical_origin = _xml_canonical_origin_url(elem)
        if not _matches_publisher(norm_url, canonical_origin):
            continue
        items.append(
            {
                "external_id": external_id,
                "title": title or link,
                "original_url": link or norm_url,
                "url": norm_url,
                "canonical_origin_url": canonical_origin,
                "summary": summary,
                "author": author,
                "published_at": published,
            }
        )
    return items


# ---------------------------------------------------------------------------
# 热榜 JSON 统一解析（DailyHotApi / NewsNow / 常见嵌套榜单）
# ---------------------------------------------------------------------------

_HB_TITLE_KEYS = ("title", "name", "word", "keyword", "query")
_HB_URL_KEYS = ("url", "link", "mobileUrl", "mobile_url", "shareUrl", "share_url", "href")
_HB_HOT_KEYS = ("hot", "hotValue", "hot_value", "heat", "score", "hotScore", "hot_score", "num", "info")
_HB_RANK_KEYS = ("rank", "rank_pos", "rankPos", "position", "index", "order")
_HB_SUMMARY_KEYS = ("summary", "desc", "description", "digest", "excerpt")
_HB_AUTHOR_KEYS = ("author", "site", "owner", "source_name")
_HB_TIME_KEYS = ("published_at", "publishedAt", "time", "timestamp", "created_at", "createdAt")
_HB_LIST_CONTAINERS = ("data", "items", "list", "word_list", "words", "result", "results", "trending")
_HB_ERROR_CODE_KEYS = ("code", "status", "statusCode", "errno", "error_code")
_HB_SUCCESS_CODES = {0, 200, "0", "200", "ok", "success", "true"}
_HB_ERROR_MSG_KEYS = ("msg", "message", "error", "errorMessage", "errmsg")
_HB_HOT_FLOAT_RE = re.compile(r"-?\d+(?:\.\d+)?")
_HB_HOT_UNITS = {"万": 1e4, "w": 1e4, "W": 1e4, "亿": 1e8, "k": 1e3, "K": 1e3}


def _parse_hot_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        try:
            val = float(raw)
        except OverflowError:
            return None
        return val if math.isfinite(val) else None
    text = str(raw).strip().replace(",", "").replace("，", "").replace(" ", "")
    if not text:
        return None
    m = _HB_HOT_FLOAT_RE.search(text)
    if m is None:
        return None
    val = float(m.group(0))
    unit = text[m.end() : m.end() + 1]
    val *= _HB_HOT_UNITS.get(unit, 1.0)
    return val if math.isfinite(val) else None


def _hb_first_text(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return str(value)
    return ""


def _hb_first_hot(row: dict[str, Any]) -> Any:
    for key in _HB_HOT_KEYS:
        if key in row and row[key] not in (None, ""):
            return row[key]
    extra = row.get("extra")
    if isinstance(extra, dict):
        for key in _HB_HOT_KEYS:
            if key in extra and extra[key] not in (None, ""):
                return extra[key]
    return None


def _hb_parse_timestamp(raw: Any) -> str | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        if stripped.isdigit() and len(stripped) in (10, 13):
            raw = int(stripped)
        else:
            return _parse_utc_iso(stripped)
    if isinstance(raw, (int, float)):
        try:
            seconds = float(raw)
            if seconds > 1e12:
                seconds /= 1000.0
            if seconds <= 0:
                return None
            ts = datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return format_utc(ts)
    return _parse_utc_iso(str(raw))


def _hb_first_timestamp(row: dict[str, Any]) -> str | None:
    for key in _HB_TIME_KEYS:
        parsed = _hb_parse_timestamp(row.get(key))
        if parsed is not None:
            return parsed
    extra = row.get("extra")
    if isinstance(extra, dict):
        for key in _HB_TIME_KEYS:
            parsed = _hb_parse_timestamp(extra.get(key))
            if parsed is not None:
                return parsed
    return None


def _hb_payload_error_message(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in (*_HB_ERROR_CODE_KEYS, "success"):
        if key not in payload:
            continue
        value = payload.get(key)
        if key == "status" and value == "cache":
            continue
        if value is None or isinstance(value, (dict, list)):
            continue
        if isinstance(value, bool):
            if value:
                continue
        elif (value.strip().lower() if isinstance(value, str) else value) in _HB_SUCCESS_CODES:
            continue
        detail = ""
        for msg_key in _HB_ERROR_MSG_KEYS:
            msg = payload.get(msg_key)
            if isinstance(msg, str) and msg.strip():
                detail = msg.strip()
                break
        return f"{key}={value}" + (f" ({detail})" if detail else "")
    return None


def _hb_collect_rows(payload: Any) -> list[Any] | None:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        error = _hb_payload_error_message(payload)
        if error is not None:
            raise SourceUnavailableError(f"hotboard payload returned business error: {error}")
        for container in _HB_LIST_CONTAINERS:
            rows = _hb_collect_rows(payload.get(container))
            if rows is not None:
                return rows
    return None


def hotboard_item_key(url: str, title: str) -> str:
    """生成热榜词条的跨次刷新稳定标识键。

    输入：条目 URL（可为空）与标题。
    输出：优先返回规范化原稿链接键；无有效链接时返回 ``hb:<16hex>``。
    副作用：无（纯计算）。
    """
    key = canonical_link_key(url) if url else ""
    if key and "://" in key:
        return key
    digest = hashlib.sha1(re.sub(r"\s+", "", title).encode("utf-8")).hexdigest()[:16]
    return f"hb:{digest}"


def parse_hotboard_payload(
    payload: Any,
    *,
    max_title_len: int = 240,
    max_summary_len: int = 360,
) -> list[dict[str, Any]]:
    """将 DailyHotApi、NewsNow 及常见热榜 JSON 归一为标准榜单条目列表。

    三类边界明确区分：
    - 业务错误码（HTTP 200 但 ``code`` 非成功值或 ``success=false``）→ 抛 ``SourceUnavailableError``；
    - 不可识别结构，或条目均缺少有效标题与链接 → 抛 ``InputInvalidError``；
    - 可识别的合法空榜（如 ``{"data": []}``）→ 返回空列表 ``[]``；
    - 缺失热度字段保留 ``None``，绝不补 0。

    输入：已反序列化的 JSON 对象（dict 或 list）。
    输出：去重后的字典列表，每条含 ``item_key``、``title``、``url``、``rank_pos``、
        ``hot_value``（float | None）、``summary``、``author``、``published_at``（UTC ISO-8601 | None）。
    副作用：无（纯计算）。
    """
    rows = _hb_collect_rows(payload)
    if rows is None:
        raise InputInvalidError("unrecognized hotboard payload structure (no list container found)")

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            continue
        title = clean_text(_hb_first_text(row, _HB_TITLE_KEYS), max_len=max_title_len)
        raw_url = _hb_first_text(row, _HB_URL_KEYS)
        url = normalize_url(raw_url) if raw_url.startswith(("http://", "https://")) else ""
        if not title and not url:
            continue
        key = hotboard_item_key(url, title)
        if key in seen:
            continue
        seen.add(key)

        rank_raw = _hb_first_text(row, _HB_RANK_KEYS)
        try:
            rank_pos = int(float(rank_raw)) if rank_raw else index
        except (ValueError, OverflowError):
            rank_pos = index
        if not 0 < rank_pos < 2**63:
            rank_pos = index

        items.append(
            {
                "item_key": key,
                "title": title or url,
                "url": url,
                "rank_pos": rank_pos,
                "hot_value": _parse_hot_float(_hb_first_hot(row)),
                "summary": clean_text(_hb_first_text(row, _HB_SUMMARY_KEYS), max_len=max_summary_len),
                "author": clean_text(_hb_first_text(row, _HB_AUTHOR_KEYS), max_len=80),
                "published_at": _hb_first_timestamp(row),
            }
        )
    if rows and not items:
        raise InputInvalidError("hotboard rows present but none contain a valid title or url")
    return items


# ---------------------------------------------------------------------------
# 热榜爬坡分（Velocity）与跨平台共振（Resonance）
# ---------------------------------------------------------------------------

_TITLE_TOKEN_RE = re.compile(r"[A-Za-z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,}")
_DEFAULT_STOP_TOKENS = frozenset(
    {
        "的", "了", "和", "与", "在", "是", "有", "个", "上", "下", "中", "将", "为",
        "被", "对", "到", "从", "以及", "如何", "为什么", "什么", "最新", "发布",
        "上线", "支持", "视频", "the", "and", "for", "with", "from", "that", "this",
        "into", "your", "new",
    }
)


def platform_key(entry_url: str, platform: str = "") -> str:
    """推导榜单/来源的稳定平台标识（显式 ``platform`` 优先，兼容 NewsNow ``/api/s?id=...``）。

    输入：入口地址 ``entry_url`` 与可选显式平台名 ``platform``。
    输出：小写平台标识字符串；无法推导时返回空字符串。
    副作用：无（纯计算）。
    """
    explicit = clean_text(platform).lower()
    inferred = host_identity(entry_url)
    if explicit and explicit != inferred:
        return explicit
    try:
        parts = urllib.parse.urlsplit(entry_url or "")
    except ValueError:
        return inferred
    if parts.path.rstrip("/") == "/api/s":
        source_ids = urllib.parse.parse_qs(parts.query).get("id")
        if source_ids:
            return f"newsnow:{source_ids[0].lower()}"
    return inferred


def tokenize_title(title: str, *, extra_stop_tokens: set[str] | None = None) -> set[str]:
    """将中英文标题切分为透明词元集合（中文长短语自动展开为 2-gram），用于跨平台相似度匹配。

    输入：标题文本及可选额外停用词集合。
    输出：小写词元集合。
    副作用：无（纯计算）。
    """
    stops = _DEFAULT_STOP_TOKENS if not extra_stop_tokens else (_DEFAULT_STOP_TOKENS | extra_stop_tokens)
    tokens: set[str] = set()
    for match in _TITLE_TOKEN_RE.findall(clean_text(title).lower()):
        if len(match) < 2 or match in stops:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", match) and len(match) > 3:
            for idx in range(len(match) - 1):
                bg = match[idx : idx + 2]
                if bg not in stops:
                    tokens.add(bg)
        else:
            tokens.add(match)
    return tokens


def compute_rank_velocity(
    history: Sequence[tuple[str, int]],
    *,
    now: datetime,
    window_minutes: int = 30,
    new_entry_score: float = 30.0,
    points_per_rank: float = 5.0,
    max_score: float = 100.0,
) -> dict[str, Any]:
    """根据排名快照序列计算窗口内爬坡分（仅使用 ``window_minutes`` 内的可比快照）。

    口径：
    - 最新快照距 ``now`` 超过 ``window_minutes`` → 记 0 分；
    - 窗口内有更早快照：取窗口内最早快照与最新快照之差 ``delta = prev - latest``，
      上升计 ``min(max_score, delta * points_per_rank)``，持平或下滑计 0；
    - 窗口内无更早快照、但历史上有更早快照 → 缺少可比基准，记 0 分；
    - 历史上从未出现且最新快照在窗口内 → 首次上榜，记 ``new_entry_score``。

    输入：按时间升序排列的 ``[(iso_timestamp, rank_pos), ...]``、锚点时间 ``now``（UTC）与窗口参数。
    输出：含 ``score``、``rank_delta``、``window_minutes``、``is_new_entry``、``latest_rank``、
        ``captured_at``、``explanation`` 的字典。
    副作用：无（纯计算）。
    失败：``window_minutes <= 0`` 抛 ``InputInvalidError``。
    """
    if window_minutes <= 0:
        raise InputInvalidError(f"window_minutes must be > 0, got {window_minutes}")
    anchor = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    empty: dict[str, Any] = {
        "score": 0.0,
        "rank_delta": 0,
        "window_minutes": None,
        "is_new_entry": False,
        "latest_rank": None,
        "captured_at": None,
        "explanation": "暂无排名快照",
    }
    if not history:
        return empty

    snapshots: list[tuple[datetime, int, str]] = []
    for raw_ts, rank in history:
        dt = parse_datetime(raw_ts)
        if dt is not None and dt <= anchor:
            snapshots.append((dt, int(rank), raw_ts))
    if not snapshots:
        return empty
    snapshots.sort(key=lambda item: item[0])

    latest_at, latest_rank, latest_raw = snapshots[-1]
    window_floor = latest_at - timedelta(minutes=window_minutes)
    if latest_at < anchor - timedelta(minutes=window_minutes):
        return {
            **empty,
            "latest_rank": latest_rank,
            "captured_at": latest_raw,
            "explanation": "最新快照已超过爬坡窗口，暂无实时爬坡证据",
        }

    has_earlier = snapshots[0][0] < latest_at
    previous = next((sample for sample in snapshots if window_floor <= sample[0] < latest_at), None)
    if previous is None:
        if has_earlier:
            return {
                "score": 0.0,
                "rank_delta": 0,
                "window_minutes": None,
                "is_new_entry": False,
                "latest_rank": latest_rank,
                "captured_at": latest_raw,
                "explanation": (
                    f"最近 {window_minutes} 分钟内没有可比快照，"
                    f"上次采集距今已超过 {window_minutes} 分钟，无法计算爬坡"
                ),
            }
        age_minutes = max(0.0, (anchor - latest_at).total_seconds() / 60.0)
        is_new = age_minutes <= window_minutes
        return {
            "score": float(new_entry_score) if is_new else 0.0,
            "rank_delta": 0,
            "window_minutes": round(age_minutes, 1),
            "is_new_entry": is_new,
            "latest_rank": latest_rank,
            "captured_at": latest_raw,
            "explanation": (
                f"首次上榜（距今 {age_minutes:.0f} 分钟）"
                if is_new
                else "首次上榜，但已超过爬坡窗口，暂无爬坡证据"
            ),
        }

    previous_at, previous_rank, _ = previous
    elapsed = max(0.1, (latest_at - previous_at).total_seconds() / 60.0)
    delta = previous_rank - latest_rank
    score = float(min(max_score, delta * points_per_rank)) if delta > 0 else 0.0
    if delta > 0:
        explanation = f"{elapsed:.0f} 分钟内从第 {previous_rank} 位升至第 {latest_rank} 位"
    elif delta == 0:
        explanation = f"{elapsed:.0f} 分钟内排名持平（第 {latest_rank} 位）"
    else:
        explanation = f"{elapsed:.0f} 分钟内从第 {previous_rank} 位降至第 {latest_rank} 位"
    return {
        "score": score,
        "rank_delta": delta,
        "window_minutes": round(elapsed, 1),
        "is_new_entry": False,
        "latest_rank": latest_rank,
        "captured_at": latest_raw,
        "explanation": explanation,
    }


def compute_cross_platform_resonance(
    items: Sequence[dict[str, Any]],
    *,
    points_per_extra_platform: float = 40.0,
    max_score: float = 100.0,
) -> dict[Any, dict[str, Any]]:
    """按独立平台统计热点条目的跨平台共振度（同平台多镜像只计 1 个平台）。

    输入：条目列表，每条需含 ``id``、``title``，以及 ``platform``（或 ``source_platform`` / ``url``），
        可选 ``source_name``。
    输出：``{item_id: {platform_count, platforms, platform_key, overlap, score}}``；
        单一平台记 0 分，每多 1 个独立平台加 ``points_per_extra_platform``，封顶 ``max_score``。
    副作用：无（纯计算）。
    """
    valid = [item for item in items if item.get("id") is not None]
    if not valid:
        return {}

    platforms: dict[Any, str] = {}
    tokens: dict[Any, set[str]] = {}
    matches: dict[Any, dict[str, str]] = {}
    overlaps: dict[Any, set[str]] = {}

    for item in valid:
        item_id = item["id"]
        plat = (
            clean_text(item.get("platform") or item.get("source_platform")).lower()
            or host_identity(item.get("url") or "")
            or f"item:{item_id}"
        )
        platforms[item_id] = plat
        tokens[item_id] = tokenize_title(str(item.get("title") or ""))
        matches[item_id] = {plat: clean_text(item.get("source_name")) or plat}
        overlaps[item_id] = set()

    for idx, left in enumerate(valid):
        lid = left["id"]
        ltokens = tokens[lid]
        if not ltokens:
            continue
        for right in valid[idx + 1 :]:
            rid = right["id"]
            if platforms[lid] == platforms[rid]:
                continue
            overlap = ltokens & tokens[rid]
            if len(overlap) < 2 and not any(len(tok) >= 4 for tok in overlap):
                continue
            matches[lid].setdefault(platforms[rid], clean_text(right.get("source_name")) or platforms[rid])
            matches[rid].setdefault(platforms[lid], clean_text(left.get("source_name")) or platforms[lid])
            overlaps[lid] |= overlap
            overlaps[rid] |= overlap

    result: dict[Any, dict[str, Any]] = {}
    for item in valid:
        item_id = item["id"]
        plat_map = matches[item_id]
        count = len(plat_map)
        score = float(min(max_score, max(0.0, (count - 1) * points_per_extra_platform)))
        result[item_id] = {
            "platform_count": count,
            "platforms": list(plat_map.values()),
            "platform_key": platforms[item_id],
            "overlap": sorted(overlaps[item_id])[:6],
            "score": score,
        }
    return result


def combined_heat_score(
    velocity_score: float,
    resonance_score: float,
    *,
    velocity_weight: float = 0.6,
    resonance_weight: float = 0.4,
) -> float:
    """计算综合热度分（默认爬坡 60% + 跨平台共振 40%，保留 1 位小数）。"""
    return round(float(velocity_score) * velocity_weight + float(resonance_score) * resonance_weight, 1)


# ---------------------------------------------------------------------------
# 原稿级出处归并与多源权威佐证核验
# ---------------------------------------------------------------------------

DEFAULT_AUTHORITY_TIERS: dict[str, int] = {
    "aggregator": 0,
    "mainstream": 1,
    "official": 2,
}


def _record_link_key(record: dict[str, Any]) -> str:
    raw = clean_text(record.get("canonical_origin_url")) or clean_text(
        record.get("normalized_url") or record.get("url")
    )
    key = canonical_link_key(raw)
    if key:
        return key
    rec_id = record.get("id") if record.get("id") is not None else record.get("lead_id")
    return f"rec:{rec_id}" if rec_id is not None else ""


def _record_publisher(record: dict[str, Any]) -> str:
    explicit = clean_text(record.get("publisher") or record.get("source_platform") or record.get("platform")).lower()
    if explicit:
        return explicit
    for field in ("canonical_origin_url", "normalized_url", "url"):
        ident = host_identity(record.get(field) or "")
        if ident:
            return ident
    source_id = record.get("source_id")
    if source_id is not None:
        return f"source:{source_id}"
    return clean_text(record.get("source_name")).lower() or "unknown"


def resolve_publications(
    records: Sequence[dict[str, Any]],
    *,
    tier_strength: dict[str, int] | None = None,
    default_tier: str = "aggregator",
) -> list[dict[str, Any]]:
    """将多条线索记录按「同一原稿合并 → 按发布机构去重」归并为独立出处列表。

    两步口径：
    1. 规范化原稿链接相同，或存在显式转载关系（``is_reprint`` / ``reprint_of_id`` / ``reprint_of_lead_id``）
       的记录合并为同一原稿出处；仅转载而无原稿的分组不计为独立出处；
    2. 按发布机构（``publisher``）去重，同机构多条原稿合并为 1 个出处并保留最高权威等级。

    输入：线索/来源字典列表（推荐含 ``id`` 或 ``lead_id``、``url``/``normalized_url``、
        ``canonical_origin_url``、``publisher``/``platform``、``authority_tier``、``is_reprint``、``reprint_of_id``）。
    输出：按发布机构去重后的出处列表，每项含 ``pub_key``、``publisher``、``source_name``、
        ``authority_tier``、``record_ids``、``member_count``。
    副作用：无（纯计算）。
    """
    if not records:
        return []
    strength = dict(DEFAULT_AUTHORITY_TIERS if tier_strength is None else tier_strength)

    def _norm_tier(raw: Any) -> str:
        t = clean_text(raw).lower()
        return t if t in strength else default_tier

    def _rec_id(rec: dict[str, Any]) -> Any:
        return rec.get("id") if rec.get("id") is not None else rec.get("lead_id")

    def _reprint_target(rec: dict[str, Any]) -> Any:
        return rec.get("reprint_of_id") if rec.get("reprint_of_id") is not None else rec.get("reprint_of_lead_id")

    keyed = [rec for rec in records if _rec_id(rec) is not None]
    plain = [rec for rec in records if _rec_id(rec) is None]

    parent: dict[Any, Any] = {_rec_id(rec): _rec_id(rec) for rec in keyed}

    def find(node: Any) -> Any:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: Any, b: Any) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_id = {_rec_id(rec): rec for rec in keyed}
    link_keys = {_rec_id(rec): _record_link_key(rec) for rec in keyed}

    for rec in keyed:
        rid = _rec_id(rec)
        target = _reprint_target(rec)
        if target in by_id:
            union(rid, target)

    seen_link: dict[str, Any] = {}
    for rec in keyed:
        rid = _rec_id(rec)
        key = link_keys[rid]
        if not key:
            continue
        if key in seen_link:
            union(seen_link[key], rid)
        else:
            seen_link[key] = rid

    groups: dict[Any, list[dict[str, Any]]] = {}
    for rec in keyed:
        groups.setdefault(find(_rec_id(rec)), []).append(rec)

    publications: list[dict[str, Any]] = []
    for members in groups.values():
        originals = [
            rec for rec in members
            if not rec.get("is_reprint") and _reprint_target(rec) is None
        ]
        if not originals:
            continue
        direct = [
            rec for rec in originals
            if canonical_link_key(rec.get("normalized_url") or rec.get("url")) == link_keys[_rec_id(rec)]
        ]
        exact_pub = [
            rec for rec in direct
            if host_identity(rec.get("normalized_url") or rec.get("url") or "") == _record_publisher(rec)
        ]
        origin = min(exact_pub or direct or originals, key=lambda r: str(_rec_id(r)))
        publications.append(
            {
                "pub_key": link_keys[_rec_id(origin)],
                "publisher": _record_publisher(origin),
                "source_name": clean_text(origin.get("source_name")),
                "authority_tier": _norm_tier(origin.get("authority_tier")),
                "record_ids": sorted((_rec_id(r) for r in members), key=str),
                "member_count": len(members),
            }
        )

    for rec in plain:
        publications.append(
            {
                "pub_key": _record_link_key(rec) or _record_publisher(rec),
                "publisher": _record_publisher(rec),
                "source_name": clean_text(rec.get("source_name")),
                "authority_tier": _norm_tier(rec.get("authority_tier")),
                "record_ids": [],
                "member_count": 1,
            }
        )

    merged: dict[str, dict[str, Any]] = {}
    for pub in publications:
        publisher = pub["publisher"]
        current = merged.get(publisher)
        if current is None:
            merged[publisher] = pub
            continue
        combined_ids = sorted(set(current["record_ids"]) | set(pub["record_ids"]), key=str)
        if strength.get(pub["authority_tier"], 0) > strength.get(current["authority_tier"], 0):
            pub["record_ids"] = combined_ids
            pub["member_count"] = len(combined_ids) if combined_ids else current["member_count"] + pub["member_count"]
            merged[publisher] = pub
        else:
            current["record_ids"] = combined_ids
            current["member_count"] = len(combined_ids) if combined_ids else current["member_count"] + pub["member_count"]
    return list(merged.values())


def evaluate_authority(
    records: Sequence[dict[str, Any]],
    *,
    min_official: int = 1,
    min_mainstream: int = 2,
    tier_strength: dict[str, int] | None = None,
    default_tier: str = "aggregator",
) -> dict[str, Any]:
    """评估一组证据记录是否满足多源权威佐证门槛（先做原稿合并与机构去重，再计数）。

    输入：证据记录列表，以及权威门槛 ``min_official``（默认 1）、``min_mainstream``（默认 2）。
    输出：含 ``state``（``authority_confirmed`` | ``mainstream_only`` | ``pending_authority``）、
        各等级计数、``publication_count``、``requires_authority``、``official_sources``、
        ``mainstream_sources`` 与 ``publications`` 的字典。
    副作用：无（纯计算）。
    """
    publications = resolve_publications(
        records,
        tier_strength=tier_strength,
        default_tier=default_tier,
    )
    counts = {"official": 0, "mainstream": 0, "aggregator": 0}
    names: dict[str, list[str]] = {"official": [], "mainstream": [], "aggregator": []}

    for pub in publications:
        tier = pub["authority_tier"]
        if tier in counts:
            counts[tier] += 1
        label = pub["source_name"] or pub["publisher"]
        if tier in names and label and label not in names[tier]:
            names[tier].append(label)

    official = counts["official"]
    mainstream = counts["mainstream"]
    aggregator = counts["aggregator"]

    if official >= min_official or mainstream >= min_mainstream:
        state = "authority_confirmed"
    elif mainstream >= 1:
        state = "mainstream_only"
    else:
        state = "pending_authority"

    return {
        "state": state,
        "official_count": official,
        "mainstream_count": mainstream,
        "aggregator_count": aggregator,
        "publication_count": len(publications),
        "requires_authority": state != "authority_confirmed",
        "official_sources": names["official"],
        "mainstream_sources": names["mainstream"],
        "publications": publications,
    }
