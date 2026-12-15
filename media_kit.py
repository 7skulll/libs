"""libs/media_kit.py — 音视频剪辑、探测、质检与字幕领域标准能力库（仅依赖 libs.core）。

提供：
1. 分数精度时间基与时间码换算（无外部依赖）
2. 平台交付画幅与编码预设（统一 ``yuv420p`` / 偶数分辨率 / 音频采样率）
3. 媒体探测、坏文件诊断与内容指纹（依赖系统 ``ffprobe``）
4. 抽帧、场景切点、静音/音量、黑场、EBU R128 响度测量与成片回读（依赖系统 ``ffmpeg`` / ``ffprobe``）
5. 无状态精确裁剪与响度归一化导出（原子落盘）
6. 音频拍点检测、高能起播偏移、卡点对齐与离线脉冲测试音轨生成
7. 字幕文件解析、双语与配音时间线、SRT/WebVTT 原子写入
8. 剪辑前静态规则校验（时间区间/缺失检查、幻灯片风险评分、镜头多样性检查）
9. 定长混音、音频拼接与变速、色键合成（依赖系统 FFmpeg）
"""
from __future__ import annotations

import array
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import tempfile
import wave
from typing import Any, TypedDict

from libs._subtitles import (
    SubtitleCue as SubtitleCue,
    combine_bilingual_cues as combine_bilingual_cues,
    parse_subtitles as parse_subtitles,
    read_subtitles as read_subtitles,
    schedule_subtitle_cues as schedule_subtitle_cues,
)
from libs.core.errors import (
    BudgetExceededError,
    ContractViolationError,
    InputInvalidError,
    SourceUnavailableError,
)
from libs.core.io import write_text

DEFAULT_FPS = 24
DEFAULT_LOUDNESS_LUFS = -14.0
DEFAULT_TRUE_PEAK_DBTP = -1.0
DEFAULT_LRA_LU = 11.0

_BLACK_LINE_RE = re.compile(
    r"black_start:([0-9.]+)\s+black_end:([0-9.]+)\s+black_duration:([0-9.]+)"
)
_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.\-]+)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s*([0-9.\-]+)\s*\|\s*silence_duration:\s*([0-9.\-]+)"
)
_MAX_VOL_RE = re.compile(r"max_volume:\s*([\-0-9.]+)\s*dB")
_MEAN_VOL_RE = re.compile(r"mean_volume:\s*([\-0-9.]+)\s*dB")
_EBU_SUMMARY_I_RE = re.compile(r"^\s*I:\s*([\-0-9.]+)\s*LUFS\s*$")
_EBU_SUMMARY_LRA_RE = re.compile(r"^\s*LRA:\s*([\-0-9.]+)\s*LU\s*$")
_EBU_SUMMARY_PEAK_RE = re.compile(r"^\s*Peak:\s*([\-0-9.]+)\s*dBFS\s*$")
_PTS_TIME_RE = re.compile(r"pts_time:\s*([0-9]+(?:\.[0-9]+)?)")

MEDIA_PROFILES: dict[str, dict[str, Any]] = {
    "vertical_1080p": {
        "name": "vertical_1080p",
        "aspect_ratio": "9:16",
        "width": 1080,
        "height": 1920,
        "fps": 24,
        "video_codec": "libx264",
        "pix_fmt": "yuv420p",
        "crf": 20,
        "preset": "medium",
        "audio_codec": "aac",
        "audio_bitrate": "192k",
        "audio_sample_rate": 48000,
        "audio_channels": 2,
        "target_lufs": -14.0,
        "platforms": ["douyin", "reels", "shorts", "xiaohongshu"],
    },
    "landscape_1080p": {
        "name": "landscape_1080p",
        "aspect_ratio": "16:9",
        "width": 1920,
        "height": 1080,
        "fps": 24,
        "video_codec": "libx264",
        "pix_fmt": "yuv420p",
        "crf": 20,
        "preset": "medium",
        "audio_codec": "aac",
        "audio_bitrate": "192k",
        "audio_sample_rate": 48000,
        "audio_channels": 2,
        "target_lufs": -14.0,
        "platforms": ["youtube", "bilibili", "xigua"],
    },
    "square_1080p": {
        "name": "square_1080p",
        "aspect_ratio": "1:1",
        "width": 1080,
        "height": 1080,
        "fps": 24,
        "video_codec": "libx264",
        "pix_fmt": "yuv420p",
        "crf": 20,
        "preset": "medium",
        "audio_codec": "aac",
        "audio_bitrate": "192k",
        "audio_sample_rate": 48000,
        "audio_channels": 2,
        "target_lufs": -14.0,
        "platforms": ["instagram", "wechat"],
    },
    "preview_540p": {
        "name": "preview_540p",
        "aspect_ratio": "16:9",
        "width": 960,
        "height": 540,
        "fps": 24,
        "video_codec": "libx264",
        "pix_fmt": "yuv420p",
        "crf": 24,
        "preset": "veryfast",
        "audio_codec": "aac",
        "audio_bitrate": "128k",
        "audio_sample_rate": 48000,
        "audio_channels": 2,
        "target_lufs": -14.0,
        "platforms": ["preview"],
    },
}


# ---------------------------------------------------------------------------
# Internal subprocess helpers
# ---------------------------------------------------------------------------


def _run_media_cmd(
    cmd: list[str],
    *,
    timeout_seconds: float,
    binary_output: bool = False,
) -> subprocess.CompletedProcess[Any]:
    if timeout_seconds <= 0:
        raise InputInvalidError("timeout_seconds must be > 0")
    exe = cmd[0]
    if not os.path.isabs(exe) and shutil.which(exe) is None:
        raise SourceUnavailableError(f"required external tool not found in PATH: {exe}")
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=not binary_output,
            check=False,
            timeout=float(timeout_seconds),
        )
    except FileNotFoundError as exc:
        raise SourceUnavailableError(f"external tool not found: {exe}") from exc
    except subprocess.TimeoutExpired as exc:
        raise BudgetExceededError(
            f"media command timed out after {timeout_seconds:.1f}s: {exe}"
        ) from exc


def _require_media_file(file_path: pathlib.Path | str) -> pathlib.Path:
    p = pathlib.Path(file_path).expanduser().resolve()
    if not p.exists() or not p.is_file():
        raise InputInvalidError(f"missing_file: {p}")
    if p.stat().st_size == 0:
        raise InputInvalidError(f"empty_file: {p}")
    return p


# ---------------------------------------------------------------------------
# 1. Timebase & Timecode Math (pure, zero external deps)
# ---------------------------------------------------------------------------


def parse_fraction(value: str | int | float | Fraction) -> Fraction:
    """将分数字符串（如 ``'1/24000'``）、整数、浮点或 ``Fraction`` 解析为精确 ``Fraction``。

    输入：``value`` 为合法有理数表达。
    输出：``Fraction`` 对象。
    副作用：无（纯计算）。
    失败：格式非法或分母为 0 时抛出 ``InputInvalidError``。
    """
    try:
        if isinstance(value, Fraction):
            return value
        if isinstance(value, bool):
            raise ValueError("bool is not a valid fraction")
        if isinstance(value, int):
            return Fraction(value, 1)
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"non-finite float: {value}")
            return Fraction(str(value))
        text = str(value).strip()
        if not text:
            raise ValueError("empty fraction")
        if "/" in text:
            num, den = text.split("/", 1)
            return Fraction(int(num.strip()), int(den.strip()))
        return Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise InputInvalidError(f"invalid fraction {value!r}: {exc}") from exc


def timebase_to_fraction(time_base: str | Fraction) -> Fraction:
    """解析并校验正数时间基（如 ``'1/24000'``、``'1/1000'``）。

    失败：时间基 ``<= 0`` 或无法解析时抛出 ``InputInvalidError``。
    """
    tb = parse_fraction(time_base)
    if tb <= 0:
        raise InputInvalidError(f"time_base must be > 0, got {time_base!r}")
    return tb


def seconds_to_ts(seconds: float | int | Fraction, time_base: str) -> int:
    """将秒数换算为源时间基下的整数时间戳（四舍五入）。"""
    tb = timebase_to_fraction(time_base)
    sec = parse_fraction(seconds)
    return int(round(sec / tb))


def ts_to_seconds(ts: int, time_base: str) -> float:
    """将源时间基整数时间戳换算为秒（float）。"""
    tb = timebase_to_fraction(time_base)
    return float(Fraction(int(ts), 1) * tb)


def frames_to_ts(frames: int, time_base: str, fps: int = DEFAULT_FPS) -> int:
    """将时间线帧数换算为目标时间基下的整数时间戳。"""
    if int(fps) <= 0:
        raise InputInvalidError(f"fps must be > 0, got {fps}")
    tb = timebase_to_fraction(time_base)
    sec = Fraction(int(frames), int(fps))
    return int(round(sec / tb))


def ts_to_frames(ts: int, time_base: str, fps: int = DEFAULT_FPS) -> int:
    """将源时间基整数时间戳换算为指定帧率下的整数帧数。"""
    if int(fps) <= 0:
        raise InputInvalidError(f"fps must be > 0, got {fps}")
    tb = timebase_to_fraction(time_base)
    sec = Fraction(int(ts), 1) * tb
    return int(round(sec * int(fps)))


def duration_frames_from_ts(
    in_ts: int,
    out_ts: int,
    time_base: str,
    fps: int = DEFAULT_FPS,
    speed: float | Fraction = 1.0,
) -> int:
    """按精确时间基与倍速计算 ``[in_ts, out_ts)`` 对应的输出帧数。

    输入：源时间基起止整数 ``in_ts`` / ``out_ts``、``time_base``、正数 ``fps`` 与 ``speed``。
    输出：``out_ts <= in_ts`` 返回 ``0``；否则至少返回 ``1``。
    副作用：无（纯计算）。
    """
    if int(fps) <= 0:
        raise InputInvalidError(f"fps must be > 0, got {fps}")
    if out_ts <= in_ts:
        return 0
    tb = timebase_to_fraction(time_base)
    src_sec = Fraction(int(out_ts) - int(in_ts), 1) * tb
    spd = parse_fraction(speed)
    if spd <= 0:
        raise InputInvalidError(f"speed must be > 0, got {speed}")
    out_sec = src_sec / spd
    return max(1, int(round(out_sec * int(fps))))


def frames_to_tc(frames: int, fps: int = DEFAULT_FPS) -> str:
    """将整数帧格式化为 ``MM:SS:FF``（满 1 小时输出 ``HH:MM:SS:FF``）。"""
    if int(fps) <= 0:
        raise InputInvalidError(f"fps must be > 0, got {fps}")
    negative = int(frames) < 0
    total = abs(int(frames))
    ff = total % int(fps)
    total_sec = total // int(fps)
    ss = total_sec % 60
    mm = (total_sec // 60) % 60
    hh = total_sec // 3600
    prefix = "-" if negative else ""
    if hh > 0:
        return f"{prefix}{hh:02d}:{mm:02d}:{ss:02d}:{ff:02d}"
    return f"{prefix}{mm:02d}:{ss:02d}:{ff:02d}"


def parse_time_to_seconds(expr: str | int | float, fps: int = DEFAULT_FPS) -> float:
    """解析常见时间表达式为秒。

    支持格式：``MM:SS:FF``、``HH:MM:SS:FF``、``MM:SS`` / ``MM:SS.mmm``、``4.5s`` / ``4.5秒`` / ``4.5``、``48f`` / ``48帧``。
    副作用：无（纯计算）。
    失败：无法解析或 ``fps <= 0`` 时抛出 ``InputInvalidError``。
    """
    if int(fps) <= 0:
        raise InputInvalidError(f"fps must be > 0, got {fps}")
    if isinstance(expr, (int, float)) and not isinstance(expr, bool):
        val = float(expr)
        if not math.isfinite(val) or val < 0:
            raise InputInvalidError(f"invalid seconds value: {expr!r}")
        return val
    raw = str(expr or "").strip()
    if not raw:
        raise InputInvalidError("empty time expression")

    m_frames = re.fullmatch(r"(\d+)\s*(?:f|帧)", raw, re.IGNORECASE)
    if m_frames:
        return int(m_frames.group(1)) / float(fps)

    m_sec = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:s|sec|秒)?", raw, re.IGNORECASE)
    if m_sec:
        return float(m_sec.group(1))

    parts = raw.split(":")
    try:
        if len(parts) == 2:
            return int(parts[0]) * 60.0 + float(parts[1])
        if len(parts) == 3:
            return int(parts[0]) * 60.0 + int(parts[1]) + int(parts[2]) / float(fps)
        if len(parts) == 4:
            return (
                int(parts[0]) * 3600.0
                + int(parts[1]) * 60.0
                + int(parts[2])
                + int(parts[3]) / float(fps)
            )
    except ValueError as exc:
        raise InputInvalidError(f"invalid time expression {expr!r}: {exc}") from exc

    raise InputInvalidError(f"unrecognized time expression: {expr!r}")


