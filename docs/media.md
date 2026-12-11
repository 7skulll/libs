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

## 时间线预检

渲染前检查输入片段的区间、素材字段、镜头重复和静态画面风险。评分适合为项目提供诊断和后续人工检查的线索。

`validate_timeline_cuts(cuts, *, check_files=False)` 返回 `{"ok": bool, "total_duration_sec": float, "errors": list[str]}`。通过 `ok` 判断校验是否通过，时长以秒计。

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
