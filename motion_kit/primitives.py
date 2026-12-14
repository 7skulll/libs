"""2D 动效与视觉 Token 纯计算原语（纯标准库，无 I/O）。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import math
import re
from typing import Any

from libs.core.errors import InputInvalidError
from libs.motion_kit._legacy import eval_easing

_CSS_IDENT_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_DEFAULT_TYPE_RATIOS: dict[str, float] = {
    "stat": 3.8,
    "hero": 3.1,
    "h1": 2.1,
    "h2": 1.45,
    "body": 1.0,
    "caption": 0.76,
}


def plan_stagger(
    count: int,
    *,
    start_frame: int = 0,
    stagger_frames: int = 4,
    duration_frames: int = 18,
) -> list[dict[str, int]]:
    """生成多元素交错入场的精确起止帧区间表（纯计算，无 I/O）。"""
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        raise InputInvalidError("count must be a non-negative integer")
    if not isinstance(start_frame, int) or isinstance(start_frame, bool) or start_frame < 0:
        raise InputInvalidError("start_frame must be a non-negative integer")
    if not isinstance(stagger_frames, int) or isinstance(stagger_frames, bool) or stagger_frames < 0:
        raise InputInvalidError("stagger_frames must be a non-negative integer")
    if not isinstance(duration_frames, int) or isinstance(duration_frames, bool) or duration_frames <= 0:
        raise InputInvalidError("duration_frames must be a positive integer")

    schedule: list[dict[str, int]] = []
    for idx in range(count):
        sf = start_frame + idx * stagger_frames
        ef = sf + duration_frames
        schedule.append(
            {
                "index": idx,
                "start_frame": sf,
                "end_frame": ef,
                "duration_frames": duration_frames,
            }
        )
    return schedule


def eval_stroke_reveal(
    frame: int | float,
    start_frame: int | float,
    end_frame: int | float,
    path_length: float,
    *,
    easing: str | tuple[float, float, float, float] | Callable[[float], float] = "ease_out_cubic",
) -> dict[str, float]:
    """计算 SVG 路径描边生长的 ``stroke_dasharray`` / ``stroke_dashoffset`` 与进度。"""
    if not isinstance(path_length, (int, float)) or isinstance(path_length, bool) or not math.isfinite(path_length) or path_length <= 0:
        raise InputInvalidError("path_length must be a positive finite number")
    if end_frame <= start_frame:
        raise InputInvalidError("end_frame must be strictly greater than start_frame")

    raw_t = (float(frame) - float(start_frame)) / (float(end_frame) - float(start_frame))
    progress = eval_easing(raw_t, easing)
    length = float(path_length)
    return {
        "progress": progress,
        "stroke_dasharray": length,
        "stroke_dashoffset": length * (1.0 - progress),
    }


def eval_mask_reveal(
    frame: int | float,
    start_frame: int | float,
    end_frame: int | float,
    *,
    direction: str = "up",
    easing: str | tuple[float, float, float, float] | Callable[[float], float] = "ease_out_cubic",
) -> dict[str, Any]:
    """计算大标题/卡片裁切揭示的 CSS ``clip_path``（``inset(...)``）。

    ``direction`` 支持 ``"up"``（自下向上揭示）、``"down"``、``"left"``、``"right"``。
    """
    if direction not in {"up", "down", "left", "right"}:
        raise InputInvalidError(f"Unsupported direction {direction!r}; expected 'up', 'down', 'left', or 'right'")
    if end_frame <= start_frame:
        raise InputInvalidError("end_frame must be strictly greater than start_frame")

    raw_t = (float(frame) - float(start_frame)) / (float(end_frame) - float(start_frame))
    progress = eval_easing(raw_t, easing)
    hidden_pct = max(0.0, min(100.0, (1.0 - progress) * 100.0))

    if direction == "up":
        top, right, bottom, left = hidden_pct, 0.0, 0.0, 0.0
    elif direction == "down":
        top, right, bottom, left = 0.0, 0.0, hidden_pct, 0.0
    elif direction == "left":
        top, right, bottom, left = 0.0, 0.0, 0.0, hidden_pct
    else:  # right
        top, right, bottom, left = 0.0, hidden_pct, 0.0, 0.0

    return {
        "progress": progress,
        "direction": direction,
        "inset_pct": (top, right, bottom, left),
        "clip_path": f"inset({top:.2f}% {right:.2f}% {bottom:.2f}% {left:.2f}%)",
    }


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    if not isinstance(hex_color, str):
        raise InputInvalidError("hex color must be a string")
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) == 3:
        cleaned = "".join(ch * 2 for ch in cleaned)
    if len(cleaned) != 6 or any(ch not in "0123456789abcdefABCDEF" for ch in cleaned):
        raise InputInvalidError(f"Invalid hex color: {hex_color!r}")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    def _linear(v: int) -> float:
        s = v / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def check_contrast_ratio(fg_hex: str, bg_hex: str) -> dict[str, Any]:
    """计算 WCAG 2.1 相对亮度对比度，返回比值及 AA/AAA 达标标记（纯计算，无 I/O）。"""
    l1 = _relative_luminance(_parse_hex_rgb(fg_hex))
    l2 = _relative_luminance(_parse_hex_rgb(bg_hex))
    lighter, darker = max(l1, l2), min(l1, l2)
    ratio = round((lighter + 0.05) / (darker + 0.05), 2)
    return {
        "ratio": ratio,
        "aa_normal": ratio >= 4.5,
        "aa_large": ratio >= 3.0,
        "aaa_normal": ratio >= 7.0,
        "aaa_large": ratio >= 4.5,
    }


def resolve_type_scale(
    width: int,
    height: int,
    *,
    base_ratio: float = 0.032,
    ratios: Mapping[str, float] | None = None,
) -> dict[str, int]:
    """按画幅短边比例换算多档字号（``hero/h1/h2/body/caption/stat``），统一横竖屏比例。"""
    if not isinstance(width, int) or isinstance(width, bool) or width <= 0:
        raise InputInvalidError("width must be a positive integer")
    if not isinstance(height, int) or isinstance(height, bool) or height <= 0:
        raise InputInvalidError("height must be a positive integer")
    if not isinstance(base_ratio, (int, float)) or isinstance(base_ratio, bool) or base_ratio <= 0:
        raise InputInvalidError("base_ratio must be a positive number")

    short_edge = min(width, height)
    base = max(12.0, short_edge * float(base_ratio))
    scale_ratios = dict(_DEFAULT_TYPE_RATIOS)
    if ratios is not None:
        for k, v in ratios.items():
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                raise InputInvalidError(f"ratio for {k!r} must be a positive number")
            scale_ratios[str(k)] = float(v)

    return {role: max(10, int(round(base * factor))) for role, factor in scale_ratios.items()}


def export_theme_css_vars(
    tokens: Mapping[str, Any],
    *,
    prefix: str = "theme",
) -> str:
    """将结构化语义 Token 字典（支持嵌套分层）校验并序列化为 ``:root { --<prefix>-*: ...; }`` CSS 块。"""
    if not isinstance(tokens, Mapping) or not tokens:
        raise InputInvalidError("tokens must be a non-empty mapping")
    if not isinstance(prefix, str) or not _CSS_IDENT_RE.match(prefix):
        raise InputInvalidError(f"Invalid CSS variable prefix: {prefix!r}")

    flat: list[tuple[str, str]] = []

    def _walk(node: Mapping[str, Any], path: tuple[str, ...]) -> None:
        for raw_key, val in node.items():
            key = str(raw_key).strip().replace("_", "-")
            if not _CSS_IDENT_RE.match(key):
                raise InputInvalidError(f"Invalid CSS token key: {raw_key!r}")
            cur_path = (*path, key)
            if isinstance(val, Mapping):
                _walk(val, cur_path)
            elif isinstance(val, (str, int, float)) and not isinstance(val, bool):
                val_str = str(val).strip()
                if not val_str or ";" in val_str or "{" in val_str or "}" in val_str:
                    raise InputInvalidError(f"Unsafe or empty CSS value for token {'-'.join(cur_path)!r}")
                flat.append(("-".join(cur_path), val_str))
            else:
                raise InputInvalidError(f"Unsupported token value type for {'-'.join(cur_path)!r}: {type(val).__name__}")

    _walk(tokens, ())
    if not flat:
        raise InputInvalidError("tokens produced no CSS variables")

    lines = [":root {"]
    for name, val in flat:
        lines.append(f"  --{prefix}-{name}: {val};")
    lines.append("}")
    return "\n".join(lines)