def parse_time_range(expr: str, fps: int = DEFAULT_FPS) -> tuple[float, float]:
    """解析时间区间（如 ``'00:00:01-00:04:12'``、``'1s~5s'``、``'0:02到0:05'``）为 ``(start_sec, end_sec)``。

    失败：区间格式非法或 ``end_sec < start_sec`` 时抛出 ``InputInvalidError``。
    """
    parts = re.split(r"\s*(?:-|–|—|~|～|to|到)\s*", str(expr or "").strip(), maxsplit=1)
    if len(parts) != 2:
        raise InputInvalidError(f"invalid time range: {expr!r}")
    start = parse_time_to_seconds(parts[0], fps=fps)
    end = parse_time_to_seconds(parts[1], fps=fps)
    if end < start:
        raise InputInvalidError(f"time range end ({end}) < start ({start})")
    return start, end


# ---------------------------------------------------------------------------
# 2. Media Delivery Profiles (pure)
# ---------------------------------------------------------------------------


def get_media_profile(name: str) -> dict[str, Any]:
    """按预设名获取平台交付规格副本（如 ``'vertical_1080p'``、``'landscape_1080p'``、``'square_1080p'``、``'preview_540p'``）。

    失败：未知预设名抛出 ``InputInvalidError``。
    """
    key = str(name or "").strip().lower()
    if key not in MEDIA_PROFILES:
        valid = ", ".join(sorted(MEDIA_PROFILES))
        raise InputInvalidError(f"unknown media profile {name!r}; expected one of: {valid}")
    prof = dict(MEDIA_PROFILES[key])
    prof["platforms"] = list(prof["platforms"])
    return prof


def build_export_ffmpeg_args(
    profile: str | dict[str, Any],
    *,
    fps: int | None = None,
    target_lufs: float | None = None,
    true_peak_dbtp: float = DEFAULT_TRUE_PEAK_DBTP,
    lra_lu: float = DEFAULT_LRA_LU,
    include_scale_pad: bool = True,
) -> list[str]:
    """根据交付规格生成兼容主流播放器的 FFmpeg 编码参数（统一 ``yuv420p`` + 偶数宽高 + ``+faststart``）。

    输入：预设名或规格字典；可选覆盖 ``fps`` 与 ``target_lufs``。
    输出：可直接拼入 FFmpeg 命令行的参数列表（不含输入输出路径）。
    副作用：无（纯计算）。
    """
    prof = get_media_profile(profile) if isinstance(profile, str) else dict(profile)
    width = int(prof.get("width") or 1920)
    height = int(prof.get("height") or 1080)
    # Enforce even dimensions required by yuv420p / H.264
    width = max(2, width - (width % 2))
    height = max(2, height - (height % 2))
    out_fps = int(fps if fps is not None else (prof.get("fps") or DEFAULT_FPS))
    if out_fps <= 0:
        raise InputInvalidError(f"fps must be > 0, got {out_fps}")

    args: list[str] = []
    if include_scale_pad:
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
            f"fps={out_fps},setsar=1"
        )
        args.extend(["-vf", vf])
    else:
        args.extend(["-r", str(out_fps)])

    args.extend(
        [
            "-c:v",
            str(prof.get("video_codec") or "libx264"),
            "-pix_fmt",
            str(prof.get("pix_fmt") or "yuv420p"),
            "-preset",
            str(prof.get("preset") or "medium"),
            "-crf",
            str(int(prof.get("crf") if prof.get("crf") is not None else 20)),
        ]
    )

    if target_lufs is not None:
        args.extend(
            [
                "-af",
                f"loudnorm=I={float(target_lufs):.1f}:TP={float(true_peak_dbtp):.1f}:LRA={float(lra_lu):.1f}",
            ]
        )

    args.extend(
        [
            "-c:a",
            str(prof.get("audio_codec") or "aac"),
            "-b:a",
            str(prof.get("audio_bitrate") or "192k"),
            "-ar",
            str(int(prof.get("audio_sample_rate") or 48000)),
            "-ac",
            str(int(prof.get("audio_channels") or 2)),
            "-movflags",
            "+faststart",
        ]
    )
    return args


# ---------------------------------------------------------------------------
# 3. Probing, Fingerprinting & Diagnostics
# ---------------------------------------------------------------------------


def file_fingerprint(file_path: pathlib.Path | str, *, chunk_bytes: int = 1_048_576) -> str:
    """计算本地媒体文件的确定性内容指纹（前/尾块 + 文件大小 SHA-256）。

    输入：``file_path`` 本地文件路径；``chunk_bytes`` 首尾采样字节数（默认 1 MiB）。
    输出：``fp_<16hex>``。
    副作用：只读文件。
    失败：文件不存在或为空抛出 ``InputInvalidError``。
    """
    p = _require_media_file(file_path)
    if chunk_bytes <= 0:
        raise InputInvalidError("chunk_bytes must be > 0")
    size = p.stat().st_size
    h = hashlib.sha256()
    h.update(str(size).encode("ascii"))
    with p.open("rb") as fh:
        h.update(fh.read(chunk_bytes))
        if size > chunk_bytes:
            fh.seek(max(0, size - chunk_bytes))
            h.update(fh.read(chunk_bytes))
    return f"fp_{h.hexdigest()[:16]}"


class MediaAudioStream(TypedDict):
    """媒体探测结果里的第一条音轨。"""

    codec: str
    sample_rate: int
    channels: int
    channel_layout: str
    duration_sec: float | None


class MediaProbe(TypedDict):
    """`probe_media()` 返回的视频与音轨信息。"""

    path: str
    filename: str
    size_bytes: int
    width: int
    height: int
    fps: float
    r_frame_rate: str
    video_codec: str
    pix_fmt: str
    time_base: str
    duration_sec: float
    duration_ts: int
    actual_frames: int | None
    has_audio: bool
    audio: MediaAudioStream | None


def probe_media(
    file_path: pathlib.Path | str,
    *,
    count_frames: bool = False,
    timeout_seconds: float = 30.0,
    ffprobe_bin: str = "ffprobe",
) -> MediaProbe:
    """用 ``ffprobe`` 探测视频文件元数据，统一返回时间基、帧率、分辨率、像素格式与音轨信息。

    输入：``file_path`` 视频路径；``count_frames=True`` 时逐帧统计真实解码帧数 ``actual_frames``。
    输出：结构化探测字典（时间单位秒，``duration_ts`` 为 ``time_base`` 下的整数刻度）。
    副作用：只读文件并调用 ``ffprobe`` 子进程。
    失败：文件缺失/空文件/无视频流/探测失败抛出 ``InputInvalidError``；工具缺失抛 ``SourceUnavailableError``；超时抛 ``BudgetExceededError``。
    依赖：系统 ``ffprobe``。
    """
    resolved = _require_media_file(file_path)
    cmd = [ffprobe_bin, "-v", "error"]
    if count_frames:
        cmd.append("-count_frames")
    cmd.extend(["-show_format", "-show_streams", "-of", "json", str(resolved)])

    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
    if proc.returncode != 0:
        raise InputInvalidError(
            f"probe_failed ({resolved.name}): {proc.stderr.strip() or proc.returncode}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise InputInvalidError(f"probe_failed invalid JSON ({resolved.name}): {exc}") from exc

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v_stream is None:
        raise InputInvalidError(f"probe_failed no video stream ({resolved.name})")
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

    time_base = str(v_stream.get("time_base") or "1/1000")
    r_frame_rate = str(
        v_stream.get("avg_frame_rate")
        or v_stream.get("r_frame_rate")
        or f"{DEFAULT_FPS}/1"
    )
    if r_frame_rate in ("0/0", "0/1"):
        r_frame_rate = str(v_stream.get("r_frame_rate") or f"{DEFAULT_FPS}/1")
    fps_val = float(parse_fraction(r_frame_rate))

    raw_dur = v_stream.get("duration") or fmt.get("duration")
    if raw_dur is None:
        raise InputInvalidError(f"probe_failed missing duration ({resolved.name})")
    duration_sec = float(raw_dur)
    if duration_sec <= 0:
        raise InputInvalidError(f"probe_failed non-positive duration ({resolved.name})")

    duration_ts_raw = v_stream.get("duration_ts")
    duration_ts = (
        int(duration_ts_raw)
        if duration_ts_raw is not None and str(duration_ts_raw).isdigit()
        else seconds_to_ts(duration_sec, time_base)
    )

    nb_read = v_stream.get("nb_read_frames") or v_stream.get("nb_frames")
    actual_frames = int(nb_read) if nb_read and str(nb_read).isdigit() else None

    audio_info: MediaAudioStream | None = None
    if a_stream is not None:
        a_dur_raw = a_stream.get("duration") or fmt.get("duration")
        audio_info = {
            "codec": str(a_stream.get("codec_name") or ""),
            "sample_rate": int(a_stream.get("sample_rate") or 0),
            "channels": int(a_stream.get("channels") or 0),
            "channel_layout": str(a_stream.get("channel_layout") or ""),
            "duration_sec": round(float(a_dur_raw), 6) if a_dur_raw is not None else None,
        }

    return {
        "path": str(resolved),
        "filename": resolved.name,
        "size_bytes": int(resolved.stat().st_size),
        "width": int(v_stream.get("width") or 0),
        "height": int(v_stream.get("height") or 0),
        "fps": round(fps_val, 4),
        "r_frame_rate": r_frame_rate,
        "video_codec": str(v_stream.get("codec_name") or ""),
        "pix_fmt": str(v_stream.get("pix_fmt") or ""),
        "time_base": time_base,
        "duration_sec": round(duration_sec, 6),
        "duration_ts": duration_ts,
        "actual_frames": actual_frames,
        "has_audio": a_stream is not None,
        "audio": audio_info,
    }


def probe_audio(
    file_path: pathlib.Path | str,
    *,
    timeout_seconds: float = 30.0,
    ffprobe_bin: str = "ffprobe",
) -> dict[str, Any]:
    """用 ``ffprobe`` 探测音频文件（时长、编码、采样率、声道数）。

    依赖：系统 ``ffprobe``。
    失败：缺失/空文件/无音轨/探测失败抛出 ``InputInvalidError``。
    """
    resolved = _require_media_file(file_path)
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(resolved),
    ]
    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
    if proc.returncode != 0:
        raise InputInvalidError(
            f"probe_failed ({resolved.name}): {proc.stderr.strip() or proc.returncode}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise InputInvalidError(f"probe_failed invalid JSON ({resolved.name}): {exc}") from exc

    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if a_stream is None:
        raise InputInvalidError(f"probe_failed no audio stream ({resolved.name})")

    raw_dur = a_stream.get("duration") or fmt.get("duration")
    duration_sec = float(raw_dur) if raw_dur is not None else 0.0
    if duration_sec <= 0:
        raise InputInvalidError(f"probe_failed non-positive audio duration ({resolved.name})")

    return {
        "path": str(resolved),
        "filename": resolved.name,
        "size_bytes": int(resolved.stat().st_size),
        "duration_sec": round(duration_sec, 6),
        "codec": str(a_stream.get("codec_name") or ""),
        "sample_rate": int(a_stream.get("sample_rate") or 0),
        "channels": int(a_stream.get("channels") or 0),
    }


# ---------------------------------------------------------------------------
# 4. Sampling, Frame Extraction, Detection & QA Measurement
# ---------------------------------------------------------------------------


def plan_sample_timestamps(
    duration_sec: float,
    *,
    scenes: list[dict[str, Any]] | None = None,
    step_sec: float = 2.0,
    max_frames: int = 24,
) -> list[float]:
    """为视频抽帧规划确定性采样时间点（秒）。

    输入：``duration_sec >= 0``；可选 ``scenes``（含 ``start_sec`` / ``end_sec``）；未传 ``scenes`` 时按 ``step_sec`` 均匀采样。
    输出：升序去重后的秒数列表，最多 ``max_frames`` 个。
    副作用：无（纯计算）。
    """
    dur = float(duration_sec)
    if dur < 0:
        raise InputInvalidError("duration_sec must be >= 0")
    if max_frames <= 0:
        raise InputInvalidError("max_frames must be > 0")
    if dur <= 0.05:
        return [0.0]

    safe_end = max(0.0, dur - 0.05)
    raw: list[float] = []
    if scenes:
        for sc in scenes:
            s = max(0.0, float(sc.get("start_sec", 0.0)))
            e = min(safe_end, float(sc.get("end_sec", safe_end)))
            span = max(0.0, e - s)
            if span <= 6.0:
                raw.append(round(s + span * 0.5, 3))
            else:
                for frac in (0.2, 0.5, 0.8):
                    raw.append(round(s + span * frac, 3))
    else:
        step = max(0.25, float(step_sec))
        t = 0.0
        while t <= safe_end + 1e-6 and len(raw) < max_frames * 4:
            raw.append(round(min(t, safe_end), 3))
            t += step
        if dur >= 0.4 and raw and (safe_end - raw[-1]) >= step * 0.5:
            raw.append(round(safe_end, 3))

    deduped: list[float] = []
    for t in sorted(raw):
        clamped = round(max(0.0, min(safe_end, t)), 3)
        if not deduped or abs(clamped - deduped[-1]) >= 0.04:
            deduped.append(clamped)

    if len(deduped) > max_frames:
        if max_frames == 1:
            return [deduped[0]]
        indices = [
            int(round(i * (len(deduped) - 1) / (max_frames - 1)))
            for i in range(max_frames)
        ]
        deduped = [deduped[i] for i in indices]
    return deduped or [0.0]


def extract_frame(
    file_path: pathlib.Path | str,
    sec: float,
    output_path: pathlib.Path | str,
    *,
    width: int = 360,
    accurate: bool = False,
    timeout_seconds: float = 30.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """在指定源时间点（秒）抽取单帧图片并原子落盘。

    输入：``sec >= 0``；``accurate=True`` 时将 ``-ss`` 置于 ``-i`` 之后做帧精确解码。
    输出：落盘后的 ``Path``。
    副作用：在 ``output_path`` 父目录写临时文件后 ``os.replace`` 落盘；调用 ``ffmpeg``。
    依赖：系统 ``ffmpeg``。
    """
    src = _require_media_file(file_path)
    target = float(sec)
    if target < 0:
        raise InputInvalidError("sec must be >= 0")
    if int(width) <= 0:
        raise InputInvalidError("width must be > 0")

    out = pathlib.Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix or ".jpg"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.stem}.", suffix=suffix, dir=str(out.parent))
    os.close(fd)
    tmp_path = pathlib.Path(tmp_name)

    if accurate:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-ss",
            f"{target:.4f}",
            "-frames:v",
            "1",
            "-vf",
            f"scale={int(width)}:-2",
            "-q:v",
            "3",
            str(tmp_path),
        ]
    else:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{target:.4f}",
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale={int(width)}:-2",
            "-q:v",
            "3",
            str(tmp_path),
        ]

    try:
        proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
        if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise InputInvalidError(
                f"extract_frame failed at {target:.3f}s ({src.name}): {proc.stderr.strip() or proc.returncode}"
            )
        os.replace(tmp_path, out)
        return out
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def detect_scenes(
    file_path: pathlib.Path | str,
    *,
    threshold: float = 0.30,
    min_scene_sec: float = 0.4,
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> list[dict[str, Any]]:
    """使用 FFmpeg ``select='gt(scene,threshold)'`` 检测视频镜头切点区间。

    输入：``threshold``（0–1 之间场景变化阈值）；``min_scene_sec`` 最短镜头时长（秒）。
    输出：按时间升序排列的区间列表 ``[{index, start_sec, end_sec, duration_sec}]``。
    依赖：系统 ``ffmpeg`` 与 ``ffprobe``。
    """
    if not (0.0 < float(threshold) < 1.0):
        raise InputInvalidError("threshold must be between 0 and 1")
    info = probe_media(file_path, timeout_seconds=min(timeout_seconds, 30.0), ffprobe_bin=ffprobe_bin)
    dur = float(info["duration_sec"])
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-v",
        "info",
        "-i",
        info["path"],
        "-vf",
        f"select='gt(scene,{float(threshold):.3f})',showinfo",
        "-an",
        "-f",
        "null",
        "-",
    ]
    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
    if proc.returncode != 0:
        raise InputInvalidError(
            f"detect_scenes failed ({info['filename']}): {proc.stderr.strip() or proc.returncode}"
        )
    cuts: list[float] = []
    min_gap = max(0.05, float(min_scene_sec))
    for line in (proc.stderr or "").splitlines():
        if "pts_time:" not in line:
            continue
        m = _PTS_TIME_RE.search(line)
        if m:
            t = float(m.group(1))
            if min_gap <= t <= max(min_gap, dur - min_gap):
                if not cuts or (t - cuts[-1]) >= min_gap:
                    cuts.append(t)

    boundaries = [0.0] + cuts + [dur]
    scenes: list[dict[str, Any]] = []
    for i in range(len(boundaries) - 1):
        s, e = boundaries[i], boundaries[i + 1]
        if e > s + 0.01:
            scenes.append(
                {
                    "index": len(scenes),
                    "start_sec": round(s, 4),
                    "end_sec": round(e, 4),
                    "duration_sec": round(e - s, 4),
                }
            )
    return scenes or [{"index": 0, "start_sec": 0.0, "end_sec": round(dur, 4), "duration_sec": round(dur, 4)}]


