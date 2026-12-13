"""可复用的内容统计、长度校验、AI 味启发式检测与富文本 HTML 合规检查。"""
from __future__ import annotations

from collections.abc import Mapping
from html.parser import HTMLParser
import math
import re
import statistics
from typing import Any, Literal, TypedDict

from libs.core.errors import InputInvalidError


class TextCounts(TypedDict):
    cjk_chars: int
    en_words: int
    num_groups: int
    punct: int
    total_chars: int
    no_space_chars: int
    social_count: int


class TextLengthCheck(TypedDict):
    actual: int
    minimum: int
    maximum: int
    status: Literal["under", "ok", "over"]
    difference: int


_TOKENS = re.compile(
    r"(?P<cjk_chars>[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff"
    r"\uac00-\ud7af\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af])"
    r"|(?P<en_words>[A-Za-z]+(?:['’\-][A-Za-z]+)*)"
    r"|(?P<num_groups>[0-9]+(?:[.,][0-9]+)*)"
    r"|(?P<punct>\S)"
)

DEFAULT_AI_STYLE_THRESHOLD: float = 45.0

AI_STYLE_WEIGHTS_LONG: dict[str, float] = {
    "burstiness": 0.30,
    "phrases": 0.30,
    "vocab": 0.20,
    "structural": 0.10,
    "punctuation": 0.10,
}

AI_STYLE_WEIGHTS_SHORT: dict[str, float] = {
    "burstiness": 0.0,
    "phrases": 0.55,
    "vocab": 0.35,
    "structural": 0.0,
    "punctuation": 0.10,
}

_AI_PHRASES: tuple[str, ...] = (
    r"首先[,，].{0,8}其次[,，].{0,10}最后",
    r"首先[,，].{0,8}其次[,，].{0,10}再次",
    r"不仅.{0,10}而且",
    r"一方面.{0,15}另一方面",
    r"值得一提的是",
    r"不可否认",
    r"毋庸置疑",
    r"综上所述",
    r"总而言之",
    r"总的来说",
    r"由此可见",
    r"众所周知",
    r"不难发现",
    r"显而易见",
    r"在.{1,15}的背景下",
    r"随着.{1,20}的发展",
    r"随着.{1,20}的不断",
    r"让我们一起来",
    r"让我们共同",
    r"归根结底",
    r"无论如何",
    r"从某种意义上(说|讲)",
    r"在当今社会",
    r"进入新时代",
    r"在.{1,10}时代",
    r"站在.{1,10}的角度",
    r"为.{1,10}提供了.{1,10}可能",
    r"打开了.{1,10}的大门",
    r"开启了.{1,10}的篇章",
    r"翻开了.{1,10}新的一页",
    r"具有(重要|深远|里程碑)的意义",
    r"产生了(深远|重大|巨大)的影响",
)

_AI_VOCAB: tuple[str, ...] = (
    "赋能", "打造", "聚焦", "深度融合", "生态", "闭环", "链路", "抓手",
    "价值链", "护城河", "方法论", "底层逻辑", "生态位", "结构化思维",
    "提升效率", "助力", "全链路", "一站式", "端到端", "量变到质变",
    "引领", "颠覆", "革命性", "前所未有", "核心竞争力", "范式", "新范式",
    "降本增效", "数字化转型", "智能化", "生态体系", "产业升级",
    "破局", "出圈", "破圈", "沉淀", "赋予", "深耕", "蓝图", "新篇章",
)

