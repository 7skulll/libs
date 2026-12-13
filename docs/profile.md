# 账号画像领域说明

公开入口位于 `libs.profile_kit`。用于六维创作者/账号画像的安全目录管理、按工作流层级裁剪加载、双画像对比、经验记忆幂等回写，以及发布前人设一致性加权评分与封顶判定。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 六维结构与安全路径

默认采用六维 Markdown 目录布局（`DEFAULT_PROFILE_FILES`）：`identity.md`、`style.md`、`audience.md`、`platforms.md`、`preferences.md`、`memory.md`，可附加其他 `.md` 文件。所有路径操作都由调用方显式传入 `profiles_dir`，并强制校验单级目录名和文件名，防止 `..`、`.`、`_` 开头内部目录、路径分隔符、冒号、控制字符及符号链接越界。

相关入口为 `valid_profile_name`、`valid_profile_filename`、`resolve_profile_dir`、`resolve_profile_file`、`profile_exists`。

## 生命周期与按层加载

`init_profile()` 支持从自定义模板目录（自动跳过 `README.md`）或内置六维骨架原子初始化画像，默认拒绝覆盖已有目录。`list_profiles()` 通过 `extract_substantive_text()` 剥离 HTML 注释、标题和分隔线后统计真实完整度，避免未填写的模板被误判为已填。

`read_profile_files()` 与 `render_profile_text()` 支持按默认工作流层级（`discover`、`plan`、`produce`、`publish`、`review`、`persona_check`）裁剪加载，默认每个层级都会带上 `preferences.md` 红线文件；调用方也可传入自定义 `layer_files` 或显式 `files`。`write_profile_file()` 通过 `libs.core.write_text` 原子落盘，`diff_profiles()` 按实质正文逐维度比较两个画像。

相关入口为 `init_profile`、`list_profiles`、`extract_substantive_text`、`read_profile_files`、`render_profile_text`、`write_profile_file`、`diff_profiles`。

## 记忆沉淀与复盘回写

`append_profile_memory()` 按固定 Markdown 结构追加经验条目，并基于规范化后的发现与行动建议生成确定性 `memory_key`（`mem_<12hex>`），默认去重，兼容已有的手写 `- 发现：` 条目。

`apply_profile_deltas()` 直接承接 `libs.review_kit.extract_profile_deltas()` 的输出（`target_file: "memory.md" | "preferences.md"`），默认 `dry_run=True` 仅预览与判重，确认后再以 `dry_run=False` 原子写入。

相关入口为 `append_profile_memory`、`apply_profile_deltas`。

## 人设一致性评分与提醒

`evaluate_persona_consistency()` 是纯计算接口，按 `DEFAULT_PERSONA_WEIGHTS`（定位 30%、形式 15%、受众 15%、语气叙事 15%、人格用词 10%、平台适配 10%、偏好经验 5%，可自定义）计算加权分，并强制执行严重偏离封顶规则：

- `positioning < 40`：总分封顶 `59.0`（`major_drift`）；
- `format < 40`：总分封顶 `69.0`（至少 `minor_drift`）；
- `redline_triggered=True`：总分封顶 `39.0`。

默认 `blocking=False`，保持「人设评分只做提醒、不阻断发布」（`publish_allowed=True`）；需要硬门禁的业务可显式传入 `blocking=True`。

相关入口为 `DEFAULT_PERSONA_WEIGHTS`、`evaluate_persona_consistency`。

## 公开接口

