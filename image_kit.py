"""图片适配几何与显式资源边界下的图像编码。"""
from __future__ import annotations

import io
import math
import pathlib
from fractions import Fraction
from typing import Literal, TypedDict

from libs.core.errors import (
    BudgetExceededError, ContractViolationError, InputInvalidError, SourceUnavailableError,
)

Size = tuple[int, int]
Box = tuple[int, int, int, int]


class ImageFit(TypedDict):
    source_box: Box
    resized_size: Size
    offset: Size
    target_size: Size


class EncodedImage(TypedDict):
    data: bytes
    size_bytes: int
    quality: int
    within_limit: bool


def plan_image_fit(
    source_size: Size,
    target_size: Size,
    *,
    mode: Literal["contain", "cover"] = "contain",
    focus: tuple[float, float] = (0.5, 0.5),
    alignment: int = 1,
) -> ImageFit:
    """计算半开源裁切框、缩放尺寸和目标像素偏移，无 I/O。

    cover 尽量把源焦点置于画面中央。contain 按 focus 分配空白。
    alignment 约束目标及缩放尺寸的倍数。
    """
    for field, size in (("source_size", source_size), ("target_size", target_size)):
        if len(size) != 2 or any(type(side) is not int or side <= 0 for side in size):
            raise InputInvalidError(f"{field} must contain two positive integers")
    if type(alignment) is not int or alignment < 1 or any(side % alignment for side in target_size):
        raise InputInvalidError("target_size must be divisible by positive alignment")
    if len(focus) != 2 or any(
        type(point) not in (int, float) or not math.isfinite(point) or not 0 <= point <= 1
        for point in focus
    ):
        raise InputInvalidError("focus must contain two fractions in [0, 1]")
    sw, sh = source_size
    tw, th = target_size
    fx, fy = focus
    if mode == "contain":
        scale = min(Fraction(tw, sw), Fraction(th, sh))
        rw = max(alignment, round(sw * scale / alignment) * alignment)
        rh = max(alignment, round(sh * scale / alignment) * alignment)
        return ImageFit(source_box=(0, 0, sw, sh), resized_size=(rw, rh),
                        offset=(round((tw - rw) * fx), round((th - rh) * fy)),
                        target_size=(tw, th))
    if mode == "cover":
        cw = max(1, min(sw, round(Fraction(sh * tw, th))))
        ch = max(1, min(sh, round(Fraction(sw * th, tw))))
        left = min(sw - cw, max(0, round(sw * fx - cw / 2)))
        top = min(sh - ch, max(0, round(sh * fy - ch / 2)))
        return ImageFit(source_box=(left, top, left + cw, top + ch), resized_size=(tw, th),
                        offset=(0, 0), target_size=(tw, th))
    raise InputInvalidError(f"unsupported fit mode: {mode!r}")


