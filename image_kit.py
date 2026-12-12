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
