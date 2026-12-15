# 动效与程序化视频领域说明

公开入口位于 `libs.motion_kit`。用于确定性帧动画数学、声明式转场时间线编译、平台安全区与中英混排词级动效字幕、电影级 FFmpeg 合成、无头 HTML/SVG 逐帧渲染、修订回归与视觉审片。

帧数学、时间线编译、音效打点规划、安全区计算与 ASS 字幕生成均**仅使用标准库，无 I/O**；视频合成依赖系统 `ffmpeg` / `ffprobe`；`render_contact_sheet` 使用可选依赖 `Pillow`（`[image]`）；`render_html_frames` 使用可选依赖 `playwright`（`[motion]`）。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 确定性帧动画数学

- `eval_easing(t, easing="linear") -> float` 支持 `EASING_PRESETS`（`linear`、`ease_in`、`ease_out`、`ease_in_out`、`ease_in_cubic`、`ease_out_cubic`、`ease_in_out_cubic`、`ease_out_expo`、`ease_out_back`、`ease_in_out_quint`）、三阶贝塞尔控制点 `(x1, y1, x2, y2)` 或自定义函数。纯计算，无 I/O。
- `interpolate(frame, input_range, output_range, *, easing="linear", extrapolate_left="clamp", extrapolate_right="clamp") -> float` 分段帧插值（与 Remotion `interpolate` 语义对齐），边界支持 `clamp` / `extend` / `identity`。
- `spring(frame, *, fps=30.0, damping=10.0, stiffness=100.0, mass=1.0, initial_velocity=0.0, overshoot_clamping=False, from_value=0.0, to_value=1.0) -> float` 二阶阻尼弹簧解析解（支持欠阻尼回弹、临界阻尼与过阻尼，无步长漂移）。
- `measure_spring(*, fps=30.0, damping=10.0, stiffness=100.0, mass=1.0, threshold=0.005, max_frames=3000) -> int` 计算弹簧收敛至目标阈值内所需的帧数。
- `animate_number(frame, start_frame, end_frame, from_val, to_val, *, easing="ease_out_cubic", decimals=0) -> float | int` 按帧号确定性滚动插值数字（用于大数字卡片跳变）。
- `interpolate_color(frame, input_range, hex_colors, *, easing="linear") -> str` 在多个 `#RRGGBB` 颜色节点间按帧号确定性插值（如状态红金翻转）。
- `latlon_to_xyz(lat_deg, lon_deg, radius=1.0) -> tuple[float, float, float]` 与 `sample_sphere_arc(lat1, lon1, lat2, lon2, *, radius=1.0, peak_height=0.25, steps=32) -> list[tuple[float, float, float]]` 将经纬度转为 Three.js 右手球面三维坐标并采样 3D 拱形飞线。

## 声明式时间线编译与音效打点

- `compile_timeline(clips, *, fps=30, transitions=None) -> dict` 接收带 `duration_frames` 或 `duration_sec` 的片段列表及相邻转场配置（`SUPPORTED_TRANSITIONS`），自动扣除转场重叠帧数并校验重叠不越界，输出每段精确帧区间、转场偏移 `offset_sec`、总帧数 `total_frames` 与 `cut_points_sec`。纯计算，无 I/O，不修改输入。
- `plan_sfx_cues(timeline_or_events, sfx_map, *, min_gap_sec=0.15, default_gain=0.65) -> list[dict]` 按 `compile_timeline` 输出或自定义事件列表规划防重叠音效打点，返回条目可直接转换为 `libs.media_kit.AudioTrack` 喂给 `mix_audio_tracks`。

## 平台安全区与词级动效字幕

- `MEDIA_SAFE_ZONES` / `get_safe_zone(platform, *, width, height) -> dict` / `check_safe_zone_overlap(box, safe_zone) -> dict` 提供抖音、小红书、Shorts、Reels、B站、YouTube 的 UI 遮挡安全区矩形与越界检查。
- `paginate_word_captions(words, *, max_units_per_line=14.0, max_lines=1, max_page_sec=2.6, pause_split_sec=0.38) -> list[dict]` 针对中英混排视觉宽度、禁行首标点与停顿气口将词级时间戳分页。
- `generate_styled_ass(pages, *, width=1080, height=1920, preset="karaoke_pop", ...) -> str` 与 `write_styled_ass(pages, output_path, **kwargs) -> pathlib.Path` 生成并原子写入带样式与动效的 ASS 字幕（支持 `karaoke_pop` 逐词高亮弹跳、`clean_box` 半透明底框、`cinematic` 电影简约风）。
- `burn_subtitles(video_path, subtitle_path, output_path, *, fonts_dir=None, crf=20, preset="medium", timeout_seconds=180.0, ffmpeg_bin="ffmpeg") -> pathlib.Path` 硬烧录 ASS/SRT 字幕（原子落盘）。要求本机 FFmpeg 启用 `libass`，缺失时抛 `SourceUnavailableError`。