def encode_image_to_limit(
    image_data: bytes,
    *,
    max_bytes: int,
    image_format: Literal["jpeg", "webp"] = "jpeg",
    min_quality: int = 30,
    max_quality: int = 95,
    jpeg_background: tuple[int, int, int] = (255, 255, 255),
    max_input_bytes: int = 25_000_000,
    max_pixels: int = 16_000_000,
) -> EncodedImage:
    """以最高达标质量编码单帧。超限时返回尝试中最小的结果，无文件写入。"""
    if any(type(value) is not int or value <= 0 for value in (max_bytes, max_input_bytes, max_pixels)):
        raise InputInvalidError("byte and pixel limits must be positive integers")
    if type(min_quality) is not int or type(max_quality) is not int or not 1 <= min_quality <= max_quality <= 100:
        raise InputInvalidError("quality bounds must satisfy 1 <= min_quality <= max_quality <= 100")
    if image_format not in ("jpeg", "webp"):
        raise InputInvalidError(f"unsupported image_format: {image_format!r}")
    if len(jpeg_background) != 3 or any(type(c) is not int or not 0 <= c <= 255 for c in jpeg_background):
        raise InputInvalidError("jpeg_background must be an RGB triple of bytes")
    if not isinstance(image_data, bytes) or not image_data:
        raise InputInvalidError("image_data must contain encoded image bytes")
    if len(image_data) > max_input_bytes:
        raise BudgetExceededError("image exceeds max_input_bytes")
    try:
        from PIL import Image, ImageOps, features
    except ImportError as exc:
        raise SourceUnavailableError("image encoding requires Pillow") from exc
    codec = "jpg" if image_format == "jpeg" else "webp"
    if not features.check(codec):
        raise SourceUnavailableError(f"Pillow lacks {codec} encoding support")

    try:
        with Image.open(io.BytesIO(image_data)) as original:
            if original.width * original.height > max_pixels:
                raise BudgetExceededError("image exceeds max_pixels")
            if getattr(original, "n_frames", 1) != 1:
                raise InputInvalidError("image_data must contain a single frame")
            source = ImageOps.exif_transpose(original).convert("RGBA")
    except Image.DecompressionBombError as exc:
        raise BudgetExceededError("image exceeds Pillow's safety limit") from exc
    except (OSError, ValueError) as exc:
        raise InputInvalidError(f"invalid image_data: {exc}") from exc

    if image_format == "jpeg":
        background = Image.new("RGBA", source.size, jpeg_background + (255,))
        source = Image.alpha_composite(background, source).convert("RGB")

    best: EncodedImage | None = None
    try:
        for quality in range(max_quality, min_quality - 1, -1):
            with io.BytesIO() as stream:
                source.save(stream, format=image_format.upper(), quality=quality)
                data = stream.getvalue()
            result = EncodedImage(data=data, size_bytes=len(data), quality=quality,
                                  within_limit=len(data) <= max_bytes)
            if result["within_limit"]:
                return result
            if best is None or result["size_bytes"] < best["size_bytes"]:
                best = result
    except (OSError, ValueError) as exc:
        raise ContractViolationError(f"{image_format} encoding failed: {exc}") from exc
    assert best is not None
    return best


class TextFit(TypedDict):
    font_size: int
    ink_box: Box
    fits: bool


def fit_text_in_box(
    text: str, font_path: str | pathlib.Path, box_size: Size, *,
    min_size: int = 8, max_size: int = 72, face_index: int = 0,
    spacing_px: int = 4, stroke_px: int = 0,
) -> TextFit:
    """测量调用方已经断行的文本，选择能容纳实际墨迹的最大整数字号。"""
    if not isinstance(text, str) or not text.strip():
        raise InputInvalidError("text must contain a non-whitespace character")
    if len(box_size) != 2 or any(type(side) is not int or side < 1 for side in box_size):
        raise InputInvalidError("box_size must contain two positive pixel counts")
    if type(min_size) is not int or type(max_size) is not int or not 1 <= min_size <= max_size <= 1024:
        raise InputInvalidError("font size bounds must satisfy 1 <= min_size <= max_size <= 1024")
    if any(type(value) is not int or value < 0 for value in (face_index, spacing_px, stroke_px)):
        raise InputInvalidError("face_index, spacing_px and stroke_px must be non-negative integers")
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise SourceUnavailableError("text fitting requires Pillow") from exc

    surface = ImageDraw.Draw(Image.new("L", (1, 1)))
    for size in range(max_size, min_size - 1, -1):
        try:
            font = ImageFont.truetype(str(pathlib.Path(font_path).expanduser()), size, index=face_index)
            bounds = surface.multiline_textbbox((0, 0), text, font=font,
                                               spacing=spacing_px, stroke_width=stroke_px)
        except (OSError, ValueError) as exc:
            raise InputInvalidError(f"could not measure text with font {font_path}: {exc}") from exc
        left, top, right, bottom = bounds
        ink_box = (math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom))
        left, top, right, bottom = ink_box
        fits = right - left <= box_size[0] and bottom - top <= box_size[1]
        if fits or size == min_size:
            return TextFit(font_size=size, ink_box=ink_box, fits=fits)
    raise AssertionError("validated size range is non-empty")


class CardDensityAudit(TypedDict):
    size: Size
    span: float
    bottom_dead: float
    max_gap: float
    fill: float
    bands: list[float]
    passed: bool
    problems: list[str]


