# 音视频制作领域说明

公开入口位于 `libs.media_kit`。用于剪辑时间处理、媒体探测、渲染、字幕和质检。项目负责时间线设计、素材选择及成片要求。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 时间基与时间码

传入明确帧率和时间基，在秒数、帧和整数时间戳间换算。`duration_frames_from_ts()` 按半开区间 `[in_ts, out_ts)` 计算输出帧数。

相关入口为 `seconds_to_ts`、`frames_to_ts`、`duration_frames_from_ts`、`frames_to_tc`、`parse_time_range`。

## 导出与裁剪

预设和参数生成只返回配置或命令参数。裁剪及响度归一化会调用系统 `ffmpeg` 并写入目标路径。编码器以实际预设和本机 FFmpeg 构建为准。

相关入口为 `get_media_profile`、`build_export_ffmpeg_args`、`trim_media`、`normalize_audio_loudness`。

## 媒体探测

探测接口用系统 `ffprobe` 读取本地媒体，以获得时长、轨道及编码信息。文件指纹读取文件大小和首尾数据块，适用于识别内容变化。

相关入口为 `probe_media`、`probe_audio`、`file_fingerprint`。

## 抽帧与区间检测

抽帧规划给出源素材时间点，提取图片和区间检测需要系统 `ffmpeg`。静音检测返回区间和音量数据，项目决定是保留、剪掉还是作为质检反馈。

相关入口为 `plan_sample_timestamps`、`extract_frame`、`detect_scenes`、`detect_silences`、`detect_black_frames`。

## 成片测量

响度测量读取实际音轨并返回 LUFS 等数据，使用系统 `ffmpeg`。成片回读用系统 `ffprobe` 核对分辨率、像素格式和其他请求属性。

`verify_video_output()` 返回 `VideoOutputVerification` 字典，始终包含三个字段。

| 字段 | 含义 |
|---|---|
| `ok` | 所有启用的规格检查通过时为 `True` |
| `issues` | 不符项的说明列表，通过时为空列表 |
| `probe` | `probe_media()` 返回的 `MediaProbe` 字典，包含宽高（像素）、`duration_sec`（秒）等。帧数不可得时 `actual_frames` 为 `None`，没有音轨时 `audio` 为 `None` |

即使规格不符，只要成功探测文件，仍可从 `probe` 读取实测数据。文件缺失、为空或无法识别视频流等探测错误抛出 `InputInvalidError`。找不到 `ffprobe` 时抛出 `SourceUnavailableError`，探测超时抛出 `BudgetExceededError`。

将 `finished.mp4` 换成你的成片路径。

```python
from libs.media_kit import verify_video_output

result = verify_video_output("finished.mp4", expected_width=1080, expected_height=1920)
if result["ok"]:
    print(f"成片时长 {result['probe']['duration_sec']:.2f} 秒")
else:
    print("\n".join(result["issues"]))
```

## 卡点与起播

脉冲 WAV 可作离线回归样例。拍点和高能量区间检测用 `ffmpeg` 解码音轨。卡点对齐把源音频拍点与项目选择的时间线帧联系起来。

相关入口为 `synthesize_pulse_wav`、`detect_beats`、`find_high_energy_offset`、`compute_beat_alignment`。

## 字幕整理

字幕使用时间线秒数。先排序和处理重叠，再生成 SRT 文本或写入文件。项目负责提供字幕内容及输出路径。

相关入口为 `format_srt_timestamp`、`parse_srt_timestamp`、`merge_subtitle_cues`、`generate_srt`、`write_srt`。

## 字幕文件与配音时间线

