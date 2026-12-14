"""2D 虚拟摄像机纯计算原语（纯标准库，无 I/O）。

实现 Van Wijk & Nuij (2003) / D3 ``interpolateZoom`` 双曲弧线运镜、包围盒自动框选、
2.5D 多图层视差计算与确定性全片轨道预采样。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import math
from typing import Any

from libs.core.errors import InputInvalidError
from libs.motion_kit._legacy import eval_easing


def _parse_viewport(viewport: tuple[int | float, int | float] | Mapping[str, Any]) -> tuple[float, float]:
    if isinstance(viewport, Mapping):
        w = viewport.get("width")
        h = viewport.get("height")
    elif isinstance(viewport, (tuple, list)) and len(viewport) == 2:
        w, h = viewport[0], viewport[1]
    else:
        raise InputInvalidError("viewport must be (width, height) or {'width': ..., 'height': ...}")
    if (
        not isinstance(w, (int, float))
        or isinstance(w, bool)
        or not isinstance(h, (int, float))
        or isinstance(h, bool)
        or not math.isfinite(w)
        or not math.isfinite(h)
        or w <= 0
        or h <= 0
    ):
        raise InputInvalidError("viewport width and height must be positive finite numbers")
    return float(w), float(h)


def _format_css_transform(
    x: float,
    y: float,
    zoom: float,
    rotation_deg: float,
    vw: float,
    vh: float,
) -> str:
    cx = vw * 0.5
    cy = vh * 0.5
    if abs(rotation_deg) < 1e-9:
        tx = cx - x * zoom
        ty = cy - y * zoom
        return f"translate({tx:.3f}px, {ty:.3f}px) scale({zoom:.6f})"
    return (
        f"translate({cx:.3f}px, {cy:.3f}px) "
        f"rotate({rotation_deg:.4f}deg) "
        f"scale({zoom:.6f}) "
        f"translate({-x:.3f}px, {-y:.3f}px)"
    )


def _visible_world_rect(
    x: float,
    y: float,
    zoom: float,
    rotation_deg: float,
    vw: float,
    vh: float,
) -> tuple[float, float, float, float]:
    hw = (vw * 0.5) / zoom
    hh = (vh * 0.5) / zoom
    if abs(rotation_deg) < 1e-9:
        return (x - hw, y - hh, x + hw, y + hh)
    rad = math.radians(-rotation_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    corners = [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]
    xs = [x + px * cos_a - py * sin_a for px, py in corners]
    ys = [y + px * sin_a + py * cos_a for px, py in corners]
    return (min(xs), min(ys), max(xs), max(ys))


def _normalize_keyframes(
    keyframes: Sequence[Mapping[str, Any]],
    vw: float,
    vh: float,
) -> list[dict[str, Any]]:
    if not keyframes:
        raise InputInvalidError("keyframes must be a non-empty sequence")

    cx0 = vw * 0.5
    cy0 = vh * 0.5
    normalized: list[dict[str, Any]] = []
    prev_end: float | None = None

    for idx, kf in enumerate(keyframes):
        if not isinstance(kf, Mapping):
            raise InputInvalidError(f"keyframe[{idx}] must be a mapping")
        if "frame" in kf:
            f = kf["frame"]
            if not isinstance(f, (int, float)) or isinstance(f, bool) or not math.isfinite(f) or f < 0:
                raise InputInvalidError(f"keyframe[{idx}].frame must be a non-negative finite number")
            start_f = float(f)
            end_f = float(f)
        elif "start_frame" in kf and "end_frame" in kf:
            sf, ef = kf["start_frame"], kf["end_frame"]
            if (
                not isinstance(sf, (int, float))
                or isinstance(sf, bool)
                or not isinstance(ef, (int, float))
                or isinstance(ef, bool)
                or sf < 0
                or ef <= sf
            ):
                raise InputInvalidError(f"keyframe[{idx}] must satisfy 0 <= start_frame < end_frame")
            start_f, end_f = float(sf), float(ef)
        else:
            raise InputInvalidError(f"keyframe[{idx}] must contain 'frame' (or 'start_frame' and 'end_frame')")

        if prev_end is not None and start_f <= prev_end:
            raise InputInvalidError(
                f"keyframe[{idx}] overlaps or is out of order (frame {start_f} <= previous {prev_end})"
            )
        prev_end = end_f

        x_val = cx0 if kf.get("x") is None else float(kf["x"])
        y_val = cy0 if kf.get("y") is None else float(kf["y"])
        zoom_val = 1.0 if kf.get("zoom") is None else float(kf["zoom"])
        rot_val = 0.0 if kf.get("rotation_deg") is None else float(kf["rotation_deg"])
        if not (math.isfinite(x_val) and math.isfinite(y_val) and math.isfinite(zoom_val) and math.isfinite(rot_val)):
            raise InputInvalidError(f"keyframe[{idx}] camera coordinates/zoom/rotation must be finite")
        if zoom_val <= 0:
            raise InputInvalidError(f"keyframe[{idx}].zoom must be positive")

        normalized.append(
            {
                "frame": start_f,
                "end_frame": end_f,
                "x": x_val,
                "y": y_val,
                "zoom": zoom_val,
                "rotation_deg": rot_val,
                "easing": kf.get("easing", "ease_in_out_cubic"),
            }
        )

    return normalized


def _interpolate_van_wijk_nuij(
    ux0: float,
    uy0: float,
    w0: float,
    ux1: float,
    uy1: float,
    w1: float,
    t: float,
    rho: float,
) -> tuple[float, float, float]:
    """Van Wijk & Nuij (2003) / D3 interpolateZoom hyperbolic zoom-and-pan curve."""
    if t <= 0.0:
        return ux0, uy0, w0
    if t >= 1.0:
        return ux1, uy1, w1

    dx = ux1 - ux0
    dy = uy1 - uy0
    d2 = dx * dx + dy * dy
    if d2 < 1e-12:
        # Pure zoom without pan: exponential/logarithmic width interpolation
        w = w0 * math.exp(math.log(w1 / w0) * t)
        return ux0 + dx * t, uy0 + dy * t, w

    d1 = math.sqrt(d2)
    rho2 = rho * rho
    rho4 = rho2 * rho2

    b0 = (w1 * w1 - w0 * w0 + rho4 * d2) / (2.0 * w0 * rho2 * d1)
    b1 = (w1 * w1 - w0 * w0 - rho4 * d2) / (2.0 * w1 * rho2 * d1)
    r0 = -math.asinh(b0)
    r1 = -math.asinh(b1)
    S = (r1 - r0) / rho
    s = t * S

    cosh_r0 = math.cosh(r0)
    frac = (w0 / (rho2 * d1)) * (cosh_r0 * math.tanh(rho * s + r0) - math.sinh(r0))
    w_s = w0 * cosh_r0 / math.cosh(rho * s + r0)
    return ux0 + frac * dx, uy0 + frac * dy, w_s


def _apply_deterministic_shake(
    frame: float,
    x: float,
    y: float,
    rotation_deg: float,
    shake: Mapping[str, Any] | None,
) -> tuple[float, float, float]:
    if not shake:
        return x, y, rotation_deg
    amp_x = float(shake.get("amp_x", 0.0))
    amp_y = float(shake.get("amp_y", 0.0))
    amp_rot = float(shake.get("amp_rot", 0.0))
    freq = float(shake.get("freq", 0.12))
    seed = float(shake.get("seed", 0.0))
    t = frame * freq + seed * 1.61803398875
    dx = amp_x * (0.65 * math.sin(t) + 0.35 * math.sin(t * 2.31 + 1.1))
    dy = amp_y * (0.65 * math.cos(t * 0.87 + 0.7) + 0.35 * math.sin(t * 1.93 + 2.4))
    drot = amp_rot * math.sin(t * 0.73 + 0.4)
    return x + dx, y + dy, rotation_deg + drot


def eval_camera(
    frame: int | float,
    keyframes: Sequence[Mapping[str, Any]],
    *,
    viewport: tuple[int | float, int | float] | Mapping[str, Any],
    mode: str = "smooth_zoom",
    rho: float = 1.4142135623730951,
    shake: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按帧计算 2D 虚拟摄像机状态、``transform-origin: 0 0`` CSS 变换与可见世界包围盒。

    纯标准库计算，无 I/O。强制校验关键帧不重叠且单调递增。
    - ``mode="smooth_zoom"``：Van Wijk & Nuij / D3 ``interpolateZoom`` 双曲弧线（自动先拉远再落焦）。
    - ``mode="direct"``：对数缩放 + 常规缓动线性平移。
    - ``shake``：可选确定性正弦叠加微漂移（``{"amp_x", "amp_y", "amp_rot", "freq", "seed"}``）。
    """
    if not isinstance(frame, (int, float)) or isinstance(frame, bool) or not math.isfinite(frame):
        raise InputInvalidError("frame must be a finite number")
    if mode not in {"smooth_zoom", "direct"}:
        raise InputInvalidError(f"Unsupported camera mode: {mode!r}; expected 'smooth_zoom' or 'direct'")
    if not isinstance(rho, (int, float)) or isinstance(rho, bool) or not math.isfinite(rho) or rho <= 0:
        raise InputInvalidError("rho must be a positive finite number")

    vw, vh = _parse_viewport(viewport)
    kfs = _normalize_keyframes(keyframes, vw, vh)
    f = float(frame)

    if f <= kfs[0]["frame"]:
        x, y, zoom, rot = kfs[0]["x"], kfs[0]["y"], kfs[0]["zoom"], kfs[0]["rotation_deg"]
    elif f >= kfs[-1]["frame"]:
        x, y, zoom, rot = kfs[-1]["x"], kfs[-1]["y"], kfs[-1]["zoom"], kfs[-1]["rotation_deg"]
    else:
        x, y, zoom, rot = kfs[-1]["x"], kfs[-1]["y"], kfs[-1]["zoom"], kfs[-1]["rotation_deg"]
        for i in range(len(kfs) - 1):
            a, b = kfs[i], kfs[i + 1]
            if a["frame"] <= f <= b["frame"]:
                span = b["frame"] - a["frame"]
                raw_t = 1.0 if span <= 0 else (f - a["frame"]) / span
                t = eval_easing(raw_t, b["easing"])
                if mode == "smooth_zoom":
                    w0 = vw / a["zoom"]
                    w1 = vw / b["zoom"]
                    x, y, w_cur = _interpolate_van_wijk_nuij(
                        a["x"], a["y"], w0, b["x"], b["y"], w1, t, float(rho)
                    )
                    zoom = vw / w_cur
                else:
                    x = a["x"] + (b["x"] - a["x"]) * t
                    y = a["y"] + (b["y"] - a["y"]) * t
                    zoom = math.exp(math.log(a["zoom"]) * (1.0 - t) + math.log(b["zoom"]) * t)
                rot = a["rotation_deg"] + (b["rotation_deg"] - a["rotation_deg"]) * t
                break

    x, y, rot = _apply_deterministic_shake(f, x, y, rot, shake)
    css = _format_css_transform(x, y, zoom, rot, vw, vh)
    rect = _visible_world_rect(x, y, zoom, rot, vw, vh)
    return {
        "frame": f,
        "x": x,
        "y": y,
        "zoom": zoom,
        "rotation_deg": rot,
        "transform_origin": "0 0",
        "css_transform": css,
        "visible_world_rect": rect,
    }