def plan_margin_crop(
    size: Size,
    *,
    top: int = 0,
    right: int = 0,
    bottom: int = 0,
    left: int = 0,
) -> Box:
    """按四边裁切像素数计算半开裁切框 ``(left, top, right, bottom)``，无 I/O。

    常用于去除底边/顶边水印或留白。任一裁切量为负或结果宽高非正时抛 ``InputInvalidError``。
    """
    if len(size) != 2 or any(type(side) is not int or side <= 0 for side in size):
        raise InputInvalidError("size must contain two positive integers")
    if any(type(margin) is not int or margin < 0 for margin in (top, right, bottom, left)):
        raise InputInvalidError("crop margins must be non-negative integers")
    w, h = size
    x0, y0, x1, y1 = left, top, w - right, h - bottom
    if x1 <= x0 or y1 <= y0:
        raise InputInvalidError("crop margins leave an empty image region")
    return (x0, y0, x1, y1)


def plan_grid_layout(
    canvas_size: Size,
    count: int,
    *,
    cols: int | None = None,
    padding: int = 0,
    gap: int = 0,
) -> list[Box]:
    """为多图拼图计算等尺寸网格单元的半开目标框列表 ``[(x0, y0, x1, y1), ...]``，无 I/O。

    输入：画布尺寸 ``canvas_size``、图片数量 ``count``（正整数）、可选列数 ``cols``、外边距 ``padding`` 与单元间距 ``gap``。
    输出：长度为 ``count`` 的单元格像素框列表（从左到右、从上到下）。
    失败：参数非法或剩余空间不足以容纳单元格时抛 ``InputInvalidError``。
    """
    if len(canvas_size) != 2 or any(type(side) is not int or side <= 0 for side in canvas_size):
        raise InputInvalidError("canvas_size must contain two positive integers")
    if type(count) is not int or count <= 0:
        raise InputInvalidError("count must be a positive integer")
    if cols is not None and (type(cols) is not int or cols <= 0):
        raise InputInvalidError("cols must be a positive integer when provided")
    if any(type(v) is not int or v < 0 for v in (padding, gap)):
        raise InputInvalidError("padding and gap must be non-negative integers")

    num_cols = cols if cols is not None else math.ceil(math.sqrt(count))
    num_rows = math.ceil(count / num_cols)
    cw, ch = canvas_size
    avail_w = cw - 2 * padding - gap * (num_cols - 1)
    avail_h = ch - 2 * padding - gap * (num_rows - 1)
    cell_w = avail_w // num_cols
    cell_h = avail_h // num_rows
    if cell_w <= 0 or cell_h <= 0:
        raise InputInvalidError("canvas_size is too small for requested grid layout")

    boxes: list[Box] = []
    for idx in range(count):
        row, col = divmod(idx, num_cols)
        x0 = padding + col * (cell_w + gap)
        y0 = padding + row * (cell_h + gap)
        boxes.append((x0, y0, x0 + cell_w, y0 + cell_h))
    return boxes


