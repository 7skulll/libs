---
name: video-produce
description: 使用 libs.motion_kit、libs.media_kit 与 libs.image_kit 以确定性工程闭环制作高质量视频（动态可视化、科普拆解、产品演示、混剪与纪录片合成）。用于需要通过 LLM + Agent 规划路线、生产素材、合成成片并完成双闭环验收的任务。
---

# 高质量视频制作与验收流程

## 视觉分工与路线路由（先判能力，再定路线）

动工前先区分两类视觉能力的边界，并核查当前运行环境是否具备外部生图/生视频工具或现成素材：

| 路线 | 擅长主场 | 明确禁区 |
|---|---|---|
| **LLM + 代码程序化渲染**（`motion_kit` + HTML/SVG/Canvas/Three.js） | 动态数据可视化（图表、数值滚动）、地图/战役推演、架构/流程图、动态字体排版、代码/UI 演示、片头片尾、精准字幕与 HUD | **禁止硬画写实人像、微表情或复杂自然风景**（既慢又显假） |
| **扩散/生成式模型或实拍**（如 Seedance、可灵、Veo、Flux 或已有素材） | 精细写实人像与表演、真实光影、自然风景、雨雪烟火等物理氛围、电影镜头 | **避免用于生成中文大段文字、精确比例数据图或严格拓扑图**（易幻觉乱码、重抽成本高） |

按「画面需求 × 环境能力」为每个镜头显式定型（`programmatic` / `generative` / `footage`）：
- **纯代码可视化路线**：信息可视化、产品/技术演示、数据解读、地图时间轴等场景，直接全链路用 `motion_kit` + `media_kit` 完成，无需生图/生视频依赖。
- **混合协作路线**：同时具备写实素材/生成能力时，**底层由扩散模型或实拍负责写实人像与情绪氛围，上层由 `render_html_frames(..., transparent=True)` 负责地图、数据卡片、片头片尾与精准字幕**，通过 `overlay_visual_layer()` 透明叠合。
- **无生成工具时的降级纪律**：若需求包含写实人像/实拍镜头，但当前 Agent 环境没有生图/生视频工具且无现成素材，**严禁强行用 SVG/HTML 拼凑写实画面**。应二选一并先与用户对齐：
  1. 切换为该主题最擅长的**纯动态可视化叙事**（地图推演、时间轴、数据对比、动效卡片）；
  2. 先用 `libs` 完成音轨、时间线与透明动效层，同时输出标准化的**外部素材规格清单**（镜头 ID、精确时长、画幅、Prompt/参考要求），待 Seedance/可灵或实拍素材就位后一键回流合成。

## 核心工程原则

- **Audio-First（音轨先行）**：先确定主旁白/音乐音轨及词级时间戳，再反推分镜时长与总帧数；禁止先硬编码镜头时长再强行塞配音。
- **确定性帧驱动**：所有程序化动效必须由帧号驱动（`spring`、`interpolate` 或 HTML `window.seekFrame(frame, fps, props)`），禁止依赖实时时钟或 CSS `transition`/`animation` 导致截帧失步。
- **消除廉价拼接感**：静图施加平滑运镜，镜头间合理使用转场与音效，多源素材统一调色。
- **双闭环验收**：成片交付前必须同时完成**视觉审片**（Contact Sheet 检查溢出、死空白、穿帮与节奏）和**硬规格验收**（画幅、帧率、`yuv420p`、音画时长、响度）。

## 标准工作流

### 1. 规格、安全区与路线定型
- 用 `libs.media_kit.get_media_profile()` 确定目标画幅、帧率与编码预设（如 `vertical_1080p` / `landscape_1080p`）。
- 用 `libs.motion_kit.get_safe_zone()` 获取对应平台（如 `douyin_9x16`、`bilibili_16x9`）的 UI 安全区；布局标题、字幕、角标前用 `check_safe_zone_overlap()` 确认无遮挡。
- 明确每个镜头走 `programmatic`（代码渲染）还是 `generative/footage`（外部扩散模型或实拍）。

### 2. 音轨准备与词级字幕规划
- 探测旁白/BGM 时长（`probe_audio`）与音乐拍点（`detect_beats` / `find_high_energy_offset`）。
- 将词级时间戳传入 `libs.motion_kit.paginate_word_captions()` 按中英视觉宽度、禁行首标点和停顿气口分页，得到供动态字幕与画面切点共用的时间锚点。

