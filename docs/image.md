# 图像制作领域说明

公开入口位于 `libs.image_kit`。画幅规划、边距裁切与拼图网格规划只用标准库。图像编码、文字测量与卡片密度质检使用可选的 Pillow，安装方法见 [引入与运行](../README.md#引入与运行)。

## 画幅适配

- `plan_image_fit(source_size, target_size, *, mode="contain", focus=(0.5, 0.5), alignment=1) -> ImageFit` 接收像素宽高，返回半开 `source_box=(left, top, right, bottom)`、`resized_size`、粘贴 `offset` 和 `target_size`。
- `contain` 保留整幅画面，边距按归一化焦点分配。`cover` 尽量将焦点置中，在源边界内钳位裁切框并填满目标。几何结果取整到整数像素，极小尺寸可能因取整产生比例误差。
- `alignment` 要求目标与缩放后的宽高为其倍数，常用于偶数像素的视频画幅。非法尺寸、焦点、模式或对齐抛 `InputInvalidError`。函数无 I/O。

## 边距裁切与拼图网格

- `plan_margin_crop(size, *, top=0, right=0, bottom=0, left=0) -> Box` 按四边裁切像素计算半开裁切框，适合去除平台底边水印或多余留白。裁切后区域为空抛 `InputInvalidError`。无 I/O。
- `plan_grid_layout(canvas_size, count, *, cols=None, padding=0, gap=0) -> list[Box]` 按画布尺寸、数量、可选列数与间距计算等尺寸单元格框列表（从左到右、从上到下），可直接配合 `plan_image_fit(..., mode="cover")` 拼装 3:4 或 N 宫格拼图。无 I/O。

## 卡片死空白质检

- `audit_card_density(image_source, *, min_span=0.80, max_dead_band=0.15, edge_tol=12, row_edge_frac=0.006, max_pixels=16_000_000) -> CardDensityAudit` 接收图像字节或文件路径，按横向像素边缘密度分析每一行是否含真实文字/图形内容（纯色与平滑竖向渐变均判为空）。
- 返回 `size`、纵向内容跨度 `span`、底部死空白占比 `bottom_dead`、内容间最大空洞 `max_gap`、总填充率 `fill`、4 段密度 `bands`、`passed` 与 `problems`（如 `bottom_dead_band`、`middle_dead_gap`、`low_vertical_span`、`top_heavy_layout`）。
- 仅依赖 Pillow（不依赖 numpy），只读图像、无文件输出。缺 Pillow 抛 `SourceUnavailableError`，超像素预算抛 `BudgetExceededError`。

## 限额编码

- `encode_image_to_limit(image_data, *, max_bytes, image_format="jpeg", min_quality=30, max_quality=95, jpeg_background=(255, 255, 255), max_input_bytes=25_000_000, max_pixels=16_000_000) -> EncodedImage` 接受可由 Pillow 解码的单帧字节。按 EXIF 方向还原画面，JPEG 对透明区域合成背景，WebP 保留透明度。输出不携带输入的 EXIF 或 ICC 数据。
- 从高到低扫描闭区间内的整数编码质量，返回首个达标结果。所有质量都超限时返回字节数最少的结果，同大小优先较高质量。`data`、`size_bytes`、`quality`、`within_limit` 供调用方决定是否保存或缩小图像。函数不读写文件，至多编码 100 次。
- 缺 Pillow 或编码器抛 `SourceUnavailableError`。坏输入、多帧或无效配置抛 `InputInvalidError`。输入字节或像素超限抛 `BudgetExceededError`。编码失败抛 `ContractViolationError`。

## 文字适配

- `fit_text_in_box(text, font_path, box_size, *, min_size=8, max_size=72, face_index=0, spacing_px=4, stroke_px=0) -> TextFit` 读取调用方指定的 TrueType/OpenType 字体，按已分行的文本测量墨迹范围。`face_index` 是字体集合中从 0 开始的面号。
- 返回能放入矩形的最大整数字号 `font_size`、以绘制原点为基准的 `ink_box`，以及 `fits`。最小字号仍超出时返回最小字号与 `fits=False`。墨迹框向外取整到整数像素。自动换行、字体回退、字体路径和面号由调用方控制。
- 只读字体，无文件输出。Pillow 缺失抛 `SourceUnavailableError`，错误参数或无法加载指定字体抛 `InputInvalidError`。

```python
from io import BytesIO

from PIL import Image
from libs.image_kit import (
    audit_card_density,
    encode_image_to_limit,
    plan_grid_layout,
    plan_image_fit,
    plan_margin_crop,
)

image = Image.new("RGB", (120, 60), "navy")
plan = plan_image_fit(image.size, (64, 64), mode="cover")
assert plan_margin_crop((1080, 1440), bottom=40) == (0, 0, 1080, 1400)
assert len(plan_grid_layout((1080, 1440), 4, cols=2, padding=20, gap=16)) == 4
with BytesIO() as png:
    image.crop(plan["source_box"]).resize(plan["resized_size"]).save(png, format="PNG")
    result = encode_image_to_limit(png.getvalue(), max_bytes=10_000)
    audit = audit_card_density(png.getvalue())
assert result["within_limit"]
assert audit["passed"] is False
```
