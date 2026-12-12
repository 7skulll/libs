"""内部字幕格式解析与时间线操作，由 media_kit 公开。"""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, TypedDict

from libs.core.errors import BudgetExceededError, InputInvalidError

SubtitleFormat = Literal["srt", "vtt", "ass"]


class SubtitleCue(TypedDict):
    start_sec: float
    end_sec: float
    text: str


_SRT_TIME = re.compile(r"\d{2,}:[0-5]\d:[0-5]\d[,.]\d{3}")
_VTT_TIME = re.compile(r"(?:\d{2,}:)?[0-5]\d:[0-5]\d\.\d{3}")
_ASS_TIME = re.compile(r"\d+:[0-5]\d:[0-5]\d\.\d{2}")
_ASS_OVERRIDE = re.compile(r"\{\\[^}]*\}")


def _timestamp(value: str, pattern: re.Pattern[str]) -> float:
    if not pattern.fullmatch(value):
        raise InputInvalidError(f"invalid subtitle timestamp: {value!r}")
    fields = value.replace(",", ".").split(":")
    seconds = float(fields[-1]) + 60 * int(fields[-2])
    if len(fields) == 3:
        seconds += 3600 * int(fields[0])
    if not math.isfinite(seconds):
        raise InputInvalidError(f"subtitle timestamp is too large: {value!r}")
    return seconds


def _cue(start: float, end: float, text: str) -> SubtitleCue:
    if not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end:
        raise InputInvalidError("subtitle time range must satisfy 0 <= start < end")
    if not isinstance(text, str) or not text.strip():
        raise InputInvalidError("subtitle text must be a non-empty string")
    return SubtitleCue(start_sec=start, end_sec=end, text=text)


def _parse_ass(raw: str) -> list[SubtitleCue]:
    cues = []
    fields: list[str] = []
    in_events = False
    found_events = False
    for lineno, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            in_events = line.casefold() == "[events]"
            found_events = found_events or in_events
        if not in_events:
            continue
        key, _, value = line.partition(":")
        if key.casefold() == "format":
            fields = [field.strip().casefold() for field in value.split(",")]
        elif key.casefold() == "dialogue":
            try:
                if not fields or fields[-1] != "text" or not {"start", "end"}.issubset(fields):
                    raise InputInvalidError("expected Events Format with Start, End and a final Text column")
                values = value.lstrip().split(",", len(fields) - 1)
                if len(values) != len(fields):
                    raise InputInvalidError("dialogue fields do not match Events Format")
                row = dict(zip(fields, values))
                body = _ASS_OVERRIDE.sub("", row["text"]).replace(r"\N", "\n").replace(r"\n", "\n")
                cues.append(_cue(_timestamp(row["start"].strip(), _ASS_TIME),
                                 _timestamp(row["end"].strip(), _ASS_TIME),
                                 body.replace(r"\h", "\u00a0")))
            except InputInvalidError as exc:
                raise InputInvalidError(f"ASS line {lineno}: {exc}") from exc
    if not found_events:
        raise InputInvalidError("ASS is missing its Events section")
    return cues