### 3. 声明式时间线编译与渲染前预检
- 用 `libs.motion_kit.compile_timeline(clips, fps=..., transitions=...)` 编译帧级精确时间线，自动扣除转场重叠并校验转场时长不越界。
- 渲染前运行 `validate_timeline_cuts()`、`score_slideshow_risk()` 和 `check_shot_variation()`，防止出现静态幻灯片风险或连续单调镜头。

### 4. 分层渲染视觉资产
- **程序化动效与可视化镜头（`programmatic`）**：编写暴露 `window.seekFrame(frame, fps, props)` 的 HTML/SVG/Canvas，内部用 `spring()` / `interpolate()` 曲线采样驱动，通过 `libs.motion_kit.render_html_frames()` 输出全屏 MP4（`transparent=False`）或带 Alpha 通道的透明叠合层（`transparent=True`）。
- **静图/写实关键帧镜头（`generative/footage`）**：用 `libs.motion_kit.render_motion_image_clip()` 为静图施加 Ken Burns 推拉或平移；已有动态视频片段直接进入转场拼接。
- **静帧质检**：对关键卡片图先跑 `libs.image_kit.audit_card_density()` 拦截底部死空白或排版空洞。

### 5. 合成、调色、动态字幕与混音
- **镜头拼接**：用 `concatenate_with_transitions()` 执行 `xfade`/`acrossfade` 转场拼接。
- **动效叠合**：用 `overlay_visual_layer()` 将透明动效层、数据卡片、地图或贴纸按精确时间区间与淡入淡出叠合到主视频。
- **色彩统一**：多源素材拼接后，用 `apply_color_grade()` 应用统一 `.cube` LUT 或微调对比度/饱和度/暗角，统一 `bt709` 与 `tv` 色彩范围。
- **动态字幕**：优先用 `write_styled_ass(..., preset="karaoke_pop" | "clean_box" | "cinematic")` + `burn_subtitles()` 硬烧录；若本机 FFmpeg 缺少 `libass`（抛 `SourceUnavailableError`），降级为用 `render_html_frames(..., transparent=True)` 渲染透明字幕层并用 `overlay_visual_layer()` 叠合。
- **多轨混音与封装**：用 `plan_sfx_cues()` 为转场/切点生成音效打点，配合 `libs.media_kit.mix_audio_tracks()`（配置 `AudioDucking` 让 BGM 避让人声）与 `normalize_audio_loudness()`，最后通过 `mux_video_audio()` 封装成片。

### 6. 视觉与规格双验收
- **视觉审片**：调用 `libs.motion_kit.render_contact_sheet()` 生成带 `#序号` 与时间码标注的网格图并实际查看，检查文字溢出、重叠、黑场、冻结帧或画面节奏问题；发现问题定位对应时间点修改后重渲。
- **规格验收**：调用 `libs.media_kit.verify_video_output()` 与 `measure_loudness()` 确认画幅、`yuv420p`、时长与目标响度（如 `-14 LUFS`）达标。

## 成本与工程纪律

- **逐层叠加与剥离排错法**：构建复杂 2D 程序化镜头时按「① 主体与主运动 → ② 确认版式可读后加摄像机（`eval_camera` / `eval_parallax`）→ ③ 加背景动态 → ④ 加表面质感/颗粒」四层递增；反复修改仍出现溢出或动效失步时，**强制回退到最简层重新验证**，严禁叠床架屋打补丁。
- **硬性停止门禁（Critic 闭环）**：每轮审片必须先通过 `audit_html_frames()` DOM 硬检（零溢出、零关键元素越出安全区、无字体加载报错），再结合 `render_html_still()` 代表帧与 `render_contact_sheet(..., time_range=...)` 局部网格图列出具体视觉缺陷清单；**差异未清零前禁止进入 1080p 终渲**。单镜头自动精修设置轮次上限，超限挂起交人工确认。
- 长流程或调用外部生成模型时，配合 `libs.orchestration_kit.StepMemo` / `ArtifactCheckpoints` 缓存中间产物，避免单步返工导致全链路重复计费。
- 仅报告实际运行并检查过的成片结果；交付时列出：成片路径、采用的视觉路线、Contact Sheet 审片结论、实测画幅/时长/响度，以及任何未覆盖的验证缺口。
