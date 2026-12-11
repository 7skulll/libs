# Libs（能力库索引）

领域能力的收录、接口设计与维护约定见 [编写标准（讨论稿）](LIBS_STANDARD.md)。

为 Python 项目和编码 Agent 提供可直接调用的领域能力。领域库共用 `libs.core`，由项目按需调用。发行包名为 `7skulll-libs`，导入路径为 `libs.*`。

## 按任务查找

使用任务词找到公开入口，再打开领域说明核对适用条件和示例。

### 公共底座

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 读写 JSON、原子写文本、追加 JSONL | `libs.core.read_json`、`libs.core.write_json`、`libs.core.write_text` | 读取 JSON，原子写入 JSON 或文本，追加和读取 JSONL | [结构化读写](docs/core.md#结构化读写) |
| 校验 Schema、错误类型 | `libs.core.validate_json_schema`、`libs.core.InputInvalidError` | 校验数据结构并定位字段错误 | [结构校验与异常](docs/core.md#结构校验与异常) |
| 清理标题、解析 UTC 时间、移除追踪参数、链接指纹 | `libs.core.clean_text`、`libs.core.parse_as_of` | 清洗文本、对齐时间锚点、规范化链接和生成指纹 | [文本时间与链接](docs/core.md#文本时间与链接) |
| 复用中间产物、文件缓存、字节缓存、JSON 缓存、容量淘汰 | `libs.core.cache_key`、`libs.core.ContentCache` | 按确定性键读写文件、字节和 JSON，按容量淘汰旧条目 | [内容缓存](docs/core.md#内容缓存) |
| 预留调用费用、结算用量、释放预算 | `libs.core.BudgetLedger`、`libs.core.BudgetExceededError` | 跟踪调用费用的预留、结算与取消 | [预算账本](docs/core.md#预算账本) |

### 资讯侦察

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 查重复新闻、线索去重、同链接、同标题 | `libs.recon_kit.dedupe_leads` | 清理采集列表中链接或标题重复的线索 | [线索去重](docs/recon.md#线索去重) |
| 找原稿、转载归并、独立出处 | `libs.recon_kit.resolve_publications` | 依据原稿链接或转载关系归并记录，按发布机构汇总出处 | [原稿归并](docs/recon.md#原稿归并) |
| 采集资讯、RSS、Atom、读取 Feed | `libs.recon_kit.fetch_url_bytes`、`libs.recon_kit.parse_feed_xml` | 采集资讯或解析已有订阅源文本 | [采集与订阅源](docs/recon.md#采集与订阅源) |
| 解析订阅源字节、相对链接、评论热度 | `libs.recon_kit.parse_feed` | 从 XML 字节读取条目并解析相对链接 | [采集与订阅源](docs/recon.md#采集与订阅源) |
| 资讯时间、热度文本、关键词匹配 | `libs.recon_kit.parse_datetime`、`libs.recon_kit.parse_heat_score` | 规范化时间和热度，查关键词命中 | [时间热度与关键词](docs/recon.md#时间热度与关键词) |
| 热榜解析、榜单条目、平台标识 | `libs.recon_kit.parse_hotboard_payload`、`libs.recon_kit.hotboard_item_key` | 解析热榜并生成词条或平台标识 | [热榜解析与标识](docs/recon.md#热榜解析与标识) |
| 热点爬坡、跨平台共振、综合热度 | `libs.recon_kit.compute_rank_velocity`、`libs.recon_kit.compute_cross_platform_resonance` | 比较排名变化与跨平台热度 | [趋势与热度](docs/recon.md#趋势与热度) |
| 新闻权威核验、多源佐证、官方出处 | `libs.recon_kit.evaluate_authority` | 按独立出处和门槛核验证据 | [权威佐证](docs/recon.md#权威佐证) |
| 要闻、行业简报、选题方向、引用核查 | `libs.news_brief.build_news_brief` | 校验编辑内容及来源引用，生成可读简报 | [资讯简报](docs/news_brief.md) |

### 内容策划

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 解析排期日期、排期幂等键 | `libs.draft_kit.parse_iso_date`、`libs.draft_kit.schedule_key` | 解析排期日期并生成稳定记录键 | [排期记录](docs/draft.md#排期记录) |
| 断更天数、滞留选题、排期空档 | `libs.draft_kit.compute_platform_cadence`、`libs.draft_kit.detect_stalled_items`、`libs.draft_kit.recommend_open_slots` | 分析发布节奏、滞留项和可用日期 | [节奏与空档](docs/draft.md#节奏与空档) |
| 选题打分、七维评分 | `libs.draft_kit.score_topic_seven_dims` | 按给定维度与权重计算选题分数 | [选题评分](docs/draft.md#选题评分) |

### 内容复盘

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 处理缺失值、均值、中位数、覆盖率、变化率 | `libs.review_kit.safe_div`、`libs.review_kit.clean_numbers` | 按缺失值口径计算统计量 | [基础统计](docs/review.md#基础统计) |
| 互动打分、爆款分组、Top N% | `libs.review_kit.engagement_score`、`libs.review_kit.split_top_group` | 计算互动分并划分高表现与普通组 | [评分与分组](docs/review.md#评分与分组) |
| 互动率、曝光或触达基数 | `libs.review_kit.engagement_rate` | 使用指定分母计算互动比例或百分数 | [评分与分组](docs/review.md#评分与分组) |
| 维度 Lift、复盘归因、画像增量 | `libs.review_kit.dimension_lift_table`、`libs.review_kit.extract_profile_deltas` | 对比各维度表现并提取画像信号 | [维度对比与画像](docs/review.md#维度对比与画像) |

### 代码审计

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 导入 SARIF、创建发现卡、规范化严重度 | `libs.audit_kit.parse_sarif`、`libs.audit_kit.build_finding_card` | 将已有扫描报告转换为标准发现记录 | [报告解析与归一](docs/audit.md#报告解析与归一) |
| 跨扫描器去重、基线过滤、报告降噪 | `libs.audit_kit.dedupe_findings`、`libs.audit_kit.filter_findings` | 合并重复发现，按基线或阈值过滤 | [去重与过滤](docs/audit.md#去重与过滤) |
| PR 增量审计、Git Diff 行号、查看源码位置 | `libs.audit_kit.parse_git_diff_hunks`、`libs.audit_kit.scope_findings_to_diff` | 筛选本次变更的发现并定位源码 | [变更范围与上下文](docs/audit.md#变更范围与上下文) |
| CI 安全门禁、运行既定扫描器 | `libs.audit_kit.evaluate_security_gate`、`libs.audit_kit.run_scanner` | 判断发现是否达到 CI 阈值，或运行项目配置的扫描器 | [门禁与扫描器](docs/audit.md#门禁与扫描器) |

### Agent 运行安全

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 路径范围、外发域名、沙箱配置 | `libs.guard_kit.validate_path_scope`、`libs.guard_kit.validate_egress_url` | 描述和检查文件、网络与隔离边界 | [路径外发与沙箱](docs/guard.md#路径外发与沙箱) |
| 标记数据来源、信任度、污点传播 | `libs.guard_kit.tag_value`、`libs.guard_kit.propagate_taint` | 跟踪数据来源、信任度和敏感度 | [数据血缘与信息流](docs/guard.md#数据血缘与信息流) |
| 工具调用门禁、凭证授权 | `libs.guard_kit.evaluate_tool_call`、`libs.guard_kit.authorize_credential_use` | 检查工具或凭证调用是否符合项目策略 | [工具与凭证决策](docs/guard.md#工具与凭证决策) |
| 检测密钥、敏感数据脱敏、结构化脱敏、审计日志 | `libs.guard_kit.scan_secrets`、`libs.guard_kit.redact_secrets`、`libs.guard_kit.redact_structure` | 脱敏文本或嵌套结构中的敏感内容并生成审计事件 | [脱敏与审计](docs/guard.md#脱敏与审计) |

### 音视频制作

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 帧秒换算、时间基、时间码、裁剪区间 | `libs.media_kit.seconds_to_ts`、`libs.media_kit.frames_to_ts` | 在秒、帧和整数时间戳之间换算 | [时间基与时间码](docs/media.md#时间基与时间码) |
| 导出画幅、编码参数、裁剪、响度归一化 | `libs.media_kit.get_media_profile`、`libs.media_kit.build_export_ffmpeg_args` | 选择规格并裁剪、导出或归一化音轨 | [导出与裁剪](docs/media.md#导出与裁剪) |
| 探测媒体、分辨率、音轨、文件指纹 | `libs.media_kit.probe_media`、`libs.media_kit.probe_audio` | 查看媒体信息或检查文件内容变化 | [媒体探测](docs/media.md#媒体探测) |
| 抽帧、镜头切点、静音检测、黑场 | `libs.media_kit.plan_sample_timestamps`、`libs.media_kit.extract_frame` | 定位镜头、静音和黑场，并可提取画面 | [抽帧与区间检测](docs/media.md#抽帧与区间检测) |
| 测响度、LUFS、成片规格校验 | `libs.media_kit.measure_loudness`、`libs.media_kit.verify_video_output` | 实测成片的响度和交付规格 | [成片测量](docs/media.md#成片测量) |
| 音乐卡点、拍点检测、最佳起播偏移 | `libs.media_kit.synthesize_pulse_wav`、`libs.media_kit.detect_beats` | 计算拍点、起播偏移和卡点 | [卡点与起播](docs/media.md#卡点与起播) |
| 字幕重叠、SRT、时间轴字幕 | `libs.media_kit.format_srt_timestamp`、`libs.media_kit.parse_srt_timestamp` | 合并重叠字幕并生成 SRT | [字幕整理](docs/media.md#字幕整理) |
| 时间线预检、分镜重复、幻灯片风险 | `libs.media_kit.validate_timeline_cuts`、`libs.media_kit.score_slideshow_risk` | 渲染前检查片段区间与镜头变化 | [时间线预检](docs/media.md#时间线预检) |

## 引入与运行

使用 Python 3.10 或更新版本。独立项目可以在自己的虚拟环境中安装库。先检出项目选定的库版本或 Git 提交，再把路径替换为该检出的实际位置。

```bash
python3 -m pip install -e /path/to/libs-checkout
```

安装后可从独立项目目录验证导入和调用。可编辑安装会使用检出中的源码。

```bash
python3 -c 'from libs.draft_kit import schedule_key; print(schedule_key("zhihu", "2026-12-11", "示例"))'
```

项目也可以直接使用源码。在项目根目录将本仓库检出为 `libs/`，然后从项目根目录运行同一条导入命令。若目录已存在，可以沿用项目记录的提交。

```bash
git clone https://github.com/7skulll/libs.git libs
git -C libs checkout --detach '<commit-sha>'
```

将 `<commit-sha>` 替换为项目选定的提交。通过源码直接使用 `validate_json_schema()` 时，在项目的 Python 环境中安装 `jsonschema>=4.20,<5`。可编辑安装会自动安装此依赖。接口的文件读写、网络请求和子进程等行为见对应说明。

如果宿主项目的测试放在 `tests/`，可以直接运行 `pytest tests`，也可以在宿主项目的 `pyproject.toml` 中配置默认收集范围，以免从根目录运行 `pytest` 时一并收集 `libs/tests/`。

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
```

## 公开能力索引

各领域文档提供完整接口、使用边界和可运行的组合示例。

- `libs.core` [公共底座领域说明](docs/core.md)
- `libs.recon_kit` [资讯侦察领域说明](docs/recon.md)
- `libs.news_brief` [资讯简报领域说明](docs/news_brief.md)
- `libs.draft_kit` [内容策划领域说明](docs/draft.md)
- `libs.review_kit` [内容复盘领域说明](docs/review.md)
- `libs.audit_kit` [代码审计领域说明](docs/audit.md)
- `libs.guard_kit` [Agent 运行安全领域说明](docs/guard.md)
- `libs.media_kit` [音视频制作领域说明](docs/media.md)