_HTML_RULES_COMMON: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    ("style_tag", re.compile(r"<style[\s>]", re.I), "error", "<style> 标签会被过滤，样式必须内联"),
    ("script_tag", re.compile(r"<script[\s>]", re.I), "error", "<script> 标签会被过滤"),
    ("link_tag", re.compile(r"<link[\s>]", re.I), "error", "外部 <link>（CSS/字体）会被过滤"),
    ("class_attr", re.compile(r"\sclass\s*=", re.I), "error", "class 属性会被剥离，请用内联 style"),
    ("id_attr", re.compile(r"\sid\s*=", re.I), "error", "id 属性会被剥离"),
    (
        "unsupported_position",
        re.compile(r"position\s*:\s*(fixed|absolute|sticky)", re.I),
        "error",
        "position fixed/absolute/sticky 不被支持",
    ),
    ("float_style", re.compile(r"float\s*:", re.I), "error", "float 不被支持"),
    ("at_media", re.compile(r"@media", re.I), "error", "@media 媒体查询不被支持"),
    ("at_keyframes", re.compile(r"@keyframes", re.I), "error", "@keyframes 动画不被支持"),
    ("at_import", re.compile(r"@import", re.I), "error", "@import 不被支持"),
    ("display_grid", re.compile(r"display\s*:\s*grid", re.I), "error", "display:grid 不被支持，请用 flex"),
    ("css_var", re.compile(r"var\s*\(\s*--", re.I), "error", "CSS 变量 var(--x) 不被支持，请写死值"),
    (
        "external_font",
        re.compile(r"url\s*\(\s*['\"]?https?://[^)]*\.(woff2?|ttf|otf|eot)", re.I),
        "error",
        "外部字体不被支持",
    ),
)

_HTML_RULES_WECHAT_EXTRA: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    ("div_tag", re.compile(r"</?div[\s>]", re.I), "error", "<div> 会被改写，请用 <section>"),
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_SKIP_TAGS = frozenset({"head", "title", "style", "script"})
_HALF_PUNCT_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf][,;!?]")
_ASCII_QUOTE_RE = re.compile(r"[\"']")
_CODE_STYLE_RE = re.compile(r"monospace|white-space\s*:\s*pre|courier|consolas|sf mono", re.I)


def count_text(text: str) -> TextCounts:
    """按互斥口径统计 Unicode 字符及中英混排单元，无 I/O。

    social_count 合计 CJK 字符、ASCII 英文单词、ASCII 数字组与其余非空白码点。
    """
    if not isinstance(text, str):
        raise InputInvalidError("text must be a string")
    counts = dict.fromkeys(("cjk_chars", "en_words", "num_groups", "punct"), 0)
    for token in _TOKENS.finditer(text):
        counts[token.lastgroup] += 1
    return TextCounts(
        cjk_chars=counts["cjk_chars"],
        en_words=counts["en_words"],
        num_groups=counts["num_groups"],
        punct=counts["punct"],
        total_chars=len(text),
        no_space_chars=sum(not char.isspace() for char in text),
        social_count=sum(counts.values()),
    )


def check_text_length(
    text: str, *, minimum: int = 0, maximum: int, metric: str = "social_count",
) -> TextLengthCheck:
    """检查计数是否处于闭区间，返回状态与距最近边界的非负差值。"""
    if type(minimum) is not int or type(maximum) is not int or not 0 <= minimum <= maximum:
        raise InputInvalidError("length bounds must be integers with 0 <= minimum <= maximum")
    counts = count_text(text)
    if not isinstance(metric, str) or metric not in counts:
        raise InputInvalidError(f"unknown length metric: {metric!r}")
    actual = counts[metric]
    if actual < minimum:
        return TextLengthCheck(
            actual=actual,
            minimum=minimum,
            maximum=maximum,
            status="under",
            difference=minimum - actual,
        )
    if actual > maximum:
        return TextLengthCheck(
            actual=actual,
            minimum=minimum,
            maximum=maximum,
            status="over",
            difference=actual - maximum,
        )
    return TextLengthCheck(
        actual=actual,
        minimum=minimum,
        maximum=maximum,
        status="ok",
        difference=0,
    )


def _strip_markdown(md_text: str) -> str:
    text = re.sub(r"```.*?```", " ", md_text, flags=re.DOTALL)
    text = re.sub(r"`[^`]+`", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    for sym in (r"==", r"\+\+", r"%%", r"&&", r"!!", r"@@", r"\^\^"):
        text = re.sub(rf"{sym}([^{sym[0]}\n]+){sym}", r"\1", text)
    text = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", text)
    text = re.sub(r"\*([^*\n]+)\*", r"\1", text)
    text = re.sub(r"^\s*#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*>\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^\|.*\|$", " ", text, flags=re.MULTILINE)
    return text.strip()


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?；;])", text)
    return [p.strip() for p in parts if p.strip()]


