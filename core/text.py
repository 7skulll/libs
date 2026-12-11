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
_TRACKING_PARAM_PREFIXES = (
    "utm_",
    "spm",
    "scm",
    "fbclid",
    "gclid",
    "mc_",
    "yclid",
    "_hs",
    "at_",
    "ns_",
    "pk_",
    "ref_",
    "share_",
    "wt_",
    "vero_",
    "oly_",
    "hsa_",
    "cmpid",
    "ocid",
)
_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "spm",
    "from",
    "from_source",
    "isappinstalled",
    "share_source",
    "share_token",
    "shareid",
    "enter_from",
    "previous_page",
    "extra_params",
    "ref",
    "source",
    "cmp",
    "campaign",
    "smid",
    "partner",
    "ncid",
    "s_cid",
    "trk",
    "trk_contact",
    "mkt_tok",
    "_ga",
    "igshid",
    "si",
    "guccounter",
    "guce_referrer",
    "guce_referrer_sig",
    "__twitter_impression",
    "fb_action_ids",
    "fb_action_types",
    "fb_source",
    "fb_ref",
    "sr_share",
    "taid",
    "is_from_webapp",
    "sender_device",
    "web_id",
    "tt_from",
    "s_trans",
}
_AMP_HOST_PREFIXES = ("www.", "m.", "amp.", "mobile.")
_AMP_PATH_SUFFIXES = (".amp", "/amp", "/amp.html", "/index.html", "/index.htm")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"})
_SECOND_LEVEL_SUFFIXES = frozenset(
    {"com.cn", "gov.cn", "org.cn", "net.cn", "edu.cn", "com.hk", "com.tw", "co.uk", "co.jp"}
)
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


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
    """规范化 HTTP(S) URL，移除追踪参数、默认端口、冗余斜杠与 fragment。

    输入：任意值；非 HTTP(S) 或空值返回空字符串。
    输出：规范化后的 URL 字符串（查询参数按键排序，便于确定性去重）。
    副作用：无（纯计算）。
    """
    raw = clean_text(url)
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return ""
    netloc = parsed.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]
    path = re.sub(r"/{2,}", "/", parsed.path)
    if path not in ("", "/") and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
        and not any(k.lower().startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES)
    ]
    query_pairs.sort()
    return urllib.parse.urlunsplit(
        (
            scheme,
            netloc,
            path,
            urllib.parse.urlencode(query_pairs),
            "",
        )
    )


def canonical_link_key(url: Any) -> str:
    """生成文章原稿级出处键（合并 www/m/amp/mobile、.amp/index.html 与 http/https）。

    输入：任意 URL 字符串或 None。
    输出：统一为 ``https://`` 开头的原稿标识键；非 HTTP(S) 或空值返回空字符串。
    副作用：无（纯计算）。
    """
    norm = normalize_url(url)
    if not norm:
        return ""
    parsed = urllib.parse.urlsplit(norm)
    netloc = parsed.netloc.lower()
    if not netloc:
        return ""
    for prefix in _AMP_HOST_PREFIXES:
        if netloc.startswith(prefix) and len(netloc) > len(prefix) + 3:
            netloc = netloc[len(prefix) :]
            break
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    lowered = path.lower()
    for suffix in _AMP_PATH_SUFFIXES:
        if lowered.endswith(suffix) and len(lowered) > len(suffix):
            path = path[: len(path) - len(suffix)]
            break
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urllib.parse.urlunsplit(("https", netloc, path, parsed.query, ""))


def host_identity(url: Any) -> str:
    """将 URL 或主机名归一为发布机构/平台标识。

    - 普通域名取可注册域名（如 ``m.thepaper.cn`` -> ``thepaper.cn``，
      ``news.gov.cn`` -> ``news.gov.cn``）；
    - 本机/IP 聚合代理按 ``host/首段路径`` 区分平台（如 ``http://127.0.0.1:6688/weibo`` -> ``127.0.0.1/weibo``）。

    输入：URL 字符串或裸域名。
    输出：小写机构/平台标识；无法解析时返回空字符串。
    副作用：无（纯计算）。
    """
    raw = clean_text(url)
    if not raw:
        return ""
    if "://" not in raw:
        raw = "http://" + raw
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    host = (parts.hostname or "").strip().lower().strip(".")
    if not host:
        return ""
    if host in _LOCAL_HOSTS or _IPV4_RE.match(host):
        segment = parts.path.strip("/").split("/")[0]
        return f"{host}/{segment}" if segment else host
    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in _SECOND_LEVEL_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


def fingerprint(title: str, url: str = "", prefix: str = "lead") -> str:
    """基于规范化 URL（优先）或标题生成确定性 12 位指纹 ID。"""
    norm_url = normalize_url(url)
    key = norm_url if norm_url else re.sub(r"\s+", "", clean_text(title).lower())
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}_{digest}"