- `parse_subtitles(raw, *, subtitle_format) -> list[SubtitleCue]` 接受 `srt`、`vtt`、`ass`。条目按文件顺序输出 `start_sec`、`end_sec` 和 `text`，以调用方当前时间线的秒为单位。函数不排序或消除重叠。
- `read_subtitles(path, *, subtitle_format=None, max_bytes=8_000_000)` 只读取 UTF-8 文件，可从扩展名推断格式。非法文件、内容及非正时长抛 `InputInvalidError`，超读取上限抛 `BudgetExceededError`。
- SRT 与 WebVTT 保留多行正文和内联标记。WebVTT 的块级样式、区域、注释、标识符和定位设置不进入通用条目。ASS 从 Events 的 Format 和 Dialogue 行提取正文与时间，转换换行转义并去除样式覆盖标签。SRT/WebVTT 转写使用通用条目，无法重建原 ASS 样式。
- `combine_bilingual_cues(cues, translations, *, translation_first=False)` 逐条按输入顺序匹配已提供的译文，时间沿用原条目。条数不同或译文为空抛 `InputInvalidError`。`schedule_subtitle_cues(texts, durations_sec, *, start_sec=0.0, gap_sec=0.0)` 按各段的正时长和非负间隙累计开始与结束时间，返回可直接序列化的条目。
- `generate_webvtt(cues) -> str` 以毫秒精度生成 WebVTT。条目起点必须非降序，取整后时长大于零，正文内部无空行。`write_webvtt(cues, output_path) -> Path` 执行相同校验并原子写入 UTF-8 文件。在这个写入接口调用前可用现有的 `merge_subtitle_cues` 归整混乱或重叠的时间轴。

```python
from libs.media_kit import combine_bilingual_cues, parse_subtitles, generate_webvtt

original = parse_subtitles("1\n00:00:00,100 --> 00:00:01,500\n你好", subtitle_format="srt")
bilingual = combine_bilingual_cues(original, ["Hello"])
assert "你好\nHello" in generate_webvtt(bilingual)
```

## 声音处理

- `AudioTrack(path, start_sec=0.0, gain=1.0, loop=False)` 指定文件、输出时间线偏移、线性振幅倍率和循环开关。`AudioDucking(background_track, trigger_track, threshold=0.03, ratio=8.0, attack_ms=20.0, release_ms=300.0)` 用一条音轨的信号压低另一条，索引从 0 开始，阈值为线性振幅，时间常数以毫秒计。
- `mix_audio_tracks(tracks, output_path, *, duration_sec, sample_rate=48000, channels=2, ducking=None, fade_out_sec=0.0, timeout_seconds=120.0, ffmpeg_bin="ffmpeg") -> Path` 取每个文件第一条音轨，偏移及持续时间取整到采样点，短轨补静音，按线性增益叠加。总线可以淡出，音量归一化由调用方决定。整数音频输出在混合振幅过大时可能削波。
- `concatenate_audio(inputs, output_path, *, sample_rate=48000, channels=2, timeout_seconds=120.0, ffmpeg_bin="ffmpeg") -> Path` 按输入顺序将第一条音轨统一采样率和声道后拼接。采样率支持 8000 至 192000 Hz，声道数支持 1 或 2。
- `change_audio_tempo(input_path, output_path, *, factor, timeout_seconds=120.0, ffmpeg_bin="ffmpeg") -> Path` 对第一条音轨应用 0.125 至 8 倍的保音高变速。具体采样点数受 FFmpeg 滤镜和编码器延迟影响。
- 音频写出读取本地文件并执行一次 FFmpeg 命令，输出编解码器由文件扩展名与当前 FFmpeg 构建决定。WAV 用于需要核对采样点数量的交付。临时文件写在目标同目录，成功时原子替换目标。缺工具抛 `SourceUnavailableError`，超时抛 `BudgetExceededError`，未产出可写结果抛 `ContractViolationError`，非法参数和缺失输入抛 `InputInvalidError`。默认没有重试。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from wave import open as open_wav

from libs.media_kit import AudioTrack, mix_audio_tracks, synthesize_pulse_wav

with TemporaryDirectory() as temp:
    voice = Path(temp) / "pulse.wav"
    synthesize_pulse_wav(voice, duration_sec=1.0)
    output = mix_audio_tracks([AudioTrack(voice, start_sec=0.25)],
                              Path(temp) / "mix.wav", duration_sec=2, channels=1)
    with open_wav(str(output), "rb") as audio:
        assert audio.getnframes() == 96_000
