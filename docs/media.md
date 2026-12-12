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

相关入口为 `measure_loudness`、`verify_video_output`。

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

## 时间线预检

渲染前检查输入片段的区间、素材字段、镜头重复和静态画面风险。评分适合为项目提供诊断和后续人工检查的线索。

相关入口为 `validate_timeline_cuts`、`score_slideshow_risk`、`check_shot_variation`。

## 公开接口

- `parse_fraction / timebase_to_fraction / seconds_to_ts / ts_to_seconds / frames_to_ts / ts_to_frames / duration_frames_from_ts / frames_to_tc / parse_time_to_seconds / parse_time_range` — 分数精度时间基与时间码换算（无外部依赖）
- `MEDIA_PROFILES` / `get_media_profile(name) -> dict` / `build_export_ffmpeg_args(profile, *, fps=None, target_lufs=None, ...) -> list[str]` — 平台交付画幅与兼容编码预设（统一 `yuv420p`、偶数宽高、可选 `loudnorm`）
- `file_fingerprint(file_path) -> str` / `probe_media(file_path, *, count_frames=False, timeout_seconds=30.0) -> dict` / `probe_audio(file_path, *, timeout_seconds=30.0) -> dict` — 内容指纹、`ffprobe` 媒体探测与缺失/空文件诊断（依赖系统 `ffprobe`）
- `plan_sample_timestamps(duration_sec, *, scenes=None, step_sec=2.0, max_frames=24) -> list[float]` / `extract_frame(file_path, sec, output_path, *, width=360, accurate=False) -> Path` — 确定性抽帧规划与原子单帧抽取（依赖系统 `ffmpeg`）
- `detect_scenes(file_path, *, threshold=0.30, min_scene_sec=0.4) -> list[dict]` / `detect_silences(file_path, *, noise_db=-50.0, min_duration_sec=1.5) -> dict` / `detect_black_frames(file_path, *, min_duration_sec=1.5) -> list[dict]` — 镜头切点、静音/音量与黑场检测（依赖系统 `ffmpeg`）
- `measure_loudness(file_path) -> dict` / `verify_video_output(file_path, *, expected_width=None, expected_height=None, expected_pix_fmt="yuv420p", ...) -> dict` — EBU R128 响度（LUFS / LRA / dBTP）测量与成片规格回读（依赖系统 `ffmpeg` / `ffprobe`）
- `trim_media(input_path, output_path, *, start_sec, end_sec, reencode=True, profile=None, target_lufs=None) -> Path` / `normalize_audio_loudness(input_path, output_path, *, target_lufs=-14.0) -> Path` — 无状态精确裁剪与响度归一化导出（原子落盘，依赖系统 `ffmpeg`）
- `synthesize_pulse_wav(output_path, *, bpm=120.0, duration_sec=6.0) -> dict` / `detect_beats(file_path) -> dict` / `find_high_energy_offset(file_path, window_sec) -> dict` / `compute_beat_alignment(beat_time_sec, target_cut_frames, *, fps=24) -> dict` — 离线脉冲音轨生成、拍点检测、高能起播偏移与帧级卡点对齐
- `format_srt_timestamp / parse_srt_timestamp / merge_subtitle_cues / generate_srt / write_srt` — 字幕时间轴防重叠归整与 SRT 原子读写
- `SubtitleCue / parse_subtitles / read_subtitles / combine_bilingual_cues / schedule_subtitle_cues / generate_webvtt / write_webvtt` — [字幕文件与配音时间线](#字幕文件与配音时间线)
- `AudioTrack / AudioDucking / mix_audio_tracks / concatenate_audio / change_audio_tempo` — [声音处理](#声音处理)
- `composite_chroma_key` — [色键合成](#色键合成)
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

[查看 media_kit 实现](../media_kit.py)