## 电影级视觉合成

均依赖系统 `ffmpeg`（部分依赖 `ffprobe`），采用同目录临时文件原子替换落盘，并统一支持可选 `encoder="cpu" | "auto" | "nvenc" | "videotoolbox" | "qsv" | "vaapi"`（默认 `"cpu"`，传 `"auto"` 自动调用 `libs.media_kit.detect_hw_encoders()` 优选 NVIDIA NVENC / Apple VideoToolbox / Intel QSV / VAAPI 硬件编码）：

- `render_motion_image_clip(image_path, output_path, *, duration_sec, width, height, fps=30, motion="zoom_in", start_scale=1.0, end_scale=1.12, focus=(0.5, 0.5), pan_end_focus=None, encoder="cpu", ...)` 为静图施加 2x 超采样平滑 Ken Burns 运镜（`zoom_in` / `zoom_out` / `pan` / `static`），消除 PPT 死图感。
- `concatenate_with_transitions(inputs, output_path, *, width, height, fps=30, transition="fade", transition_sec=0.5, transitions=None, fit_mode="cover", audio_mode="drop", encoder="cpu", ...)` 基于 `compile_timeline` 执行 FFmpeg `xfade` 与可选 `acrossfade` 转场拼接。
- `overlay_visual_layer(base_video_path, overlay_path, output_path, *, start_sec=0.0, end_sec=None, x="(W-w)/2", y="(H-h)/2", scale_width=None, scale_height=None, opacity=1.0, fade_in_sec=0.0, fade_out_sec=0.0, overlay_is_still=False, encoder="cpu", ...)` 将透明通道动效视频（`.webm` VP9 / `.mov` QuickTime RLE / `.mkv` FFV1）、PNG 贴纸或画中画按指定时空区间与淡入淡出叠合到主视频。
- `apply_color_grade(video_path, output_path, *, lut_path=None, brightness=0.0, contrast=1.0, saturation=1.0, gamma=1.0, vignette=0.0, grain=0.0, encoder="cpu", ...)` 应用 `.cube` 3D LUT、色度微调、暗角与胶片颗粒，并统一输出 `bt709` 色彩空间。

## 2D 虚拟摄像机纯计算原语

均仅使用标准库，无 I/O，不修改输入：

- `eval_camera(frame, keyframes, *, viewport, mode="smooth_zoom", rho=1.4142135623730951, shake=None) -> dict` 按帧计算 2D 虚拟摄像机状态（`x`/`y`/`zoom`/`rotation_deg`）、锁死 `transform-origin: 0 0` 的 `css_transform` 与 `visible_world_rect`。强制校验关键帧单调递增且不重叠；`mode="smooth_zoom"` 走 Van Wijk & Nuij / D3 `interpolateZoom` 双曲弧线（自动先拉远再落焦），`mode="direct"` 走对数缩放 + 常规缓动；`shake` 支持确定性正弦微漂移。
- `frame_to_fit_box(box, *, viewport, padding=0.12) -> dict` 输入世界包围盒 `(x0, y0, x1, y1)`，反推将其居中框入视口并保留边距的 `{"x", "y", "zoom"}`。
- `eval_parallax(camera_state, *, depth=1.0, viewport, anchor=None) -> dict` 按图层深度（`0.0` 固定 HUD、`0.25` 背景、`1.0` 主世界、`1.2` 前景）输出独立 CSS 变换。
- `sample_camera_track(total_frames, keyframes, *, viewport, layers=(...), start_frame=0, end_frame=None, mode="smooth_zoom", rho=..., shake=None) -> dict` 一次性采样全片或指定区间的摄像机及各视差图层变换表。

## 2D 动效与视觉 Token 纯计算原语

均仅使用标准库，无 I/O：

