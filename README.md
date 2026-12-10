# Scaffold Libs（器材速查目录 · v2.3）

> 遵循 Scaffold 标准 v2.3 **星型单向依赖**：业务库只能依赖 `libs/core/`，领域库之间严禁互相 `import`。

---

## `libs.core`（公共底座）
- `errors`: `InputInvalidError`, `SourceUnavailableError`, `ContractViolationError`, `BudgetExceededError`
- `io.read_json(path) -> Any` — 读取 UTF-8 JSON，失败抛 `InputInvalidError`
- `io.write_json(path, data) -> Path` — 原子落盘（同目录 `.tmp` + `os.replace`）
- `io.validate_json_schema(data, schema, error_cls=InputInvalidError) -> None` — Draft 2020-12 校验
- `io.make_envelope(status, artifacts, evidence, error=None) -> dict` — 唯一标准返回包
- `io.run_scaffold_checks(checks_dir, skip_idempotent=True) -> list[dict]` — 自动执行 `checks/c*.py`（默认跳过 `c004` 防递归）
- `text.clean_text(raw, max_len=None) -> str` — 剥离 CDATA/HTML/占位符/模板废话
- `text.parse_as_of(as_of) -> datetime` / `text.format_utc(dt) -> str` — UTC 锚点时钟
- `text.normalize_url(url) -> str` / `text.fingerprint(title, url="", prefix="lead") -> str`

```python
from libs.core import read_json, write_json, clean_text, parse_as_of, format_utc
```

---

## `libs.recon_kit`（侦察画笔）
- `fetch_url_bytes(url, timeout=12.0, retries=2, max_bytes=5_000_000, headers=None) -> bytes` — 退避重试抓包，失败抛 `SourceUnavailableError`
- `parse_datetime(raw, anchor=None) -> datetime | None` — RFC 2822 / ISO-8601 / 中文相对时间转 UTC
- `parse_heat_score(raw) -> int | None` — 解析「128万 / 3.2亿 / 42 comments」
- `match_keywords(text, keywords) -> list[str]` — 中英文关键词命中列表
- `build_lead_card(*, title, url, source_name, source_key, source_ref, fetched_at, ...) -> dict | None` — 构造标准线索卡
- `dedupe_leads(leads) -> tuple[list[dict], int]` — URL + 标题确定性去重

```python
from libs.recon_kit import fetch_url_bytes, build_lead_card, dedupe_leads
raw = fetch_url_bytes("https://sspai.com/feed", timeout=10.0)
```

---

## `libs.draft_kit`（策划画笔）
- `parse_iso_date(raw) -> date | None` — 解析 `YYYY-MM-DD`
- `schedule_key(platform, date_str, title) -> str` — 确定性排期幂等键 `sched_<12hex>`
- `compute_platform_cadence(items, platforms, anchor_date, window_days=14) -> list[dict]` — 断更天数、未来排期与积压统计
- `detect_stalled_items(items, anchor_date, stale_days=7) -> list[dict]` — 滞留/过期选题检测
- `recommend_open_slots(items, platforms, anchor_date, window_days=14, max_slots_per_platform=3) -> list[dict]` — 无冲突空档推荐
- `score_topic_seven_dims(scores, weights=None) -> dict` — 七维选题加权评分与 S/A/B/C 分档

```python
from libs.draft_kit import schedule_key, compute_platform_cadence, recommend_open_slots
```

---

## `libs.review_kit`（复盘画笔）
- `safe_div / mean / median / coverage / pct_change` — 缺失值安全统计原语（除 0 返回 `None`）
- `engagement_score(record, weights=None) -> float | None` — 加权互动综合分
- `split_top_group(scored_records, top_ratio=0.2) -> tuple[list, list, float]` — Top N% 爆款分组
- `dimension_lift_table(scored_records, dimensions, top_ids, min_group_size=2) -> list[dict]` — 多维 Lift 归因表
- `extract_profile_deltas(lift_rows, source_ref, fetched_at, reinforce_lift=1.25, avoid_lift=0.75) -> list[dict]` — 画像增量候选

```python
from libs.review_kit import engagement_score, split_top_group, dimension_lift_table, extract_profile_deltas
```