def _score_burstiness(sentences: list[str]) -> tuple[float, dict[str, Any]]:
    if len(sentences) < 5:
        return 50.0, {"sentence_count": len(sentences), "cv": None, "reason": "too_few_sentences"}
    lengths = [len(s) for s in sentences]
    mean = statistics.mean(lengths)
    stdev = statistics.stdev(lengths) if len(lengths) > 1 else 0.0
    cv = stdev / mean if mean else 0.0
    if cv <= 0.3:
        ai = 90.0
    elif cv >= 0.8:
        ai = 10.0
    else:
        ai = 90.0 - (cv - 0.3) * (80.0 / 0.5)
    return round(ai, 1), {
        "sentence_count": len(sentences),
        "mean_length": round(mean, 1),
        "stdev": round(stdev, 1),
        "cv": round(cv, 3),
    }


def _score_phrases(text: str) -> tuple[float, dict[str, Any]]:
    seen_spans: dict[tuple[int, int], str] = {}
    for pat in _AI_PHRASES:
        for match in re.finditer(pat, text):
            span = (match.start(), match.end())
            if span not in seen_spans:
                seen_spans[span] = match.group(0)
    spans = sorted(seen_spans.keys(), key=lambda s: (s[0], -s[1]))
    kept: list[tuple[int, int]] = []
    for span in spans:
        contained = any(
            other != span and other[0] <= span[0] and other[1] >= span[1]
            for other in seen_spans
        )
        if not contained:
            kept.append(span)
    hits = [seen_spans[s] for s in kept]
    ai = min(100.0, float(len(hits) * 15))
    return round(ai, 1), {"hit_count": len(hits), "samples": hits[:8]}


def _score_vocab(text: str) -> tuple[float, dict[str, Any]]:
    hits: dict[str, int] = {}
    for word in _AI_VOCAB:
        count = text.count(word)
        if count > 0:
            hits[word] = count
    total = sum(hits.values())
    char_count = max(1, len(text))
    density = total / (char_count / 1000.0)
    if density <= 2.0:
        ai = density * 15.0
    elif density <= 5.0:
        ai = 30.0 + (density - 2.0) * 15.0
    else:
        ai = min(100.0, 75.0 + (density - 5.0) * 5.0)
    top = sorted(hits.items(), key=lambda item: (-item[1], item[0]))[:10]
    return round(float(ai), 1), {
        "total_hits": total,
        "density_per_1k": round(density, 2),
        "top": top,
    }


def _score_structural(text: str) -> tuple[float, dict[str, Any]]:
    patterns = (
        r"第一[,，、].{0,80}第二[,，、].{0,80}第三",
        r"一[是、][^。]{0,60}二[是、][^。]{0,60}三[是、]",
    )
    hits = sum(len(re.findall(pat, text)) for pat in patterns)
    ai = min(100.0, float(hits * 35))
    return round(ai, 1), {"hit_count": hits}


def _score_punctuation(text: str) -> tuple[float, dict[str, Any]]:
    chars = len(text)
    flavor = 0
    flavor += text.count("——") * 3
    flavor += text.count("…") * 2
    flavor += text.count("?") + text.count("？")
    flavor += (text.count("!") + text.count("！")) // 2
    flavor += text.count("(") + text.count("（") + text.count(")") + text.count("）")
    expected = max(chars, 200) / 1000.0 * 5.0
    ratio = flavor / expected if expected else 0.0
    if ratio >= 1.0:
        ai = 10.0
    elif ratio >= 0.5:
        ai = 30.0
    elif ratio >= 0.2:
        ai = 60.0
    else:
        ai = 85.0
    return round(ai, 1), {
        "flavor_points": flavor,
        "expected": round(expected, 1),
        "ratio": round(ratio, 2),
    }