def detect_silences(
    file_path: pathlib.Path | str,
    *,
    noise_db: float = -50.0,
    min_duration_sec: float = 1.5,
    total_duration_sec: float | None = None,
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, Any]:
    """在单次 FFmpeg 音频扫描中返回静音区间及峰值/平均音量。

    输入：``noise_db`` 静音判定阈值（dB，如 ``-50.0``）；``min_duration_sec`` 最短静音时长（秒）。
    输出：``{"silences": [{start_sec, end_sec, duration_sec}], "max_volume_db": float|None, "mean_volume_db": float|None}``。
    副作用：只读文件并调用 ``ffmpeg``。
    依赖：系统 ``ffmpeg``。
    """
    src = _require_media_file(file_path)
    if float(min_duration_sec) <= 0:
        raise InputInvalidError("min_duration_sec must be > 0")
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostats",
        "-i",
        str(src),
        "-vn",
        "-af",
        f"silencedetect=noise={float(noise_db):.1f}dB:d={float(min_duration_sec):.3f},volumedetect",
        "-f",
        "null",
        "-",
    ]
    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
    if proc.returncode != 0:
        raise InputInvalidError(
            f"detect_silences failed ({src.name}): {proc.stderr.strip() or proc.returncode}"
        )

    silences: list[dict[str, float]] = []
    open_start: float | None = None
    max_vol: float | None = None
    mean_vol: float | None = None

    for line in (proc.stderr or "").splitlines():
        ms = _SILENCE_START_RE.search(line)
        if ms:
            open_start = max(0.0, float(ms.group(1)))
            continue
        me = _SILENCE_END_RE.search(line)
        if me:
            end_s = max(0.0, float(me.group(1)))
            dur_s = max(0.0, float(me.group(2)))
            start_s = open_start if open_start is not None else max(0.0, end_s - dur_s)
            silences.append(
                {
                    "start_sec": round(start_s, 4),
                    "end_sec": round(end_s, 4),
                    "duration_sec": round(dur_s, 4),
                }
            )
            open_start = None
            continue
        mv = _MAX_VOL_RE.search(line)
        if mv:
            max_vol = float(mv.group(1))
        mn = _MEAN_VOL_RE.search(line)
        if mn:
            mean_vol = float(mn.group(1))

    if open_start is not None and total_duration_sec is not None and total_duration_sec > open_start:
        dur_s = float(total_duration_sec) - open_start
        if dur_s >= float(min_duration_sec) - 0.05:
            silences.append(
                {
                    "start_sec": round(open_start, 4),
                    "end_sec": round(float(total_duration_sec), 4),
                    "duration_sec": round(dur_s, 4),
                }
            )

    return {
        "silences": silences,
        "max_volume_db": max_vol,
        "mean_volume_db": mean_vol,
    }


def detect_black_frames(
    file_path: pathlib.Path | str,
    *,
    min_duration_sec: float = 1.5,
    pix_th: float = 0.10,
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
) -> list[dict[str, float]]:
    """使用 FFmpeg ``blackdetect`` 检测持续时长 ``>= min_duration_sec`` 的黑场区间。

    依赖：系统 ``ffmpeg``。
    """
    src = _require_media_file(file_path)
    if float(min_duration_sec) <= 0:
        raise InputInvalidError("min_duration_sec must be > 0")
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostats",
        "-i",
        str(src),
        "-vf",
        f"blackdetect=d={float(min_duration_sec):.3f}:pix_th={float(pix_th):.3f}",
        "-an",
        "-f",
        "null",
        "-",
    ]
    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
    if proc.returncode != 0:
        raise InputInvalidError(
            f"detect_black_frames failed ({src.name}): {proc.stderr.strip() or proc.returncode}"
        )
    intervals: list[dict[str, float]] = []
    for line in (proc.stderr or "").splitlines():
        m = _BLACK_LINE_RE.search(line)
        if m:
            intervals.append(
                {
                    "start_sec": round(float(m.group(1)), 4),
                    "end_sec": round(float(m.group(2)), 4),
                    "duration_sec": round(float(m.group(3)), 4),
                }
            )
    return intervals


def measure_loudness(
    file_path: pathlib.Path | str,
    *,
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, float | None]:
    """用 FFmpeg ``ebur128`` 测量 ITU-R BS.1770 综合响度（LUFS）、动态范围（LRA）与真峰值（dBTP）。

    输出：``{"integrated_lufs": float|None, "lra_lu": float|None, "true_peak_dbtp": float|None}``（纯静音时对应值为 ``None``）。
    依赖：系统 ``ffmpeg``。
    """
    src = _require_media_file(file_path)
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-nostats",
        "-i",
        str(src),
        "-vn",
        "-af",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
    if proc.returncode != 0:
        raise InputInvalidError(
            f"measure_loudness failed ({src.name}): {proc.stderr.strip() or proc.returncode}"
        )

    integrated_lufs: float | None = None
    lra_lu: float | None = None
    true_peak_dbtp: float | None = None
    in_summary = False
    for line in (proc.stderr or "").splitlines():
        if "Summary:" in line:
            in_summary = True
            continue
        if not in_summary:
            continue
        mi = _EBU_SUMMARY_I_RE.match(line)
        if mi:
            val = float(mi.group(1))
            integrated_lufs = round(val, 2) if val > -69.5 else None
            continue
        ml = _EBU_SUMMARY_LRA_RE.match(line)
        if ml:
            lra_lu = round(float(ml.group(1)), 2)
            continue
        mp = _EBU_SUMMARY_PEAK_RE.match(line)
        if mp:
            val = float(mp.group(1))
            true_peak_dbtp = round(val, 2) if val > -119.0 else None
            continue

    return {
        "integrated_lufs": integrated_lufs,
        "lra_lu": lra_lu,
        "true_peak_dbtp": true_peak_dbtp,
    }


class VideoOutputVerification(TypedDict):
    """成片规格核对结果，包含探测数据及所有不符项。"""

    ok: bool
    issues: list[str]
    probe: MediaProbe


def verify_video_output(
    file_path: pathlib.Path | str,
    *,
    expected_width: int | None = None,
    expected_height: int | None = None,
    expected_pix_fmt: str | None = "yuv420p",
    min_duration_sec: float = 0.0,
    require_audio: bool = False,
    count_frames: bool = True,
    timeout_seconds: float = 60.0,
    ffprobe_bin: str = "ffprobe",
) -> VideoOutputVerification:
    """回读实际成片文件并核对规格（分辨率、像素格式、时长、音轨、帧数）。

    输出：``ok`` 在规格全部通过时为 ``True``，``issues`` 列出不符项，``probe`` 为探测结果。
    失败：工具缺失、超时及无法探测的输入沿用 ``probe_media()`` 的异常。
    依赖：系统 ``ffprobe``。
    """
    info = probe_media(
        file_path,
        count_frames=count_frames,
        timeout_seconds=timeout_seconds,
        ffprobe_bin=ffprobe_bin,
    )
    issues: list[str] = []
    if expected_width is not None and info["width"] != int(expected_width):
        issues.append(f"width mismatch: expected {expected_width}, got {info['width']}")
    if expected_height is not None and info["height"] != int(expected_height):
        issues.append(f"height mismatch: expected {expected_height}, got {info['height']}")
    if expected_pix_fmt and info["pix_fmt"] != expected_pix_fmt:
        issues.append(f"pix_fmt mismatch: expected {expected_pix_fmt}, got {info['pix_fmt']}")
    if info["duration_sec"] < float(min_duration_sec):
        issues.append(
            f"duration_sec {info['duration_sec']} < min_duration_sec {min_duration_sec}"
        )
    if require_audio and not info["has_audio"]:
        issues.append("missing required audio stream")
    if count_frames and (info["actual_frames"] is None or info["actual_frames"] <= 0):
        issues.append("actual_frames is 0 or unreadable")
    return {"ok": len(issues) == 0, "issues": issues, "probe": info}


# ---------------------------------------------------------------------------
# 5. Stateless Trim & Loudness-Normalized Export (atomic output)
# ---------------------------------------------------------------------------