def frame_to_fit_box(
    box: tuple[int | float, int | float, int | float, int | float] | Mapping[str, Any],
    *,
    viewport: tuple[int | float, int | float] | Mapping[str, Any],
    padding: float = 0.12,
) -> dict[str, float]:
    """给定世界包围盒 ``(x0, y0, x1, y1)``，反推将其居中框入视口并保留边距的 ``{"x", "y", "zoom"}``。"""
    vw, vh = _parse_viewport(viewport)
    if not isinstance(padding, (int, float)) or isinstance(padding, bool) or not (0.0 <= padding < 0.49):
        raise InputInvalidError("padding must be in [0.0, 0.49)")

    if isinstance(box, Mapping):
        x0, y0, x1, y1 = float(box["x0"]), float(box["y0"]), float(box["x1"]), float(box["y1"])
    elif isinstance(box, (tuple, list)) and len(box) == 4:
        x0, y0, x1, y1 = (float(v) for v in box)
    else:
        raise InputInvalidError("box must be (x0, y0, x1, y1) or {'x0','y0','x1','y1'}")

    bw = x1 - x0
    bh = y1 - y0
    if not (math.isfinite(bw) and math.isfinite(bh)) or bw <= 0 or bh <= 0:
        raise InputInvalidError("box must have positive finite width and height (x1 > x0, y1 > y0)")

    usable_w = vw * (1.0 - 2.0 * float(padding))
    usable_h = vh * (1.0 - 2.0 * float(padding))
    zoom = min(usable_w / bw, usable_h / bh)
    return {
        "x": (x0 + x1) * 0.5,
        "y": (y0 + y1) * 0.5,
        "zoom": zoom,
    }


