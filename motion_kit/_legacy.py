"""libs/motion_kit.py — 声明式动效、时间线编译、动态字幕、电影级合成与程序化帧渲染领域库。

吸收 Remotion 等程序化视频框架的核心设计（确定性帧数学、声明式转场时间线、
词级动态字幕分页、虚拟时钟逐帧渲染与视觉审片），以引擎无关、纯 Python 可复用的方式沉淀：

1. 确定性帧动画数学：``eval_easing``、``interpolate``、``spring``、``measure_spring``（纯标准库，无 I/O）
2. 声明式时间线编译与音效打点：``compile_timeline``、``plan_sfx_cues``（纯标准库，无 I/O）
3. 平台安全区与中英混排词级动效字幕：``MEDIA_SAFE_ZONES``、``get_safe_zone``、
   ``check_safe_zone_overlap``、``paginate_word_captions``、``generate_styled_ass``、
   ``write_styled_ass``、``burn_subtitles``
4. 电影级 FFmpeg 视觉合成：``render_motion_image_clip``（Ken Burns 运镜）、
   ``concatenate_with_transitions``（xfade/acrossfade 转场）、
   ``overlay_visual_layer``（透明通道/画中画叠合）、``apply_color_grade``（LUT 与统一调色）
5. 确定性 HTML/SVG 逐帧渲染：``render_html_frames``（可选 ``playwright`` + 系统 ``ffmpeg``）
6. Agent 视觉自检网格图：``render_contact_sheet``（系统 ``ffmpeg`` + 可选 ``Pillow``）
7. 局部修订与动效回归：``check_frame_revision``（纯标准库，无 I/O）
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from itertools import zip_longest
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
from typing import Any, TypedDict

from libs.core.errors import (
    BudgetExceededError,
    ContractViolationError,
    InputInvalidError,
    SourceUnavailableError,
)
from libs.core.io import write_text
from libs.media_kit import build_video_encode_args

# ---------------------------------------------------------------------------
# 1. 确定性帧动画数学（纯标准库，无 I/O）
# ---------------------------------------------------------------------------

EASING_PRESETS: tuple[str, ...] = (
    "linear",
    "ease_in",
    "ease_out",
    "ease_in_out",
    "ease_in_cubic",
    "ease_out_cubic",
    "ease_in_out_cubic",
    "ease_out_expo",
    "ease_out_back",
    "ease_in_out_quint",
)

_CUBIC_BEZIER_PRESETS: dict[str, tuple[float, float, float, float]] = {
    "ease_in": (0.42, 0.0, 1.0, 1.0),
    "ease_out": (0.0, 0.0, 0.58, 1.0),
    "ease_in_out": (0.42, 0.0, 0.58, 1.0),
}


def _cubic_bezier_sample(u: float, p1: float, p2: float) -> float:
    inv = 1.0 - u
    return 3.0 * inv * inv * u * p1 + 3.0 * inv * u * u * p2 + u * u * u


def _cubic_bezier_derivative(u: float, p1: float, p2: float) -> float:
    inv = 1.0 - u
    return 3.0 * inv * inv * p1 + 6.0 * inv * u * (p2 - p1) + 3.0 * u * u * (1.0 - p2)


def _eval_cubic_bezier(t: float, x1: float, y1: float, x2: float, y2: float) -> float:
    if not (0.0 <= x1 <= 1.0 and 0.0 <= x2 <= 1.0):
        raise InputInvalidError("cubic bezier x1/x2 must be in [0, 1]")
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    # Newton-Raphson with bisection fallback for deterministic convergence
    lo, hi = 0.0, 1.0
    u = t
    for _ in range(8):
        x = _cubic_bezier_sample(u, x1, x2) - t
        if abs(x) < 1e-7:
            break
        dx = _cubic_bezier_derivative(u, x1, x2)
        if abs(dx) < 1e-7:
            break
        u_next = u - x / dx
        if lo < u_next < hi:
            u = u_next
        else:
            break
    # Refine via bisection if needed
    for _ in range(20):
        x = _cubic_bezier_sample(u, x1, x2)
        if abs(x - t) < 1e-7:
            break
        if x < t:
            lo = u
        else:
            hi = u
        u = 0.5 * (lo + hi)
    return _cubic_bezier_sample(u, y1, y2)


def eval_easing(
    t: float,
    easing: str | tuple[float, float, float, float] | Callable[[float], float] = "linear",
) -> float:
    """按预设名、三阶贝塞尔控制点 ``(x1, y1, x2, y2)`` 或自定义函数计算缓动值。

    纯计算，无 I/O。输入 ``t`` 须为有限数值；超出 ``[0, 1]`` 时先钳位至 ``[0, 1]``。
    """
    if not isinstance(t, (int, float)) or isinstance(t, bool) or not math.isfinite(t):
        raise InputInvalidError("t must be a finite number")
    x = max(0.0, min(1.0, float(t)))

    if callable(easing):
        val = float(easing(x))
        if not math.isfinite(val):
            raise InputInvalidError("easing callable returned non-finite value")
        return val

    if isinstance(easing, tuple):
        if len(easing) != 4 or any(
            not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
            for v in easing
        ):
            raise InputInvalidError("cubic bezier easing tuple must be 4 finite numbers")
        return _eval_cubic_bezier(x, float(easing[0]), float(easing[1]), float(easing[2]), float(easing[3]))

    if not isinstance(easing, str):
        raise InputInvalidError(f"unsupported easing type: {type(easing).__name__}")

    name = easing.strip().lower()
    if name == "linear":
        return x
    if name in _CUBIC_BEZIER_PRESETS:
        return _eval_cubic_bezier(x, *_CUBIC_BEZIER_PRESETS[name])
    if name == "ease_in_cubic":
        return x * x * x
    if name == "ease_out_cubic":
        return 1.0 - (1.0 - x) ** 3
    if name == "ease_in_out_cubic":
        return 4.0 * x * x * x if x < 0.5 else 1.0 - ((-2.0 * x + 2.0) ** 3) / 2.0
    if name == "ease_out_expo":
        return 1.0 if x >= 1.0 else 1.0 - math.pow(2.0, -10.0 * x)
    if name == "ease_out_back":
        c1 = 1.70158
        c3 = c1 + 1.0
        return 1.0 + c3 * ((x - 1.0) ** 3) + c1 * ((x - 1.0) ** 2)
    if name == "ease_in_out_quint":
        return 16.0 * (x ** 5) if x < 0.5 else 1.0 - ((-2.0 * x + 2.0) ** 5) / 2.0
    raise InputInvalidError(f"unknown easing preset: {easing!r}; supported: {EASING_PRESETS}")


def interpolate(
    frame: float,
    input_range: Sequence[float],
    output_range: Sequence[float],
    *,
    easing: str | tuple[float, float, float, float] | Callable[[float], float] = "linear",
    extrapolate_left: str = "clamp",
    extrapolate_right: str = "clamp",
) -> float:
    """分段帧插值函数（与 Remotion ``interpolate`` 语义对齐）。

    纯计算，无 I/O。
    - ``input_range`` 须为长度 >= 2 的严格递增有限数值序列；
    - ``output_range`` 须与 ``input_range`` 等长；
    - ``extrapolate_left`` / ``extrapolate_right`` 支持 ``"clamp"``、``"extend"``、``"identity"``。
    """
    if not isinstance(frame, (int, float)) or isinstance(frame, bool) or not math.isfinite(frame):
        raise InputInvalidError("frame must be a finite number")
    if len(input_range) < 2 or len(input_range) != len(output_range):
        raise InputInvalidError("input_range and output_range must have the same length >= 2")
    valid_extrap = ("clamp", "extend", "identity")
    if extrapolate_left not in valid_extrap or extrapolate_right not in valid_extrap:
        raise InputInvalidError(f"extrapolate policy must be one of {valid_extrap}")

    ins = [float(v) for v in input_range]
    outs = [float(v) for v in output_range]
    if any(not math.isfinite(v) for v in ins + outs):
        raise InputInvalidError("input_range and output_range values must be finite")
    for idx in range(len(ins) - 1):
        if ins[idx + 1] <= ins[idx]:
            raise InputInvalidError("input_range must be strictly increasing")

    f = float(frame)
    if f < ins[0]:
        if extrapolate_left == "clamp":
            return outs[0]
        if extrapolate_left == "identity":
            return f
        # extend using first segment slope
        ratio = (f - ins[0]) / (ins[1] - ins[0])
        return outs[0] + ratio * (outs[1] - outs[0])

    if f > ins[-1]:
        if extrapolate_right == "clamp":
            return outs[-1]
        if extrapolate_right == "identity":
            return f
        ratio = (f - ins[-2]) / (ins[-1] - ins[-2])
        return outs[-2] + ratio * (outs[-1] - outs[-2])

    # Locate segment
    seg = len(ins) - 2
    for idx in range(len(ins) - 1):
        if ins[idx] <= f <= ins[idx + 1]:
            seg = idx
            break
    progress = (f - ins[seg]) / (ins[seg + 1] - ins[seg])
    eased = eval_easing(progress, easing)
    return outs[seg] + eased * (outs[seg + 1] - outs[seg])


def _spring_progress_at_time(
    t: float,
    *,
    damping: float,
    stiffness: float,
    mass: float,
    initial_velocity: float,
) -> float:
    """二阶阻尼弹簧解析解，从 0 趋向 1。"""
    if t <= 0.0:
        return 0.0
    # x(t) = position - 1, starts at x(0) = -1, x'(0) = v0
    # m x'' + c x' + k x = 0
    omega0 = math.sqrt(stiffness / mass)
    zeta = damping / (2.0 * math.sqrt(stiffness * mass))
    x0 = -1.0
    v0 = initial_velocity

    if zeta < 1.0 - 1e-9:
        # 欠阻尼（带自然回弹）
        omega_d = omega0 * math.sqrt(1.0 - zeta * zeta)
        envelope = math.exp(-zeta * omega0 * t)
        a = x0
        b = (v0 + zeta * omega0 * x0) / omega_d
        x = envelope * (a * math.cos(omega_d * t) + b * math.sin(omega_d * t))
    elif abs(zeta - 1.0) <= 1e-9:
        # 临界阻尼
        envelope = math.exp(-omega0 * t)
        a = x0
        b = v0 + omega0 * x0
        x = envelope * (a + b * t)
    else:
        # 过阻尼
        root = omega0 * math.sqrt(zeta * zeta - 1.0)
        r1 = -omega0 * zeta + root
        r2 = -omega0 * zeta - root
        c2 = (v0 - r1 * x0) / (r2 - r1)
        c1 = x0 - c2
        x = c1 * math.exp(r1 * t) + c2 * math.exp(r2 * t)
    return 1.0 + x


def spring(
    frame: float,
    *,
    fps: float = 30.0,
    damping: float = 10.0,
    stiffness: float = 100.0,
    mass: float = 1.0,
    initial_velocity: float = 0.0,
    overshoot_clamping: bool = False,
    from_value: float = 0.0,
    to_value: float = 1.0,
) -> float:
    """确定性二阶阻尼弹簧物理曲线（解析解，无时间步长漂移）。

    纯计算，无 I/O。``frame <= 0`` 返回 ``from_value``，随 ``frame`` 增大收敛至 ``to_value``。
    """
    if not isinstance(frame, (int, float)) or isinstance(frame, bool) or not math.isfinite(frame):
        raise InputInvalidError("frame must be a finite number")
    if fps <= 0 or not math.isfinite(fps):
        raise InputInvalidError("fps must be > 0")
    if damping <= 0 or stiffness <= 0 or mass <= 0:
        raise InputInvalidError("damping, stiffness, and mass must all be > 0")
    if not all(math.isfinite(v) for v in (damping, stiffness, mass, initial_velocity, from_value, to_value)):
        raise InputInvalidError("spring parameters must be finite")

    if frame <= 0:
        return float(from_value)
    t = float(frame) / float(fps)
    p = _spring_progress_at_time(
        t,
        damping=float(damping),
        stiffness=float(stiffness),
        mass=float(mass),
        initial_velocity=float(initial_velocity),
    )
    if overshoot_clamping:
        p = max(0.0, min(1.0, p))
    return float(from_value) + p * (float(to_value) - float(from_value))


def measure_spring(
    *,
    fps: float = 30.0,
    damping: float = 10.0,
    stiffness: float = 100.0,
    mass: float = 1.0,
    initial_velocity: float = 0.0,
    threshold: float = 0.005,
    max_frames: int = 3000,
) -> int:
    """计算弹簧动画收敛到目标值 ``±threshold`` 之内所需的帧数。纯计算，无 I/O。"""
    if threshold <= 0 or threshold >= 1.0:
        raise InputInvalidError("threshold must be in (0, 1)")
    if max_frames <= 0:
        raise InputInvalidError("max_frames must be > 0")
    # Require consecutive settled frames so underdamped oscillation crossing 1.0 doesn't trigger early
    settled_run = 0
    required_run = max(3, int(round(fps * 0.15)))
    for f in range(1, max_frames + 1):
        val = spring(
            f,
            fps=fps,
            damping=damping,
            stiffness=stiffness,
            mass=mass,
            initial_velocity=initial_velocity,
        )
        if abs(1.0 - val) <= threshold:
            settled_run += 1
            if settled_run >= required_run:
                return f - required_run + 1
        else:
            settled_run = 0
    return max_frames


def animate_number(
    frame: float,
    start_frame: float,
    end_frame: float,
    from_val: float,
    to_val: float,
    *,
    easing: str | tuple[float, float, float, float] | Callable[[float], float] = "ease_out_cubic",
    decimals: int = 0,
) -> float | int:
    """按帧号确定性滚动插值数字（用于大数字卡片滚动跳变）。纯计算，无 I/O。"""
    if end_frame <= start_frame:
        raise InputInvalidError("end_frame must be > start_frame")
    if decimals < 0:
        raise InputInvalidError("decimals must be >= 0")
    val = interpolate(frame, [start_frame, end_frame], [from_val, to_val], easing=easing)
    return int(round(val)) if decimals == 0 else round(val, decimals)


def interpolate_color(
    frame: float,
    input_range: Sequence[float],
    hex_colors: Sequence[str],
    *,
    easing: str | tuple[float, float, float, float] | Callable[[float], float] = "linear",
) -> str:
    """在多个 ``#RRGGBB`` 颜色节点间按帧号确定性插值（如血红翻转金色）。纯计算，无 I/O。"""
    if len(input_range) < 2 or len(input_range) != len(hex_colors):
        raise InputInvalidError("input_range and hex_colors must have the same length >= 2")
    rgbs: list[tuple[int, int, int]] = []
    for c in hex_colors:
        s = c.strip().lstrip("#")
        if len(s) != 6:
            raise InputInvalidError(f"invalid #RRGGBB color: {c!r}")
        try:
            rgbs.append((int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)))
        except ValueError as exc:
            raise InputInvalidError(f"invalid #RRGGBB color: {c!r}") from exc
    r = int(round(interpolate(frame, input_range, [rgb[0] for rgb in rgbs], easing=easing)))
    g = int(round(interpolate(frame, input_range, [rgb[1] for rgb in rgbs], easing=easing)))
    b = int(round(interpolate(frame, input_range, [rgb[2] for rgb in rgbs], easing=easing)))
    return f"#{max(0, min(255, r)):02X}{max(0, min(255, g)):02X}{max(0, min(255, b)):02X}"


