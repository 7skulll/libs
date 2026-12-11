# 公共底座领域说明

公开入口位于 `libs.core`。用于文件读写、结构校验、常用文本和链接处理、缓存及预算跟踪。项目按需调用这些基础能力。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 结构化读写

JSON 适合整份数据的读取或原子替换，JSONL 适合逐条追加事件。`read_jsonl()` 在文件不存在时返回空列表。目标路径由调用方提供。

相关入口为 `read_json`、`write_json`、`write_text`、`append_jsonl`、`read_jsonl`。

## 结构校验与异常

结构校验使用 JSON Schema Draft 2020-12，需要 `jsonschema`。校验失败时会附上字段位置，调用方可按需指定异常类型。

相关入口为 `validate_json_schema`、`InputInvalidError`、`LibraryError`。

## 文本时间与链接

`parse_as_of()` 可接收固定时间锚点以便回放，省略参数值时读取当前 UTC 时间。`normalize_url()` 用于常规 URL 清洗，`canonical_link_key()` 还会合并等价的原稿链接形式。`host_identity()` 用于提取发布机构或平台标识。

相关入口为 `clean_text`、`parse_as_of`、`normalize_url`、`canonical_link_key`、`fingerprint`。

## 内容缓存

使用命名空间和稳定输入生成键。`ContentCache.put()` 写入产物副本，`get()` 返回命中信息或 `None`，`stats()` 查看容量，`evict_to_limit()` 可清理旧条目。读命中会尽力更新最近访问时间，容量限制可能触发删除。

- `put_bytes(key, data, *, metadata=None)` 写入 `bytes`，`put_json(key, data, *, metadata=None)` 写入可 JSON 序列化的数据（UTF-8）。两者都返回与 `put()` 相同的记录，包含 `key`、`path`、`size_bytes`、`metadata` 和 `created_ts`。数据类型或 JSON 序列化错误会抛出 `InputInvalidError`。
- `get_bytes(key) -> bytes | None` 读回字节，未命中时返回 `None`。`get_json(key, *, default=None)` 读回 JSON，未命中时返回 `default`，内容格式错误时抛出 `InputInvalidError`。可以传入自定义的 `default` 来区分未命中和已缓存的 JSON `null`。

```python
from libs.core import ContentCache, cache_key

cache = ContentCache("out/cache", max_total_bytes=10_000_000)
key = cache_key("brief", {"date": "2026-12-11"})
cache.put_json(key, {"title": "创作者工具简报"}, metadata={"stage": "draft"})
assert cache.get_json(key) == {"title": "创作者工具简报"}
```

相关入口为 `cache_key`、`ContentCache`。

## 预算账本

金额以美元为单位。调用外部资源前 `reserve()`，完成后 `reconcile()`，取消时 `release()`。`summary()` 返回余额概况。提供 `log_path` 时账本会读写该 JSON 文件。实际审批和外部调用由项目处理。

相关入口为 `BudgetLedger`、`BudgetExceededError`。

## 公开接口

- `errors`: `InputInvalidError`, `SourceUnavailableError`, `ContractViolationError`, `BudgetExceededError`
- `io.read_json(path) -> Any` — 读取 UTF-8 JSON，失败抛 `InputInvalidError`
- `io.write_json(path, data) -> Path` — 原子落盘（`.tmp` + `fsync` + `os.replace`）
- `io.write_text(path, text) -> Path` — 原子写入 UTF-8 文本
- `io.append_jsonl(path, record) -> Path` / `io.read_jsonl(path) -> list[dict]` — 只追加结构化 JSONL 事件流读写
- `io.validate_json_schema(data, schema, error_cls=InputInvalidError) -> None` — Draft 2020-12 校验
- `cache.cache_key(namespace, payload) -> str` / `cache.ContentCache(root, *, max_total_bytes=None)` — 确定性内容寻址产物缓存（原子写入 + LRU 容量淘汰）
- `budget.BudgetLedger(limit_usd=None, approval_threshold_usd=None, log_path=None)` — 外部调用预算三段式账本（`reserve` / `reconcile` / `release`，超额抛 `BudgetExceededError`）
- `text.clean_text(raw, max_len=None) -> str` — 剥离 CDATA/HTML/占位符/模板废话
- `text.parse_as_of(as_of) -> datetime` / `text.format_utc(dt) -> str` — UTC 锚点时钟
- `text.normalize_url(url) -> str` / `text.canonical_link_key(url) -> str` / `text.host_identity(url) -> str` — URL 规范化、原稿级出处键（合并 www/m/amp 与 http/https）及发布机构/平台标识推导
- `text.fingerprint(title, url="", prefix="lead") -> str` — 基于规范化 URL（优先）或标题的确定性 12 位指纹 ID
- `LibraryError` — 公共异常的基类，提供机器可读的错误码与诊断信息。
- `text.is_placeholder(value) -> bool` / `text.PLACEHOLDERS` / `text.BOILERPLATE_TEXTS` — 占位符判断及现有词表。

## 调用示例

在临时目录逐条追加事件，再从 JSONL 读回并保存摘要。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from libs.core import append_jsonl, read_jsonl, write_json

with TemporaryDirectory() as directory:
    root = Path(directory)
    events_path = root / "events.jsonl"
    append_jsonl(events_path, {"phase": "started"})
    append_jsonl(events_path, {"phase": "finished"})
    events = read_jsonl(events_path)
    assert [event["phase"] for event in events] == ["started", "finished"]
    write_json(root / "summary.json", {"event_count": len(events)})
```

实现按职责分布在 [读写](../core/io.py)、[异常](../core/errors.py)、[文本](../core/text.py)、[缓存](../core/cache.py) 和 [预算](../core/budget.py) 中。
