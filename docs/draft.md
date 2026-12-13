# 内容策划领域说明

公开入口位于 `libs.draft_kit`。用于内容排期、选题评分、离线农历节日换算和定时发布队列管理。调用方传入平台、日期锚点与路径。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 排期记录

`parse_iso_date()` 解析日期，无法解析时返回 `None`。`schedule_key()` 根据平台、日期和标题生成稳定键，适用于标识本次排期记录。

相关入口为 `parse_iso_date`、`schedule_key`。

## 节奏与空档

节奏统计读取 `platform`、`date` 和 `status`，未来排期窗口包含锚点当天。空档查询从锚点次日开始，将 `scheduled` 和 `published` 的日期视为被占用。滞留检测针对 `idea`、`draft`、`scheduled`，返回条目 ID 和逾期天数等字段。

相关入口为 `compute_platform_cadence`、`detect_stalled_items`、`recommend_open_slots`。

## 选题评分

传入各维度的分值，可覆盖默认权重。函数返回总分、分档和各维度明细。项目决定怎么使用评分。

相关入口为 `score_topic_seven_dims`。

## 农历与营销节点

`lunar_to_solar()` 与 `solar_to_lunar()` 使用 1900–2100 十六进制农历年表离线互转，纯标准库、无 I/O。`lunar_festival_date()` 计算 `LUNAR_FESTIVALS`（春节、元宵、龙抬头、端午、七夕、中元、中秋、重阳、腊八、小年、除夕）在指定公历年的日期。

相关入口为 `LUNAR_FESTIVALS`、`lunar_to_solar`、`solar_to_lunar`、`lunar_festival_date`。

## 定时发布队列

`PublishQueue(path)` 基于 `libs.core.write_json` 原子维护本地 JSON 发布队列，支持入队（`add`）、过滤查询（`list_items`）、按显式当前时刻筛选到期项（`due_items`，不读取系统时钟）以及状态流转（`mark`：`pending` / `done` / `failed` / `skipped`）。队列只管排期状态，实际发布由调用方执行。

相关入口为 `QUEUE_STATUSES`、`PublishQueue`。

## 公开接口

- `parse_iso_date(raw) -> date | None` — 解析 `YYYY-MM-DD`
- `schedule_key(platform, date_str, title) -> str` — 确定性排期幂等键 `sched_<12hex>`
- `compute_platform_cadence(items, platforms, anchor_date, window_days=14) -> list[dict]` — 断更天数、未来排期与积压统计
- `detect_stalled_items(items, anchor_date, stale_days=7) -> list[dict]` — 滞留/过期选题检测
- `recommend_open_slots(items, platforms, anchor_date, window_days=14, max_slots_per_platform=3, *, include_anchor=False) -> list[dict]` — 返回窗口内无冲突日期，`include_anchor=True` 从当天开始，上限为 `None` 时返回全部空档
- `score_topic_seven_dims(scores, weights=None) -> dict` — 七维选题加权评分与 S/A/B/C 分档
- `lunar_to_solar(year, month, day, *, is_leap=False) -> date` — 农历转公历（1900–2100）
- `solar_to_lunar(solar_date) -> tuple[int, int, int, bool]` — 公历转农历 `(年, 月, 日, 是否闰月)`
- `lunar_festival_date(name, solar_year) -> date` — 查询传统农历节日在指定公历年的日期
- `PublishQueue(path)` — 原子 JSON 定时发布队列（`add` / `list_items` / `due_items` / `mark`）

## 组合示例

### 策划：排期节奏统计 + 无冲突空档推荐 + 农历节点 + 定时队列

```python
from datetime import date
from libs.core import parse_as_of, write_json
from libs.draft_kit import (
    PublishQueue,
    compute_platform_cadence,
    lunar_festival_date,
    recommend_open_slots,
    schedule_key,
    score_topic_seven_dims,
)

anchor = parse_as_of("2026-12-10T03:00:00Z").date()
items = [{"id": schedule_key("zhihu", "2026-12-06", "旧稿"), "title": "旧稿", "platform": "zhihu", "date": "2026-12-06", "status": "published"}]
cadence = compute_platform_cadence(items, ["zhihu"], anchor, window_days=14)
slots = recommend_open_slots(items, ["zhihu"], anchor, window_days=14, max_slots_per_platform=2)
grade = score_topic_seven_dims({"audience_fit": 9, "timeliness": 8, "differentiation": 8, "conversion_potential": 7, "production_feasibility": 9, "platform_fit": 8, "evergreen_value": 7})
assert lunar_festival_date("春节", 2025) == date(2025, 1, 29)

queue = PublishQueue("out/publish_queue.json")
item = queue.add("2026-12-11 09:00", "zhihu", "outputs/topic/post.md", title="新稿")
assert len(queue.due_items("2026-12-11 09:30")) == 1
queue.mark(item["id"], "done")
write_json("out/plan_brief.json", {"cadence": cadence, "slots": slots, "grade": grade})
```

[查看 draft_kit 实现](../draft_kit.py)