```

## 色键合成

- `composite_chroma_key(foreground_path, background_path, output_path, *, width, height, background_is_still=False, color="00ff00", similarity=0.15, blend=0.05, timeout_seconds=120.0, ffmpeg_bin="ffmpeg") -> Path` 接受本地前景视频、背景图像或视频以及显式目标画幅。静止图片请指定 `background_is_still=True`。目标宽高是正偶数像素，色键颜色是六位 RGB 十六进制，容差范围为 0.01 至 1，边缘混合范围为 0 至 1。
- 背景等比放大后从中心裁切并循环，前景在画幅内等比居中。输出以背景帧率为准，结束时间由前景视频流决定，保留前景第一条音轨并按视频时长补齐或截断。保存为 H.264/AAC MP4，依赖具备相应编码器及滤镜的 FFmpeg。资源与原子替换规则同[声音处理](#声音处理)。

## 视频装配

- `concatenate_videos(inputs, output_path, *, width, height, fps=30, fit_mode="cover", audio_mode="drop", sample_rate=48000, channels=2, crf=20, preset="medium", encoder="cpu", copy_compatible=False, timeout_seconds=300.0, ffmpeg_bin="ffmpeg", ffprobe_bin="ffprobe") -> Path` 按输入顺序将多段视频统一画幅（`cover` 居中裁切或 `contain` 黑边居中）、帧率与 `yuv420p` 像素格式后拼接为 H.264 MP4（含 `+faststart`）。目标宽高须为正偶数像素，输出路径须以 `.mp4` 结尾。
  - **编码与无损快路径**：`encoder` 与 `motion_kit` 合成函数一致，支持 `"cpu"`（默认 `libx264`）、`"auto"`、`"nvenc"`、`"videotoolbox"`、`"qsv"`、`"vaapi"`；显式请求不可用的硬件后端抛 `SourceUnavailableError`，非法取值抛 `InputInvalidError`。当 `copy_compatible=True` 且 `audio_mode="drop"` 时，若所有输入经 `ffprobe` 确认已是 H.264 / `yuv420p` 且宽高、帧率与目标一致，先尝试 concat demuxer 流复制（`-c copy`）免重编码；不满足条件或 ffmpeg 复制失败时自动回退到重编码路径。
  - **源音轨保留规则**：`audio_mode="drop"`（默认）丢弃全部源音轨、仅输出视频流，适合后续由调用方配合 `mix_audio_tracks` 与 `mux_video_audio` 统一配音封装；`audio_mode="keep"` 保留每段第一条音轨并统一采样率与声道后同步拼接为 AAC，若其中部分片段不含音轨（例如与静图视频混拼），自动按该片段视频时长补齐静音以避免音画错位。
- `render_image_clip(image_path, output_path, *, duration_sec, width, height, fps=30, fit_mode="cover", crf=20, preset="medium", timeout_seconds=120.0, ffmpeg_bin="ffmpeg") -> Path` 将单张本地静图渲染为指定时长（秒）、画幅与帧率的无声 H.264（`yuv420p`）MP4 片段，可直接传入 `concatenate_videos` 或 `mux_video_audio`。
- `mux_video_audio(video_path, audio_path, output_path, *, mismatch_policy="pad_audio", duration_tolerance_sec=0.25, audio_bitrate="192k", sample_rate=48000, channels=2, timeout_seconds=180.0, ffmpeg_bin="ffmpeg", ffprobe_bin="ffprobe") -> Path` 将 `video_path` 的第一条视频流无损直通（`-c:v copy`）并与独立音轨封装为 H.264/AAC MP4（含 `+faststart`）。
  - **源音轨规则**：始终丢弃 `video_path` 原有音轨，以 `audio_path` 替换；当 `audio_path=None` 时，自动生成与视频等长的静音 AAC 音轨。
  - **音画时长不一致处理（`mismatch_policy`）**：
    - `pad_audio`（默认，以视频时长为准）：音频短于视频时尾部补静音至视频结束，音频长于视频时按视频时长截断。
    - `shortest`：以视频和音频中较短一方结束，不补静音。
    - `error`：封装前用 `ffprobe` 核对音画时长差，超过 `duration_tolerance_sec` 时抛 `InputInvalidError`，拒绝静默截断或补齐。
- 资源与原子替换规则同[声音处理](#声音处理)。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from libs.media_kit import (
    concatenate_videos,
    mux_video_audio,
    probe_media,
    render_image_clip,
    synthesize_pulse_wav,
)

with TemporaryDirectory() as temp:
    root = Path(temp)
    clip_a = render_image_clip("slide_a.png", root / "a.mp4", duration_sec=2.0, width=720, height=1280, fps=30)
    clip_b = render_image_clip("slide_b.png", root / "b.mp4", duration_sec=2.0, width=720, height=1280, fps=30)
    joined = concatenate_videos([clip_a, clip_b], root / "video_only.mp4", width=720, height=1280, fps=30)
    voice = root / "voice.wav"
    synthesize_pulse_wav(voice, duration_sec=4.0)
    final = mux_video_audio(joined, voice, root / "final.mp4", mismatch_policy="pad_audio")
    assert probe_media(final)["has_audio"] is True
```

