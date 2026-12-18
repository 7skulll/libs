# Libs（能力库索引）

领域能力的收录、接口设计与维护约定见 [编写标准（讨论稿）](LIBS_STANDARD.md)。

为 Python 项目和编码 Agent 提供可直接调用的领域能力。领域库共用 `libs.core`，由项目按需调用。发行包名为 `7skulll-libs`，导入路径为 `libs.*`。

编码 Agent 的需求澄清、代码实现和独立审计流程见 [软件工程 Skills 库](skills/README.md)。

## 按任务查找

使用任务词找到公开入口，再打开领域说明核对适用条件和示例。

### 公共底座

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 读写 JSON、原子写文本、追加 JSONL | `libs.core.read_json`、`libs.core.write_json`、`libs.core.write_text` | 读取 JSON，原子写入 JSON 或文本，追加和读取 JSONL | [结构化读写](docs/core.md#结构化读写) |
| 校验 Schema、错误类型 | `libs.core.validate_json_schema`、`libs.core.InputInvalidError` | 校验数据结构并定位字段错误 | [结构校验与异常](docs/core.md#结构校验与异常) |
| 清理标题、解析 UTC 时间、本地时区、半开时间窗口、链接指纹 | `libs.core.clean_text`、`libs.core.parse_datetime_to_utc`、`libs.core.in_time_window` | 清洗文本、按显式时区转 UTC、判断 `[start, end)` 窗口、规范化链接和生成指纹 | [文本时间与链接](docs/core.md#文本时间与链接) |
| 复用中间产物、缓存键、容量淘汰 | `libs.core.cache_key`、`libs.core.ContentCache` | 按确定性键保存、查找和淘汰中间产物 | [内容缓存](docs/core.md#内容缓存) |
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
| 农历公历换算、传统营销节日 | `libs.draft_kit.lunar_to_solar`、`libs.draft_kit.solar_to_lunar`、`libs.draft_kit.lunar_festival_date` | 1900–2100 纯标准库离线农历换算与传统节日日期计算 | [农历与营销节点](docs/draft.md#农历与营销节点) |
| 定时发布队列、到期项筛选、排期状态流转 | `libs.draft_kit.PublishQueue` | 基于原子 JSON 的发布队列入队、显式时刻到期计算与状态标记 | [定时发布队列](docs/draft.md#定时发布队列) |

### 内容复盘

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 处理缺失值、均值、中位数、覆盖率、变化率 | `libs.review_kit.safe_div`、`libs.review_kit.clean_numbers` | 按缺失值口径计算统计量 | [基础统计](docs/review.md#基础统计) |
| 互动打分、爆款分组、Top N% | `libs.review_kit.engagement_score`、`libs.review_kit.split_top_group` | 计算互动分并划分高表现与普通组 | [评分与分组](docs/review.md#评分与分组) |
| 互动率、曝光或触达基数 | `libs.review_kit.engagement_rate` | 使用指定分母计算互动比例或百分数 | [评分与分组](docs/review.md#评分与分组) |
| 维度 Lift、复盘归因、画像增量 | `libs.review_kit.dimension_lift_table`、`libs.review_kit.extract_profile_deltas` | 对比各维度表现并提取画像信号 | [维度对比与画像](docs/review.md#维度对比与画像) |
| 观察窗口快照、D1/D7 成熟度对齐、累计回撤检测 | `libs.review_kit.select_cohort_snapshot`、`libs.review_kit.compute_cumulative_deltas` | 在目标容差窗口内择优匹配快照，计算累计增量并检测指标回撤 | [快照窗口与回撤检测](docs/review.md#快照窗口与回撤检测) |

### 账号画像

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 画像名校验、安全路径、防路径穿越 | `libs.profile_kit.valid_profile_name`、`libs.profile_kit.resolve_profile_file` | 校验单级画像目录名与 Markdown 维度文件名 | [六维结构与安全路径](docs/profile.md#六维结构与安全路径) |
| 初始化画像、完整度统计、按层加载、双画像对比 | `libs.profile_kit.init_profile`、`libs.profile_kit.list_profiles`、`libs.profile_kit.render_profile_text`、`libs.profile_kit.diff_profiles` | 管理六维画像目录、按工作流层级裁剪注入并对比差异 | [生命周期与按层加载](docs/profile.md#生命周期与按层加载) |
| 画像记忆追加、去重、复盘增量回写 | `libs.profile_kit.append_profile_memory`、`libs.profile_kit.apply_profile_deltas` | 幂等追加经验记忆，或将 `review_kit` 画像增量回写到对应维度 | [记忆沉淀与复盘回写](docs/profile.md#记忆沉淀与复盘回写) |
| 人设一致性评分、严重偏离封顶、非阻断提醒 | `libs.profile_kit.evaluate_persona_consistency` | 按七维权重与封顶规则计算人设一致性与发布提醒 | [人设一致性评分与提醒](docs/profile.md#人设一致性评分与提醒) |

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
| 检测密钥、敏感数据脱敏、审计日志 | `libs.guard_kit.scan_secrets`、`libs.guard_kit.redact_secrets` | 脱敏敏感内容并生成审计事件 | [脱敏与审计](docs/guard.md#脱敏与审计) |
| 虚拟工作区路径投影、出口防泄露、写操作不可逆分级、失败八类分类、Skill 包校验 | `libs.guard_kit.guard_outbound_payload`、`libs.guard_kit.grade_write_intent`、`libs.guard_kit.classify_tool_failure`、`libs.guard_kit.validate_skill_archive` | 阻断真实路径泄露、按不可逆性分级写入、禁止 `outcome_unknown` 盲目重试、纯内存校验 Skill 包 | [公开接口](docs/guard.md#公开接口) |
| 公开发布文案防泄露、`.env` 真值回扫、AI 自曝提醒 | `libs.guard_kit.scan_public_copy`、`libs.guard_kit.redact_public_copy`、`libs.guard_kit.load_sensitive_env_literals` | 分级拦截公开文案里的密钥/私网 IP/内网域名/绝对路径，并对 AI 自曝措辞做非阻断提醒 | [公开接口](docs/guard.md#公开接口) |

### 多 Agent 与长程编排

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 任务 DAG、拓扑调度、跨 Session 账本、租约认领、重试熔断 | `libs.orchestration_kit.validate_task_dag`、`libs.orchestration_kit.TaskLedger` | 编排多 Agent 依赖任务，管理认领租约、超时回收与失败熔断 | [任务 DAG 与租约账本](docs/orchestration.md#任务-dag-与租约账本) |
| 幂等事件日志、状态推导、步级缓存、崩溃续跑 | `libs.orchestration_kit.EventLog`、`libs.orchestration_kit.StepMemo` | 按 `request_id` 幂等记录事实事件，缓存昂贵步骤结果防重复计费 | [事件日志与步级幂等](docs/orchestration.md#事件日志与步级幂等) |
| 多 Agent 派单信封、结构化回执、决策门禁 | `libs.orchestration_kit.build_dispatch_envelope`、`libs.orchestration_kit.DecisionStore` | 隔离传递任务目标与客观回执，挂起并裁决人工/协调者决策门禁 | [交接信封与决策门禁](docs/orchestration.md#交接信封与决策门禁) |
| Git Worktree 隔离、并行分支、合并冲突预检 | `libs.orchestration_kit.create_task_worktree`、`libs.orchestration_kit.check_merge_cleanliness`、`libs.orchestration_kit.detect_branch_overlaps` | 为并行编码 Agent 分配独立 worktree，只读预检多分支重叠与合并冲突 | [Git Worktree 隔离](docs/orchestration.md#git-worktree-隔离) |
| 文件所有权隔离、越界检查、停滞与死循环检测 | `libs.orchestration_kit.validate_scope_isolation`、`libs.orchestration_kit.verify_worktree_scope`、`libs.orchestration_kit.detect_orchestration_stall` | 派单前防文件范围重叠、交付后验越界，检测死锁与重复失败循环 | [文件所有权与停滞检测](docs/orchestration.md#文件所有权与停滞检测) |
| 增量工作区 SHA-256 快照、非 Git 文件差异、单 Run 重复调用防循环 | `libs.orchestration_kit.snapshot_workspace_manifest`、`libs.orchestration_kit.diff_workspace_manifests`、`libs.orchestration_kit.RepeatCallGuard` | 复用未变文件摘要做有界目录 diff；单 Run 连续相同调用拒绝且写操作后自动重置 | [增量工作区清单与单 Run 防循环守卫](docs/orchestration.md#增量工作区清单与单-run-防循环守卫) |
| 单 Run 工具配额、单调截止时间、多文件产物检查点 | `libs.orchestration_kit.ToolBudget`、`libs.orchestration_kit.artifact_fingerprint`、`libs.orchestration_kit.ArtifactCheckpoints` | 同步预留工具调用额度与单调超时控制；独占锁校验输入/产物指纹实现可重放断点续跑 | [同步预留工具预算与文件产物检查点](docs/orchestration.md#同步预留工具预算与文件产物检查点) |
| 外部动作回执对账、幂等合约、结果不明重试判定 | `libs.orchestration_kit.reconcile_external_effect` | 按外部回执与幂等窗口区分已完成、可同键重试、冲突与未知，禁止无回执盲目重放 | [外部动作回执对账与重试判定](docs/orchestration.md#外部动作回执对账与重试判定) |

### 测试验证与 AI 评测

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| JUnit XML、pytest/Surefire 报告、测试回归差分、漏跑检测 | `libs.verify_kit.parse_junit_cases`、`libs.verify_kit.diff_test_runs` | 归一多框架测试报告，按精确用例键识别新增失败、恢复与未运行用例 | [测试报告解析与回归差分](docs/verify.md#junit-报告解析与回归差分) |
| 自动重试、尝试号、首次失败证据、失败后重试通过 | `libs.verify_kit.summarize_test_attempts` | 单次运行内按显式尝试号解释重复记录，区分首次通过、重试通过、最终失败与证据不足 | [测试尝试归并](docs/verify.md#测试尝试归并) |
| wheel / JAR 发布包成员校验、产物清单、跨版本文件差分 | `libs.verify_kit.check_artifact_manifest`、`libs.verify_kit.diff_artifact_manifests` | 根据交付规则检查遗漏、额外或禁止文件，并按路径和 SHA-256 比较版本 | [发布产物清单](docs/verify.md#发布产物清单) |
| A/B 评测配对、样本覆盖审计、配对 Bootstrap 置信区间 | `libs.eval_kit.align_eval_cases`、`libs.eval_kit.paired_delta_interval` | 严格按用例 ID 与评测协议对齐 A/B 结果，计算固定种子配对差分与置信区间 | [配对对齐与置信区间](docs/eval.md#配对对齐与置信区间) |
| 二元通过率 Wilson/Newcombe 区间、防篡改预登记、严格漂移回放 Cassette、RAG IR 指标 | `libs.eval_kit.compare_binary_arms`、`libs.eval_kit.freeze_protocol`、`libs.eval_kit.ReplayCassette`、`libs.eval_kit.compute_ir_metrics` | 计算两臂二元通过率区间、冻结校验预登记协议、严格检测回放漂移并统计 P/R/MRR/NDCG@K 与拒答率 | [公开接口](docs/eval.md#公开接口) |
| 提示缓存未命中、前缀复用、首个变化区域、块对齐 | `libs.eval_kit.diff_prompt_prefix` | 比较两次已渲染请求的有序块摘要，给出公共满块数、首个变化区域与身份不一致项 | [提示前缀漂移诊断](docs/eval.md#提示前缀漂移诊断) |

### RAG 检索与上下文装配

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 零依赖 Token 估算、头尾保留中间截断 | `libs.rag_kit.estimate_tokens`、`libs.rag_kit.truncate_middle` | 估算中英文 token 数并在换行边界对齐截断超长工具输出 | [Token 估算与中间截断](docs/rag.md#token-估算与中间截断) |
| 结构感知切片、表格/代码按行切分、重叠对齐 | `libs.rag_kit.split_text`、`libs.rag_kit.chunk_blocks` | 按标题/表格/代码结构与 token 预算递归切片并消除尾块碎片 | [结构感知文档切片](docs/rag.md#结构感知文档切片) |
| 多路 RRF 融合、精确去重、近重复软降权 | `libs.rag_kit.fuse_ranked_lists`、`libs.rag_kit.dedupe_candidates`、`libs.rag_kit.diversify_candidates` | 融合向量与关键词召回列表，保留出处并对近重复做 5-gram 软降权 | [多路召回融合与近重复软降权](docs/rag.md#多路召回融合与近重复软降权) |
| KMP 切片重叠拼接、严格引用协议校验与渲染 | `libs.rag_kit.join_fragments`、`libs.rag_kit.parse_grounded_answer`、`libs.rag_kit.render_grounded_answer` | 去除相邻切片重叠、校验 JSON 来源编号并由服务端渲染 `[1][2]` 引用 | [严格来源引用协议与渲染](docs/rag.md#严格来源引用协议与渲染) |
| 引文版本绑定、精确文本锚点、前后文消歧、坐标单位核验 | `libs.rag_kit.check_quote_anchors` | 核验直接引文在指定版本快照中的唯一文本位置与坐标，拒绝版本漂移与歧义匹配 | [版本绑定与精确文本锚点核验](docs/rag.md#版本绑定与精确文本锚点核验) |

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
| 完整字幕文件、WebVTT、ASS、双语字幕、按录音时长排字幕 | `libs.media_kit.parse_subtitles`、`libs.media_kit.combine_bilingual_cues`、`libs.media_kit.schedule_subtitle_cues` | 读取与转换字幕内容，并按素材时间组装字幕 | [字幕文件与配音时间线](docs/media.md#字幕文件与配音时间线) |
| 多轨混音、BGM 闪避、音轨拼接、保音高变速 | `libs.media_kit.mix_audio_tracks`、`libs.media_kit.concatenate_audio`、`libs.media_kit.change_audio_tempo` | 按明确时间线处理本地音轨 | [声音处理](docs/media.md#声音处理) |
| 色键、绿幕合成、背景替换 | `libs.media_kit.composite_chroma_key` | 将指定颜色变透明并合成到图像或视频背景 | [色键合成](docs/media.md#色键合成) |
| 视频拼接、无损流复制拼接、硬件编码拼接、静图转视频、音视频封装 | `libs.media_kit.concatenate_videos`、`libs.media_kit.render_image_clip`、`libs.media_kit.mux_video_audio` | 统一规格后拼接多段视频（`encoder` 支持硬件编码，`copy_compatible=True` 对同构片段零重编码流复制）、将静图转为视频片段、封装独立音轨 | [视频装配](docs/media.md#视频装配) |
| 分镜字幕对齐、竖横画幅模糊/焦点转换、说话人硬切 Pan、音频互相关偏移 | `libs.media_kit.align_storyboard_timing`、`libs.media_kit.build_reframe_filter`、`libs.media_kit.build_pan_crop_expr`、`libs.media_kit.find_audio_offset` | 按台词时间戳对齐镜头时长，构建模糊填充/焦点裁切与硬切滤镜，FFT 定位音频偏移 | [分镜对齐、画幅转换、说话人硬切与音频偏移](docs/media.md#分镜对齐画幅转换说话人硬切与音频偏移) |

### 动效与程序化视频

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
|---|---|---|---|
| 帧插值、缓动曲线、弹簧物理动画、数字滚动、颜色插值、3D 球面飞线 | `libs.motion_kit.eval_easing`、`libs.motion_kit.interpolate`、`libs.motion_kit.spring`、`libs.motion_kit.animate_number`、`libs.motion_kit.interpolate_color`、`libs.motion_kit.sample_sphere_arc` | 按帧号确定性采样缓动、弹簧、大数字滚动、颜色翻转与 3D 地球飞线坐标 | [确定性帧动画数学](docs/motion.md#确定性帧动画数学) |
| 声明式时间线编译、转场重叠扣除、音效卡点规划 | `libs.motion_kit.compile_timeline`、`libs.motion_kit.plan_sfx_cues` | 串行编译片段与转场偏移，按切点/转场规划防重叠音效打点 | [声明式时间线编译与音效打点](docs/motion.md#声明式时间线编译与音效打点) |
| 平台安全区、词级动态字幕、逐词高亮 ASS、硬烧录 | `libs.motion_kit.get_safe_zone`、`libs.motion_kit.paginate_word_captions`、`libs.motion_kit.generate_styled_ass`、`libs.motion_kit.burn_subtitles` | 校验抖音/B站等 UI 遮挡区，中英混排词级分页并生成逐词高亮 ASS 字幕 | [平台安全区与词级动效字幕](docs/motion.md#平台安全区与词级动效字幕) |
| 静图运镜、Ken Burns、xfade 转场拼接、透明层叠合、电影调色 LUT | `libs.motion_kit.render_motion_image_clip`、`libs.motion_kit.concatenate_with_transitions`、`libs.motion_kit.overlay_visual_layer`、`libs.motion_kit.apply_color_grade` | 为静图施加平滑推拉平移，执行音画转场拼接、Alpha 叠合与统一调色 | [电影级视觉合成](docs/motion.md#电影级视觉合成) |
| 2D 虚拟摄像机、双曲缩放运镜、包围盒框选、2.5D 视差轨道 | `libs.motion_kit.eval_camera`、`libs.motion_kit.frame_to_fit_box`、`libs.motion_kit.eval_parallax`、`libs.motion_kit.sample_camera_track` | 按帧计算 Van Wijk & Nuij 弧线运镜、包围盒自动构图、多图层视差与全片轨道预采样 | [2D 虚拟摄像机纯计算原语](docs/motion.md#2d-虚拟摄像机纯计算原语) |
| 交错入场、SVG 描边生长、裁切揭示、WCAG 对比度、响应式字号、主题 CSS 变量 | `libs.motion_kit.plan_stagger`、`libs.motion_kit.eval_stroke_reveal`、`libs.motion_kit.eval_mask_reveal`、`libs.motion_kit.check_contrast_ratio`、`libs.motion_kit.resolve_type_scale`、`libs.motion_kit.export_theme_css_vars` | 纯标准库计算 2D 动效曲线、对比度校验、横竖屏字号比例与 `:root` CSS Token 导出 | [2D 动效与视觉 Token 纯计算原语](docs/motion.md#2d-动效与视觉-token-纯计算原语) |
| HTML 动画转视频、SVG 逐帧渲染、静帧直出、DOM 溢出硬检、透明动效层 | `libs.motion_kit.render_html_frames`、`libs.motion_kit.render_html_still`、`libs.motion_kit.audit_html_frames` | 用无头浏览器确定性步进 `window.seekFrame` 渲染区间 MP4/WebM、单帧静图或执行 DOM/安全区硬检 | [确定性 HTML/SVG 逐帧渲染、静帧直出与 DOM 硬检](docs/motion.md#确定性-htmlsvg-逐帧渲染静帧直出与-dom-硬检) |
| 局部修订、逐帧回归、动画静止检测 | `libs.motion_kit.check_frame_revision` | 按对齐的帧指纹核对锁定镜头、指定修订与应有动效 | [逐帧修订与动画回归](docs/motion.md#逐帧修订与动画回归) |
| 视频审片网格图、Contact Sheet、VLM 抽帧质检 | `libs.motion_kit.render_contact_sheet` | 按时间点抽帧并拼成带时间码标注的网格图供 VLM Agent 全局审片 | [Agent 视觉审片网格图](docs/motion.md#agent-视觉审片网格图) |

### 图像、文档与文字制作

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
| --- | --- | --- | --- |
| 画幅、裁切框、焦点、补边 | `libs.image_kit.plan_image_fit` | 计算图像或视频的等比适配几何 | [画幅适配](docs/image.md#画幅适配) |
| 图片压缩、字节上限、JPEG、WebP | `libs.image_kit.encode_image_to_limit` | 为单图选择达标的编码质量 | [限额编码](docs/image.md#限额编码) |
| 卡片文字溢出、字体、字号 | `libs.image_kit.fit_text_in_box` | 用给定字体测量并寻找可容纳字幕或排版文字的字号 | [文字适配](docs/image.md#文字适配) |
| 卡片死空白质检、视觉密度、边距去水印裁切、拼图网格 | `libs.image_kit.audit_card_density`、`libs.image_kit.plan_margin_crop`、`libs.image_kit.plan_grid_layout` | 按横向边缘密度检出底部死空白与中段空洞；规划边距裁切框与 N 宫格拼图布局 | [卡片死空白质检](docs/image.md#卡片死空白质检) |
| PDF 截图、PDF 页面、坐标裁图 | `libs.document_kit.render_pdf_region` | 将指定页或矩形区域渲染成 PNG | [PDF 区域渲染](docs/document.md#pdf-区域渲染) |
| Markdown 大纲、标题树、列表层级 | `libs.document_kit.parse_markdown_outline` | 提取文档结构供导图、导航或后续渲染使用 | [Markdown 大纲](docs/document.md#markdown-大纲) |
| 多格式文档解析、PDF/Word/Excel 文本块、表头展平 | `libs.document_kit.parse_document` | 将 TXT/MD/PDF/DOCX/XLSX 解析为带标题层级与页码的结构化文本块 | [多格式结构化文档解析](docs/document.md#多格式结构化文档解析) |
| 字数、中英混排、文案长度 | `libs.content_kit.count_text`、`libs.content_kit.check_text_length` | 统计指定口径并校验长度区间 | [文字计数与检查](docs/content.md#中英混排计数) |
| AI 味检测、去 AI 味自检、公众号/富文本 HTML 合规检查 | `libs.content_kit.score_ai_style`、`libs.content_kit.lint_rich_html` | 对中文/Markdown 文案做启发式 AI 味评分，校验内联样式 HTML 与 `<span leaf>` 规范 | [AI 味启发式检测](docs/content.md#ai-味启发式检测) |

### 3D 网格与资产质检

| 任务词 | 公开入口 | 适用场景 | 领域说明 |
| --- | --- | --- | --- |
| STL、OBJ、GLB 解析与写出、Z-up 统一、顶点焊接 | `libs.mesh_kit.load_mesh`、`libs.mesh_kit.save_mesh` | 纯标准库读写 Binary/ASCII STL、多分组 OBJ 与 glTF 2.0 GLB | [多格式读写](docs/mesh.md#多格式读写) |
| 3D 水密检查、非流形检测、体积、包围盒、悬垂占比 | `libs.mesh_kit.inspect_mesh`、`libs.mesh_kit.inspect_part` | 计算拓扑不变量、绕序一致性、有符号体积、重心与悬垂面比例 | [拓扑与流形体检](docs/mesh.md#拓扑与流形体检) |
| 多部件装配接触、穿模检测、3D 打印 DFM 门禁 | `libs.mesh_kit.check_assembly_contacts`、`libs.mesh_kit.evaluate_mesh_gate` | 识别贴合/穿模/悬空，按成型尺寸、面数、落底与稳定性分层放行 | [装配接触与交付门禁](docs/mesh.md#装配接触与交付门禁) |
| 3D 模型落底居中、负体积翻面、版本几何差分 | `libs.mesh_kit.normalize_mesh`、`libs.mesh_kit.diff_meshes` | 缩放、XY 居中、`align_z0` 落底修复，并生成迭代前后紧凑 Diff | [几何归一与版本差分](docs/mesh.md#几何归一与版本差分) |
| 零 GPU 四视图预览、三视图 SVG 工程蓝图 | `libs.mesh_kit.render_mesh_preview`、`libs.mesh_kit.render_mesh_blueprint_svg` | 无头环境生成带标注的 SVG 工程蓝图与 Pillow 四视图着色 PNG | [零 GPU 蓝图与四视图预览](docs/mesh.md#零-gpu-蓝图与四视图预览) |

## 引入与运行

使用 Python 3.10 或更新版本。独立项目可以在自己的虚拟环境中安装库。先检出项目选定的库版本或 Git 提交，再把路径替换为该检出的实际位置。

```bash
python3 -m pip install -e /path/to/libs-checkout
```

图像编码和字体测量、PDF 渲染、Markdown 大纲、多格式文档文本解析（PDF/DOCX/XLSX）分别使用可选依赖组 `image`、`pdf`、`outline`、`documents`。按需在安装路径后追加依赖组，或在直接使用源码的环境中安装相应依赖。音视频写出需要 PATH 中的 FFmpeg，或由调用方传入二进制路径。

```bash
python3 -m pip install -e '/path/to/libs-checkout[image,pdf,outline]'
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

## 公开能力索引

各领域文档提供完整接口、使用边界和可运行的组合示例。

- `libs.core` [公共底座领域说明](docs/core.md)
- `libs.recon_kit` [资讯侦察领域说明](docs/recon.md)
- `libs.news_brief` [资讯简报领域说明](docs/news_brief.md)
- `libs.draft_kit` [内容策划领域说明](docs/draft.md)
- `libs.review_kit` [内容复盘领域说明](docs/review.md)
- `libs.profile_kit` [账号画像领域说明](docs/profile.md)
- `libs.audit_kit` [代码审计领域说明](docs/audit.md)
- `libs.guard_kit` [Agent 运行安全领域说明](docs/guard.md)
- `libs.orchestration_kit` [多 Agent 与长程编排领域说明](docs/orchestration.md)
- `libs.verify_kit` [测试验证与回归领域说明](docs/verify.md)
- `libs.eval_kit` [AI 评测与配对统计领域说明](docs/eval.md)
- `libs.rag_kit` [RAG 检索与上下文装配领域说明](docs/rag.md)
- `libs.mesh_kit` [3D 网格与资产质检领域说明](docs/mesh.md)
- `libs.media_kit` [音视频制作领域说明](docs/media.md)
- `libs.motion_kit` [动效与程序化视频领域说明](docs/motion.md)
- `libs.image_kit` [图像制作领域说明](docs/image.md)
- `libs.document_kit` [文档制作领域说明](docs/document.md)
- `libs.content_kit` [内容制作领域说明](docs/content.md)
