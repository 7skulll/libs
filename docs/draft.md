# 内容策划领域说明

公开入口位于 `libs.draft_kit`。用于内容排期和选题评分。调用方传入平台、日期锚点和项目规则。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 排期记录

`parse_iso_date()` 解析日期，无法解析时返回 `None`。`schedule_key()` 根据平台、日期和标题生成稳定键，适用于标识本次排期记录。

相关入口为 `parse_iso_date`、`schedule_key`。

## 节奏与空档

节奏统计读取 `platform`、`date` 和 `status`，未来排期窗口包含锚点当天。空档查询从锚点次日开始，将 `scheduled` 和 `published` 的日期视为被占用。滞留检测针对 `idea`、`draft`、`scheduled`，返回条目 ID 和逾期天数等字段。

相关入口为 `compute_platform_cadence`、`detect_stalled_items`、`recommend_open_slots`。

## 选题评分

传入各维度的分值，可覆盖默认权重。默认评分使用百分制，`total_score` 为加权总分，`tier` 为分档。返回示例为 `{"total_score": 81.0, "tier": "A"}`。

相关入口为 `score_topic_seven_dims`。

## 公开接口

- `parse_iso_date(raw) -> date | None` — 解析 `YYYY-MM-DD`
- `schedule_key(platform, date_str, title) -> str` — 确定性排期幂等键 `sched_<12hex>`
- `compute_platform_cadence(items, platforms, anchor_date, window_days=14) -> list[dict]` — 断更天数、未来排期与积压统计
- `detect_stalled_items(items, anchor_date, stale_days=7) -> list[dict]` — 滞留/过期选题检测
- `recommend_open_slots(items, platforms, anchor_date, window_days=14, max_slots_per_platform=3, *, include_anchor=False) -> list[dict]` — 返回窗口内无冲突日期，`include_anchor=True` 从当天开始，上限为 `None` 时返回全部空档
- `score_topic_seven_dims(scores, weights=None)` 返回 `{"total_score": float, "tier": "S" | "A" | "B" | "C"}`，分别为七维加权总分和分档。

## 组合示例

### 策划：排期节奏统计 + 无冲突空档推荐 + 选题七维评分

```python
from libs.core import parse_as_of, write_json
from libs.draft_kit import compute_platform_cadence, recommend_open_slots, schedule_key, score_topic_seven_dims

anchor = parse_as_of("2026-12-10T03:00:00Z").date()
items = [{"id": schedule_key("zhihu", "2026-12-06", "旧稿"), "title": "旧稿", "platform": "zhihu", "date": "2026-12-06", "status": "published"}]
cadence = compute_platform_cadence(items, ["zhihu"], anchor, window_days=14)
slots = recommend_open_slots(items, ["zhihu"], anchor, window_days=14, max_slots_per_platform=2)
grade = score_topic_seven_dims({"audience_fit": 9, "timeliness": 8, "differentiation": 8, "conversion_potential": 7, "production_feasibility": 9, "platform_fit": 8, "evergreen_value": 7})
write_json("out/plan_brief.json", {"cadence": cadence, "slots": slots, "grade": grade})
```

[查看 draft_kit 实现](../draft_kit.py)
