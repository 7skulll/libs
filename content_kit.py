"""可复用的内容统计与长度校验。"""
from __future__ import annotations

import re
from typing import Literal, TypedDict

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
        cjk_chars=counts["cjk_chars"], en_words=counts["en_words"],
        num_groups=counts["num_groups"], punct=counts["punct"],
        total_chars=len(text), no_space_chars=sum(not char.isspace() for char in text),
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
        return TextLengthCheck(actual=actual, minimum=minimum, maximum=maximum,
                               status="under", difference=minimum - actual)
    if actual > maximum:
        return TextLengthCheck(actual=actual, minimum=minimum, maximum=maximum,
                               status="over", difference=actual - maximum)
    return TextLengthCheck(actual=actual, minimum=minimum, maximum=maximum,
                           status="ok", difference=0)