def trim_media(
    input_path: pathlib.Path | str,
    output_path: pathlib.Path | str,
    *,
    start_sec: float,
    end_sec: float,
    reencode: bool = True,
    profile: str | dict[str, Any] | None = None,
    fps: int | None = None,
    target_lufs: float | None = None,
    timeout_seconds: float = 180.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """按源时间区间 ``[start_sec, end_sec)`` 裁剪媒体文件并原子落盘。

    输入：``0 <= start_sec < end_sec``；``reencode=True`` 时精确帧裁切并按 ``profile`` 或兼容默认参数编码。
    输出：落盘后的 ``Path``。
    副作用：在 ``output_path`` 父目录写临时文件后 ``os.replace``；调用 ``ffmpeg``。
    依赖：系统 ``ffmpeg``。
    """
    src = _require_media_file(input_path)
    s = float(start_sec)
    e = float(end_sec)
    if s < 0 or e <= s:
        raise InputInvalidError(f"invalid trim range: start_sec={s}, end_sec={e}")

    out = pathlib.Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix or ".mp4"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.stem}.", suffix=suffix, dir=str(out.parent))
    os.close(fd)
    tmp_path = pathlib.Path(tmp_name)

    dur = e - s
    if not reencode:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{s:.6f}",
            "-i",
            str(src),
            "-t",
            f"{dur:.6f}",
            "-c",
            "copy",
            str(tmp_path),
        ]
    else:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-ss",
            f"{s:.6f}",
            "-t",
            f"{dur:.6f}",
        ]
        if profile is not None:
            cmd.extend(
                build_export_ffmpeg_args(
                    profile,
                    fps=fps,
                    target_lufs=target_lufs,
                )
            )
        else:
            if fps is not None:
                if int(fps) <= 0:
                    raise InputInvalidError(f"fps must be > 0, got {fps}")
                cmd.extend(["-r", str(int(fps))])
            cmd.extend(["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "20"])
            if target_lufs is not None:
                cmd.extend(
                    [
                        "-af",
                        f"loudnorm=I={float(target_lufs):.1f}:TP={DEFAULT_TRUE_PEAK_DBTP:.1f}:LRA={DEFAULT_LRA_LU:.1f}",
                    ]
                )
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart"])
        cmd.append(str(tmp_path))

    try:
        proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
        if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise ContractViolationError(
                f"trim_media failed ({src.name}): {proc.stderr.strip() or proc.returncode}"
            )
        os.replace(tmp_path, out)
        return out
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def normalize_audio_loudness(
    input_path: pathlib.Path | str,
    output_path: pathlib.Path | str,
    *,
    target_lufs: float = DEFAULT_LOUDNESS_LUFS,
    true_peak_dbtp: float = DEFAULT_TRUE_PEAK_DBTP,
    lra_lu: float = DEFAULT_LRA_LU,
    sample_rate: int = 48000,
    timeout_seconds: float = 180.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """将音轨或视频中的音频按目标 LUFS 响度归一化并原子落盘（视频流存在时无损直通）。

    依赖：系统 ``ffmpeg``。
    """
    src = _require_media_file(input_path)
    out = pathlib.Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    suffix = out.suffix or ".wav"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.stem}.", suffix=suffix, dir=str(out.parent))
    os.close(fd)
    tmp_path = pathlib.Path(tmp_name)

    af = f"loudnorm=I={float(target_lufs):.1f}:TP={float(true_peak_dbtp):.1f}:LRA={float(lra_lu):.1f}"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-v",
        "error",
        "-i",
        str(src),
        "-c:v",
        "copy",
        "-af",
        af,
        "-ar",
        str(int(sample_rate)),
        str(tmp_path),
    ]
    try:
        proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds)
        if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise ContractViolationError(
                f"normalize_audio_loudness failed ({src.name}): {proc.stderr.strip() or proc.returncode}"
            )
        os.replace(tmp_path, out)
        return out
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class AudioTrack:
    """待混音的文件、在输出时间线的起点（秒）、线性增益及是否循环。"""

    path: pathlib.Path | str
    start_sec: float = 0.0
    gain: float = 1.0
    loop: bool = False


@dataclass(frozen=True)
class AudioDucking:
    """用 trigger_track 压低 background_track，索引从 0 开始。"""

    background_track: int
    trigger_track: int
    threshold: float = 0.03
    ratio: float = 8.0
    attack_ms: float = 20.0
    release_ms: float = 300.0


def _bounded_number(name: str, value: float, low: float, high: float = math.inf) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise InputInvalidError(f"{name} must be finite and in [{low}, {high}]")
    return float(value)


def _audio_format(sample_rate: int, channels: int) -> str:
    if type(sample_rate) is not int or not 8_000 <= sample_rate <= 192_000:
        raise InputInvalidError("sample_rate must be an integer in [8000, 192000]")
    if type(channels) is not int or channels not in (1, 2):
        raise InputInvalidError("channels must be 1 or 2")
    layout = "mono" if channels == 1 else "stereo"
    return f"aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts={layout}"


def _export_media(
    args: list[str], output_path: pathlib.Path | str, *, timeout_seconds: float, ffmpeg_bin: str,
) -> pathlib.Path:
    if _bounded_number("timeout_seconds", timeout_seconds, 0) == 0:
        raise InputInvalidError("timeout_seconds must be positive")
    out = pathlib.Path(output_path).expanduser().absolute()
    if not out.suffix:
        raise InputInvalidError("output_path must have a container extension")
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{out.stem}.", suffix=out.suffix, dir=out.parent)
    os.close(fd)
    tmp = pathlib.Path(name)
    try:
        proc = _run_media_cmd(
            [ffmpeg_bin, "-nostdin", "-v", "error", "-y", *args, str(tmp)],
            timeout_seconds=timeout_seconds,
        )
        if proc.returncode or not tmp.stat().st_size:
            raise ContractViolationError(f"ffmpeg export failed ({out.name}): {proc.stderr.strip() or proc.returncode}")
        os.replace(tmp, out)
        return out
    finally:
        tmp.unlink(missing_ok=True)