- `plan_stagger(count, *, start_frame=0, stagger_frames=4, duration_frames=18) -> list[dict]` 生成多元素交错入场的精确起止帧区间表。
- `eval_stroke_reveal(frame, start_frame, end_frame, path_length, *, easing="ease_out_cubic") -> dict` 计算 SVG 路径描边生长的 `stroke_dasharray` / `stroke_dashoffset`。
- `eval_mask_reveal(frame, start_frame, end_frame, *, direction="up", easing="ease_out_cubic") -> dict` 计算标题/卡片裁切揭示的 CSS `clip_path`（`inset(...)`）。
- `check_contrast_ratio(fg_hex, bg_hex) -> dict` 计算 WCAG 2.1 相对亮度对比度及 AA/AAA 达标标记。
- `resolve_type_scale(width, height, *, base_ratio=0.032, ratios=None) -> dict` 按画幅短边比例换算多档字号（`stat/hero/h1/h2/body/caption`），统一 16:9 与 9:16 视觉比例。
- `export_theme_css_vars(tokens, *, prefix="theme") -> str` 将结构化语义 Token 字典（支持嵌套分层）校验并序列化为 `:root { --theme-*: ...; }` CSS 块。

## 确定性 HTML/SVG 逐帧渲染、静帧直出与 DOM 硬检

- `render_html_frames(html_source, output_path, *, width, height, fps=30, duration_frames, start_frame=0, end_frame=None, props=None, transparent=False, alpha_codec="vp9", encoder="cpu", webgl=False, webgl_backend="auto", block_external_requests=True, allowed_local_roots=(), browser_executable_path=None, crf=18, preset="medium", workers=1, timeout_seconds=300.0, ffmpeg_bin="ffmpeg") -> pathlib.Path`
  - 启动无头 Chromium 逐帧调用 `window.seekFrame(frame, fps, props)`（支持 `async`）并管道直喂 FFmpeg；支持区间渲染 `[start_frame, end_frame)`（始终传入全局帧号保持相位一致）、多进程分片并行 `workers > 1`（`ProcessPoolExecutor` + FFmpeg `-c copy` 无损拼合）、默认开启网络沙箱阻断外网与未授权本地文件访问（`file://` 本地导航按授权根目录放行，兼容 Windows 盘符与 UNC 路径）、支持 `encoder` 硬件加速、`webgl_backend`（`"auto" | "swiftshader" | "hardware"`，Windows 下 `"hardware"` 强制 ANGLE/D3D11 使用本机 GPU 合成与光栅化）及 macOS/Linux/Windows 本机 Chromium 自动发现。FFmpeg 在渲染中途提前退出时抛 `ContractViolationError` 并附带其 stderr 片段。
  - `transparent=False` 输出标准 H.264 MP4（`yuv420p` + `bt709`）；`transparent=True` 支持 `alpha_codec="vp9"`（默认 `.webm` 网页交付）、`alpha_codec="qtrle"`（`.mov` QuickTime RLE 数学无损极速透明中间层）与 `alpha_codec="ffv1"`（`.mkv` ISO/RFC 9043 归档无损透明层），均可直接传给 `overlay_visual_layer` 叠合到主视频。
  - 缺 `playwright` 抛 `SourceUnavailableError`，超时抛 `BudgetExceededError`。
- `render_html_still(html_source, output_path, *, frame=0, width=1280, height=720, fps=30, props=None, transparent=False, block_external_requests=True, allowed_local_roots=(), browser_executable_path=None, timeout_seconds=60.0) -> pathlib.Path`
  - 单帧直出 PNG（原子落盘，不启动 FFmpeg），专供 Layer 1 版式静帧预演与封面导出。
- `audit_html_frames(html_source, *, frames, width=1280, height=720, fps=30, props=None, safe_zone=None, block_external_requests=True, allowed_local_roots=(), browser_executable_path=None, timeout_seconds=60.0) -> dict`
  - 在指定关键帧上检查 DOM 溢出（`scrollHeight > clientHeight` / `scrollWidth > clientWidth`）、`[data-safe-zone]` 元素安全区越界与 `document.fonts` 字体加载失败，返回结构化报告。

## Agent 视觉审片网格图