def latlon_to_xyz(lat_deg: float, lon_deg: float, radius: float = 1.0) -> tuple[float, float, float]:
    """将地理经纬度（度）转换为 Three.js Y-up 右手球面三维坐标 ``(x, y, z)``。纯计算，无 I/O。"""
    if radius <= 0 or not math.isfinite(radius):
        raise InputInvalidError("radius must be > 0")
    phi = math.radians(90.0 - lat_deg)
    theta = math.radians(lon_deg + 180.0)
    x = -radius * math.sin(phi) * math.cos(theta)
    y = radius * math.cos(phi)
    z = radius * math.sin(phi) * math.sin(theta)
    return (round(x, 6), round(y, 6), round(z, 6))


def sample_sphere_arc(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
    *,
    radius: float = 1.0,
    peak_height: float = 0.25,
    steps: int = 32,
) -> list[tuple[float, float, float]]:
    """采样两点间的 3D 球面拱形飞线坐标点（用于 3D 地球资本/兵力飞线）。纯计算，无 I/O。"""
    if steps < 2:
        raise InputInvalidError("steps must be >= 2")
    if peak_height < 0 or not math.isfinite(peak_height):
        raise InputInvalidError("peak_height must be >= 0")
    p1 = latlon_to_xyz(lat1, lon1, radius)
    p2 = latlon_to_xyz(lat2, lon2, radius)
    pts: list[tuple[float, float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        # Linear chord interpolation normalized onto sphere + parabolic altitude arch
        vx = p1[0] * (1.0 - t) + p2[0] * t
        vy = p1[1] * (1.0 - t) + p2[1] * t
        vz = p1[2] * (1.0 - t) + p2[2] * t
        norm = math.sqrt(vx * vx + vy * vy + vz * vz) or 1e-9
        alt = radius + peak_height * 4.0 * t * (1.0 - t)
        pts.append((round(vx / norm * alt, 6), round(vy / norm * alt, 6), round(vz / norm * alt, 6)))
    return pts


# ---------------------------------------------------------------------------
# 2. 声明式时间线编译与音效卡点规划（纯标准库，无 I/O）
# ---------------------------------------------------------------------------

SUPPORTED_TRANSITIONS: tuple[str, ...] = (
    "fade",
    "dissolve",
    "fadeblack",
    "fadewhite",
    "wipeleft",
    "wiperight",
    "wipeup",
    "wipedown",
    "slideleft",
    "slideright",
    "slideup",
    "slidedown",
    "smoothleft",
    "smoothright",
    "circleopen",
    "circleclose",
    "radial",
    "zoomin",
)


def compile_timeline(
    clips: Sequence[dict[str, Any]],
    *,
    fps: int = 30,
    transitions: Sequence[dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """将声明式片段与转场列表编译为帧级精确时间线（吸收 Remotion Series/TransitionSeries 设计）。

    纯计算，无 I/O，不修改输入。
    - 每个 clip 需提供 ``duration_frames``（正整数）或 ``duration_sec``（正浮点秒数）。
    - ``transitions``（可选）长度为 ``len(clips) - 1``；每项为 ``None``（硬切）或
      ``{"type": "fade", "duration_frames": 15}``（或 ``duration_sec``）。
    - 自动扣除转场重叠帧数，校验转场时长不超过相邻片段时长。
    """
    if not isinstance(fps, int) or isinstance(fps, bool) or fps <= 0:
        raise InputInvalidError("fps must be a positive integer")
    if not clips:
        raise InputInvalidError("clips must be a non-empty sequence")

    n = len(clips)
    if transitions is not None and len(transitions) != max(0, n - 1):
        raise InputInvalidError(f"transitions length must equal len(clips) - 1 ({max(0, n - 1)})")

    clip_frames: list[int] = []
    for idx, clip in enumerate(clips):
        if not isinstance(clip, dict):
            raise InputInvalidError(f"clip[{idx}] must be a dict")
        if "duration_frames" in clip and clip["duration_frames"] is not None:
            df = clip["duration_frames"]
            if not isinstance(df, int) or isinstance(df, bool) or df <= 0:
                raise InputInvalidError(f"clip[{idx}].duration_frames must be a positive int")
            clip_frames.append(df)
        elif "duration_sec" in clip and clip["duration_sec"] is not None:
            ds = float(clip["duration_sec"])
            if not math.isfinite(ds) or ds <= 0:
                raise InputInvalidError(f"clip[{idx}].duration_sec must be > 0")
            clip_frames.append(max(1, int(round(ds * fps))))
        else:
            raise InputInvalidError(f"clip[{idx}] requires duration_frames or duration_sec")

    trans_specs: list[dict[str, Any] | None] = [None] * max(0, n - 1)
    if transitions is not None:
        for idx, tr in enumerate(transitions):
            if tr is None:
                continue
            if not isinstance(tr, dict):
                raise InputInvalidError(f"transitions[{idx}] must be dict or None")
            tr_type = str(tr.get("type", "fade")).strip().lower()
            if tr_type not in SUPPORTED_TRANSITIONS:
                raise InputInvalidError(
                    f"transitions[{idx}].type={tr_type!r} not in {SUPPORTED_TRANSITIONS}"
                )
            if "duration_frames" in tr and tr["duration_frames"] is not None:
                tf = tr["duration_frames"]
                if not isinstance(tf, int) or isinstance(tf, bool) or tf < 0:
                    raise InputInvalidError(f"transitions[{idx}].duration_frames must be >= 0 int")
            elif "duration_sec" in tr and tr["duration_sec"] is not None:
                ts = float(tr["duration_sec"])
                if not math.isfinite(ts) or ts < 0:
                    raise InputInvalidError(f"transitions[{idx}].duration_sec must be >= 0")
                tf = int(round(ts * fps))
            else:
                raise InputInvalidError(f"transitions[{idx}] requires duration_frames or duration_sec")
            if tf == 0:
                continue
            if tf >= clip_frames[idx] or tf >= clip_frames[idx + 1]:
                raise InputInvalidError(
                    f"transitions[{idx}] overlap ({tf} frames) must be strictly less than "
                    f"adjacent clip lengths ({clip_frames[idx]}, {clip_frames[idx + 1]})"
                )
            trans_specs[idx] = {"type": tr_type, "duration_frames": tf}

    compiled_clips: list[dict[str, Any]] = []
    compiled_transitions: list[dict[str, Any]] = []
    cut_points_sec: list[float] = []

    cursor = 0
    for idx, clip in enumerate(clips):
        dur_f = clip_frames[idx]
        start_f = cursor
        end_f = start_f + dur_f
        compiled_clips.append(
            {
                "index": idx,
                "id": clip.get("id", f"clip_{idx}"),
                "source": clip.get("source"),
                "kind": clip.get("kind", "video"),
                "start_frame": start_f,
                "end_frame": end_f,
                "duration_frames": dur_f,
                "start_sec": round(start_f / fps, 6),
                "end_sec": round(end_f / fps, 6),
                "duration_sec": round(dur_f / fps, 6),
                "meta": dict(clip.get("meta", {})) if isinstance(clip.get("meta"), dict) else {},
            }
        )
        if idx < n - 1:
            tr = trans_specs[idx]
            if tr is not None:
                tf = tr["duration_frames"]
                tr_start = end_f - tf
                compiled_transitions.append(
                    {
                        "index": idx,
                        "from_clip": compiled_clips[idx]["id"],
                        "to_clip": clips[idx + 1].get("id", f"clip_{idx + 1}"),
                        "type": tr["type"],
                        "start_frame": tr_start,
                        "end_frame": end_f,
                        "duration_frames": tf,
                        "offset_sec": round(tr_start / fps, 6),
                        "duration_sec": round(tf / fps, 6),
                    }
                )
                cut_points_sec.append(round(tr_start / fps, 6))
                cursor = tr_start
            else:
                cut_points_sec.append(round(end_f / fps, 6))
                cursor = end_f
        else:
            cursor = end_f

    return {
        "fps": fps,
        "total_frames": cursor,
        "total_duration_sec": round(cursor / fps, 6),
        "clips": compiled_clips,
        "transitions": compiled_transitions,
        "cut_points_sec": cut_points_sec,
    }


def plan_sfx_cues(
    timeline_or_events: dict[str, Any] | Sequence[dict[str, Any]],
    sfx_map: dict[str, str],
    *,
    min_gap_sec: float = 0.15,
    default_gain: float = 0.65,
) -> list[dict[str, Any]]:
    """根据 ``compile_timeline`` 输出或自定义事件列表规划音效打点（防重叠碰撞）。

    纯计算，无 I/O。返回 ``[{"path", "start_sec", "gain", "event"}]``，
    可直接转换为 ``media_kit.AudioTrack`` 传给 ``mix_audio_tracks``。
    """
    if min_gap_sec < 0 or not math.isfinite(min_gap_sec):
        raise InputInvalidError("min_gap_sec must be >= 0")
    if default_gain <= 0 or not math.isfinite(default_gain):
        raise InputInvalidError("default_gain must be > 0")
    if not isinstance(sfx_map, dict):
        raise InputInvalidError("sfx_map must be a dict")

    events: list[dict[str, Any]] = []
    if isinstance(timeline_or_events, dict) and "clips" in timeline_or_events:
        tr_by_offset = {
            round(float(tr["offset_sec"]), 6): tr for tr in timeline_or_events.get("transitions", [])
        }
        for cut_sec in timeline_or_events.get("cut_points_sec", []):
            key = round(float(cut_sec), 6)
            if key in tr_by_offset:
                tr_type = tr_by_offset[key]["type"]
                ev_name = f"transition:{tr_type}" if f"transition:{tr_type}" in sfx_map else "transition"
                events.append({"time_sec": key, "event": ev_name})
            else:
                events.append({"time_sec": key, "event": "cut"})
    elif isinstance(timeline_or_events, Sequence):
        for idx, item in enumerate(timeline_or_events):
            if not isinstance(item, dict) or "time_sec" not in item or "event" not in item:
                raise InputInvalidError(f"events[{idx}] requires 'time_sec' and 'event'")
            t = float(item["time_sec"])
            if not math.isfinite(t) or t < 0:
                raise InputInvalidError(f"events[{idx}].time_sec must be >= 0")
            events.append(
                {
                    "time_sec": t,
                    "event": str(item["event"]),
                    "gain": float(item["gain"]) if "gain" in item else default_gain,
                }
            )
    else:
        raise InputInvalidError("timeline_or_events must be a CompiledTimeline dict or event sequence")

    events.sort(key=lambda e: e["time_sec"])
    cues: list[dict[str, Any]] = []
    last_sec = -1e9
    for ev in events:
        path = sfx_map.get(ev["event"])
        if not path:
            continue
        if ev["time_sec"] - last_sec < min_gap_sec:
            continue
        cues.append(
            {
                "path": str(path),
                "start_sec": round(ev["time_sec"], 6),
                "gain": float(ev.get("gain", default_gain)),
                "event": ev["event"],
            }
        )
        last_sec = ev["time_sec"]
    return cues


# ---------------------------------------------------------------------------
# 3. 平台安全区与中英混排词级动效字幕
# ---------------------------------------------------------------------------

MEDIA_SAFE_ZONES: dict[str, dict[str, float]] = {
    # 归一化边距（相对画幅宽/高比例），留出平台标题、点赞栏与底部文案区
    "douyin_9x16": {"top": 0.12, "bottom": 0.22, "left": 0.06, "right": 0.16},
    "xiaohongshu_9x16": {"top": 0.11, "bottom": 0.20, "left": 0.06, "right": 0.15},
    "shorts_9x16": {"top": 0.12, "bottom": 0.21, "left": 0.06, "right": 0.16},
    "reels_9x16": {"top": 0.14, "bottom": 0.22, "left": 0.06, "right": 0.16},
    "bilibili_16x9": {"top": 0.06, "bottom": 0.12, "left": 0.05, "right": 0.05},
    "youtube_16x9": {"top": 0.06, "bottom": 0.12, "left": 0.05, "right": 0.05},
}


def get_safe_zone(platform: str, *, width: int, height: int) -> dict[str, Any]:
    """返回指定平台与画幅的像素级安全区矩形。纯计算，无 I/O。"""
    if platform not in MEDIA_SAFE_ZONES:
        raise InputInvalidError(
            f"unknown platform safe zone: {platform!r}; supported: {tuple(MEDIA_SAFE_ZONES)}"
        )
    if width <= 0 or height <= 0:
        raise InputInvalidError("width and height must be positive integers")
    m = MEDIA_SAFE_ZONES[platform]
    left = int(round(width * m["left"]))
    right = int(round(width * (1.0 - m["right"])))
    top = int(round(height * m["top"]))
    bottom = int(round(height * (1.0 - m["bottom"])))
    return {
        "platform": platform,
        "canvas": (width, height),
        "box": (left, top, right, bottom),
        "x": left,
        "y": top,
        "width": right - left,
        "height": bottom - top,
        "margins": {
            "left": left,
            "right": width - right,
            "top": top,
            "bottom": height - bottom,
        },
    }


def check_safe_zone_overlap(
    box: tuple[int, int, int, int],
    safe_zone: dict[str, Any],
) -> dict[str, Any]:
    """检查元素包围盒 ``(left, top, right, bottom)`` 是否越出平台安全区。纯计算，无 I/O。"""
    if len(box) != 4:
        raise InputInvalidError("box must be (left, top, right, bottom)")
    bl, bt, br, bb = box
    if br <= bl or bb <= bt:
        raise InputInvalidError("box must have right > left and bottom > top")
    sz_box = safe_zone.get("box")
    if not isinstance(sz_box, tuple) or len(sz_box) != 4:
        raise InputInvalidError("safe_zone must be returned by get_safe_zone()")
    sl, st, sr, sb = sz_box
    overflow = {
        "left": max(0, sl - bl),
        "top": max(0, st - bt),
        "right": max(0, br - sr),
        "bottom": max(0, bb - sb),
    }
    violations = [side for side, px in overflow.items() if px > 0]
    return {
        "within_safe_zone": len(violations) == 0,
        "overflow_px": overflow,
        "violations": violations,
    }


_NO_LINE_START_PUNCT = set("，。！？、；：,.!?;:)]}）】》」』”’")


def _visual_width(text: str) -> float:
    total = 0.0
    for ch in text:
        if ord(ch) > 127:
            total += 1.0
        elif ch.isspace():
            total += 0.35
        else:
            total += 0.55
    return total


def _join_tokens(tokens: Sequence[dict[str, Any]]) -> str:
    if not tokens:
        return ""
    parts: list[str] = []
    for tok in tokens:
        w = tok["text"]
        if not parts:
            parts.append(w)
            continue
        prev = parts[-1]
        # Insert space only between two ASCII alphanumeric words
        if prev and w and prev[-1].isascii() and prev[-1].isalnum() and w[0].isascii() and w[0].isalnum():
            parts.append(" " + w)
        else:
            parts.append(w)
    return "".join(parts)


def paginate_word_captions(
    words: Sequence[dict[str, Any]],
    *,
    max_units_per_line: float = 14.0,
    max_lines: int = 1,
    max_page_sec: float = 2.6,
    pause_split_sec: float = 0.38,
) -> list[dict[str, Any]]:
    """中英混排词级字幕分页器（吸收 ``@remotion/captions`` 思想并针对中文优化）。

    纯计算，无 I/O。
    - ``words`` 每项包含 ``text``（或 ``word``）、``start_sec``、``end_sec``。
    - 按视觉宽度（中文=1.0、英文=0.55）、停顿间隔（``pause_split_sec``）、单页时长上限与
      禁行首标点规则自动分页，输出每页文本、起止时间与完整词级时间数组。
    """
    if max_units_per_line <= 0 or max_lines <= 0 or max_page_sec <= 0 or pause_split_sec < 0:
        raise InputInvalidError("pagination parameters must be positive (pause_split_sec >= 0)")
    if not words:
        return []

    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(words):
        if not isinstance(item, dict):
            raise InputInvalidError(f"words[{idx}] must be a dict")
        txt = str(item.get("text", item.get("word", ""))).strip()
        if not txt:
            continue
        st = float(item["start_sec"])
        en = float(item["end_sec"])
        if not (math.isfinite(st) and math.isfinite(en)) or st < 0 or en <= st:
            raise InputInvalidError(f"words[{idx}] has invalid start_sec/end_sec: {st}..{en}")
        normalized.append({"text": txt, "start_sec": st, "end_sec": en})

    if not normalized:
        return []

    max_page_units = max_units_per_line * max_lines
    pages: list[dict[str, Any]] = []
    cur: list[dict[str, Any]] = []
    cur_units = 0.0

    def _flush() -> None:
        nonlocal cur, cur_units
        if not cur:
            return
        # Wrap into lines if max_lines > 1
        lines: list[list[dict[str, Any]]] = [[]]
        line_u = 0.0
        for tok in cur:
            tu = _visual_width(tok["text"])
            if (
                lines[-1]
                and line_u + tu > max_units_per_line
                and len(lines) < max_lines
                and tok["text"][0] not in _NO_LINE_START_PUNCT
            ):
                lines.append([tok])
                line_u = tu
            else:
                lines[-1].append(tok)
                line_u += tu
        rendered_text = "\n".join(_join_tokens(ln) for ln in lines)
        pages.append(
            {
                "index": len(pages),
                "start_sec": round(cur[0]["start_sec"], 6),
                "end_sec": round(cur[-1]["end_sec"], 6),
                "text": rendered_text,
                "words": list(cur),
            }
        )
        cur = []
        cur_units = 0.0

    for tok in normalized:
        tu = _visual_width(tok["text"])
        if cur:
            gap = tok["start_sec"] - cur[-1]["end_sec"]
            span = tok["end_sec"] - cur[0]["start_sec"]
            is_punct_only = all(ch in _NO_LINE_START_PUNCT for ch in tok["text"])
            if not is_punct_only and (
                gap >= pause_split_sec
                or span > max_page_sec
                or (cur_units + tu > max_page_units)
            ):
                _flush()
        cur.append(tok)
        cur_units += tu
    _flush()
    return pages


def _hex_to_ass_color(hex_color: str) -> str:
    """将 ``#RRGGBB`` 或 ``#RRGGBBAA``（AA 为不透明度 00=透明, FF=不透明）转为 ASS ``&HAABBGGRR``。"""
    s = hex_color.strip().lstrip("#")
    if len(s) == 6:
        rr, gg, bb = s[0:2], s[2:4], s[4:6]
        ass_alpha = "00"
    elif len(s) == 8:
        rr, gg, bb = s[0:2], s[2:4], s[4:6]
        opacity = int(s[6:8], 16)
        ass_alpha = f"{255 - opacity:02X}"
    else:
        raise InputInvalidError(f"invalid hex color: {hex_color!r}; expected #RRGGBB or #RRGGBBAA")
    try:
        int(rr, 16)
        int(gg, 16)
        int(bb, 16)
    except ValueError as exc:
        raise InputInvalidError(f"invalid hex color: {hex_color!r}") from exc
    return f"&H{ass_alpha}{bb.upper()}{gg.upper()}{rr.upper()}"


def _format_ass_time(sec: float) -> str:
    cs_total = max(0, int(round(sec * 100)))
    h = cs_total // 360000
    rem = cs_total % 360000
    m = rem // 6000
    rem %= 6000
    s = rem // 100
    cs = rem % 100
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}").replace("\n", r"\N")


def generate_styled_ass(
    pages: Sequence[dict[str, Any]],
    *,
    width: int = 1080,
    height: int = 1920,
    preset: str = "karaoke_pop",
    font_name: str = "PingFang SC",
    font_size: int | None = None,
    primary_color: str = "#FFFFFF",
    highlight_color: str = "#FFD400",
    outline_color: str = "#000000",
    back_color: str = "#00000099",
    margin_v: int | None = None,
    safe_zone_platform: str | None = None,
) -> str:
    """将词级字幕页或普通字幕条目编译为带高级动效与样式的 ASS 文本。

    纯计算，无 I/O。
    - ``preset`` 支持：
      - ``"karaoke_pop"``：逐词高亮变色 + 轻微弹跳放大（适合短视频/科普）
      - ``"clean_box"``：半透明背景框 + 柔和淡入淡出
      - ``"cinematic"``：电影感细描边简约字幕
    """
    valid_presets = ("karaoke_pop", "clean_box", "cinematic")
    if preset not in valid_presets:
        raise InputInvalidError(f"preset must be one of {valid_presets}")
    if width <= 0 or height <= 0:
        raise InputInvalidError("width and height must be positive integers")

    fsize = font_size if font_size is not None else max(28, int(round(min(width, height) * 0.062)))
    if margin_v is not None:
        mv = margin_v
    elif safe_zone_platform is not None:
        sz = get_safe_zone(safe_zone_platform, width=width, height=height)
        mv = sz["margins"]["bottom"] + 20
    else:
        mv = int(round(height * (0.20 if height > width else 0.08)))

    prim = _hex_to_ass_color(primary_color)
    high = _hex_to_ass_color(highlight_color)
    outl = _hex_to_ass_color(outline_color)
    back = _hex_to_ass_color(back_color)

    border_style = 3 if preset == "clean_box" else 1
    outline_px = 5 if preset == "karaoke_pop" else (8 if preset == "clean_box" else 2)
    shadow_px = 2 if preset == "karaoke_pop" else (0 if preset == "clean_box" else 1)
    bold = -1 if preset == "karaoke_pop" else 0

    header = [
        "[Script Info]",
        "ScriptType: v4.00+",
        f"PlayResX: {width}",
        f"PlayResY: {height}",
        "WrapStyle: 2",
        "ScaledBorderAndShadow: yes",
        "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Default,{font_name},{fsize},{prim},{high},{outl},{back},"
        f"{bold},0,0,0,100,100,1,0,{border_style},{outline_px},{shadow_px},2,48,48,{mv},1",
        "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    lines = list(header)
    for page in pages:
        st = float(page["start_sec"])
        en = float(page["end_sec"])
        if en <= st:
            continue
        words = page.get("words")
        if preset == "karaoke_pop" and words and len(words) > 0:
            # Generate active-word highlight events for crisp pop effect
            for active_idx, active_w in enumerate(words):
                w_st = max(st, float(active_w["start_sec"]))
                w_en = min(en, float(active_w["end_sec"]))
                if active_idx + 1 < len(words):
                    next_st = float(words[active_idx + 1]["start_sec"])
                    w_en = max(w_en, min(en, next_st))
                else:
                    w_en = max(w_en, en)
                if w_en <= w_st:
                    continue
                parts: list[str] = []
                for j, tok in enumerate(words):
                    raw_t = _escape_ass_text(str(tok["text"]))
                    sep = ""
                    if j > 0:
                        prev_t = str(words[j - 1]["text"])
                        if (
                            prev_t
                            and raw_t
                            and prev_t[-1].isascii()
                            and prev_t[-1].isalnum()
                            and raw_t[0].isascii()
                            and raw_t[0].isalnum()
                        ):
                            sep = " "
                    if j == active_idx:
                        parts.append(
                            f"{sep}{{\\1c{high}\\fscx112\\fscy112\\t(0,90,\\fscx100\\fscy100)}}{raw_t}{{\\r}}"
                        )
                    else:
                        parts.append(f"{sep}{raw_t}")
                body = "".join(parts)
                lines.append(
                    f"Dialogue: 0,{_format_ass_time(w_st)},{_format_ass_time(w_en)},Default,,0,0,0,,{body}"
                )
        else:
            txt = _escape_ass_text(str(page.get("text", "")))
            fx = r"{\fad(120,100)}" if preset in ("clean_box", "cinematic") else r"{\fad(80,80)}"
            lines.append(
                f"Dialogue: 0,{_format_ass_time(st)},{_format_ass_time(en)},Default,,0,0,0,,{fx}{txt}"
            )

    return "\n".join(lines) + "\n"


def write_styled_ass(
    pages: Sequence[dict[str, Any]],
    output_path: str | pathlib.Path,
    **kwargs: Any,
) -> pathlib.Path:
    """生成并原子写入高级样式 ASS 字幕文件。"""
    content = generate_styled_ass(pages, **kwargs)
    return write_text(output_path, content)


# ---------------------------------------------------------------------------
# 内部 FFmpeg 工具辅助
# ---------------------------------------------------------------------------

def _require_bin(bin_name: str) -> str:
    resolved = shutil.which(bin_name)
    if resolved is None:
        raise SourceUnavailableError(f"required binary not found on PATH: {bin_name}")
    return resolved


def _run_subprocess(
    cmd: list[str],
    *,
    timeout_seconds: float,
    stage: str,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise BudgetExceededError(f"{stage} timed out after {timeout_seconds}s") from exc
    except OSError as exc:
        raise SourceUnavailableError(f"{stage} failed to launch: {exc}") from exc
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-600:]
        raise ContractViolationError(f"{stage} failed (exit {proc.returncode}): {err_tail}")
    return proc


def _probe_duration_and_audio(
    file_path: pathlib.Path,
    *,
    ffprobe_bin: str = "ffprobe",
    timeout_seconds: float = 30.0,
) -> tuple[float, bool]:
    bin_path = _require_bin(ffprobe_bin)
    if not file_path.exists():
        raise InputInvalidError(f"media file not found: {file_path}")
    cmd = [
        bin_path,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type",
        "-of",
        "json",
        str(file_path),
    ]
    proc = _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="ffprobe")
    try:
        data = json.loads(proc.stdout)
        dur = float(data["format"]["duration"])
        has_audio = any(s.get("codec_type") == "audio" for s in data.get("streams", []))
    except (KeyError, TypeError, ValueError) as exc:
        raise ContractViolationError(f"unable to parse ffprobe output for {file_path}") from exc
    if not math.isfinite(dur) or dur <= 0:
        raise InputInvalidError(f"invalid media duration for {file_path}: {dur}")
    return dur, has_audio


def _validate_even_size(width: int, height: int) -> None:
    if width <= 0 or height <= 0 or width % 2 != 0 or height % 2 != 0:
        raise InputInvalidError(f"width and height must be positive even integers, got {width}x{height}")


def _atomic_tmp_path(output_path: pathlib.Path, suffix: str | None = None) -> pathlib.Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ext = suffix if suffix is not None else output_path.suffix
    fd, tmp_name = tempfile.mkstemp(prefix=".motion_", suffix=ext, dir=str(output_path.parent))
    os.close(fd)
    return pathlib.Path(tmp_name)


def _escape_ffmpeg_filter_path(path: pathlib.Path) -> str:
    s = str(path.resolve())
    return s.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


# ---------------------------------------------------------------------------
# 4. 电影级 FFmpeg 视觉合成原语
# ---------------------------------------------------------------------------

def _ffmpeg_has_filter(ffmpeg_path: str, filter_name: str) -> bool:
    try:
        proc = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-filters"],
            capture_output=True,
            text=True,
            timeout=10.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    pattern = re.compile(rf"\s+{re.escape(filter_name)}\s+")
    return bool(pattern.search(proc.stdout or ""))


def burn_subtitles(
    video_path: str | pathlib.Path,
    subtitle_path: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    fonts_dir: str | pathlib.Path | None = None,
    crf: int = 20,
    preset: str = "medium",
    encoder: str = "cpu",
    timeout_seconds: float = 180.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """将 ASS/SRT 字幕硬烧录进视频（原子落盘，输出 H.264/AAC MP4）。

    要求本机 FFmpeg 编译启用了 ``libass``（具备 ``ass`` / ``subtitles`` 滤镜）；
    缺失时抛 ``SourceUnavailableError``。
    """
    ff = _require_bin(ffmpeg_bin)
    v_in = pathlib.Path(video_path)
    s_in = pathlib.Path(subtitle_path)
    out = pathlib.Path(output_path)
    if not v_in.exists():
        raise InputInvalidError(f"video_path not found: {v_in}")
    if not s_in.exists():
        raise InputInvalidError(f"subtitle_path not found: {s_in}")

    filter_name = "ass" if s_in.suffix.lower() == ".ass" else "subtitles"
    if not _ffmpeg_has_filter(ff, filter_name):
        raise SourceUnavailableError(
            f"ffmpeg build lacks '{filter_name}' filter (libass); "
            "install ffmpeg with libass or render captions via render_html_frames()"
        )

    sub_escaped = _escape_ffmpeg_filter_path(s_in)
    vf = f"{filter_name}='{sub_escaped}'"
    if fonts_dir is not None:
        fd_path = pathlib.Path(fonts_dir)
        if not fd_path.exists():
            raise InputInvalidError(f"fonts_dir not found: {fd_path}")
        vf += f":fontsdir='{_escape_ffmpeg_filter_path(fd_path)}'"

    v_args = build_video_encode_args(
        encoder=encoder, crf=crf, preset=preset, pix_fmt="yuv420p", ffmpeg_bin=ff
    )
    tmp = _atomic_tmp_path(out)
    try:
        cmd = [
            ff,
            "-y",
            "-v",
            "error",
            "-i",
            str(v_in),
            "-vf",
            vf,
            *v_args,
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(tmp),
        ]
        _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="burn_subtitles")
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def render_motion_image_clip(
    image_path: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    duration_sec: float,
    width: int,
    height: int,
    fps: int = 30,
    motion: str = "zoom_in",
    start_scale: float = 1.0,
    end_scale: float = 1.12,
    focus: tuple[float, float] = (0.5, 0.5),
    pan_end_focus: tuple[float, float] | None = None,
    crf: int = 20,
    preset: str = "medium",
    encoder: str = "cpu",
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """将单张静图渲染为带平滑 Ken Burns 运镜的 MP4 片段（消除 PPT 死图感，原子落盘）。

    - ``motion`` 支持：``"zoom_in"``、``"zoom_out"``、``"pan"``、``"static"``。
    - 采用 2x 超采样平滑缩放，避免 FFmpeg ``zoompan`` 整数像素抖动。
    """
    ff = _require_bin(ffmpeg_bin)
    img = pathlib.Path(image_path)
    out = pathlib.Path(output_path)
    if not img.exists():
        raise InputInvalidError(f"image_path not found: {img}")
    _validate_even_size(width, height)
    if duration_sec <= 0 or not math.isfinite(duration_sec):
        raise InputInvalidError("duration_sec must be > 0")
    if fps <= 0:
        raise InputInvalidError("fps must be > 0")
    valid_motions = ("zoom_in", "zoom_out", "pan", "static")
    if motion not in valid_motions:
        raise InputInvalidError(f"motion must be one of {valid_motions}")
    if start_scale < 1.0 or end_scale < 1.0:
        raise InputInvalidError("start_scale and end_scale must be >= 1.0")
    fx0, fy0 = focus
    if not (0.0 <= fx0 <= 1.0 and 0.0 <= fy0 <= 1.0):
        raise InputInvalidError("focus coordinates must be in [0, 1]")

    total_frames = max(1, int(round(duration_sec * fps)))
    denom = max(1, total_frames - 1)
    # Smoothstep progress: p = 3t^2 - 2t^3 where t = on/denom
    t_expr = f"(on/{denom})"
    p_expr = f"(3*{t_expr}*{t_expr}-2*{t_expr}*{t_expr}*{t_expr})"

    if motion == "zoom_in":
        s0, s1 = min(start_scale, end_scale), max(start_scale, end_scale)
        fx1, fy1 = fx0, fy0
    elif motion == "zoom_out":
        s0, s1 = max(start_scale, end_scale), min(start_scale, end_scale)
        fx1, fy1 = fx0, fy0
    elif motion == "pan":
        s0 = s1 = max(1.08, start_scale, end_scale)
        fx1, fy1 = pan_end_focus if pan_end_focus is not None else (1.0 - fx0, fy0)
        if not (0.0 <= fx1 <= 1.0 and 0.0 <= fy1 <= 1.0):
            raise InputInvalidError("pan_end_focus coordinates must be in [0, 1]")
    else:
        s0 = s1 = 1.0
        fx1, fy1 = fx0, fy0

    z_expr = f"{s0:.6f}+({s1 - s0:.6f})*{p_expr}"
    fx_expr = f"({fx0:.6f}+({fx1 - fx0:.6f})*{p_expr})"
    fy_expr = f"({fy0:.6f}+({fy1 - fy0:.6f})*{p_expr})"
    x_expr = f"(iw-iw/zoom)*{fx_expr}"
    y_expr = f"(ih-ih/zoom)*{fy_expr}"

    # 2x supersample canvas before zoompan for sub-pixel smooth motion
    up_w = width * 2
    up_h = height * 2
    vf = (
        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
        f"crop={up_w}:{up_h},setsar=1,"
        f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={total_frames}:s={width}x{height}:fps={fps},"
        f"format=yuv420p"
    )

    v_args = build_video_encode_args(
        encoder=encoder, crf=crf, preset=preset, pix_fmt="yuv420p", ffmpeg_bin=ff
    )
    tmp = _atomic_tmp_path(out, suffix=".mp4")
    try:
        cmd = [
            ff,
            "-y",
            "-v",
            "error",
            "-loop",
            "1",
            "-i",
            str(img),
            "-vf",
            vf,
            "-frames:v",
            str(total_frames),
            "-r",
            str(fps),
            *v_args,
            "-an",
            "-movflags",
            "+faststart",
            str(tmp),
        ]
        _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="render_motion_image_clip")
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def concatenate_with_transitions(
    inputs: Sequence[str | pathlib.Path],
    output_path: str | pathlib.Path,
    *,
    width: int,
    height: int,
    fps: int = 30,
    transition: str = "fade",
    transition_sec: float = 0.5,
    transitions: Sequence[dict[str, Any] | None] | None = None,
    fit_mode: str = "cover",
    audio_mode: str = "drop",
    sample_rate: int = 48000,
    channels: int = 2,
    crf: int = 20,
    preset: str = "medium",
    encoder: str = "cpu",
    timeout_seconds: float = 300.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> pathlib.Path:
    """用 FFmpeg ``xfade`` / ``acrossfade`` 将多段视频带转场拼接为统一规格 MP4（原子落盘）。

    - 自动通过 ``ffprobe`` 探测各段时长并调用 ``compile_timeline`` 计算精确转场偏移。
    - ``fit_mode`` 支持 ``"cover"``（居中裁切）或 ``"contain"``（黑边居中）。
    - ``audio_mode`` 支持 ``"drop"``（丢弃音轨，推荐后续统一混音）或 ``"keep"``（音频交叉淡化）。
    """
    ff = _require_bin(ffmpeg_bin)
    _validate_even_size(width, height)
    if not inputs:
        raise InputInvalidError("inputs must be non-empty")
    if fit_mode not in ("cover", "contain"):
        raise InputInvalidError("fit_mode must be 'cover' or 'contain'")
    if audio_mode not in ("drop", "keep"):
        raise InputInvalidError("audio_mode must be 'drop' or 'keep'")

    paths = [pathlib.Path(p) for p in inputs]
    durations_audio = [
        _probe_duration_and_audio(p, ffprobe_bin=ffprobe_bin) for p in paths
    ]
    n = len(paths)

    if transitions is None:
        tr_list: list[dict[str, Any] | None] = [
            {"type": transition, "duration_sec": transition_sec} for _ in range(max(0, n - 1))
        ]
    else:
        tr_list = list(transitions)

    compiled = compile_timeline(
        [{"source": str(p), "duration_sec": dur} for p, (dur, _) in zip(paths, durations_audio)],
        fps=fps,
        transitions=tr_list,
    )

    scale_chain = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
        if fit_mode == "cover"
        else f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"
    )

    filter_parts: list[str] = []
    for idx in range(n):
        filter_parts.append(
            f"[{idx}:v]{scale_chain},fps={fps},format=yuv420p,setsar=1,setpts=PTS-STARTPTS[v{idx}]"
        )
        if audio_mode == "keep":
            dur, has_audio = durations_audio[idx]
            ch_layout = "stereo" if channels == 2 else "mono"
            if has_audio:
                filter_parts.append(
                    f"[{idx}:a]aresample={sample_rate},aformat=sample_rates={sample_rate}:channel_layouts={ch_layout},"
                    f"asetpts=PTS-STARTPTS[a{idx}]"
                )
            else:
                filter_parts.append(
                    f"anullsrc=r={sample_rate}:cl={ch_layout},atrim=duration={dur:.6f},asetpts=PTS-STARTPTS[a{idx}]"
                )

    if n == 1:
        v_out = "[v0]"
        a_out = "[a0]" if audio_mode == "keep" else None
    else:
        tr_by_idx = {tr["index"]: tr for tr in compiled["transitions"]}
        prev_v = "v0"
        prev_a = "a0"
        for idx in range(n - 1):
            next_v = f"v{idx + 1}"
            out_v = f"xv{idx + 1}"
            tr = tr_by_idx.get(idx)
            if tr is not None:
                filter_parts.append(
                    f"[{prev_v}][{next_v}]xfade=transition={tr['type']}:"
                    f"duration={tr['duration_sec']:.6f}:offset={tr['offset_sec']:.6f}[{out_v}]"
                )
            else:
                filter_parts.append(f"[{prev_v}][{next_v}]concat=n=2:v=1:a=0[{out_v}]")
            prev_v = out_v

            if audio_mode == "keep":
                next_a = f"a{idx + 1}"
                out_a = f"xa{idx + 1}"
                if tr is not None:
                    filter_parts.append(
                        f"[{prev_a}][{next_a}]acrossfade=d={tr['duration_sec']:.6f}:c1=tri:c2=tri[{out_a}]"
                    )
                else:
                    filter_parts.append(f"[{prev_a}][{next_a}]concat=n=2:v=0:a=1[{out_a}]")
                prev_a = out_a
        v_out = f"[{prev_v}]"
        a_out = f"[{prev_a}]" if audio_mode == "keep" else None

    v_args = build_video_encode_args(
        encoder=encoder, crf=crf, preset=preset, pix_fmt="yuv420p", ffmpeg_bin=ff
    )
    out = pathlib.Path(output_path)
    tmp = _atomic_tmp_path(out, suffix=".mp4")
    try:
        cmd: list[str] = [ff, "-y", "-v", "error"]
        for p in paths:
            cmd.extend(["-i", str(p)])
        cmd.extend(["-filter_complex", ";".join(filter_parts), "-map", v_out])
        if a_out is not None:
            cmd.extend(["-map", a_out, "-c:a", "aac", "-b:a", "192k"])
        else:
            cmd.append("-an")
        cmd.extend(
            [
                *v_args,
                "-movflags",
                "+faststart",
                str(tmp),
            ]
        )
        _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="concatenate_with_transitions")
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def overlay_visual_layer(
    base_video_path: str | pathlib.Path,
    overlay_path: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    x: str | int = "(W-w)/2",
    y: str | int = "(H-h)/2",
    scale_width: int | None = None,
    scale_height: int | None = None,
    opacity: float = 1.0,
    fade_in_sec: float = 0.0,
    fade_out_sec: float = 0.0,
    overlay_is_still: bool = False,
    crf: int = 20,
    preset: str = "medium",
    encoder: str = "cpu",
    timeout_seconds: float = 180.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> pathlib.Path:
    """将透明通道动效视频、PNG 贴纸或画中画叠合到主视频指定时空位置（原子落盘）。"""
    ff = _require_bin(ffmpeg_bin)
    base_p = pathlib.Path(base_video_path)
    ov_p = pathlib.Path(overlay_path)
    out = pathlib.Path(output_path)
    if not base_p.exists():
        raise InputInvalidError(f"base_video_path not found: {base_p}")
    if not ov_p.exists():
        raise InputInvalidError(f"overlay_path not found: {ov_p}")
    if start_sec < 0 or not math.isfinite(start_sec):
        raise InputInvalidError("start_sec must be >= 0")
    if end_sec is not None and end_sec <= start_sec:
        raise InputInvalidError("end_sec must be > start_sec")
    if not (0.0 <= opacity <= 1.0):
        raise InputInvalidError("opacity must be in [0, 1]")
    if fade_in_sec < 0 or fade_out_sec < 0:
        raise InputInvalidError("fade_in_sec and fade_out_sec must be >= 0")

    base_dur, _ = _probe_duration_and_audio(base_p, ffprobe_bin=ffprobe_bin)
    eff_end = min(base_dur, end_sec) if end_sec is not None else base_dur
    ov_dur = max(0.05, eff_end - start_sec)

    ov_filters: list[str] = ["format=rgba"]
    if scale_width is not None or scale_height is not None:
        sw = scale_width if scale_width is not None else -1
        sh = scale_height if scale_height is not None else -1
        ov_filters.append(f"scale={sw}:{sh}")
    if opacity < 1.0:
        ov_filters.append(f"colorchannelmixer=aa={opacity:.4f}")
    if fade_in_sec > 0:
        ov_filters.append(f"fade=t=in:st=0:d={fade_in_sec:.4f}:alpha=1")
    if fade_out_sec > 0:
        fade_out_st = max(0.0, ov_dur - fade_out_sec)
        ov_filters.append(f"fade=t=out:st={fade_out_st:.4f}:d={fade_out_sec:.4f}:alpha=1")
    ov_filters.append(f"setpts=PTS-STARTPTS+{start_sec:.6f}/TB")

    enable_expr = f"between(t,{start_sec:.6f},{eff_end:.6f})"
    fc = (
        f"[1:v]{','.join(ov_filters)}[ov];"
        f"[0:v][ov]overlay=x={x}:y={y}:enable='{enable_expr}':eof_action=pass,format=yuv420p[vout]"
    )

    tmp = _atomic_tmp_path(out, suffix=".mp4")
    try:
        cmd: list[str] = [ff, "-y", "-v", "error", "-i", str(base_p)]
        if overlay_is_still:
            cmd.extend(["-loop", "1", "-t", f"{ov_dur:.6f}"])
        elif ov_p.suffix.lower() == ".webm":
            # FFmpeg's default vp9 decoder strips alpha; libvpx-vp9 preserves yuva420p
            cmd.extend(["-c:v", "libvpx-vp9"])
        v_args = build_video_encode_args(
            encoder=encoder, crf=crf, preset=preset, pix_fmt="yuv420p", color_bt709=True, ffmpeg_bin=ff
        )
        cmd.extend(
            [
                "-i",
                str(ov_p),
                "-filter_complex",
                fc,
                "-map",
                "[vout]",
                "-map",
                "0:a?",
                *v_args,
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(tmp),
            ]
        )
        _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="overlay_visual_layer")
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def apply_color_grade(
    video_path: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    lut_path: str | pathlib.Path | None = None,
    brightness: float = 0.0,
    contrast: float = 1.0,
    saturation: float = 1.0,
    gamma: float = 1.0,
    vignette: float = 0.0,
    grain: float = 0.0,
    crf: int = 20,
    preset: str = "medium",
    encoder: str = "cpu",
    timeout_seconds: float = 180.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """对视频应用统一电影调色（支持 ``.cube`` 3D LUT、色度微调、暗角与胶片颗粒，原子落盘）。"""
    ff = _require_bin(ffmpeg_bin)
    v_in = pathlib.Path(video_path)
    out = pathlib.Path(output_path)
    if not v_in.exists():
        raise InputInvalidError(f"video_path not found: {v_in}")
    if not (-1.0 <= brightness <= 1.0):
        raise InputInvalidError("brightness must be in [-1, 1]")
    if not (0.0 <= contrast <= 3.0) or not (0.0 <= saturation <= 3.0) or not (0.1 <= gamma <= 5.0):
        raise InputInvalidError("contrast/saturation must be in [0, 3], gamma in [0.1, 5]")
    if not (0.0 <= vignette <= 1.0) or not (0.0 <= grain <= 40.0):
        raise InputInvalidError("vignette must be in [0, 1], grain in [0, 40]")

    filters: list[str] = []
    if lut_path is not None:
        lp = pathlib.Path(lut_path)
        if not lp.exists():
            raise InputInvalidError(f"lut_path not found: {lp}")
        filters.append(f"lut3d='{_escape_ffmpeg_filter_path(lp)}'")
    if brightness != 0.0 or contrast != 1.0 or saturation != 1.0 or gamma != 1.0:
        filters.append(
            f"eq=brightness={brightness:.4f}:contrast={contrast:.4f}:"
            f"saturation={saturation:.4f}:gamma={gamma:.4f}"
        )
    if vignette > 0.0:
        angle = 0.25 + vignette * 0.75  # radians
        filters.append(f"vignette=angle={angle:.4f}")
    if grain > 0.0:
        filters.append(f"noise=alls={int(round(grain))}:allf=t+u")
    filters.append("format=yuv420p")

    v_args = build_video_encode_args(
        encoder=encoder, crf=crf, preset=preset, pix_fmt="yuv420p", color_bt709=True, ffmpeg_bin=ff
    )
    tmp = _atomic_tmp_path(out, suffix=".mp4")
    try:
        cmd = [
            ff,
            "-y",
            "-v",
            "error",
            "-i",
            str(v_in),
            "-vf",
            ",".join(filters),
            *v_args,
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
            str(tmp),
        ]
        _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="apply_color_grade")
        os.replace(tmp, out)
        return out
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 5. 无头 HTML/SVG 确定性逐帧渲染（吸收 Remotion 核心渲染协议）
# ---------------------------------------------------------------------------

def render_html_frames(
    html_source: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    width: int,
    height: int,
    fps: int = 30,
    duration_frames: int,
    props: dict[str, Any] | None = None,
    transparent: bool = False,
    webgl: bool = False,
    crf: int = 18,
    timeout_seconds: float = 300.0,
    ffmpeg_bin: str = "ffmpeg",
) -> pathlib.Path:
    """用无头浏览器确定性步进 ``frame = 0..duration_frames-1`` 渲染 HTML/SVG 动效视频（原子落盘）。

    前端页面只需可选暴露 ``window.seekFrame(frame, fps, props)``（支持 async）；
    每帧渲染完成后通过管道直喂 FFmpeg：
    - ``transparent=False``：输出 H.264 MP4（``yuv420p`` + ``+faststart``）
    - ``transparent=True``：输出带 Alpha 透明通道的 WebM（VP9 ``yuva420p``，推荐 `.webm` 后缀）

    依赖可选 Python 包 ``playwright``（及已安装的 Chromium）与系统 ``ffmpeg``。
    """
    ff = _require_bin(ffmpeg_bin)
    _validate_even_size(width, height)
    if fps <= 0 or duration_frames <= 0:
        raise InputInvalidError("fps and duration_frames must be positive integers")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SourceUnavailableError(
            "playwright is required for render_html_frames(); install playwright and chromium"
        ) from exc

    is_file = isinstance(html_source, pathlib.Path) or (
        isinstance(html_source, str) and "<" not in html_source and pathlib.Path(html_source).exists()
    )
    if is_file:
        html_path = pathlib.Path(html_source).resolve()
        if not html_path.exists():
            raise InputInvalidError(f"html_source file not found: {html_path}")
        page_url: str | None = html_path.as_uri()
        raw_html: str | None = None
    else:
        if not isinstance(html_source, str) or not html_source.strip():
            raise InputInvalidError("html_source must be an existing file path or non-empty HTML string")
        page_url = None
        raw_html = html_source

    out = pathlib.Path(output_path)
    default_ext = ".webm" if transparent else ".mp4"
    tmp = _atomic_tmp_path(out, suffix=out.suffix or default_ext)
    props_payload = props or {}

    if transparent:
        encode_args = [
            "-c:v",
            "libvpx-vp9",
            "-pix_fmt",
            "yuva420p",
            "-auto-alt-ref",
            "0",
            "-b:v",
            "0",
            "-crf",
            str(crf),
        ]
    else:
        encode_args = [
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-crf",
            str(crf),
            "-preset",
            "medium",
            "-movflags",
            "+faststart",
        ]

    cmd = [
        ff,
        "-y",
        "-v",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-framerate",
        str(fps),
        "-i",
        "-",
        *encode_args,
        str(tmp),
    ]

    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        try:
            with sync_playwright() as pw:
                launch_args = (
                    ["--enable-webgl", "--ignore-gpu-blocklist", "--enable-unsafe-swiftshader"]
                    if webgl
                    else []
                )
                browser = pw.chromium.launch(args=launch_args)
                try:
                    page = browser.new_page(viewport={"width": width, "height": height})
                    if page_url is not None:
                        page.goto(page_url, wait_until="load", timeout=int(timeout_seconds * 1000))
                    else:
                        assert raw_html is not None
                        page.set_content(raw_html, wait_until="load", timeout=int(timeout_seconds * 1000))

                    for frame_idx in range(duration_frames):
                        page.evaluate(
                            """async ([f, fpsVal, p]) => {
                                if (typeof window.seekFrame === 'function') {
                                    await window.seekFrame(f, fpsVal, p);
                                }
                            }""",
                            [frame_idx, fps, props_payload],
                        )
                        png_bytes = page.screenshot(type="png", omit_background=transparent)
                        proc.stdin.write(png_bytes)
                finally:
                    browser.close()
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

        proc.wait(timeout=timeout_seconds)
        stderr_bytes = proc.stderr.read() if proc.stderr is not None else b""
        if proc.returncode != 0:
            err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()[-600:]
            raise ContractViolationError(f"render_html_frames ffmpeg failed: {err_msg}")
        os.replace(tmp, out)
        return out
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise BudgetExceededError(f"render_html_frames timed out after {timeout_seconds}s") from exc
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# 6. Agent 视觉自检原语（Contact Sheet 网格图）
# ---------------------------------------------------------------------------

def render_contact_sheet(
    video_path: str | pathlib.Path,
    output_path: str | pathlib.Path,
    *,
    cols: int = 4,
    rows: int = 3,
    thumb_width: int = 320,
    timestamps: Sequence[float] | None = None,
    time_range: tuple[float, float] | None = None,
    annotate: bool = True,
    timeout_seconds: float = 120.0,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> dict[str, Any]:
    """将视频按指定时间点、局部区间 ``time_range=(start_sec, end_sec)`` 或全片均匀采样抽帧，拼成带时间码标注的网格图供 VLM Agent 审片（原子落盘）。

    依赖系统 ``ffmpeg`` / ``ffprobe`` 与可选包 ``Pillow``。各采样帧由最多 8 个并发
    ``ffmpeg`` 子进程独立抽取，再按时间顺序组装，输出与逐帧串行版本一致。
    """
    ff = _require_bin(ffmpeg_bin)
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise SourceUnavailableError(
            "Pillow is required for render_contact_sheet(); install with [image] extra"
        ) from exc

    v_in = pathlib.Path(video_path)
    out = pathlib.Path(output_path)
    if not v_in.exists():
        raise InputInvalidError(f"video_path not found: {v_in}")
    if cols <= 0 or rows <= 0 or thumb_width <= 0:
        raise InputInvalidError("cols, rows, and thumb_width must be positive integers")

    dur, _ = _probe_duration_and_audio(v_in, ffprobe_bin=ffprobe_bin)
    max_cells = cols * rows
    if timestamps is not None:
        sample_ts = [max(0.0, min(dur - 0.01, float(t))) for t in timestamps[:max_cells]]
        if not sample_ts:
            raise InputInvalidError("timestamps must be non-empty when provided")
    elif time_range is not None:
        if len(time_range) != 2:
            raise InputInvalidError("time_range must be a (start_sec, end_sec) tuple")
        t0, t1 = float(time_range[0]), float(time_range[1])
        if t0 < 0.0 or t1 <= t0:
            raise InputInvalidError("time_range must satisfy 0 <= start_sec < end_sec")
        lo = min(t0, max(0.0, dur - 0.01))
        hi = min(t1, max(lo, dur - 0.01))
        count = max_cells
        if count == 1 or hi <= lo:
            sample_ts = [round(lo, 3)]
        else:
            step = (hi - lo) / (count - 1)
            sample_ts = [round(lo + step * i, 3) for i in range(count)]
    else:
        count = max_cells
        if count == 1:
            sample_ts = [dur * 0.5]
        else:
            step = dur / (count + 1)
            sample_ts = [round(step * (i + 1), 3) for i in range(count)]

    def _extract_thumb(task: tuple[int, float]) -> tuple[float, Any]:
        idx, ts = task
        frame_p = td_path / f"f_{idx:03d}.png"
        cmd = [
            ff,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{ts:.3f}",
            "-i",
            str(v_in),
            "-frames:v",
            "1",
            "-vf",
            f"scale={thumb_width}:-2",
            str(frame_p),
        ]
        _run_subprocess(cmd, timeout_seconds=timeout_seconds, stage="render_contact_sheet.extract")
        with Image.open(frame_p) as im:
            return ts, im.convert("RGB").copy()

    thumbs: list[tuple[float, Any]] = []
    with tempfile.TemporaryDirectory(prefix="contact_sheet_") as td:
        td_path = pathlib.Path(td)
        # Extract independent sample frames concurrently (up to 8 ffmpeg processes); map keeps order.
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(sample_ts)))) as pool:
            thumbs = list(pool.map(_extract_thumb, enumerate(sample_ts)))

    cell_w, cell_h = thumbs[0][1].size
    pad = 8
    sheet_w = cols * cell_w + (cols + 1) * pad
    sheet_h = rows * cell_h + (rows + 1) * pad
    canvas = Image.new("RGB", (sheet_w, sheet_h), (18, 18, 22))
    draw = ImageDraw.Draw(canvas)

    for idx, (ts, im) in enumerate(thumbs):
        r = idx // cols
        c = idx % cols
        x0 = pad + c * (cell_w + pad)
        y0 = pad + r * (cell_h + pad)
        if im.size != (cell_w, cell_h):
            im = im.resize((cell_w, cell_h))
        canvas.paste(im, (x0, y0))
        if annotate:
            label = f"#{idx + 1} {ts:.2f}s"
            draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + len(label) * 7 + 8, y0 + 22], fill=(0, 0, 0))
            draw.text((x0 + 8, y0 + 6), label, fill=(255, 220, 60))

    tmp = _atomic_tmp_path(out, suffix=".png")
    try:
        canvas.save(tmp, format="PNG")
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)

    return {
        "path": str(out),
        "cols": cols,
        "rows": rows,
        "count": len(thumbs),
        "timestamps": sample_ts,
        "size": (sheet_w, sheet_h),
    }