## 时间线预检

渲染前检查输入片段的区间、素材字段、镜头重复和静态画面风险。评分适合为项目提供诊断和后续人工检查的线索。

相关入口为 `validate_timeline_cuts`、`score_slideshow_risk`、`check_shot_variation`。

## 公开接口

- `parse_fraction / timebase_to_fraction / seconds_to_ts / ts_to_seconds / frames_to_ts / ts_to_frames / duration_frames_from_ts / frames_to_tc / parse_time_to_seconds / parse_time_range` — 分数精度时间基与时间码换算（无外部依赖）
- `MEDIA_PROFILES` / `get_media_profile(name) -> dict` / `build_export_ffmpeg_args(profile, *, fps=None, target_lufs=None, ...) -> list[str]` — 平台交付画幅与兼容编码预设（统一 `yuv420p`、偶数宽高、可选 `loudnorm`）
- `file_fingerprint(file_path) -> str` / `probe_media(file_path, *, count_frames=False, timeout_seconds=30.0) -> MediaProbe` / `probe_audio(file_path, *, timeout_seconds=30.0) -> dict` — 内容指纹、`ffprobe` 媒体探测与缺失/空文件诊断（依赖系统 `ffprobe`）
- `plan_sample_timestamps(duration_sec, *, scenes=None, step_sec=2.0, max_frames=24) -> list[float]` / `extract_frame(file_path, sec, output_path, *, width=360, accurate=False) -> Path` — 确定性抽帧规划与原子单帧抽取（依赖系统 `ffmpeg`）
- `detect_scenes(file_path, *, threshold=0.30, min_scene_sec=0.4) -> list[dict]` / `detect_silences(file_path, *, noise_db=-50.0, min_duration_sec=1.5) -> dict` / `detect_black_frames(file_path, *, min_duration_sec=1.5) -> list[dict]` — 镜头切点、静音/音量与黑场检测（依赖系统 `ffmpeg`）
- `measure_loudness(file_path) -> dict` / `verify_video_output(file_path, *, expected_width=None, expected_height=None, expected_pix_fmt="yuv420p", ...) -> VideoOutputVerification` — EBU R128 响度（LUFS / LRA / dBTP）测量与[成片规格回读](#成片测量)（依赖系统 `ffmpeg` / `ffprobe`）
- `trim_media(input_path, output_path, *, start_sec, end_sec, reencode=True, profile=None, target_lufs=None) -> Path` / `normalize_audio_loudness(input_path, output_path, *, target_lufs=-14.0) -> Path` — 无状态精确裁剪与响度归一化导出（原子落盘，依赖系统 `ffmpeg`）
- `synthesize_pulse_wav(output_path, *, bpm=120.0, duration_sec=6.0) -> dict` / `detect_beats(file_path) -> dict` / `find_high_energy_offset(file_path, window_sec) -> dict` / `compute_beat_alignment(beat_time_sec, target_cut_frames, *, fps=24) -> dict` — 离线脉冲音轨生成、拍点检测、高能起播偏移与帧级卡点对齐
- `format_srt_timestamp / parse_srt_timestamp / merge_subtitle_cues / generate_srt / write_srt` — 字幕时间轴防重叠归整与 SRT 原子读写
- `SubtitleCue / parse_subtitles / read_subtitles / combine_bilingual_cues / schedule_subtitle_cues / generate_webvtt / write_webvtt` — [字幕文件与配音时间线](#字幕文件与配音时间线)
- `AudioTrack / AudioDucking / mix_audio_tracks / concatenate_audio / change_audio_tempo` — [声音处理](#声音处理)
- `composite_chroma_key` — [色键合成](#色键合成)
- `concatenate_videos / render_image_clip / mux_video_audio` — [视频装配](#视频装配)
- `validate_timeline_cuts / score_slideshow_risk / check_shot_variation` — 渲染前静态规则校验（区间合法性、幻灯片风险评分、连续镜头单调性检查）

## 组合示例

### 音视频制作：剪辑前静态校验 → 卡点对齐 → 字幕归整与 SRT 落盘

```python
from libs.media_kit import (
    check_shot_variation,
    compute_beat_alignment,
    get_media_profile,
    merge_subtitle_cues,
    score_slideshow_risk,
    validate_timeline_cuts,
    write_srt,
)

cuts = [
    {"source": "clip_a.mp4", "in_sec": 0.0, "out_sec": 2.0, "media_type": "video", "shot_type": "wide"},
    {"source": "clip_b.mp4", "in_sec": 1.0, "out_sec": 3.5, "media_type": "video", "shot_type": "closeup"},
]
check = validate_timeline_cuts(cuts)
risk = score_slideshow_risk(cuts)
variation = check_shot_variation(cuts)
align = compute_beat_alignment(beat_time_sec=4.0, target_cut_frames=48, fps=24)
profile = get_media_profile("vertical_1080p")

cues = merge_subtitle_cues(
    [
        {"start_sec": 0.2, "end_sec": 2.3, "text": "第一句台词"},
        {"start_sec": 2.0, "end_sec": 4.2, "text": "第二句台词"},
    ],
    total_duration_sec=check["total_duration_sec"],
)
write_srt(cues, "out/captions.srt")
```

## 分镜对齐、画幅转换、说话人硬切与音频偏移

- `align_storyboard_timing(shots, line_timings, *, min_shot_duration=2.5, line_gap=0.25, total_audio_duration=None) -> list[dict]` — 根据台词时间戳（如 SRT）重建每个镜头的 `start_sec` / `end_sec` / `duration_sec`，无台词镜头自动衔接前后边界，不修改输入，无 I/O。
- `build_reframe_filter(source_size, target_size, *, mode="blur", focus=(0.5, 0.5), blur_sigma=24) -> str` — 生成竖横画幅智能转换的 FFmpeg `-vf` 滤镜（`blur` 模糊背景填充或 `crop` 偶数像素焦点裁切），无 I/O。
- `build_pan_crop_expr(segments, position_map) -> str` — 为多说话人硬切镜头生成 FFmpeg `crop` 的嵌套 `if(lt(t\,...))` 时间表达式，无 I/O。
- `find_audio_offset(clip_samples, source_samples, sample_rate, *, window_offset_sec=0.0) -> dict` — 基于 FFT 互相关定位短音频片段在长源音频中的时间偏移（秒）；需可选依赖 `numpy`，无文件 I/O。

[查看 media_kit 实现](../media_kit.py)