def score_ai_style(
    text: str,
    *,
    mode: Literal["long", "short"] = "long",
    threshold: float = DEFAULT_AI_STYLE_THRESHOLD,
    weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """对中文/Markdown 文本做启发式「AI 味」评分（0~100，越高越像 AI），纯计算无 I/O。

    输入：原文 ``text``；``mode`` 为 ``"long"``（长文五维）或 ``"short"``（短图文三维度）；
    ``threshold`` 为通过上限（``total_score < threshold`` 判通过）；可选自定义 ``weights``。
    输出：含 ``total_score``、``verdict``（``pass`` / ``warn`` / ``fail``）、``passed``、
    ``dimensions``、``hit_phrases``、``hit_vocab`` 等字段的字典。
    失败：输入类型错误、未知 ``mode``、非法阈值或权重时抛 ``InputInvalidError``。
    """
    if not isinstance(text, str):
        raise InputInvalidError("text must be a string")
    if mode not in ("long", "short"):
        raise InputInvalidError(f"unknown mode: {mode!r}; expected 'long' or 'short'")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise InputInvalidError("threshold must be a number in [0, 100]")
    thr = float(threshold)
    if not math.isfinite(thr) or thr < 0.0 or thr > 100.0:
        raise InputInvalidError(f"threshold must be within [0, 100], got {threshold!r}")

    base_weights = AI_STYLE_WEIGHTS_LONG if mode == "long" else AI_STYLE_WEIGHTS_SHORT
    if weights is None:
        weight_map = dict(base_weights)
    else:
        weight_map = {}
        for key in base_weights:
            raw_w = weights.get(key, 0.0)
            if isinstance(raw_w, bool) or not isinstance(raw_w, (int, float)):
                raise InputInvalidError(f"weight for {key!r} must be a number")
            w = float(raw_w)
            if not math.isfinite(w) or w < 0.0:
                raise InputInvalidError(f"weight for {key!r} must be non-negative and finite")
            weight_map[key] = w
        unknown = set(weights.keys()) - set(base_weights.keys())
        if unknown:
            raise InputInvalidError(f"unknown weight dimensions: {sorted(unknown)}")
        if sum(weight_map.values()) <= 0.0:
            raise InputInvalidError("sum of weights must be positive")

    plain = _strip_markdown(text)
    sentences = _split_sentences(plain)

    b_score, b_det = _score_burstiness(sentences)
    p_score, p_det = _score_phrases(plain)
    v_score, v_det = _score_vocab(plain)
    s_score, s_det = _score_structural(plain)
    pu_score, pu_det = _score_punctuation(plain)

    dim_scores = {
        "burstiness": b_score,
        "phrases": p_score,
        "vocab": v_score,
        "structural": s_score,
        "punctuation": pu_score,
    }
    total_weight = sum(weight_map.values())
    total = round(sum(dim_scores[k] * weight_map[k] for k in dim_scores) / total_weight, 1)

    if total < 35.0:
        verdict = "pass"
    elif total < 55.0:
        verdict = "warn"
    else:
        verdict = "fail"

    return {
        "total_score": total,
        "verdict": verdict,
        "passed": total < thr,
        "threshold": thr,
        "mode": mode,
        "char_count": len(plain),
        "sentence_count": len(sentences),
        "dimensions": {
            "burstiness": {"score": b_score, "detail": b_det},
            "phrases": {"score": p_score, "detail": p_det},
            "vocab": {"score": v_score, "detail": v_det},
            "structural": {"score": s_score, "detail": s_det},
            "punctuation": {"score": pu_score, "detail": pu_det},
        },
        "hit_phrases": list(p_det["samples"]),
        "hit_vocab": [word for word, _ in v_det["top"]],
        "weights": weight_map,
    }


class _LeafChecker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool, bool]] = []
        self.leaf_depth = 0
        self.code_depth = 0
        self.span_leaf_count = 0
        self.unwrapped: list[tuple[str, str]] = []
        self.half_punct: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = dict(attrs)
        is_leaf = tag == "span" and "leaf" in ad
        is_code = bool(_CODE_STYLE_RE.search(ad.get("style", "") or ""))
        if is_leaf:
            self.span_leaf_count += 1
            self.leaf_depth += 1
        if is_code:
            self.code_depth += 1
        self.stack.append((tag, is_leaf, is_code))

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == tag:
                for _, was_leaf, was_code in self.stack[idx:]:
                    if was_leaf:
                        self.leaf_depth -= 1
                    if was_code:
                        self.code_depth -= 1
                del self.stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if not text or not _CJK_RE.search(text):
            return
        if any(t in _SKIP_TAGS for t, _, _ in self.stack):
            return
        if self.leaf_depth == 0:
            parent = self.stack[-1][0] if self.stack else "(root)"
            snippet = text[:24] + ("…" if len(text) > 24 else "")
            self.unwrapped.append((snippet, parent))
        if self.code_depth == 0 and (_HALF_PUNCT_RE.search(text) or _ASCII_QUOTE_RE.search(text)):
            snippet = text[:24] + ("…" if len(text) > 24 else "")
            self.half_punct.append(snippet)