class FrameFingerprintSpec(TypedDict):
    """等间隔帧的尺寸、像素格式、帧间隔（秒）和指纹算法。"""

    width: int
    height: int
    pixel_format: str
    frame_period: str
    hash_algorithm: str


class FrameFingerprints(TypedDict):
    """从同一时间线起点按显示顺序编号的帧指纹，缺失帧用 ``None`` 占位。"""

    spec: FrameFingerprintSpec
    hashes: Sequence[str | None]


def _frame_fingerprints(
    frames: FrameFingerprints, label: str,
) -> tuple[FrameFingerprintSpec, Sequence[str | None]]:
    if not isinstance(frames, Mapping) or not isinstance(frames.get("spec"), Mapping):
        raise InputInvalidError(f"{label}.spec must be a frame specification mapping")
    spec = frames["spec"]
    width, height = spec.get("width"), spec.get("height")
    if type(width) is not int or type(height) is not int or min(width, height) < 1:
        raise InputInvalidError(f"{label}.spec width and height must be positive integers")
    pixel_format = spec.get("pixel_format")
    algorithm = spec.get("hash_algorithm")
    if not isinstance(pixel_format, str) or not pixel_format.strip():
        raise InputInvalidError(f"{label}.spec.pixel_format must be a non-empty string")
    if not isinstance(algorithm, str) or not algorithm.strip():
        raise InputInvalidError(f"{label}.spec.hash_algorithm must be a non-empty string")
    period = spec.get("frame_period")
    if not isinstance(period, str) or re.fullmatch(r"[0-9]+/[0-9]+", period) is None:
        raise InputInvalidError(f"{label}.spec.frame_period must be a positive fraction in seconds")
    try:
        frame_period = Fraction(period)
    except (ValueError, ZeroDivisionError) as exc:
        raise InputInvalidError(f"{label}.spec.frame_period is invalid") from exc
    if frame_period <= 0:
        raise InputInvalidError(f"{label}.spec.frame_period must be positive")

    hashes = frames.get("hashes")
    if not isinstance(hashes, Sequence) or isinstance(hashes, (str, bytes, bytearray)):
        raise InputInvalidError(f"{label}.hashes must be a sequence of strings or None")
    for index, digest in enumerate(hashes):
        if digest is not None and (not isinstance(digest, str) or not digest.strip()):
            raise InputInvalidError(f"{label}.hashes[{index}] must be a non-empty string or None")
    return (
        {
            "width": width,
            "height": height,
            "pixel_format": pixel_format,
            "frame_period": str(frame_period),
            "hash_algorithm": algorithm,
        },
        hashes,
    )


