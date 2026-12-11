# Scaffold Libs（能力库索引）

领域能力的收录、接口设计与维护约定见 [编写标准（讨论稿）](LIBS_STANDARD.md)。

遵循 [Scaffold 标准 v2.5](https://github.com/7skulll/Scaffolds/blob/main/scaffold_v2_5.md)。领域库之间保持独立，共用能力放在 `libs.core`，由项目按需调用。发行包 `scaffold-libs` 的版本由本仓库独立管理。

## 引入与运行

使用 Python 3.10 或更新版本。独立项目可以在自己的虚拟环境中安装库。先检出项目选定的库版本或 Git 提交，再把路径替换为该检出的实际位置。

```bash
python3 -m pip install -e /path/to/libs-checkout
```

安装后可从独立项目目录验证导入和调用。可编辑安装会使用检出中的源码。

```bash
python3 -c 'from libs.draft_kit import schedule_key; print(schedule_key("zhihu", "2026-12-11", "示例"))'
```

现有 Scaffold 工作区也可以直接从源码引入。在工作区根目录将本仓库检出为 `libs/`，然后从工作区根目录运行同一条导入命令。若目录已存在，可以沿用项目记录的提交。

```bash
git clone https://github.com/7skulll/libs.git libs
git -C libs checkout --detach '<commit-sha>'
```

将 `<commit-sha>` 替换为项目选定的提交。通过源码直接使用 `validate_json_schema()` 时，在项目的 Python 环境中安装 `jsonschema>=4.20,<5`。可编辑安装会自动安装此依赖。接口的文件读写、网络请求和子进程等行为见对应说明。

## 公开能力索引

下列模块与函数是库提供的公开调用入口。参数、返回值和副作用以对应接口文档为准。

---

## `libs.core`（公共底座）
- `errors`: `InputInvalidError`, `SourceUnavailableError`, `ContractViolationError`, `BudgetExceededError`
- `io.read_json(path) -> Any` — 读取 UTF-8 JSON，失败抛 `InputInvalidError`
- `io.write_json(path, data) -> Path` — 原子落盘（`.tmp` + `fsync` + `os.replace`）
- `io.write_text(path, text) -> Path` — 同样机制原子写入 UTF-8 文本
- `io.validate_json_schema(data, schema, error_cls=InputInvalidError) -> None` — Draft 2020-12 校验
- `io.make_envelope(status, artifacts, evidence, error=None) -> dict` — 构造标准结果包
- `io.run_scaffold_checks(checks_dir, skip_idempotent=True) -> list[dict]` — 执行可选 `checks/c*.py`
- `text.clean_text(raw, max_len=None) -> str` — 剥离 CDATA/HTML/占位符/模板废话
- `text.parse_as_of(as_of) -> datetime` / `text.format_utc(dt) -> str` — UTC 锚点时钟
- `text.normalize_url(url) -> str` / `text.fingerprint(title, url="", prefix="lead") -> str`

---

## `libs.recon_kit`（侦察能力）
- `fetch_url_bytes(url, timeout=12.0, retries=2, max_bytes=5_000_000, headers=None) -> bytes` — 退避重试抓包，失败抛 `SourceUnavailableError`
- `parse_feed(raw, source_url, *, limit=500, include_metadata=False)` — 解析 RSS 2.0、RSS 1.0/RDF 和 Atom 的 XML 字节。用绝对 HTTP(S) 源地址解析相对链接，按原顺序返回含 `id`、`title`、`url` 和 UTC `published_at` 的记录。缺少有效链接时返回空字符串，缺少源 ID 或带时区的发布日期时相应字段为 `None`。打开 `include_metadata` 后另返回纯文本 `summary` 和 `heat_text`，缺失值为空字符串。无效 XML 抛 `InputInvalidError`，超过 2 MiB 或结构上限抛 `BudgetExceededError`。不访问网络、不读取时钟。
- `parse_datetime(raw, anchor=None) -> datetime | None` — RFC 2822 / ISO-8601 / 中文相对时间转 UTC
- `parse_heat_score(raw) -> int | None` — 解析「128万 / 3.2亿 / 42 comments」
- `match_keywords(text, keywords) -> list[str]` — 中英文关键词命中列表
- `build_lead_card(*, title, url, source_name, source_key, source_ref, fetched_at, ...) -> dict | None` — 构造标准线索卡
- `dedupe_leads(leads) -> tuple[list[dict], int]` — URL + 标题确定性去重

---

## `libs.news_brief`（资讯简报）

`build_news_brief(leads, editorial_config, *, generate)` 接收标准线索卡。调用方传入标题、读者（`audience`）、关注方向（`focus`）及可选的截止时点、来源覆盖说明和篇幅上限（默认 6 条要闻、5 个选题）。生成回调接收线索、编辑要求和 JSON Schema，返回 `headlines` 与 `topics`。库校验引用，并用线索里的文章链接生成 Markdown。返回值同时包含两种结构化编辑条目、可引用来源、缺少链接的条目数和 `markdown`。

无可引用线索或配置错误抛 `InputInvalidError`。回调返回格式错误或虚构来源 ID 抛 `ContractViolationError`。回调的异常传回调用方。库不访问网络、读写文件或读取时钟。编辑审核负责判断文字是否得到来源支持。

## `libs.draft_kit`（策划能力）
- `parse_iso_date(raw) -> date | None` — 解析 `YYYY-MM-DD`
- `schedule_key(platform, date_str, title) -> str` — 确定性排期幂等键 `sched_<12hex>`
- `compute_platform_cadence(items, platforms, anchor_date, window_days=14) -> list[dict]` — 断更天数、未来排期与积压统计
- `detect_stalled_items(items, anchor_date, stale_days=7) -> list[dict]` — 滞留/过期选题检测
- `recommend_open_slots(items, platforms, anchor_date, window_days=14, max_slots_per_platform=3, *, include_anchor=False) -> list[dict]` — 返回窗口内无冲突空档。默认从次日起算，`include_anchor=True` 从当天起算。上限为 `None` 时返回全部空档。已有排期按日期部分占用空档。窗口或非空上限小于等于 0 时返回空列表。
- `score_topic_seven_dims(scores, weights=None) -> dict` — 七维选题加权评分与 S/A/B/C 分档

---

## `libs.review_kit`（复盘能力）
- `safe_div / mean / median / coverage / pct_change` — 缺失值安全统计原语（除 0 返回 `None`）
- `engagement_score(record, weights=None) -> float | None` — 加权互动综合分
- `engagement_rate(interactions, denominator, *, as_percent=False) -> float | None` — 调用方传入所选触达、曝光或播放量。默认返回未舍入的比例，也可返回百分数。缺失、非有限、负数或零分母返回 `None`。
- `split_top_group(scored_records, top_ratio=0.2, *, rounding="ceil", preserve_input_ties=False) -> tuple[list, list, float]` — Top N% 分组。默认向上取整并按 ID、标题处理同分项，`rounding="nearest"` 使用 Python `round`，`preserve_input_ties=True` 保持同分项输入顺序。
- `dimension_lift_table(scored_records, dimensions, top_ids, min_group_size=2) -> list[dict]` — 多维 Lift 归因表。同一条记录中的重复标签只计一次。
- `extract_profile_deltas(lift_rows, source_ref, fetched_at, reinforce_lift=1.25, avoid_lift=0.75) -> list[dict]` — 画像增量候选

---

## 组合示例（数据传递与落盘）

### 生成资讯简报

```python
from libs.core import write_text
from libs.news_brief import build_news_brief
from libs.recon_kit import build_lead_card

lead = build_lead_card(
    title="剪辑工具发布导出预设",
    url="https://example.com/news/export",
    source_name="产品动态",
    source_key="product",
    source_ref="https://example.com/news",
    fetched_at="2026-12-11T03:00:00Z",
)

def generate(request):
    # 回放示例。实际项目可在这个回调里调用模型并按 response_schema 解码。
    lead_ids = [request["leads"][0]["id"]]
    return {
        "headlines": [{
            "title": "剪辑工具更新",
            "summary": "产品动态发布了新增导出预设的消息。",
            "lead_ids": lead_ids,
        }],
        "topics": [{
            "title": "导出预设实测",
            "angle": "用同一段素材比较默认导出与新预设。",
            "why_now": "导出预设刚公布，适合安排一次上手测试。",
            "format": "图文教程",
            "next_step": "核对版本、适用平台和实际输出参数。",
            "lead_ids": lead_ids,
        }],
    }

brief = build_news_brief(
    [lead], {"title": "创作者工具简报", "audience": "视频创作者", "focus": "剪辑效率"},
    generate=generate,
)
write_text("out/brief.md", brief["markdown"])
```

### 订阅解析

```python
from libs.recon_kit import parse_feed

raw = b"<rss><channel><item><title>New post</title><link>post</link></item></channel></rss>"
items = parse_feed(raw, "https://example.com/news/feed.xml", limit=5)
assert items[0]["url"] == "https://example.com/news/post"
```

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
from libs.review_kit import dimension_lift_table, engagement_rate, engagement_score, extract_profile_deltas, split_top_group

as_of = format_utc(parse_as_of("2026-12-10T03:00:00Z"))
records = [
    {"id": "p1", "title": "反常识标题1", "likes": 1200, "comments": 90, "hook_type": "反常识"},
    {"id": "p2", "title": "反常识标题2", "likes": 900, "comments": 70, "hook_type": "反常识"},
    {"id": "p3", "title": "清单标题1", "likes": 120, "comments": 10, "hook_type": "清单体"},
    {"id": "p4", "title": "清单标题2", "likes": 100, "comments": 8, "hook_type": "清单体"},
]
for r in records:
    r["_score"] = engagement_score(r)
assert engagement_rate(25, 1000, as_percent=True) == 2.5
top, normal, threshold = split_top_group(records, top_ratio=0.3)
lifts = dimension_lift_table(records, ["hook_type"], {r["id"] for r in top}, min_group_size=2)
deltas = extract_profile_deltas(lifts, source_ref="local://review", fetched_at=as_of)
write_json("out/profile_deltas.json", {"threshold": threshold, "lifts": lifts, "profile_deltas": deltas})
```
