# Recon 领域说明

公开入口位于 `libs.recon_kit`。安装和导入方式见 [引入与运行](../README.md#引入与运行)，也可以返回 [按任务查找](../README.md#按任务查找) 查找其他能力。

| 当前任务 | 选哪个入口 | 得到什么 |
|---|---|---|
| 清理已经采到的列表，去掉同链接或同标题的记录 | `dedupe_leads()` | 保留下来的线索列表和移除条数 |
| 判断一批报道来自几个独立出处，归并原稿和转载 | `resolve_publications()` | 按发布机构去重后的出处列表，包含所归并的记录 ID |

两种操作都以调用方传入的记录为依据。相同标题可以用于清理重复线索。确认原稿或转载关系需要链接或明确的来源字段。若任务是按事件聚类，由调用方先确定哪些报道属于同一事件，再按需要处理这个事件的证据。

## 线索去重

已有标准线索卡时，直接调用 `dedupe_leads(leads)`。原始标题和链接可以先交给 `build_lead_card()`，由它清洗标题并规范化 URL。空标题或占位标题会返回 `None`。

`build_lead_card()` 通过 `heat_text` 接收原始热度文本，返回的 `heat` 含清洗后的 `text` 和解析后的 `score`。线索卡的来源名通过 `card["source"]["name"]` 读取，`source` 还包含 `key`、`ref` 和 `fetched_at`。

`dedupe_leads()` 按输入顺序处理。非空的规范化 URL 相同，或者非空标题在去掉空白并忽略大小写后相同，都会被视为重复。函数保留先出现的线索，返回去重后的列表和移除条数。如果项目有来源优先级，可以在调用前排序。操作只处理内存数据。

```python
from libs.recon_kit import build_lead_card, dedupe_leads

raw_items = [
    ("剪辑工具发布新版", "https://example.com/news/1?utm_source=rss"),
    ("新版剪辑工具上线", "https://example.com/news/1?utm_source=share"),
    ("剪辑工具 发布新版", "https://mirror.example.net/posts/release"),
    ("新版剪辑工具增加自动字幕", "https://other.example.net/posts/caption"),
]
leads = []
for title, url in raw_items:
    card = build_lead_card(
        title=title,
        url=url,
        source_name="示例源",
        source_key="demo",
        source_ref="https://example.com/feed",
        fetched_at="2026-12-11T03:00:00Z",
    )
    if card is not None:
        leads.append(card)

unique, removed = dedupe_leads(leads)
assert removed == 2
assert [card["title"] for card in unique] == [
    "剪辑工具发布新版",
    "新版剪辑工具增加自动字幕",
]
```

第二条与第一条的链接规范化后相同。第三条的标题去掉空白后与第一条相同。第四条有自己的标题和链接，因此保留。[实现](../recon_kit.py)

## 原稿归并

`resolve_publications(records)` 用于统计独立出处。给每条记录提供唯一的 `id` 或 `lead_id`，以及 `url` 或 `normalized_url`。有可靠的原稿链接时填写 `canonical_origin_url`。掌握明确的转载关系时，可以用 `reprint_of_id` 或 `reprint_of_lead_id` 指向本批记录中的原稿，并用 `is_reprint` 标记已知的转载。只有转载标记时，还需要原稿链接或可关联的记录 ID 才能并入具体原稿组。

函数先按原稿链接或明确的转载关系归并，再按发布机构去重，同机构的多条稿件因此只计一个出处。只有转载、没有原稿的带 ID 分组不计为独立出处。可用 `publisher` 显式标明发布机构，缺省时函数会尝试从平台或链接等字段推导。每个出处会返回 `publisher`、`authority_tier`、`record_ids` 和 `member_count` 等信息。操作只处理内存数据。

```python
from libs.recon_kit import resolve_publications

records = [
    {
        "id": "origin",
        "url": "https://publisher.example.com/news/1",
        "publisher": "publisher.example.com",
        "authority_tier": "mainstream",
    },
    {
        "id": "reprint",
        "url": "https://mirror.example.net/posts/release",
        "publisher": "mirror.example.net",
        "is_reprint": True,
        "reprint_of_id": "origin",
    },
    {
        "id": "followup",
        "url": "https://publisher.example.com/news/2",
        "publisher": "publisher.example.com",
        "authority_tier": "mainstream",
    },
    {
        "id": "independent",
        "url": "https://other.example.net/posts/caption",
        "publisher": "other.example.net",
        "authority_tier": "mainstream",
    },
]

publications = resolve_publications(records)
assert {item["publisher"]: item["record_ids"] for item in publications} == {
    "publisher.example.com": ["followup", "origin", "reprint"],
    "other.example.net": ["independent"],
}
```

转载记录归入原稿。同一机构的后续稿仍计入同一个出处，另一家机构则单独计数。要保留转载关系并统计出处，可以把原始证据记录直接传给此函数。先按标题删掉记录，可能丢掉独立出处或关联证据。[实现](../recon_kit.py)

## 采集与订阅源

`fetch_url_bytes()` 请求外部来源并返回字节，支持超时、重试和响应大小限制。`parse_feed_xml()` 接收已经解码的 RSS、Atom 或 RDF 文本，可按 `publisher_domain` 筛选发布方。已有文本可直接交给解析函数。

`parse_feed(raw, source_url, *, limit=500, include_metadata=False)` 接收 RSS 2.0、RSS 1.0/RDF 或 Atom 字节和绝对 HTTP(S) 源地址，解析相对链接，按文档顺序返回 `id`、`title`、`url` 与 UTC `published_at`。打开 `include_metadata` 会额外返回纯文本摘要与评论热度。无效 XML 抛出 `InputInvalidError`，输入超过 2 MiB 或结构上限抛出 `BudgetExceededError`。两个解析入口都只处理输入数据。

相关入口为 `fetch_url_bytes`、`parse_feed_xml`、`parse_feed`。

## 时间热度与关键词

中文相对时间可以通过 `anchor` 指定统一的参照时刻。日期解析或热度解析失败时可能返回 `None`。关键词匹配返回命中的词列表。

相关入口为 `parse_datetime`、`parse_heat_score`、`match_keywords`。

## 热榜解析与标识

`parse_hotboard_payload()` 将已有热榜 JSON 转成条目，区分空榜和结构错误。`hotboard_item_key()` 生成同一词条跨次刷新使用的键，`platform_key()` 和 `tokenize_title()` 提供平台标识与标题词元。

相关入口为 `parse_hotboard_payload`、`hotboard_item_key`、`platform_key`、`tokenize_title`。

## 趋势与热度

按同一词条的历史排名快照计算爬坡，从多个平台的条目计算共振。综合分使用两者的分值，权重可由调用方指定。

相关入口为 `compute_rank_velocity`、`compute_cross_platform_resonance`、`combined_heat_score`。

## 权威佐证

在调用方给定的证据范围内按独立出处计数，再根据官方和主流来源门槛返回核验状态。原稿归并可以单独调用以查看出处列表。

相关入口为 `evaluate_authority`。

## 公开接口

- `fetch_url_bytes(url, timeout=12.0, retries=2, max_bytes=5_000_000, headers=None) -> bytes` — 退避重试抓包，失败抛 `SourceUnavailableError`
- `parse_datetime(raw, anchor=None) -> datetime | None` — RFC 2822 / ISO-8601 / 中文相对时间转 UTC
- `parse_heat_score(raw) -> int | None` — 解析「128万 / 3.2亿 / 42 comments」
- `parse_feed_xml(xml_text, *, publisher_domain=None, max_title_len=240, max_summary_len=360) -> list[dict]` — 解析 RSS 2.0 / Atom / RDF，识别 WAF HTML 页并按可选 `publisher_domain` 过滤中转源混入稿件
- `hotboard_item_key(url, title) -> str` / `parse_hotboard_payload(payload, *, max_title_len=240, max_summary_len=360) -> list[dict]` — 统一解析 DailyHotApi / NewsNow / 常见嵌套热榜 JSON，区分业务错误、结构异常、合法空榜与缺失热度（`None`）
- `platform_key(entry_url, platform="") -> str` / `tokenize_title(title, *, extra_stop_tokens=None) -> set[str]` — 平台标识推导与中英文标题词元切分
- `compute_rank_velocity(history, *, now, window_minutes=30, new_entry_score=30.0, points_per_rank=5.0, max_score=100.0) -> dict` — 基于窗口内排名快照序列计算爬坡分
- `compute_cross_platform_resonance(items, *, points_per_extra_platform=40.0, max_score=100.0) -> dict` / `combined_heat_score(velocity_score, resonance_score, *, velocity_weight=0.6, resonance_weight=0.4) -> float` — 按独立平台去重的跨平台共振与综合热度分
- `resolve_publications(records, *, tier_strength=None, default_tier="aggregator") -> list[dict]` / `evaluate_authority(records, *, min_official=1, min_mainstream=2, tier_strength=None, default_tier="aggregator") -> dict` — 原稿链接/显式转载合并、按发布机构去重与多源权威佐证核验
- `match_keywords(text, keywords) -> list[str]` — 中英文关键词命中列表
- `build_lead_card(*, title, url, source_name, source_key, source_ref, fetched_at, ...) -> dict | None` — 构造标准线索卡
- `dedupe_leads(leads) -> tuple[list[dict], int]` — URL + 标题确定性去重

## 组合示例

### 侦察：构建线索卡 → 指纹去重 → 原子落盘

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

### 热点趋势与权威核验：热榜解析 → 爬坡与跨平台共振 → 原稿归并核验

```python
from libs.core import parse_as_of, write_json
from libs.recon_kit import (
    combined_heat_score,
    compute_cross_platform_resonance,
    compute_rank_velocity,
    evaluate_authority,
    parse_hotboard_payload,
)

now = parse_as_of("2026-12-11T04:00:00Z")
board = parse_hotboard_payload({
    "code": 200,
    "data": [
        {"title": "国产大模型开源推理框架发布", "url": "https://m.36kr.com/p/101?utm_source=app", "hot": "18.5万"},
    ],
})
velocity = compute_rank_velocity(
    [("2026-12-11T03:40:00Z", 12), ("2026-12-11T03:55:00Z", 2)],
    now=now,
    window_minutes=30,
)
resonance = compute_cross_platform_resonance([
    {"id": "a", "title": "国产大模型开源推理框架发布", "platform": "36kr.com", "source_name": "36氪"},
    {"id": "b", "title": "国产大模型开源推理框架正式开源", "platform": "zhihu.com", "source_name": "知乎"},
])
heat = combined_heat_score(velocity["score"], resonance["a"]["score"])
authority = evaluate_authority([
    {"id": 1, "url": "https://www.reuters.com/tech/ai-1", "authority_tier": "mainstream", "source_name": "Reuters"},
    {"id": 2, "url": "https://www.bbc.com/news/ai-1", "authority_tier": "mainstream", "source_name": "BBC"},
])
write_json("out/hotspot_verdict.json", {"board": board, "velocity": velocity, "resonance": resonance["a"], "heat": heat, "authority": authority})
```

[查看 recon_kit 实现](../recon_kit.py)