def _frame_ranges(
    intervals: Sequence[Sequence[int]], label: str, frame_count: int, *, minimum: int = 1,
) -> list[tuple[int, int]]:
    if not isinstance(intervals, Sequence) or isinstance(intervals, (str, bytes, bytearray)):
        raise InputInvalidError(f"{label} must be a sequence of frame ranges")
    ranges = set()
    for index, interval in enumerate(intervals):
        if (
            not isinstance(interval, Sequence)
            or isinstance(interval, (str, bytes, bytearray))
            or len(interval) != 2
            or any(type(endpoint) is not int for endpoint in interval)
        ):
            raise InputInvalidError(f"{label}[{index}] must contain two integer frame indices")
        start, end = interval
        if not (0 <= start and start + minimum <= end <= frame_count):
            raise InputInvalidError(
                f"{label}[{index}] must span at least {minimum} frames within [0, {frame_count})"
            )
        ranges.add((start, end))
    return sorted(ranges)


def check_frame_revision(
    baseline: FrameFingerprints,
    current: FrameFingerprints,
    *,
    locked_ranges: Sequence[Sequence[int]] = (),
    required_change_ranges: Sequence[Sequence[int]] = (),
    motion_ranges: Sequence[Sequence[int]] = (),
) -> dict[str, Any]:
    """按显示顺序比对已对齐的等间隔帧指纹，区间均为零起点半开区间。

    返回锁定区间变化帧 ``outside_changes``、整段相同的修订区间 ``unchanged_edits``、
    新版整段无变化的 ``static_motion_ranges``、两侧 ``missing`` 帧号与规格差异 ``incomparable``。
    缺帧不计作相同或变化。规格不一致时仅报告规格差异和缺帧。非法输入抛出
    ``InputInvalidError``。只比较已有指纹，无 I/O，不修改输入。
    """
    base_spec, base_hashes = _frame_fingerprints(baseline, "baseline")
    curr_spec, curr_hashes = _frame_fingerprints(current, "current")
    frame_count = max(len(base_hashes), len(curr_hashes))
    locked = _frame_ranges(locked_ranges, "locked_ranges", frame_count)
    edits = _frame_ranges(required_change_ranges, "required_change_ranges", frame_count)
    motion = _frame_ranges(motion_ranges, "motion_ranges", frame_count, minimum=2)
    missing_base: list[int] = []
    missing_curr: list[int] = []
    changed: set[int] = set()
    comparable = base_spec == curr_spec
    for index, (before, after) in enumerate(zip_longest(base_hashes, curr_hashes)):
        if before is None:
            missing_base.append(index)
        if after is None:
            missing_curr.append(index)
        if comparable and before is not None and after is not None and before != after:
            changed.add(index)

    outside_changes = []
    unchanged_edits = []
    static_motion = []
    if comparable:
        outside_changes = sorted(
            {index for start, end in locked for index in range(start, end) if index in changed}
        )
        unverified_or_changed = changed.union(missing_base, missing_curr)
        unchanged_edits = [
            (start, end) for start, end in edits
            if unverified_or_changed.isdisjoint(range(start, end))
        ]
        static_motion = [
            (start, end) for start, end in motion
            if end <= len(curr_hashes) and curr_hashes[start] is not None and all(
                curr_hashes[start] == digest for digest in curr_hashes[start:end]
            )
        ]
    return {
        "outside_changes": outside_changes,
        "unchanged_edits": unchanged_edits,
        "static_motion_ranges": static_motion,
        "missing": {"baseline": missing_base, "current": missing_curr},
        "incomparable": sorted(field for field in base_spec if base_spec[field] != curr_spec[field]),
    }