def audit_card_density(
    image_source: bytes | str | pathlib.Path,
    *,
    min_span: float = 0.80,
    max_dead_band: float = 0.15,
    edge_tol: int = 12,
    row_edge_frac: float = 0.006,
    max_pixels: int = 16_000_000,
) -> CardDensityAudit:
    """按横向边缘密度对图文卡片成图做确定性质检（检测死空白、中段空洞与头重脚轻）。

    输入：图像字节或文件路径 ``image_source``；可选纵向跨度下限 ``min_span``、最大空白带占比 ``max_dead_band``、
    边缘灰度差阈值 ``edge_tol``、行有效边缘占比 ``row_edge_frac`` 与像素预算 ``max_pixels``。
    输出：``CardDensityAudit``，含 ``size``、``span``、``bottom_dead``、``max_gap``、``fill``、
    4 段密度 ``bands``、``passed`` 与 ``problems``。
    依赖：仅需 Pillow（不依赖 numpy）；无文件写入。
    """
    if not (isinstance(min_span, (int, float)) and not isinstance(min_span, bool) and 0.0 <= float(min_span) <= 1.0):
        raise InputInvalidError("min_span must be within [0, 1]")
    if not (
        isinstance(max_dead_band, (int, float))
        and not isinstance(max_dead_band, bool)
        and 0.0 <= float(max_dead_band) <= 1.0
    ):
        raise InputInvalidError("max_dead_band must be within [0, 1]")
    if type(edge_tol) is not int or not 0 <= edge_tol <= 255:
        raise InputInvalidError("edge_tol must be an integer in [0, 255]")
    if not (
        isinstance(row_edge_frac, (int, float))
        and not isinstance(row_edge_frac, bool)
        and 0.0 <= float(row_edge_frac) <= 1.0
    ):
        raise InputInvalidError("row_edge_frac must be within [0, 1]")
    if type(max_pixels) is not int or max_pixels <= 0:
        raise InputInvalidError("max_pixels must be a positive integer")

    try:
        from PIL import Image, ImageChops
    except ImportError as exc:
        raise SourceUnavailableError("card density audit requires Pillow") from exc

    try:
        if isinstance(image_source, bytes):
            if not image_source:
                raise InputInvalidError("image_source bytes must be non-empty")
            opened = Image.open(io.BytesIO(image_source))
        elif isinstance(image_source, (str, pathlib.Path)):
            path = pathlib.Path(image_source)
            if not path.is_file():
                raise InputInvalidError(f"image file not found: {path}")
            opened = Image.open(path)
        else:
            raise InputInvalidError("image_source must be bytes, str, or Path")

        with opened as img:
            w, h = img.size
            if w < 2 or h < 4:
                raise InputInvalidError("image must be at least 2x4 pixels for density audit")
            if w * h > max_pixels:
                raise BudgetExceededError("image exceeds max_pixels")
            gray = img.convert("L")
    except (BudgetExceededError, InputInvalidError):
        raise
    except Image.DecompressionBombError as exc:
        raise BudgetExceededError("image exceeds Pillow's safety limit") from exc
    except (OSError, ValueError) as exc:
        raise InputInvalidError(f"invalid image_source: {exc}") from exc

    diff = ImageChops.difference(gray.crop((0, 0, w - 1, h)), gray.crop((1, 0, w, h)))
    edge_mask = diff.point(lambda p: 1 if p > edge_tol else 0)
    raw = edge_mask.tobytes()
    row_stride = w - 1
    threshold_edges = row_stride * float(row_edge_frac)

    has_content = [
        sum(raw[y * row_stride : (y + 1) * row_stride]) > threshold_edges
        for y in range(h)
    ]
    content_rows = sum(has_content)
    fill = content_rows / h

    if content_rows:
        first = next(i for i, flag in enumerate(has_content) if flag)
        last = h - 1 - next(i for i, flag in enumerate(reversed(has_content)) if flag)
        span = (last - first + 1) / h
    else:
        first, last, span = 0, 0, 0.0

    bottom_empty = 0
    for flag in reversed(has_content):
        if flag:
            break
        bottom_empty += 1
    bottom_dead = bottom_empty / h

    max_gap = 0
    if content_rows:
        cur = 0
        for flag in has_content[first : last + 1]:
            if not flag:
                cur += 1
                if cur > max_gap:
                    max_gap = cur
            else:
                cur = 0
    max_gap_frac = max_gap / h

    bands: list[float] = []
    for b in range(4):
        start = int(b * h / 4)
        end = int((b + 1) * h / 4)
        band_len = max(1, end - start)
        bands.append(round(sum(has_content[start:end]) / band_len, 2))

    problems: list[str] = []
    if bottom_dead > float(max_dead_band):
        problems.append(f"bottom_dead_band:{bottom_dead:.3f}>{float(max_dead_band):.3f}")
    if max_gap_frac > float(max_dead_band):
        problems.append(f"middle_dead_gap:{max_gap_frac:.3f}>{float(max_dead_band):.3f}")
    if span < float(min_span):
        problems.append(f"low_vertical_span:{span:.3f}<{float(min_span):.3f}")
    if bands[3] < 0.10 and bands[0] > 0.30:
        problems.append("top_heavy_layout")

    return CardDensityAudit(
        size=(w, h),
        span=round(span, 3),
        bottom_dead=round(bottom_dead, 3),
        max_gap=round(max_gap_frac, 3),
        fill=round(fill, 3),
        bands=bands,
        passed=not problems,
        problems=problems,
    )