def lint_rich_html(
    html: str,
    *,
    profile: Literal["wechat_mp", "inline_email"] = "wechat_mp",
    require_leaf_span: bool | None = None,
    check_cjk_punctuation: bool = True,
) -> dict[str, Any]:
    """校验富文本 HTML 是否符合内联样式平台规范（默认微信公众号），纯计算无 I/O。

    输入：HTML 文本；``profile`` 支持 ``"wechat_mp"``（含禁用 ``<div>`` 与默认检查 ``<span leaf="">``）
    与 ``"inline_email"``（内联样式邮件基础规范）；可选覆盖 ``require_leaf_span`` 与 ``check_cjk_punctuation``。
    输出：字典，含 ``ok``（无 error 为 True）、``profile``、``errors``、``warnings``、
    ``span_leaf_count``、``unwrapped_count`` 与 ``half_punct_count``。
    失败：输入类型错误或未知 ``profile`` 时抛 ``InputInvalidError``。
    """
    if not isinstance(html, str):
        raise InputInvalidError("html must be a string")
    if profile not in ("wechat_mp", "inline_email"):
        raise InputInvalidError(f"unknown html lint profile: {profile!r}")

    enforce_leaf = (profile == "wechat_mp") if require_leaf_span is None else bool(require_leaf_span)
    rules = _HTML_RULES_COMMON + (_HTML_RULES_WECHAT_EXTRA if profile == "wechat_mp" else ())

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    for rule_id, pattern, level, message in rules:
        hits = len(pattern.findall(html))
        if hits:
            entry = {"rule": rule_id, "message": message, "count": hits}
            (errors if level == "error" else warnings).append(entry)

    checker = _LeafChecker()
    try:
        checker.feed(html)
    except Exception as exc:  # noqa: BLE001
        warnings.append({"rule": "html_parse_error", "message": f"HTML 解析中断: {exc}", "count": 1})

    has_cjk = bool(_CJK_RE.search(html))
    if enforce_leaf:
        if has_cjk and checker.span_leaf_count == 0:
            errors.append(
                {
                    "rule": "missing_span_leaf",
                    "message": '全文没有任何 <span leaf=""> 包裹，粘贴后样式可能丢失',
                    "count": max(1, len(checker.unwrapped)),
                }
            )
        elif checker.unwrapped:
            sample = "；".join(f"「{s}」(在 <{p}> 内)" for s, p in checker.unwrapped[:5])
            warnings.append(
                {
                    "rule": "partial_unwrapped_leaf",
                    "message": f"{len(checker.unwrapped)} 处中文文本未被 <span leaf> 包裹，例：{sample}",
                    "count": len(checker.unwrapped),
                }
            )

    if check_cjk_punctuation and checker.half_punct:
        sample = "；".join(f"「{s}」" for s in checker.half_punct[:5])
        warnings.append(
            {
                "rule": "cjk_half_punctuation",
                "message": f"{len(checker.half_punct)} 处正文疑似半角标点或英文引号，例：{sample}",
                "count": len(checker.half_punct),
            }
        )

    return {
        "ok": len(errors) == 0,
        "profile": profile,
        "errors": errors,
        "warnings": warnings,
        "span_leaf_count": checker.span_leaf_count,
        "unwrapped_count": len(checker.unwrapped),
        "half_punct_count": len(checker.half_punct),
    }


__all__ = [
    "AI_STYLE_WEIGHTS_LONG",
    "AI_STYLE_WEIGHTS_SHORT",
    "DEFAULT_AI_STYLE_THRESHOLD",
    "TextCounts",
    "TextLengthCheck",
    "check_text_length",
    "count_text",
    "lint_rich_html",
    "score_ai_style",
]