def mix_audio_tracks(
    tracks: Sequence[AudioTrack], output_path: pathlib.Path | str, *,
    duration_sec: float, sample_rate: int = 48_000, channels: int = 2,
    ducking: AudioDucking | None = None, fade_out_sec: float = 0.0,
    timeout_seconds: float = 120.0, ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """将各文件的第一条音轨按指定起点混成定长音频，使用 FFmpeg 原子替换输出。

    起点及输出长度四舍五入到样本。非循环轨尾部补静音，混音不自动归一化。
    """
    audio_format = _audio_format(sample_rate, channels)
    duration_sec = _bounded_number("duration_sec", duration_sec, 1 / sample_rate)
    total_samples = round(duration_sec * sample_rate)
    fade = round(_bounded_number("fade_out_sec", fade_out_sec, 0, duration_sec) * sample_rate)
    if not tracks:
        raise InputInvalidError("at least one audio track is required")

    args: list[str] = []
    filters: list[str] = []
    labels: list[str] = []
    for index, track in enumerate(tracks):
        if not isinstance(track, AudioTrack):
            raise InputInvalidError(f"track {index} must be an AudioTrack")
        start = _bounded_number(f"track {index} start_sec", track.start_sec, 0, duration_sec)
        delay = round(start * sample_rate)
        if delay >= total_samples:
            raise InputInvalidError(f"track {index} must start before the end of the mix")
        gain = _bounded_number(f"track {index} gain", track.gain, 0)
        if track.loop:
            args += ["-stream_loop", "-1"]
        args += ["-i", str(_require_media_file(track.path))]
        label = f"[track{index}]"
        filters.append(f"[{index}:a:0]{audio_format},asetpts=N/SR/TB,volume={gain},"
                       f"adelay={delay}S:all=1,apad=whole_len={total_samples},"
                       f"atrim=end_sample={total_samples}{label}")
        labels.append(label)

    if ducking is not None:
        background, trigger = ducking.background_track, ducking.trigger_track
        if (
            any(type(index) is not int or not 0 <= index < len(tracks) for index in (background, trigger))
            or background == trigger
        ):
            raise InputInvalidError("ducking requires two distinct valid track indices")
        threshold = _bounded_number("ducking threshold", ducking.threshold, 0.00097563, 1)
        ratio = _bounded_number("ducking ratio", ducking.ratio, 1, 20)
        attack = _bounded_number("ducking attack_ms", ducking.attack_ms, 0.01, 2000)
        release = _bounded_number("ducking release_ms", ducking.release_ms, 0.01, 9000)
        filters.append(f"{labels[trigger]}asplit=2[trigger_out][control]")
        filters.append(f"{labels[background]}[control]sidechaincompress="
                       f"threshold={threshold}:ratio={ratio}:attack={attack}:release={release}[ducked]")
        labels[trigger], labels[background] = "[trigger_out]", "[ducked]"

    mix = f"amix=inputs={len(labels)}:normalize=0" if len(labels) > 1 else "anull"
    if fade:
        mix += f",afade=t=out:ss={total_samples - fade}:ns={fade}"
    filters.append(f"{''.join(labels)}{mix}[audio]")
    args += ["-filter_complex", ";".join(filters), "-map", "[audio]", "-map_metadata", "-1"]
    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


def concatenate_audio(
    inputs: Sequence[pathlib.Path | str], output_path: pathlib.Path | str, *,
    sample_rate: int = 48_000, channels: int = 2,
    timeout_seconds: float = 120.0, ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """按调用顺序拼接各文件第一条音轨，统一采样率和声道并原子替换输出。"""
    if not inputs or isinstance(inputs, (str, bytes)):
        raise InputInvalidError("inputs must contain at least one audio path")
    audio_format = _audio_format(sample_rate, channels)
    args: list[str] = []
    filters = []
    labels = []
    for index, path in enumerate(inputs):
        args += ["-i", str(_require_media_file(path))]
        label = f"[part{index}]"
        filters.append(f"[{index}:a:0]{audio_format},asetpts=N/SR/TB{label}")
        labels.append(label)
    filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=0:a=1[audio]")
    args += ["-filter_complex", ";".join(filters), "-map", "[audio]", "-map_metadata", "-1"]
    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


def change_audio_tempo(
    input_path: pathlib.Path | str, output_path: pathlib.Path | str, *, factor: float,
    timeout_seconds: float = 120.0, ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """以 [0.125, 8] 倍处理第一条音轨，使用 atempo 滤镜保留音高。"""
    factor = _bounded_number("factor", factor, 0.125, 8)
    filters = []
    while factor > 2:
        filters.append("atempo=2")
        factor /= 2
    while factor < 0.5:
        filters.append("atempo=0.5")
        factor *= 2
    filters.append(f"atempo={factor}")
    args = ["-i", str(_require_media_file(input_path)), "-map", "0:a:0",
            "-af", ",".join(filters), "-map_metadata", "-1"]
    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


def composite_chroma_key(
    foreground_path: pathlib.Path | str, background_path: pathlib.Path | str,
    output_path: pathlib.Path | str, *, width: int, height: int,
    background_is_still: bool = False, color: str = "00ff00",
    similarity: float = 0.15, blend: float = 0.05,
    timeout_seconds: float = 120.0, ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """色键前景覆盖在居中填满画幅的循环背景上，输出 H.264/AAC MP4。"""
    if any(type(side) is not int or side < 2 or side % 2 for side in (width, height)):
        raise InputInvalidError("width and height must be positive, even pixel counts")
    if not isinstance(color, str) or not re.fullmatch(r"[a-fA-F0-9]{6}", color):
        raise InputInvalidError("color must be a six-digit RGB hex string")
    if pathlib.Path(output_path).suffix.lower() != ".mp4":
        raise InputInvalidError("chroma key output requires an .mp4 path")
    similarity = _bounded_number("similarity", similarity, 0.01, 1)
    blend = _bounded_number("blend", blend, 0, 1)
    fg = _require_media_file(foreground_path)
    bg = _require_media_file(background_path)
    loop = ["-loop", "1"] if background_is_still else ["-stream_loop", "-1"]
    graph = (
        f"[1:v:0]setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},setsar=1[bg];"
        f"[0:v:0]setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"setsar=1,chromakey=0x{color}:{similarity}:{blend}[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1[video]"
    )
    args = ["-i", str(fg), *loop, "-i", str(bg), "-filter_complex", graph,
            "-map", "[video]", "-map", "0:a:0?", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-af", "apad", "-shortest", "-map_metadata", "-1", "-f", "mp4"]
    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


def _validate_video_canvas(width: int, height: int, fps: int, fit_mode: str, crf: int, preset: str) -> None:
    if any(type(side) is not int or side < 2 or side % 2 for side in (width, height)):
        raise InputInvalidError("width and height must be positive, even pixel counts")
    if type(fps) is not int or not 1 <= fps <= 120:
        raise InputInvalidError("fps must be an integer in [1, 120]")
    if fit_mode not in ("cover", "contain"):
        raise InputInvalidError("fit_mode must be 'cover' or 'contain'")
    if type(crf) is not int or not 0 <= crf <= 51:
        raise InputInvalidError("crf must be an integer in [0, 51]")
    if not isinstance(preset, str) or not preset.strip():
        raise InputInvalidError("preset must be a non-empty string")


def _video_fit_filter(width: int, height: int, fps: int, fit_mode: str) -> str:
    if fit_mode == "cover":
        geom = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
    else:
        geom = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    return f"{geom},setsar=1,fps={fps},format=yuv420p"


def _stream_copy_compatible(
    inputs: Sequence[pathlib.Path],
    *,
    width: int,
    height: int,
    fps: int,
    timeout_seconds: float,
    ffprobe_bin: str,
) -> bool:
    """Return True when every clip already matches canvas, fps, pix_fmt and H.264 for -c copy concat."""
    for src in inputs:
        try:
            probe = probe_media(src, timeout_seconds=min(30.0, timeout_seconds), ffprobe_bin=ffprobe_bin)
        except (InputInvalidError, SourceUnavailableError, BudgetExceededError):
            return False
        if (
            probe.get("video_codec") != "h264"
            or int(probe.get("width") or 0) != width
            or int(probe.get("height") or 0) != height
            or probe.get("pix_fmt") != "yuv420p"
            or abs(float(probe.get("fps") or 0.0) - float(fps)) > 0.01
        ):
            return False
    return True


def _try_stream_copy_concat(
    inputs: Sequence[pathlib.Path],
    output_path: pathlib.Path | str,
    *,
    timeout_seconds: float,
    ffmpeg_bin: str,
) -> bool:
    """Try lossless concat-demuxer stream copy; return False (without raising) when ffmpeg refuses."""
    lines: list[str] = []
    for src in inputs:
        escaped = str(src.resolve()).replace("\\", "/").replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    with tempfile.TemporaryDirectory(prefix="concat_copy_") as td:
        list_file = pathlib.Path(td) / "concat.txt"
        list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        args = [
            "-f", "concat", "-safe", "0",
            "-i", str(list_file),
            "-an", "-map_metadata", "-1",
            "-c", "copy", "-movflags", "+faststart",
            "-f", "mp4",
        ]
        try:
            _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)
            return True
        except (ContractViolationError, InputInvalidError, SourceUnavailableError, BudgetExceededError):
            return False


def concatenate_videos(
    inputs: Sequence[pathlib.Path | str],
    output_path: pathlib.Path | str,
    *,
    width: int,
    height: int,
    fps: int = 30,
    fit_mode: str = "cover",
    audio_mode: str = "drop",
    sample_rate: int = 48_000,
    channels: int = 2,
    crf: int = 20,
    preset: str = "medium",
    encoder: str = "cpu",
    copy_compatible: bool = False,
    timeout_seconds: float = 300.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> pathlib.Path:
    """按输入顺序将多段视频统一画幅、帧率与像素格式后拼接为 H.264 MP4 并原子落盘。

    源音轨保留规则：
    - ``audio_mode='drop'``（默认）：丢弃所有输入片段的源音轨，仅输出视频流，适合后续由
      ``mix_audio_tracks`` 与 ``mux_video_audio`` 统一封装独立音轨。
    - ``audio_mode='keep'``：保留每段输入的第一条音轨并统一采样率与声道后同步拼接为 AAC；
      若部分片段不含音轨（如静图生成的无声片段），自动按该片段视频时长补齐静音以避免错位。

    编码与无损快路径：
    - ``encoder`` 支持 ``"cpu"``（默认 ``libx264``）、``"auto"``、``"nvenc"``、``"videotoolbox"``、
      ``"qsv"``、``"vaapi"``，与 ``motion_kit`` 合成函数一致；不可用的显式硬件后端抛
      ``SourceUnavailableError``，非法取值抛 ``InputInvalidError``。
    - ``copy_compatible=True`` 且 ``audio_mode='drop'`` 时，若所有输入经 ``ffprobe`` 确认已经是
      H.264 / ``yuv420p`` 且宽高、帧率与目标一致，则先尝试 concat demuxer 流复制（``-c copy``）
      免重编码；不满足条件或 ffmpeg 复制失败时自动回退到重编码路径。流复制成功时忽略
      ``crf`` / ``preset`` / ``encoder`` 的编码效果（但仍校验取值）；流复制检测依赖 ``ffprobe``。
    """
    if not inputs or isinstance(inputs, (str, bytes)):
        raise InputInvalidError("inputs must contain at least one video path")
    _validate_video_canvas(width, height, fps, fit_mode, crf, preset)
    if audio_mode not in ("drop", "keep"):
        raise InputInvalidError("audio_mode must be 'drop' or 'keep'")
    if pathlib.Path(output_path).suffix.lower() != ".mp4":
        raise InputInvalidError("concatenate_videos output requires an .mp4 path")

    v_args = build_video_encode_args(
        encoder=encoder, crf=crf, preset=preset, pix_fmt="yuv420p", ffmpeg_bin=ffmpeg_bin
    )
    resolved_inputs = [_require_media_file(p) for p in inputs]
    if copy_compatible and audio_mode == "drop":
        if _stream_copy_compatible(
            resolved_inputs,
            width=width,
            height=height,
            fps=fps,
            timeout_seconds=timeout_seconds,
            ffprobe_bin=ffprobe_bin,
        ) and _try_stream_copy_concat(
            resolved_inputs,
            output_path,
            timeout_seconds=timeout_seconds,
            ffmpeg_bin=ffmpeg_bin,
        ):
            return pathlib.Path(output_path).expanduser().absolute()

    vfilter = _video_fit_filter(width, height, fps, fit_mode)
    args: list[str] = []
    filters: list[str] = []
    v_labels: list[str] = []
    a_labels: list[str] = []

    audio_fmt = _audio_format(sample_rate, channels) if audio_mode == "keep" else ""
    layout = "mono" if channels == 1 else "stereo"

    for index, src in enumerate(resolved_inputs):
        args += ["-i", str(src)]
        v_lbl = f"[v{index}]"
        filters.append(f"[{index}:v:0]{vfilter},setpts=PTS-STARTPTS{v_lbl}")
        v_labels.append(v_lbl)

        if audio_mode == "keep":
            probe = probe_media(src, timeout_seconds=min(30.0, timeout_seconds), ffprobe_bin=ffprobe_bin)
            a_lbl = f"[a{index}]"
            if probe.get("has_audio"):
                filters.append(f"[{index}:a:0]{audio_fmt},asetpts=N/SR/TB{a_lbl}")
            else:
                dur = float(probe.get("duration_sec") or 0.0)
                if dur <= 0.0:
                    raise InputInvalidError(
                        f"cannot synthesize matching silence for audio-less clip without duration: {src.name}"
                    )
                filters.append(
                    f"anullsrc=r={sample_rate}:cl={layout},atrim=duration={dur:.6f},asetpts=N/SR/TB{a_lbl}"
                )
            a_labels.append(a_lbl)

    if audio_mode == "keep":
        interleaved = "".join(f"{v}{a}" for v, a in zip(v_labels, a_labels))
        filters.append(f"{interleaved}concat=n={len(v_labels)}:v=1:a=1[video][audio]")
        args += [
            "-filter_complex", ";".join(filters),
            "-map", "[video]", "-map", "[audio]",
            *v_args,
            "-c:a", "aac", "-b:a", "192k", "-ar", str(sample_rate), "-ac", str(channels),
            "-movflags", "+faststart", "-map_metadata", "-1", "-f", "mp4",
        ]
    else:
        filters.append(f"{''.join(v_labels)}concat=n={len(v_labels)}:v=1:a=0[video]")
        args += [
            "-filter_complex", ";".join(filters),
            "-map", "[video]", "-an",
            *v_args,
            "-movflags", "+faststart", "-map_metadata", "-1", "-f", "mp4",
        ]

    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


def render_image_clip(
    image_path: pathlib.Path | str,
    output_path: pathlib.Path | str,
    *,
    duration_sec: float,
    width: int,
    height: int,
    fps: int = 30,
    fit_mode: str = "cover",
    crf: int = 20,
    preset: str = "medium",
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """将单张本地静图转为指定时长、画幅与帧率的无声 H.264 (yuv420p) MP4 片段并原子落盘。

    依赖：系统 ``ffmpeg``。默认不包含音轨（``-an``），可直接送入 ``concatenate_videos`` 或 ``mux_video_audio``。
    """
    src = _require_media_file(image_path)
    duration_sec = _bounded_number("duration_sec", duration_sec, 0.01)
    _validate_video_canvas(width, height, fps, fit_mode, crf, preset)
    if pathlib.Path(output_path).suffix.lower() != ".mp4":
        raise InputInvalidError("render_image_clip output requires an .mp4 path")

    vfilter = _video_fit_filter(width, height, fps, fit_mode)
    args = [
        "-loop", "1",
        "-i", str(src),
        "-t", f"{duration_sec:.6f}",
        "-vf", vfilter,
        "-r", str(fps),
        "-c:v", "libx264",
        "-preset", preset.strip(),
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-an",
        "-movflags", "+faststart",
        "-map_metadata", "-1",
        "-f", "mp4",
    ]
    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


def mux_video_audio(
    video_path: pathlib.Path | str,
    audio_path: pathlib.Path | str | None,
    output_path: pathlib.Path | str,
    *,
    mismatch_policy: str = "pad_audio",
    duration_tolerance_sec: float = 0.25,
    audio_bitrate: str = "192k",
    sample_rate: int = 48_000,
    channels: int = 2,
    timeout_seconds: float = 180.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> pathlib.Path:
    """将视频流（无损直通）与独立音轨封装为 H.264/AAC MP4 并原子落盘。

    源音轨规则：始终丢弃 ``video_path`` 原有音轨，仅保留其第一条视频流并用 ``audio_path`` 替换；
    若 ``audio_path`` 为 ``None``，自动生成与视频等长的静音 AAC 音轨。

    音画时长不一致处理策略（``mismatch_policy``）：
    - ``'pad_audio'``（默认，以视频时长为准）：音频短于视频时尾部补静音，长于视频时按视频时长截断。
    - ``'shortest'``：以视频和音频中较短一方结束，不补静音。
    - ``'error'``：先用 ``ffprobe`` 核对时长差，超过 ``duration_tolerance_sec`` 时抛 ``InputInvalidError``。
    """
    v_src = _require_media_file(video_path)
    if mismatch_policy not in ("pad_audio", "shortest", "error"):
        raise InputInvalidError("mismatch_policy must be 'pad_audio', 'shortest', or 'error'")
    duration_tolerance_sec = _bounded_number("duration_tolerance_sec", duration_tolerance_sec, 0.0)
    _audio_format(sample_rate, channels)
    if not isinstance(audio_bitrate, str) or not audio_bitrate.strip():
        raise InputInvalidError("audio_bitrate must be a non-empty string")
    if pathlib.Path(output_path).suffix.lower() != ".mp4":
        raise InputInvalidError("mux_video_audio output requires an .mp4 path")

    layout = "mono" if channels == 1 else "stereo"

    if audio_path is None:
        args = [
            "-i", str(v_src),
            "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl={layout}",
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", audio_bitrate.strip(),
            "-ar", str(sample_rate), "-ac", str(channels),
            "-shortest",
            "-movflags", "+faststart", "-map_metadata", "-1", "-f", "mp4",
        ]
        return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)

    a_src = _require_media_file(audio_path)
    if mismatch_policy == "error":
        v_info = probe_media(v_src, timeout_seconds=min(30.0, timeout_seconds), ffprobe_bin=ffprobe_bin)
        a_info = probe_audio(a_src, timeout_seconds=min(30.0, timeout_seconds), ffprobe_bin=ffprobe_bin)
        v_dur = float(v_info.get("duration_sec") or 0.0)
        a_dur = float(a_info.get("duration_sec") or 0.0)
        if abs(v_dur - a_dur) > duration_tolerance_sec:
            raise InputInvalidError(
                f"video/audio duration mismatch ({v_dur:.3f}s vs {a_dur:.3f}s) exceeds tolerance {duration_tolerance_sec:.3f}s"
            )

    args = [
        "-i", str(v_src),
        "-i", str(a_src),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", audio_bitrate.strip(),
        "-ar", str(sample_rate), "-ac", str(channels),
    ]
    if mismatch_policy in ("pad_audio", "error"):
        args += ["-af", "apad"]
    args += ["-shortest", "-movflags", "+faststart", "-map_metadata", "-1", "-f", "mp4"]
    return _export_media(args, output_path, timeout_seconds=timeout_seconds, ffmpeg_bin=ffmpeg_bin)


# ---------------------------------------------------------------------------
# 6. Beat Detection, Energy Offset & Beat Alignment
# ---------------------------------------------------------------------------


def _decode_mono_f32(
    file_path: pathlib.Path | str,
    *,
    sample_rate: int,
    timeout_seconds: float = 60.0,
    ffmpeg_bin: str = "ffmpeg",
) -> array.array:
    src = _require_media_file(file_path)
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(int(sample_rate)),
        "-f",
        "f32le",
        "pipe:1",
    ]
    proc = _run_media_cmd(cmd, timeout_seconds=timeout_seconds, binary_output=True)
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise InputInvalidError(f"decode audio failed ({src.name}): {err or proc.returncode}")
    buf = array.array("f")
    if proc.stdout:
        buf.frombytes(proc.stdout[: len(proc.stdout) - (len(proc.stdout) % 4)])
    return buf


def synthesize_pulse_wav(
    output_path: pathlib.Path | str,
    *,
    bpm: float = 120.0,
    duration_sec: float = 6.0,
    first_beat_sec: float = 0.5,
    sample_rate: int = 22050,
    pulse_freq_hz: float = 1200.0,
    pulse_duration_sec: float = 0.025,
    pulse_amp: float = 0.85,
) -> dict[str, Any]:
    """生成带精确已知拍点脉冲的立体声 WAV 文件（纯标准库，用于离线回归与卡点验证）。

    输出：``{"path", "bpm", "duration_sec", "sample_rate", "expected_beat_times_sec"}``。
    副作用：原子写入 ``output_path``。
    """
    if float(bpm) <= 0 or float(duration_sec) <= 0 or int(sample_rate) <= 0:
        raise InputInvalidError("bpm, duration_sec, and sample_rate must be > 0")
    out = pathlib.Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    sr = int(sample_rate)
    n_samples = max(1, int(round(float(duration_sec) * sr)))
    mono = [0.0] * n_samples

    pulse_len = max(1, int(round(float(pulse_duration_sec) * sr)))
    decay_tau = max(0.004, float(pulse_duration_sec) * 0.35)
    pulse = [
        float(pulse_amp)
        * math.exp(-(i / float(sr)) / decay_tau)
        * math.sin(2.0 * math.pi * float(pulse_freq_hz) * (i / float(sr)))
        for i in range(pulse_len)
    ]

    interval = 60.0 / float(bpm)
    expected: list[float] = []
    cur = float(first_beat_sec)
    while cur < float(duration_sec) - 0.01:
        idx = int(round(cur * sr))
        if 0 <= idx < n_samples:
            end_idx = min(n_samples, idx + pulse_len)
            for k in range(end_idx - idx):
                mono[idx + k] += pulse[k]
            expected.append(round(cur, 4))
        cur += interval

    pcm = bytearray()
    for val in mono:
        clamped = max(-0.98, min(0.98, val))
        s16 = int(round(clamped * 32767.0))
        pcm.extend(struct.pack("<hh", s16, s16))

    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.stem}.", suffix=".wav", dir=str(out.parent))
    os.close(fd)
    try:
        with wave.open(tmp_name, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(sr)
            wf.writeframes(bytes(pcm))
        os.replace(tmp_name, out)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return {
        "path": str(out),
        "bpm": round(float(bpm), 2),
        "duration_sec": round(float(duration_sec), 4),
        "sample_rate": sr,
        "expected_beat_times_sec": expected,
    }


def detect_beats(
    file_path: pathlib.Path | str,
    *,
    sample_rate: int = 22050,
    timeout_seconds: float = 60.0,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, Any]:
    """从本地音频/视频音轨提取确定性拍点时间戳（秒）与估计 BPM（仅依赖 ``ffmpeg`` + 标准库）。

    输出：``{"bpm": float, "beat_times_sec": list[float], "backend": str}``；纯静音时 ``beat_times_sec=[]``。
    依赖：系统 ``ffmpeg``。
    """
    samples = _decode_mono_f32(
        file_path,
        sample_rate=sample_rate,
        timeout_seconds=timeout_seconds,
        ffmpeg_bin=ffmpeg_bin,
    )
    n = len(samples)
    if n < 256:
        return {"bpm": 0.0, "beat_times_sec": [], "backend": "silence"}
    peak_amp = max(abs(x) for x in samples)
    if peak_amp < 1e-5:
        return {"bpm": 0.0, "beat_times_sec": [], "backend": "silence"}

    frame_len = 256
    hop = 128
    n_frames = 1 + (n - frame_len) // hop
    rms: list[float] = []
    for i in range(n_frames):
        base = i * hop
        acc = 0.0
        for j in range(base, base + frame_len):
            v = samples[j]
            acc += v * v
        rms.append(math.sqrt(acc / frame_len + 1e-12))

    flux = [0.0] * n_frames
    for i in range(1, n_frames):
        diff = rms[i] - rms[i - 1]
        flux[i] = diff if diff > 0.0 else 0.0
    max_flux = max(flux)
    if max_flux < 1e-5:
        return {"bpm": 0.0, "beat_times_sec": [], "backend": "silence"}
    norm_flux = [v / max_flux for v in flux]

    sorted_flux = sorted(norm_flux)
    median_f = sorted_flux[len(sorted_flux) // 2]
    height = max(0.18, median_f + 0.20)
    min_dist = max(1, int(round(0.25 * sample_rate / hop)))

    peaks: list[int] = []
    last_idx = -min_dist
    for i in range(1, n_frames - 1):
        if norm_flux[i] >= height and norm_flux[i] >= norm_flux[i - 1] and norm_flux[i] > norm_flux[i + 1]:
            if i - last_idx >= min_dist:
                peaks.append(i)
                last_idx = i
            elif peaks and norm_flux[i] > norm_flux[peaks[-1]]:
                peaks[-1] = i
                last_idx = i

    beat_times: list[float] = []
    for p_idx in peaks:
        center = p_idx * hop
        w_start = max(0, center - hop)
        w_end = min(n, center + frame_len)
        local_max = 0.0
        local_peak = 0
        for k in range(w_end - w_start):
            a = abs(samples[w_start + k])
            if a > local_max:
                local_max = a
                local_peak = k
        thr = local_max * 0.35
        onset_offset = local_peak
        for k in range(local_peak + 1):
            if abs(samples[w_start + k]) >= thr:
                onset_offset = k
                break
        t_sec = round((w_start + onset_offset) / float(sample_rate), 4)
        if not beat_times or t_sec - beat_times[-1] >= 0.20:
            beat_times.append(t_sec)

    bpm = 0.0
    if len(beat_times) >= 2:
        diffs = [
            beat_times[i] - beat_times[i - 1]
            for i in range(1, len(beat_times))
            if 0.24 <= (beat_times[i] - beat_times[i - 1]) <= 2.0
        ]
        if diffs:
            diffs.sort()
            med_ioi = diffs[len(diffs) // 2]
            if med_ioi > 0:
                bpm = 60.0 / med_ioi
                while bpm > 200.0:
                    bpm /= 2.0
                while bpm < 55.0:
                    bpm *= 2.0
                bpm = round(bpm, 2)

    return {"bpm": bpm, "beat_times_sec": beat_times, "backend": "onset_rms"}


def find_high_energy_offset(
    file_path: pathlib.Path | str,
    window_sec: float,
    *,
    sample_rate: int = 16000,
    step_sec: float = 0.5,
    timeout_seconds: float = 60.0,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, float]:
    """在音频中滑动搜索平均 RMS 能量最高的连续区间，返回最佳起播偏移（秒）。

    输入：``window_sec > 0`` 目标使用时长（秒）；``step_sec > 0`` 步进（秒）。
    输出：``{"offset_sec", "window_sec", "duration_sec", "rms_energy"}``；音轨短于窗口时返回 ``offset_sec=0.0``。
    依赖：系统 ``ffmpeg``。
    """
    win = float(window_sec)
    step = float(step_sec)
    if win <= 0 or step <= 0:
        raise InputInvalidError("window_sec and step_sec must be > 0")
    samples = _decode_mono_f32(
        file_path,
        sample_rate=sample_rate,
        timeout_seconds=timeout_seconds,
        ffmpeg_bin=ffmpeg_bin,
    )
    n = len(samples)
    dur = n / float(sample_rate) if n > 0 else 0.0
    if n == 0 or dur <= win:
        rms = math.sqrt(sum(v * v for v in samples) / n) if n > 0 else 0.0
        return {
            "offset_sec": 0.0,
            "window_sec": round(min(win, dur), 4),
            "duration_sec": round(dur, 4),
            "rms_energy": round(rms, 6),
        }

    # Prefix sum of squares for O(n) exact sliding window RMS
    prefix = [0.0] * (n + 1)
    acc = 0.0
    for idx, v in enumerate(samples):
        acc += v * v
        prefix[idx + 1] = acc

    win_n = max(1, int(round(win * sample_rate)))
    step_n = max(1, int(round(step * sample_rate)))
    best_pos = 0
    best_energy = -1.0
    pos = 0
    while pos + win_n <= n:
        energy = (prefix[pos + win_n] - prefix[pos]) / float(win_n)
        if energy > best_energy:
            best_energy = energy
            best_pos = pos
        pos += step_n

    return {
        "offset_sec": round(best_pos / float(sample_rate), 4),
        "window_sec": round(win, 4),
        "duration_sec": round(dur, 4),
        "rms_energy": round(math.sqrt(max(0.0, best_energy)), 6),
    }


def compute_beat_alignment(
    beat_time_sec: float,
    target_cut_frames: int,
    *,
    fps: int = DEFAULT_FPS,
    timeline_start_frames: int | None = None,
    source_in_sec: float | None = None,
) -> dict[str, Any]:
    """求解使指定拍点精准落在目标切点帧上的 ``(source_in_sec, timeline_start_frames)``。

    输入：``beat_time_sec >= 0``（配乐源时间秒）；``target_cut_frames >= 0``（成片目标切点帧）。
    输出：包含 ``source_in_sec``、``timeline_start_frames``、``actual_beat_frame`` 与 ``frame_error`` 的字典。
    副作用：无（纯计算）。
    失败：参数非法或无法满足约束时抛出 ``InputInvalidError``。
    """
    bt = float(beat_time_sec)
    t_cut_f = int(target_cut_frames)
    if bt < 0.0 or t_cut_f < 0 or int(fps) <= 0:
        raise InputInvalidError("beat_time_sec >= 0, target_cut_frames >= 0, fps > 0 required")

    t_cut_sec = t_cut_f / float(fps)
    if timeline_start_frames is not None and source_in_sec is not None:
        eff_tl_f = int(timeline_start_frames)
        eff_src_in = float(source_in_sec)
        if eff_tl_f < 0 or eff_src_in < 0:
            raise InputInvalidError("timeline_start_frames and source_in_sec must be >= 0")
    elif timeline_start_frames is not None:
        eff_tl_f = int(timeline_start_frames)
        if eff_tl_f < 0:
            raise InputInvalidError("timeline_start_frames must be >= 0")
        offset_sec = t_cut_sec - (eff_tl_f / float(fps))
        eff_src_in = bt - offset_sec
        if eff_src_in < -1e-6:
            raise InputInvalidError(
                f"beat_time_sec={bt:.3f}s is earlier than required offset={offset_sec:.3f}s"
            )
        eff_src_in = max(0.0, eff_src_in)
    elif source_in_sec is not None:
        eff_src_in = float(source_in_sec)
        if eff_src_in < 0.0 or bt < eff_src_in - 1e-6:
            raise InputInvalidError("source_in_sec must satisfy 0 <= source_in_sec <= beat_time_sec")
        delta_sec = max(0.0, bt - eff_src_in)
        eff_tl_f = int(round((t_cut_sec - delta_sec) * float(fps)))
        if eff_tl_f < 0:
            raise InputInvalidError(
                f"computed timeline_start_frames={eff_tl_f} < 0; increase source_in_sec or pick an earlier beat"
            )
    else:
        if bt >= t_cut_sec - 1e-6:
            eff_tl_f = 0
            eff_src_in = max(0.0, bt - t_cut_sec)
        else:
            eff_src_in = 0.0
            eff_tl_f = int(round((t_cut_sec - bt) * float(fps)))

    actual_timeline_sec = (eff_tl_f / float(fps)) + (bt - eff_src_in)
    actual_frame = actual_timeline_sec * float(fps)
    return {
        "beat_time_sec": round(bt, 6),
        "target_cut_frames": t_cut_f,
        "source_in_sec": round(eff_src_in, 6),
        "timeline_start_frames": eff_tl_f,
        "actual_beat_timeline_sec": round(actual_timeline_sec, 6),
        "actual_beat_frame": round(actual_frame, 4),
        "frame_error": round(abs(actual_frame - t_cut_f), 4),
    }


# ---------------------------------------------------------------------------
# 7. Subtitle Timeline & SRT Primitives (pure + atomic write)
# ---------------------------------------------------------------------------


def format_srt_timestamp(seconds: float) -> str:
    """将秒数格式化为标准 SRT 时间码 ``HH:MM:SS,mmm``。"""
    total_ms = max(0, int(round(max(0.0, float(seconds)) * 1000.0)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    ss = total_s % 60
    mm = (total_s // 60) % 60
    hh = total_s // 3600
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def parse_srt_timestamp(expr: str) -> float:
    """解析标准 SRT 时间码 ``HH:MM:SS,mmm``（或 ``.mmm``）为秒。"""
    clean = str(expr or "").strip().replace(",", ".")
    parts = clean.split(":")
    if len(parts) != 3:
        raise InputInvalidError(f"invalid SRT timestamp: {expr!r}")
    try:
        return int(parts[0]) * 3600.0 + int(parts[1]) * 60.0 + float(parts[2])
    except ValueError as exc:
        raise InputInvalidError(f"invalid SRT timestamp {expr!r}: {exc}") from exc


def merge_subtitle_cues(
    cues: list[dict[str, Any]],
    *,
    min_duration_sec: float = 0.10,
    total_duration_sec: float | None = None,
) -> list[dict[str, Any]]:
    """按时间线排序、钳位并消除重叠，返回规范化后的字幕条目列表。

    输入：每条 cue 含 ``start_sec``、``end_sec``（时间线秒）与 ``text``。
    输出：按 ``start_sec`` 升序、互不重叠且时长 ``>= min_duration_sec`` 的新列表（不修改入参）。
    副作用：无（纯计算）。
    """
    cleaned: list[dict[str, Any]] = []
    for item in cues:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        s = max(0.0, float(item["start_sec"]))
        e = float(item["end_sec"])
        if total_duration_sec is not None:
            cap = max(0.0, float(total_duration_sec))
            s = min(s, cap)
            e = min(e, cap)
        if e - s < float(min_duration_sec):
            continue
        cleaned.append({"start_sec": round(s, 4), "end_sec": round(e, 4), "text": text})

    cleaned.sort(key=lambda c: (c["start_sec"], c["end_sec"]))
    resolved: list[dict[str, Any]] = []
    for cue in cleaned:
        if resolved and cue["start_sec"] < resolved[-1]["end_sec"]:
            prev = resolved[-1]
            if cue["start_sec"] - prev["start_sec"] >= float(min_duration_sec):
                prev["end_sec"] = cue["start_sec"]
            else:
                cue = dict(cue, start_sec=prev["end_sec"])
        if cue["end_sec"] - cue["start_sec"] >= float(min_duration_sec):
            resolved.append(dict(cue))
    return resolved


def generate_srt(cues: list[dict[str, Any]]) -> str:
    """将带时间线的字幕条目序列化为 UTF-8 SRT 文本。"""
    blocks: list[str] = []
    seq = 1
    for cue in cues:
        text = str(cue.get("text") or "").strip()
        if not text:
            continue
        start_tc = format_srt_timestamp(float(cue["start_sec"]))
        end_tc = format_srt_timestamp(float(cue["end_sec"]))
        blocks.append(f"{seq}\n{start_tc} --> {end_tc}\n{text}")
        seq += 1
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def write_srt(cues: list[dict[str, Any]], output_path: pathlib.Path | str) -> pathlib.Path:
    """将字幕条目原子写入 UTF-8 SRT 文件。"""
    out = pathlib.Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    content = generate_srt(cues)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=str(out.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, out)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return out


def generate_webvtt(cues: Sequence[SubtitleCue]) -> str:
    """生成 WebVTT 时间线文本。条目按起点升序，时间四舍五入至毫秒。"""
    blocks = ["WEBVTT"]
    previous_start = -1.0
    for index, cue in enumerate(cues, 1):
        start = _bounded_number(f"cue {index} start_sec", cue["start_sec"], 0)
        end = _bounded_number(f"cue {index} end_sec", cue["end_sec"], start)
        if start < previous_start or round(end * 1000) <= round(start * 1000):
            raise InputInvalidError(f"invalid WebVTT interval at cue {index}")
        text = cue["text"]
        if not isinstance(text, str) or "-->" in text:
            raise InputInvalidError(f"invalid WebVTT text at cue {index}")
        lines = text.splitlines()
        if not lines or any(not line.strip() for line in lines):
            raise InputInvalidError(f"WebVTT cue {index} cannot contain blank lines")
        start_tc = format_srt_timestamp(start).replace(",", ".")
        end_tc = format_srt_timestamp(end).replace(",", ".")
        blocks.append(f"{start_tc} --> {end_tc}\n" + "\n".join(lines))
        previous_start = start
    return "\n\n".join(blocks) + "\n\n"


def write_webvtt(
    cues: Sequence[SubtitleCue], output_path: pathlib.Path | str,
) -> pathlib.Path:
    """生成 WebVTT 并通过公共文本写入原子落盘。"""
    return write_text(pathlib.Path(output_path).expanduser().absolute(), generate_webvtt(cues))


# ---------------------------------------------------------------------------
# 8. Pre-Render Static Plan Validators (pure, zero external deps)
# ---------------------------------------------------------------------------


def validate_timeline_cuts(
    cuts: list[dict[str, Any]],
    *,
    check_files: bool = False,
) -> dict[str, Any]:
    """在渲染前静态校验剪辑片段列表的区间合法性与文件存在性。

    输入：``cuts`` 列表，每项建议含 ``source``、``in_sec``、``out_sec``（可选 ``speed``）。
    输出：``{"ok": bool, "total_duration_sec": float, "errors": list[str]}``。
    副作用：仅当 ``check_files=True`` 时检查路径存在性。
    """
    if not isinstance(cuts, list) or not cuts:
        return {"ok": False, "total_duration_sec": 0.0, "errors": ["cuts must be a non-empty list"]}

    errors: list[str] = []
    total_dur = 0.0
    for idx, cut in enumerate(cuts):
        if not isinstance(cut, dict):
            errors.append(f"cuts[{idx}]: must be a dict")
            continue
        source = str(cut.get("source") or "").strip()
        if not source:
            errors.append(f"cuts[{idx}]: missing source")
        elif check_files:
            p = pathlib.Path(source).expanduser()
            if not p.is_file() or p.stat().st_size == 0:
                errors.append(f"cuts[{idx}]: source missing or empty: {source}")
        try:
            in_s = float(cut["in_sec"])
            out_s = float(cut["out_sec"])
        except (KeyError, TypeError, ValueError):
            errors.append(f"cuts[{idx}]: invalid in_sec/out_sec")
            continue
        speed = float(cut.get("speed") if cut.get("speed") is not None else 1.0)
        if in_s < 0 or out_s <= in_s:
            errors.append(f"cuts[{idx}]: invalid range [{in_s}, {out_s})")
            continue
        if speed <= 0:
            errors.append(f"cuts[{idx}]: speed must be > 0, got {speed}")
            continue
        total_dur += (out_s - in_s) / speed

    return {
        "ok": len(errors) == 0,
        "total_duration_sec": round(total_dur, 4),
        "errors": errors,
    }


def score_slideshow_risk(
    cuts: list[dict[str, Any]],
    *,
    max_static_ratio: float = 0.50,
    max_still_sec: float = 6.0,
) -> dict[str, Any]:
    """评估分镜/剪辑单退化为「静态 PPT 幻灯片」的风险。

    输入：``cuts`` 列表，每项含 ``duration_sec``（或 ``in_sec``/``out_sec``）及可选 ``media_type``（``'image'`` / ``'video'``）。
    输出：``{"risk_level": "low"|"medium"|"high", "static_ratio": float, "long_stills": list[int], "warnings": list[str]}``。
    副作用：无（纯计算）。
    """
    if not cuts:
        return {"risk_level": "low", "static_ratio": 0.0, "long_stills": [], "warnings": []}

    total_dur = 0.0
    static_dur = 0.0
    long_stills: list[int] = []
    warnings: list[str] = []

    for idx, cut in enumerate(cuts):
        dur = cut.get("duration_sec")
        if dur is None and "in_sec" in cut and "out_sec" in cut:
            dur = max(0.0, float(cut["out_sec"]) - float(cut["in_sec"]))
        dur_f = max(0.0, float(dur or 0.0))
        total_dur += dur_f
        is_static = str(cut.get("media_type") or "video").strip().lower() in ("image", "still", "photo")
        if is_static:
            static_dur += dur_f
            if dur_f > float(max_still_sec):
                long_stills.append(idx)
                warnings.append(f"cuts[{idx}] static hold {dur_f:.2f}s > {max_still_sec:.2f}s")

    ratio = (static_dur / total_dur) if total_dur > 0 else 0.0
    if ratio > float(max_static_ratio):
        warnings.append(f"static_ratio {ratio:.2f} > max_static_ratio {max_static_ratio:.2f}")

    if ratio > float(max_static_ratio) and long_stills:
        level = "high"
    elif ratio > float(max_static_ratio) or long_stills:
        level = "medium"
    else:
        level = "low"

    return {
        "risk_level": level,
        "static_ratio": round(ratio, 4),
        "long_stills": long_stills,
        "warnings": warnings,
    }


def check_shot_variation(
    cuts: list[dict[str, Any]],
    *,
    max_consecutive_same_shot: int = 2,
    max_consecutive_same_source: int = 3,
) -> dict[str, Any]:
    """检测连续镜头景别或同源素材重复度，防止剪辑节奏单调。

    输入：``cuts`` 列表，每项可选含 ``shot_type``（如 ``'closeup'`` / ``'wide'``）与 ``source``。
    输出：``{"ok": bool, "warnings": list[str]}``。
    副作用：无（纯计算）。
    """
    warnings: list[str] = []
    prev_shot: str | None = None
    shot_run = 0
    prev_src: str | None = None
    src_run = 0

    for idx, cut in enumerate(cuts):
        shot = str(cut.get("shot_type") or "").strip().lower()
        if shot:
            shot_run = shot_run + 1 if shot == prev_shot else 1
            prev_shot = shot
            if shot_run > int(max_consecutive_same_shot):
                warnings.append(
                    f"cuts[{idx}]: consecutive same shot_type '{shot}' run={shot_run} > {max_consecutive_same_shot}"
                )
        else:
            prev_shot = None
            shot_run = 0

        src = str(cut.get("source") or "").strip()
        if src:
            src_run = src_run + 1 if src == prev_src else 1
            prev_src = src
            if src_run > int(max_consecutive_same_source):
                warnings.append(
                    f"cuts[{idx}]: consecutive same source '{src}' run={src_run} > {max_consecutive_same_source}"
                )
        else:
            prev_src = None
            src_run = 0

    return {"ok": len(warnings) == 0, "warnings": warnings}


# ---------------------------------------------------------------------------
# 9. Storyboard Alignment, Reframe Filters, Speaker Pan & Audio Offset
# ---------------------------------------------------------------------------


def align_storyboard_timing(
    shots: list[dict[str, Any]],
    line_timings: dict[str, tuple[float, float]],
    *,
    min_shot_duration: float = 2.5,
    line_gap: float = 0.25,
    total_audio_duration: float | None = None,
) -> list[dict[str, Any]]:
    """根据台词时间戳（如 SRT 解析结果）重建每个分镜的 ``start_sec`` / ``end_sec`` / ``duration_sec``。

    输入：``shots`` 列表（每项可含 ``lines: list[str]``）与 ``line_timings``（``line_id -> (start_sec, end_sec)``）；
    无台词镜头自动衔接前后有台词镜头的边界，尾镜不足时按 ``min_shot_duration`` 补齐。
    输出：新构造的分镜字典列表（不修改输入），每项附加 ``start_sec``、``end_sec``、``duration_sec``。
    副作用：无（纯计算）。
    """
    if not isinstance(shots, list):
        raise InputInvalidError("shots must be a list of dicts")
    if not isinstance(line_timings, dict):
        raise InputInvalidError("line_timings must be a mapping of line_id -> (start, end)")
    if min_shot_duration <= 0 or line_gap < 0:
        raise InputInvalidError("min_shot_duration must be > 0 and line_gap >= 0")
    if not shots:
        return []

    inferred_total = max((float(end) for _, end in line_timings.values()), default=0.0)
    total_audio = float(total_audio_duration) if total_audio_duration is not None else inferred_total

    anchor_starts: list[float | None] = [None] * len(shots)
    anchor_ends: list[float | None] = [None] * len(shots)

    for idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            raise InputInvalidError(f"shots[{idx}] must be a dict")
        line_ids = shot.get("lines") or []
        matched = [line_timings[lid] for lid in line_ids if lid in line_timings]
        if matched:
            anchor_starts[idx] = min(float(s) for s, _ in matched)
            anchor_ends[idx] = max(float(e) for _, e in matched) + float(line_gap)

    for idx in range(len(shots)):
        if anchor_starts[idx] is None:
            prev_end = next(
                (anchor_ends[j] for j in range(idx - 1, -1, -1) if anchor_ends[j] is not None),
                None,
            )
            nxt_start = next(
                (anchor_starts[j] for j in range(idx + 1, len(shots)) if anchor_starts[j] is not None),
                None,
            )
            start = 0.0 if prev_end is None else prev_end
            if nxt_start is not None and nxt_start > start:
                end = nxt_start
            elif total_audio > start:
                end = min(start + float(min_shot_duration), total_audio)
            else:
                end = start + float(min_shot_duration)
            anchor_starts[idx] = start
            anchor_ends[idx] = end

    aligned: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, shot in enumerate(shots):
        raw_start = anchor_starts[idx] if anchor_starts[idx] is not None else cursor
        start = max(cursor, float(raw_start))
        raw_end = anchor_ends[idx] if anchor_ends[idx] is not None else (start + float(min_shot_duration))
        end = max(start + 0.05, float(raw_end))
        cursor = end
        item = dict(shot)
        item["start_sec"] = round(start, 3)
        item["end_sec"] = round(end, 3)
        item["duration_sec"] = round(end - start, 3)
        aligned.append(item)
    return aligned


def build_reframe_filter(
    source_size: tuple[int, int],
    target_size: tuple[int, int],
    *,
    mode: str = "blur",
    focus: tuple[float, float] = (0.5, 0.5),
    blur_sigma: int = 24,
) -> str:
    """构建视频竖横画幅智能转换的 FFmpeg ``-vf`` 滤镜字符串，纯计算无 I/O。

    - ``mode="blur"``：原画完整居中 + 放大裁切并高斯模糊的自身作为背景，无黑边。
    - ``mode="crop"``：按归一化焦点 ``focus=(fx, fy)`` 裁切为目标比例的偶数像素框再缩放。
    """
    for field, dims in (("source_size", source_size), ("target_size", target_size)):
        if len(dims) != 2 or any(type(v) is not int or v <= 0 for v in dims):
            raise InputInvalidError(f"{field} must contain two positive integers")
    sw, sh = source_size
    ow, oh = target_size
    if ow % 2 != 0 or oh % 2 != 0:
        raise InputInvalidError("target_size dimensions must be even integers for video encoding")
    if mode == "blur":
        if type(blur_sigma) is not int or blur_sigma <= 0:
            raise InputInvalidError("blur_sigma must be a positive integer")
        return (
            f"split=2[bg][fg];"
            f"[bg]scale={ow}:{oh}:force_original_aspect_ratio=increase,"
            f"crop={ow}:{oh},gblur=sigma={blur_sigma}[bgb];"
            f"[fg]scale={ow}:{oh}:force_original_aspect_ratio=decrease[fgs];"
            f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,setsar=1"
        )
    if mode == "crop":
        if len(focus) != 2 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not 0.0 <= float(v) <= 1.0
            for v in focus
        ):
            raise InputInvalidError("focus must be two floats in [0.0, 1.0]")
        fx, fy = float(focus[0]), float(focus[1])
        target_ar = ow / oh
        src_ar = sw / sh
        if src_ar > target_ar:
            cw, ch = sh * target_ar, float(sh)
        else:
            cw, ch = float(sw), sw / target_ar
        even_w = max(2, int(round(cw / 2.0)) * 2)
        even_h = max(2, int(round(ch / 2.0)) * 2)
        x_expr = f"min(max(0\\,{fx:.4f}*iw-{even_w}/2)\\,iw-{even_w})"
        y_expr = f"min(max(0\\,{fy:.4f}*ih-{even_h}/2)\\,ih-{even_h})"
        return f"crop={even_w}:{even_h}:{x_expr}:{y_expr},scale={ow}:{oh},setsar=1"
    raise InputInvalidError(f"unsupported reframe mode: {mode!r}; expected 'blur' or 'crop'")


def build_pan_crop_expr(
    segments: list[dict[str, Any]],
    position_map: dict[str, int],
) -> str:
    """为多说话人硬切镜头生成 FFmpeg ``crop`` 滤镜的 ``x`` 时间表达式，纯计算无 I/O。

    输入：按时间升序排列的 ``segments``（每项含 ``speaker`` 与 ``end`` 秒数）和 ``position_map``（``speaker -> x_px``）。
    输出：可直接填入 ``crop=W:H:x='EXPR':y=0`` 的嵌套 ``if(lt(t\\,...))`` 表达式。
    """
    if not isinstance(segments, list) or not segments:
        raise InputInvalidError("segments must be a non-empty list")
    if not isinstance(position_map, dict) or not position_map:
        raise InputInvalidError("position_map must be a non-empty mapping")

    prev_end = -1.0
    validated: list[tuple[float, int]] = []
    for idx, seg in enumerate(segments):
        if not isinstance(seg, dict):
            raise InputInvalidError(f"segments[{idx}] must be a dict")
        speaker = seg.get("speaker")
        if speaker not in position_map:
            raise InputInvalidError(f"segments[{idx}] speaker {speaker!r} not in position_map")
        pos = position_map[speaker]
        if type(pos) is not int or pos < 0:
            raise InputInvalidError(f"position_map[{speaker!r}] must be a non-negative integer")
        try:
            end_s = float(seg["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise InputInvalidError(f"segments[{idx}] requires numeric 'end'") from exc
        if end_s <= prev_end:
            raise InputInvalidError(f"segments[{idx}].end ({end_s}) must be strictly increasing")
        prev_end = end_s
        validated.append((end_s, pos))

    expr = str(validated[-1][1])
    for end_s, pos in reversed(validated[:-1]):
        expr = f"if(lt(t\\,{end_s:.4f})\\,{pos}\\,{expr})"
    return expr


def find_audio_offset(
    clip_samples: Any,
    source_samples: Any,
    sample_rate: int,
    *,
    window_offset_sec: float = 0.0,
) -> dict[str, Any]:
    """通过 FFT 互相关定位短音频片段在长源音频中的时间偏移（秒）。

    输入：一维数值采样序列 ``clip_samples``、``source_samples``，正整数 ``sample_rate``（Hz）与窗口起始偏移 ``window_offset_sec``。
    输出：``{offset_sec, offset_in_window_sec, peak_correlation, sample_rate}``。
    依赖：可选 ``numpy``（未安装抛 ``SourceUnavailableError``）；无文件 I/O。
    """
    if type(sample_rate) is not int or sample_rate <= 0:
        raise InputInvalidError("sample_rate must be a positive integer")
    try:
        import numpy as np
    except ImportError as exc:
        raise SourceUnavailableError("find_audio_offset requires numpy") from exc

    clip = np.asarray(clip_samples, dtype=np.float32).reshape(-1)
    src = np.asarray(source_samples, dtype=np.float32).reshape(-1)
    if clip.size == 0 or src.size == 0:
        raise InputInvalidError("clip_samples and source_samples must be non-empty")
    if clip.size > src.size:
        raise InputInvalidError("clip_samples length cannot exceed source_samples length")

    clip_norm = (clip - float(clip.mean())) / (float(clip.std()) + 1e-9)
    src_norm = (src - float(src.mean())) / (float(src.std()) + 1e-9)

    n = int(src_norm.size + clip_norm.size)
    fft_size = 1
    while fft_size < n:
        fft_size *= 2

    spec_src = np.fft.rfft(src_norm, fft_size)
    spec_clip = np.fft.rfft(clip_norm[::-1], fft_size)
    corr = np.fft.irfft(spec_src * spec_clip, fft_size)[: n - 1]
    peak_idx = int(np.argmax(corr))
    offset_in_window = (peak_idx - (clip_norm.size - 1)) / float(sample_rate)
    abs_offset = float(window_offset_sec) + offset_in_window
    return {
        "offset_sec": round(abs_offset, 4),
        "offset_in_window_sec": round(offset_in_window, 4),
        "peak_correlation": round(float(corr[peak_idx]), 4),
        "sample_rate": sample_rate,
    }


# ---------------------------------------------------------------------------
# Hardware Video Encoder Detection & Unified FFmpeg Encode Arguments
# ---------------------------------------------------------------------------

_HW_ENCODER_CACHE: dict[tuple[str, bool], dict[str, Any]] = {}

_HW_BACKEND_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("nvenc", "h264_nvenc"),
    ("videotoolbox", "h264_videotoolbox"),
    ("qsv", "h264_qsv"),
    ("vaapi", "h264_vaapi"),
    ("cpu", "libx264"),
)

_NVENC_PRESET_MAP: dict[str, str] = {
    "ultrafast": "p1",
    "superfast": "p2",
    "veryfast": "p3",
    "faster": "p4",
    "fast": "p4",
    "medium": "p5",
    "slow": "p6",
    "slower": "p7",
    "veryslow": "p7",
}


def _smoke_test_encoder(ffmpeg_path: str, codec: str, timeout_seconds: float = 8.0) -> bool:
    """Run a 1-frame 64x64 null-mux smoke test to verify real hardware encoder availability."""
    cmd = [
        ffmpeg_path,
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=black:s=256x256:d=0.04:r=25",
        "-frames:v",
        "1",
        "-pix_fmt",
        "yuv420p",
        "-c:v",
        codec,
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout_seconds, check=False)
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def detect_hw_encoders(
    ffmpeg_bin: str = "ffmpeg",
    *,
    probe_hardware: bool = True,
    refresh: bool = False,
) -> dict[str, Any]:
    """探测本机 FFmpeg 实际可用的 GPU/CPU H.264 硬件编码器（进程内缓存）。

    输入：``ffmpeg_bin``（默认 ``"ffmpeg"``），``probe_hardware=True`` 时对已编译的硬件编码器执行
    1 帧 256×256 真机冒烟测试以排除“编译存在但无对应显卡”的误判（64×64 低于 NVENC 最小帧尺寸）。
    输出：``{ffmpeg_bin, available, preferred_h264, preferred_backend, has_gpu, backends}``。
    """
    resolved = shutil.which(ffmpeg_bin)
    if not resolved:
        raise SourceUnavailableError(f"FFmpeg binary not found: {ffmpeg_bin}")

    cache_key_tuple = (resolved, bool(probe_hardware))
    if not refresh and cache_key_tuple in _HW_ENCODER_CACHE:
        cached = _HW_ENCODER_CACHE[cache_key_tuple]
        return {
            **cached,
            "available": list(cached["available"]),
            "backends": dict(cached["backends"]),
        }

    try:
        enc_proc = subprocess.run(
            [resolved, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceUnavailableError(f"Failed to query FFmpeg encoders: {exc}") from exc

    encoder_text = enc_proc.stdout or ""
    backends: dict[str, bool] = {}
    available: list[str] = []

    for backend, codec in _HW_BACKEND_CANDIDATES:
        compiled = re.search(rf"\b{re.escape(codec)}\b", encoder_text) is not None
        if not compiled:
            backends[backend] = False
            continue
        if backend == "cpu":
            ok = True
        elif probe_hardware:
            ok = _smoke_test_encoder(resolved, codec)
        else:
            ok = True
        backends[backend] = ok
        if ok:
            available.append(codec)

    preferred_backend = "cpu"
    preferred_h264 = "libx264"
    for backend, codec in _HW_BACKEND_CANDIDATES:
        if backends.get(backend):
            preferred_backend = backend
            preferred_h264 = codec
            break

    result: dict[str, Any] = {
        "ffmpeg_bin": resolved,
        "available": available,
        "preferred_h264": preferred_h264,
        "preferred_backend": preferred_backend,
        "has_gpu": preferred_backend != "cpu",
        "backends": backends,
    }
    _HW_ENCODER_CACHE[cache_key_tuple] = result
    return {
        **result,
        "available": list(available),
        "backends": dict(backends),
    }


def build_video_encode_args(
    *,
    encoder: str = "cpu",
    crf: int = 20,
    preset: str = "medium",
    pix_fmt: str = "yuv420p",
    color_bt709: bool = False,
    ffmpeg_bin: str = "ffmpeg",
) -> list[str]:
    """根据目标硬件后端与统一画质参数生成权威 FFmpeg H.264 编码参数列表。

    支持 ``encoder`` 取值：``"cpu"``（默认 ``libx264``）、``"auto"``（按 ``detect_hw_encoders``
    自动优选 NVENC > VideoToolbox > QSV > VAAPI > CPU）、或显式指定 ``"nvenc"`` / ``"videotoolbox"`` /
    ``"qsv"`` / ``"vaapi"``。显式指定不可用硬件后端时抛出 ``SourceUnavailableError``。
    """
    valid_encoders = {"auto", "cpu", "nvenc", "videotoolbox", "qsv", "vaapi"}
    if encoder not in valid_encoders:
        raise InputInvalidError(f"Unsupported encoder {encoder!r}; expected one of {sorted(valid_encoders)}")
    if not (0 <= crf <= 51):
        raise InputInvalidError(f"crf must be in [0, 51], got {crf}")

    resolved_backend = encoder
    if encoder == "auto":
        hw = detect_hw_encoders(ffmpeg_bin=ffmpeg_bin, probe_hardware=True)
        resolved_backend = str(hw["preferred_backend"])
    elif encoder != "cpu":
        hw = detect_hw_encoders(ffmpeg_bin=ffmpeg_bin, probe_hardware=True)
        if not hw["backends"].get(encoder, False):
            raise SourceUnavailableError(
                f"Requested hardware encoder '{encoder}' is unavailable on this machine "
                f"(available: {hw['available']})"
            )

    args: list[str]
    if resolved_backend == "nvenc":
        nv_preset = _NVENC_PRESET_MAP.get(preset, "p5")
        args = [
            "-c:v", "h264_nvenc",
            "-preset", nv_preset,
            "-rc", "vbr",
            "-cq", str(crf),
            "-b:v", "0",
            "-pix_fmt", pix_fmt,
        ]
    elif resolved_backend == "videotoolbox":
        # Map x264 CRF (0..51, lower=better) to VideoToolbox q:v (1..100, higher=better)
        vt_q = max(20, min(95, int(round(100 - crf * 1.6))))
        args = [
            "-c:v", "h264_videotoolbox",
            "-q:v", str(vt_q),
            "-pix_fmt", pix_fmt,
        ]
    elif resolved_backend == "qsv":
        args = [
            "-c:v", "h264_qsv",
            "-global_quality", str(crf),
            "-preset", preset,
            "-pix_fmt", pix_fmt,
        ]
    elif resolved_backend == "vaapi":
        args = [
            "-c:v", "h264_vaapi",
            "-qp", str(crf),
            "-pix_fmt", pix_fmt,
        ]
    else:
        args = [
            "-c:v", "libx264",
            "-pix_fmt", pix_fmt,
            "-crf", str(crf),
            "-preset", preset,
        ]

    if color_bt709:
        args.extend([
            "-color_range", "tv",
            "-colorspace", "bt709",
            "-color_primaries", "bt709",
            "-color_trc", "bt709",
        ])
    return args