- `render_contact_sheet(video_path, output_path, *, cols=4, rows=3, thumb_width=320, timestamps=None, time_range=None, annotate=True, timeout_seconds=120.0, ffmpeg_bin="ffmpeg", ffprobe_bin="ffprobe") -> dict`
  - 按均匀时间、局部区间 `time_range=(start_sec, end_sec)` 或指定时间戳抽帧，拼成带 `#序号` 与时间码标注的 PNG 网格图，便于 VLM Agent 一次看图检查排版溢出、黑帧与转场节奏。各采样帧由最多 8 个并发 `ffmpeg` 子进程独立抽取后按时间顺序组装，输出与串行版本一致。缺 Pillow 或 FFmpeg 抛 `SourceUnavailableError`。

## 逐帧修订与动画回归

`check_frame_revision(baseline, current, *, locked_ranges=(), required_change_ranges=(), motion_ranges=()) -> dict` 接收两份 `FrameFingerprints`。`spec` 为 `FrameFingerprintSpec`，包含像素宽高 `width` / `height`、`pixel_format`、每帧间隔 `frame_period`（以秒为单位的分数字符串，例如 `"1/30"`）和 `hash_algorithm`。`hashes` 按显示顺序提供精确匹配的指纹字符串。采集时使用相同的时间线起点、像素格式和算法，缺帧用 `None` 占位。严格回归优先使用编码前或无损帧，有损编码可能改变未修订帧的像素。

- 区间按零起点 `[start, end)` 表示，分别检查，输出按帧号或区间排序并去重。`outside_changes` 给出锁定区间内变化的帧号。`unchanged_edits` 给出前后都齐全且整段相同的必改区间。`static_motion_ranges` 给出新版至少两帧、帧均齐全且整段相同的动效区间。
- `missing` 分别列出 `baseline` 与 `current` 的缺帧帧号，包括较短一侧的尾部缺帧。`incomparable` 列出不一致的规格字段，存在规格差异时只返回规格和缺帧诊断。调用方可以把不可比或缺帧视为需要补证的结果。
- 区间上限为两版中较长的指纹序列长度。两版都缺预计存在的尾帧时，用 `None` 补到预计长度。两份空序列可在没有区间时比较。非法输入或越界区间抛 `InputInvalidError`。接口仅依赖标准库和 `libs.core`，无 I/O，不修改输入。指纹变化反映像素数据变化，视觉效果仍可通过审片确认。

```python
from libs.motion_kit import check_frame_revision

spec = {
    "width": 640, "height": 360, "pixel_format": "rgb24",
    "frame_period": "1/30", "hash_algorithm": "sha256",
}
report = check_frame_revision(
    {"spec": spec, "hashes": ["a", "a", "b", "b"]},
    {"spec": spec, "hashes": ["a", "a", "c", "d"]},
    locked_ranges=[(0, 2)], required_change_ranges=[(2, 4)], motion_ranges=[(2, 4)],
)
assert report == {
    "outside_changes": [], "unchanged_edits": [], "static_motion_ranges": [],
    "missing": {"baseline": [], "current": []}, "incomparable": [],
}
```

## 组合示例

```python
from libs.motion_kit import (
    compile_timeline,
    generate_styled_ass,
    interpolate,
    paginate_word_captions,
    plan_sfx_cues,
    spring,
)

# 1. 确定性弹簧与插值采样
scale = spring(12, fps=30, damping=10, stiffness=140)
opacity = interpolate(12, [0, 15], [0.0, 1.0], easing="ease_out_cubic")

# 2. 编译带转场重叠的时间线并规划音效
tl = compile_timeline(
    [{"id": "intro", "duration_sec": 3.0}, {"id": "main", "duration_sec": 5.0}],
    fps=30,
    transitions=[{"type": "dissolve", "duration_sec": 0.5}],
)
sfx = plan_sfx_cues(tl, {"transition": "sfx/whoosh.wav"})

# 3. 词级字幕分页并生成逐词高亮 ASS
pages = paginate_word_captions(
    [
        {"text": "代码", "start_sec": 0.0, "end_sec": 0.35},
        {"text": "驱动", "start_sec": 0.35, "end_sec": 0.70},
        {"text": "视频", "start_sec": 0.70, "end_sec": 1.10},
    ]
)
ass_text = generate_styled_ass(pages, preset="karaoke_pop", safe_zone_platform="douyin_9x16")
assert tl["total_frames"] == 225 and "PlayResX: 1080" in ass_text
```

[查看 motion_kit 实现](../motion_kit/__init__.py)
