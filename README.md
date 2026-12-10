# Scaffold Libs（能力库索引 · v2.4）

> 遵循 Scaffold 标准 v2.4 **按层组织依赖**：领域库仅依赖 `libs.core`，领域库之间保持独立，由项目按需组合调用。
> 依赖准备：Python 3.10+，`pip install -e .`（仅需 `jsonschema`）。除 `write_json`（同目录 `.tmp` + `os.replace` 原子落盘）外，其余函数均为纯函数无落盘副作用。

---

## `libs.core`（公共底座）
- `errors`: `InputInvalidError`, `SourceUnavailableError`, `ContractViolationError`, `BudgetExceededError`
- `io.read_json(path) -> Any` — 读取 UTF-8 JSON，失败抛 `InputInvalidError`
- `io.write_json(path, data) -> Path` — 原子落盘（`.tmp` + `fsync` + `os.replace`）
- `io.validate_json_schema(data, schema, error_cls=InputInvalidError) -> None` — Draft 2020-12 校验
- `io.make_envelope(status, artifacts, evidence, error=None) -> dict` — 构造标准结果包
- `io.run_scaffold_checks(checks_dir, skip_idempotent=True) -> list[dict]` — 执行可选 `checks/c*.py`
- `text.clean_text(raw, max_len=None) -> str` — 剥离 CDATA/HTML/占位符/模板废话
- `text.parse_as_of(as_of) -> datetime` / `text.format_utc(dt) -> str` — UTC 锚点时钟
- `text.normalize_url(url) -> str` / `text.fingerprint(title, url="", prefix="lead") -> str`

---

## `libs.recon_kit`（侦察能力）
- `fetch_url_bytes(url, timeout=12.0, retries=2, max_bytes=5_000_000, headers=None) -> bytes` — 退避重试抓包，失败抛 `SourceUnavailableError`
- `parse_datetime(raw, anchor=None) -> datetime | None` — RFC 2822 / ISO-8601 / 中文相对时间转 UTC
- `parse_heat_score(raw) -> int | None` — 解析「128万 / 3.2亿 / 42 comments」
- `match_keywords(text, keywords) -> list[str]` — 中英文关键词命中列表
- `build_lead_card(*, title, url, source_name, source_key, source_ref, fetched_at, ...) -> dict | None` — 构造标准线索卡
- `dedupe_leads(leads) -> tuple[list[dict], int]` — URL + 标题确定性去重

---

## `libs.draft_kit`（策划能力）
- `parse_iso_date(raw) -> date | None` — 解析 `YYYY-MM-DD`
- `schedule_key(platform, date_str, title) -> str` — 确定性排期幂等键 `sched_<12hex>`
- `compute_platform_cadence(items, platforms, anchor_date, window_days=14) -> list[dict]` — 断更天数、未来排期与积压统计
- `detect_stalled_items(items, anchor_date, stale_days=7) -> list[dict]` — 滞留/过期选题检测
- `recommend_open_slots(items, platforms, anchor_date, window_days=14, max_slots_per_platform=3) -> list[dict]` — 无冲突空档推荐
- `score_topic_seven_dims(scores, weights=None) -> dict` — 七维选题加权评分与 S/A/B/C 分档

---

## `libs.review_kit`（复盘能力）
- `safe_div / mean / median / coverage / pct_change` — 缺失值安全统计原语（除 0 返回 `None`）
- `engagement_score(record, weights=None) -> float | None` — 加权互动综合分
- `split_top_group(scored_records, top_ratio=0.2) -> tuple[list, list, float]` — Top N% 爆款分组
- `dimension_lift_table(scored_records, dimensions, top_ids, min_group_size=2) -> list[dict]` — 多维 Lift 归因表
- `extract_profile_deltas(lift_rows, source_ref, fetched_at, reinforce_lift=1.25, avoid_lift=0.75) -> list[dict]` — 画像增量候选

---

## 组合示例（数据传递与落盘）

### 1. 侦察：构建线索卡 → 指纹去重 → 原子落盘
```python
from libs.core import format_utc, parse_as_of, write_json
from libs.recon_kit import build_lead_card, dedupe_leads, match_keywords, parse_datetime

as_of = parse_as_of("2026-12-10T03:00:00Z")
raw_items = [
    {"title": "AI Agent 工具链更新", "url": "https://example.com/a?utm_source=rss", "time": "2小时前"},
    {"title": "AI Agent 工具链更新", "url": "https://example.com/a?utm_source=share", "time": "2小时前"},
]
leads = []
for r in raw_items:
    pub = parse_datetime(r["time"], anchor=as_of)
    card = build_lead_card(
        title=r["title"], url=r["url"], source_name="示例源", source_key="demo",
        source_ref="https://example.com/feed", fetched_at=format_utc(as_of),
        published_at=format_utc(pub) if pub else None,
        keywords_matched=match_keywords(r["title"], ["AI", "Agent"]),
    )
    if card:
        leads.append(card)
unique, deduped = dedupe_leads(leads)
write_json("out/items.json", {"items": unique, "deduped": deduped})
```

### 2. 策划：排期节奏统计 + 无冲突空档推荐 + 选题七维评分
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

### 3. 复盘：互动评分 → Top 分组 → 多维 Lift → 画像增量落盘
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