- `DEFAULT_PROFILE_FILES / DEFAULT_LAYER_FILES / DEFAULT_PROFILE_TEMPLATES / DEFAULT_PERSONA_WEIGHTS` — 默认六维顺序、层级映射、骨架模板与七维人设权重
- `valid_profile_name(name) -> bool` — 校验单级画像名
- `valid_profile_filename(filename) -> bool` — 校验单级 `.md` 维度文件名
- `resolve_profile_dir(profiles_dir, name) -> Path` — 解析并校验画像目录安全路径
- `resolve_profile_file(profiles_dir, name, filename) -> Path` — 解析并校验维度文件安全路径
- `profile_exists(profiles_dir, name) -> bool` — 检查合法画像目录是否存在
- `extract_substantive_text(markdown_text) -> str` — 剥离注释、标题与分隔线，提取实质正文
- `list_profiles(profiles_dir, *, file_order=DEFAULT_PROFILE_FILES) -> list[dict]` — 列出有效画像、摘要与完整度
- `init_profile(profiles_dir, name, *, template_dir=None, overwrite=False) -> Path` — 原子初始化新画像目录
- `read_profile_files(profiles_dir, name, *, files=None, layer=None, file_order=DEFAULT_PROFILE_FILES, include_extra=True, layer_files=None) -> list[dict]` — 按顺序、列表或层级读取维度文件
- `render_profile_text(profiles_dir, name, *, files=None, layer=None, file_order=DEFAULT_PROFILE_FILES, include_extra=True, layer_files=None, separator="\n\n---\n\n", missing_ok=False) -> str` — 拼接非空画像文本
- `write_profile_file(profiles_dir, name, filename, content, *, create_profile=False) -> Path` — 原子更新单个维度文件
- `diff_profiles(profiles_dir, name_a, name_b, *, file_order=DEFAULT_PROFILE_FILES, include_extra=True) -> list[dict]` — 逐维度比较两个画像的实质差异
- `append_profile_memory(profiles_dir, name, *, date_str, source, finding, action_hint, filename="memory.md", dedupe=True) -> dict` — 幂等追加结构化记忆条目
- `apply_profile_deltas(profiles_dir, name, deltas, *, date_str=None, dry_run=True, dedupe=True) -> list[dict]` — 预览或回写 `review_kit.extract_profile_deltas()` 增量
- `evaluate_persona_consistency(dimension_scores, *, weights=None, redline_triggered=False, consistent_threshold=80.0, minor_threshold=60.0, blocking=False, positioning_key="positioning", format_key="format") -> dict` — 七维加权评分、严重偏离封顶与档位判定

## 组合示例

### 初始化画像 → 按层渲染 → 承接复盘增量回写 → 人设一致性评估

```python
from pathlib import Path
from libs.core import format_utc, parse_as_of
from libs.profile_kit import (
    apply_profile_deltas,
    evaluate_persona_consistency,
    init_profile,
    render_profile_text,
    write_profile_file,
)
from libs.review_kit import dimension_lift_table, engagement_score, extract_profile_deltas, split_top_group

profiles_dir = Path("out/profiles")
init_profile(profiles_dir, "科技数码达人", overwrite=True)
write_profile_file(
    profiles_dir,
    "科技数码达人",
    "identity.md",
    "# 身份定位\n\n硬核拆机与理性选购指南博主。\n",
)
write_profile_file(
    profiles_dir,
    "科技数码达人",
    "preferences.md",
    "# 偏好与红线\n\n不做夸大参数的软广。\n",
)

# 1. 策划层只加载 identity + audience + preferences
plan_context = render_profile_text(profiles_dir, "科技数码达人", layer="plan")

# 2. 复盘增量直接回写到 memory.md / preferences.md
as_of = format_utc(parse_as_of("2026-12-12T08:00:00Z"))
records = [
    {"id": "p1", "likes": 1200, "comments": 90, "hook_type": "实测对比"},
    {"id": "p2", "likes": 950, "comments": 75, "hook_type": "实测对比"},
    {"id": "p3", "likes": 110, "comments": 8, "hook_type": "纯参数朗读"},
    {"id": "p4", "likes": 90, "comments": 6, "hook_type": "纯参数朗读"},
]
for r in records:
    r["_score"] = engagement_score(r)
top, _, _ = split_top_group(records, top_ratio=0.3)
lifts = dimension_lift_table(records, ["hook_type"], {r["id"] for r in top}, min_group_size=2)
deltas = extract_profile_deltas(lifts, source_ref="local://review", fetched_at=as_of)
applied = apply_profile_deltas(profiles_dir, "科技数码达人", deltas, dry_run=False)

# 3. 发布前人设一致性判定（赛道严重偏离触发 59 分封顶，但默认不阻断发布）
report = evaluate_persona_consistency(
    {
        "positioning": 35,
        "format": 85,
        "audience": 80,
        "tone_narrative": 90,
        "persona_voice": 88,
        "platform_fit": 85,
        "preferences_memory": 80,
    }
)
assert report["overall_score"] == 59.0
assert report["verdict"] == "major_drift"
assert report["publish_allowed"] is True
```

[查看 profile_kit 实现](../profile_kit.py)