def eval_parallax(
    camera_state: Mapping[str, Any],
    *,
    depth: float = 1.0,
    viewport: tuple[int | float, int | float] | Mapping[str, Any],
    anchor: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """按图层深度（``0.0`` 固定 HUD、``0.25`` 背景、``1.0`` 主世界、``1.2`` 前景）输出独立 CSS 变换。"""
    if not isinstance(depth, (int, float)) or isinstance(depth, bool) or not math.isfinite(depth):
        raise InputInvalidError("depth must be a finite number")
    vw, vh = _parse_viewport(viewport)
    ax, ay = (vw * 0.5, vh * 0.5) if anchor is None else (float(anchor[0]), float(anchor[1]))

    cam_x = float(camera_state["x"])
    cam_y = float(camera_state["y"])
    cam_zoom = float(camera_state["zoom"])
    cam_rot = float(camera_state.get("rotation_deg", 0.0))

    d = float(depth)
    if abs(d) < 1e-12:
        return {
            "depth": 0.0,
            "x": ax,
            "y": ay,
            "zoom": 1.0,
            "rotation_deg": 0.0,
            "transform_origin": "0 0",
            "css_transform": "translate(0.000px, 0.000px) scale(1.000000)",
        }

    eff_x = ax + (cam_x - ax) * d
    eff_y = ay + (cam_y - ay) * d
    eff_zoom = max(0.05, 1.0 + (cam_zoom - 1.0) * d)
    eff_rot = cam_rot * d
    return {
        "depth": d,
        "x": eff_x,
        "y": eff_y,
        "zoom": eff_zoom,
        "rotation_deg": eff_rot,
        "transform_origin": "0 0",
        "css_transform": _format_css_transform(eff_x, eff_y, eff_zoom, eff_rot, vw, vh),
    }


def sample_camera_track(
    total_frames: int,
    keyframes: Sequence[Mapping[str, Any]],
    *,
    viewport: tuple[int | float, int | float] | Mapping[str, Any],
    layers: Sequence[tuple[str, float]] = (("bg", 0.25), ("world", 1.0), ("fg", 1.2)),
    start_frame: int = 0,
    end_frame: int | None = None,
    mode: str = "smooth_zoom",
    rho: float = 1.4142135623730951,
    shake: Mapping[str, Any] | None = None,
    anchor: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """一次性采样全片或指定区间 ``[start_frame, end_frame)`` 的摄像机与各视差图层变换表。"""
    if not isinstance(total_frames, int) or isinstance(total_frames, bool) or total_frames <= 0:
        raise InputInvalidError("total_frames must be a positive integer")
    resolved_end = total_frames if end_frame is None else end_frame
    if start_frame < 0 or resolved_end <= start_frame or resolved_end > total_frames:
        raise InputInvalidError(
            f"Invalid range [{start_frame}, {resolved_end}) for total_frames={total_frames}"
        )

    vw, vh = _parse_viewport(viewport)
    frames_out: list[dict[str, Any]] = []
    for f in range(start_frame, resolved_end):
        cam = eval_camera(f, keyframes, viewport=(vw, vh), mode=mode, rho=rho, shake=shake)
        layer_transforms = {
            name: eval_parallax(cam, depth=depth, viewport=(vw, vh), anchor=anchor)["css_transform"]
            for name, depth in layers
        }
        frames_out.append(
            {
                "frame": f,
                "x": cam["x"],
                "y": cam["y"],
                "zoom": cam["zoom"],
                "rotation_deg": cam["rotation_deg"],
                "css_transform": cam["css_transform"],
                "visible_world_rect": cam["visible_world_rect"],
                "layers": layer_transforms,
            }
        )
    return {
        "total_frames": total_frames,
        "start_frame": start_frame,
        "end_frame": resolved_end,
        "viewport": {"width": vw, "height": vh},
        "mode": mode,
        "frames": frames_out,
    }