def parse_subtitles(raw: str, *, subtitle_format: SubtitleFormat) -> list[SubtitleCue]:
    """由 SRT、WebVTT 或 ASS 文本提取按源文件顺序排列的时间线秒和正文。

    SRT/VTT 正文保留内联标记。VTT 区域、样式及 cue settings 不进入结果。
    ASS 只处理 Dialogue，以换行表示 ASS 换行转义并移除 override tags。
    """
    if not isinstance(raw, str):
        raise InputInvalidError("subtitle input must be a string")
    raw = raw.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    if subtitle_format == "ass":
        return _parse_ass(raw)
    if subtitle_format not in ("srt", "vtt"):
        raise InputInvalidError(f"unsupported subtitle format: {subtitle_format!r}")
    blocks = re.split(r"\n(?:[ \t]*\n)+", raw.strip()) if raw.strip() else []
    if subtitle_format == "vtt":
        if not blocks or not re.fullmatch(r"WEBVTT(?:[ \t].*)?", blocks[0].split("\n", 1)[0]):
            raise InputInvalidError("WebVTT is missing its WEBVTT header")
        header = blocks.pop(0)
        if "-->" in header:
            raise InputInvalidError("WebVTT header and first cue must be separated by a blank line")
    pattern = _SRT_TIME if subtitle_format == "srt" else _VTT_TIME
    cues = []
    for index, block in enumerate(blocks, 1):
        lines = block.split("\n")
        if subtitle_format == "vtt" and (
            lines[0] in ("STYLE", "REGION") or re.match(r"NOTE(?:[ \t]|$)", lines[0])
        ):
            continue
        time_index = int("-->" not in lines[0])
        try:
            if time_index >= len(lines) or "-->" not in lines[time_index]:
                raise InputInvalidError("missing cue time range")
            start, _, end = lines[time_index].partition("-->")
            end_fields = end.split()
            if not end_fields or (subtitle_format == "srt" and len(end_fields) != 1):
                raise InputInvalidError("invalid end timestamp")
            cues.append(_cue(_timestamp(start.strip(), pattern), _timestamp(end_fields[0], pattern),
                             "\n".join(lines[time_index + 1:])))
        except InputInvalidError as exc:
            raise InputInvalidError(f"{subtitle_format} block {index}: {exc}") from exc
    return cues


def read_subtitles(
    path: str | Path, *, subtitle_format: SubtitleFormat | None = None, max_bytes: int = 8_000_000,
) -> list[SubtitleCue]:
    """读取 UTF-8 字幕，可按文件扩展名推断格式；读取量受 max_bytes 限制。"""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise InputInvalidError("max_bytes must be a positive integer")
    source = Path(path).expanduser()
    if not source.is_file():
        raise InputInvalidError(f"subtitle must be a local file: {source}")
    try:
        with source.open("rb") as stream:
            data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise BudgetExceededError(f"subtitle exceeds max_bytes: {source}")
        return parse_subtitles(data.decode("utf-8-sig"),
                               subtitle_format=subtitle_format or source.suffix.removeprefix(".").lower())
    except (OSError, UnicodeError, InputInvalidError) as exc:
        raise InputInvalidError(f"could not read subtitles from {source}: {exc}") from exc


def combine_bilingual_cues(
    cues: Sequence[SubtitleCue], translations: Sequence[str], *, translation_first: bool = False,
) -> list[SubtitleCue]:
    """按输入顺序逐条组合两种语言。译文数量必须一致，条目时间沿用原字幕。"""
    if isinstance(translations, str) or len(cues) != len(translations):
        raise InputInvalidError("translations must contain one entry per cue")
    combined = []
    for index, (cue, translation) in enumerate(zip(cues, translations), 1):
        if not isinstance(translation, str) or not translation.strip():
            raise InputInvalidError(f"translation {index} must be a non-empty string")
        original = cue["text"]
        values = (translation, original) if translation_first else (original, translation)
        combined.append(_cue(cue["start_sec"], cue["end_sec"], "\n".join(values)))
    return combined


def schedule_subtitle_cues(
    texts: Sequence[str], durations_sec: Sequence[float], *,
    start_sec: float = 0.0, gap_sec: float = 0.0,
) -> list[SubtitleCue]:
    """按实测片段时长和间隔生成非重叠字幕。时长与间隔按秒累计。"""
    if isinstance(texts, str) or len(texts) != len(durations_sec):
        raise InputInvalidError("texts and durations_sec must have the same number of entries")
    for name, value in (("start_sec", start_sec), ("gap_sec", gap_sec)):
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise InputInvalidError(f"{name} must be a finite non-negative number")
    cues = []
    cursor = float(start_sec)
    for index, (text, duration) in enumerate(zip(texts, durations_sec), 1):
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            raise InputInvalidError(f"duration {index} must be finite and positive")
        end = cursor + duration
        cues.append(_cue(cursor, end, text))
        cursor = end + gap_sec
    return cues
