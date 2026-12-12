# 内容复盘领域说明

公开入口位于 `libs.review_kit`。用于缺失值统计、内容分组和复盘信号提取。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 基础统计

先确认业务上缺失与零的区别。`clean_numbers()` 过滤 `None`、布尔值和 NaN，均值与中位数在无有效样本时返回 `None`，比例变化在基数为零或缺失时也返回 `None`。

相关入口为 `safe_div`、`clean_numbers`、`mean`、`median`、`coverage`、`pct_change`。

## 评分与分组

计算互动分后，把有效分写入记录的 `_score` 再分组。指标全部缺失的记录会得到 `None`。分组返回 Top、普通组和阈值。

相关入口为 `engagement_rate`、`engagement_score`、`split_top_group`。

## 维度对比与画像

用打分记录和 Top 组 ID 对比各维度，指定最小组样本数。画像增量由 Lift 表和阈值导出，并带上来源信息。结果描述样本内的关联。

相关入口为 `dimension_lift_table`、`extract_profile_deltas`。

## 快照窗口与回撤检测

累计型平台指标（播放、点赞、曝光等）需先对齐成熟度窗口，再计算周期增量。`select_cohort_snapshot()` 在 `[target_hours, target_hours + tolerance_hours]` 窗口内选出最早达标的快照，严格拒绝过早样本，并支持按 `source_priority` 和完整性 `predicate` 筛选。`compute_cumulative_deltas()` 按分组与时间排序后逐对做差，遇到 `curr < prev` 的回撤时将该指标增量置为 `None` 并写入 `rollback_keys`。

相关入口为 `select_cohort_snapshot`、`compute_cumulative_deltas`。

## 公开接口

- `safe_div / mean / median / coverage / pct_change` — 缺失值安全统计原语（除 0 返回 `None`）
- `engagement_score(record, weights=None) -> float | None` — 加权互动综合分
- `engagement_rate(interactions, denominator, *, as_percent=False) -> float | None` — 使用调用方传入的基数计算互动率，输入缺失、非有限、负数或零分母时返回 `None`
- `split_top_group(scored_records, top_ratio=0.2, *, rounding="ceil", preserve_input_ties=False) -> tuple[list, list, float]` — Top N% 分组，`rounding="nearest"` 使用 Python `round`，`preserve_input_ties=True` 保留同分项输入顺序
- `dimension_lift_table(scored_records, dimensions, top_ids, min_group_size=2) -> list[dict]` — 多维 Lift 归因表，同一条记录中的重复标签只计一次
- `extract_profile_deltas(lift_rows, source_ref, fetched_at, reinforce_lift=1.25, avoid_lift=0.75) -> list[dict]` — 画像增量候选
- `compute_cumulative_deltas(snapshots, metric_keys, *, observed_at_key="observed_at", id_key="snapshot_id", metrics_key="metrics", group_keys=(), default_tz=None) -> list[dict]` — 累计快照区间差分与单调回撤检测
- `select_cohort_snapshot(published_at, snapshots, *, target_hours, tolerance_hours, observed_at_key="observed_at", id_key="snapshot_id", source_key="source", source_priority=None, predicate=None, default_tz=None) -> dict | None` — 观察窗口快照匹配（拒绝早于 `target_hours` 的样本）
- `clean_numbers(values) -> list[float]` — 过滤缺失值、布尔值和 NaN，返回浮点数列表。

## 组合示例

### 复盘：互动评分 → Top 分组 → 多维 Lift → 画像增量落盘

```python
from libs.core import format_utc, parse_as_of, write_json
from libs.review_kit import dimension_lift_table, engagement_score, extract_profile_deltas, split_top_group

as_of = format_utc(parse_as_of("2026-12-10T03:00:00Z"))
records = [
    {"id": "p1", "title": "反常识标题1", "likes": 1200, "comments": 90, "hook_type": "反常识"},
    {"id": "p2", "title": "反常识标题2", "likes": 900, "comments": 70, "hook_type": "反常识"},
    {"id": "p3", "title": "清单标题1", "likes": 120, "comments": 10, "hook_type": "清单体"},
    {"id": "p4", "title": "清单标题2", "likes": 100, "comments": 8, "hook_type": "清单体"},
]
for r in records:
    r["_score"] = engagement_score(r)
top, normal, threshold = split_top_group(records, top_ratio=0.3)
lifts = dimension_lift_table(records, ["hook_type"], {r["id"] for r in top}, min_group_size=2)
deltas = extract_profile_deltas(lifts, source_ref="local://review", fetched_at=as_of)
write_json("out/profile_deltas.json", {"threshold": threshold, "lifts": lifts, "profile_deltas": deltas})
```

[查看 review_kit 实现](../review_kit.py)
