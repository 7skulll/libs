# 公共底座领域说明

公开入口位于 `libs.core`。用于文件读写、结构校验、常用文本和链接处理、缓存及预算跟踪。项目按需调用这些基础能力。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 结构化读写

JSON 适合整份数据的读取或原子替换，JSONL 适合逐条追加事件。`read_jsonl()` 在文件不存在时返回空列表。目标路径由调用方提供。

相关入口为 `read_json`、`write_json`、`write_text`、`append_jsonl`、`read_jsonl`。

## 结构校验与异常

结构校验使用 JSON Schema Draft 2020-12，需要 `jsonschema`。校验失败时会附上字段位置，调用方可按需指定异常类型。

相关入口为 `validate_json_schema`、`InputInvalidError`、`LibraryError`。

## 文本时间与链接

`parse_as_of()` 可接收固定时间锚点以便回放，省略参数值时读取当前 UTC 时间。多时区业务使用 `parse_datetime_to_utc()` 将本地时间按显式 IANA 时区转为 UTC（拒绝无时区时间静默按 UTC 解释），并用 `resolve_time_window()` / `in_time_window()` 计算或判断 `[start, end)` 半开周期窗口。`normalize_url()` 用于常规 URL 清洗，`canonical_link_key()` 还会合并等价的原稿链接形式。`host_identity()` 用于提取发布机构或平台标识。

相关入口为 `clean_text`、`parse_as_of`、`parse_datetime_to_utc`、`resolve_time_window`、`in_time_window`、`normalize_url`、`canonical_link_key`、`fingerprint`。

## 内容缓存

使用命名空间和稳定输入生成键。`ContentCache.put()` 写入产物副本，`get()` 返回命中信息或 `None`，`stats()` 查看容量，`evict_to_limit()` 可清理旧条目。读命中会尽力更新最近访问时间，容量限制可能触发删除。

相关入口为 `cache_key`、`ContentCache`。

## 预算账本

金额以美元为单位。调用外部资源前 `reserve()`，完成后 `reconcile()`，取消时 `release()`。`summary()` 返回余额概况。提供 `log_path` 时账本会读写该 JSON 文件。实际审批和外部调用由项目处理。

`reserve(tool_name, estimated_usd, *, approved=False, metadata=None, timestamp=None)` 返回 `BudgetReservation` 字典。超过总预算，或单笔金额超过审批阈值且未获批准时，抛出 `BudgetExceededError`。

| 字段 | 含义 |
|---|---|
| `reservation_id` | 传给 `reconcile()` 或 `release()` 的预留 ID |
| `tool_name` | 去除首尾空白后的工具名 |
| `status` | 初始值为 `"reserved"` |
| `estimated_usd` | 本次预留的估算金额 |
| `actual_usd` | 预留时为 `None`，实际金额在结算时记录 |
| `created_at`、`updated_at` | UTC 时间字符串，预留时两者相同 |
| `metadata` | 调用方提供的附加数据，默认是空字典 |

`summary()` 返回 `BudgetSummary` 字典。

| 字段 | 含义 |
|---|---|
| `limit_usd` | 总预算上限，无上限时为 `None` |
| `settled_usd` | 已结算的实际费用总额 |
| `reserved_usd` | 尚未结算或释放的预留金额 |
| `committed_usd` | 已结算金额与在途预留金额之和 |
| `remaining_usd` | 上限减去总占用，无上限时为 `None`，实际结算导致超额时可以为负 |
| `entry_count` | 总记录数，包含已释放的记录 |

```python
from libs.core import BudgetLedger

ledger = BudgetLedger(limit_usd=5.0)
reservation = ledger.reserve("tts", 1.0)
assert ledger.summary()["reserved_usd"] == 1.0
ledger.reconcile(reservation["reservation_id"], actual_usd=0.75)
summary = ledger.summary()
assert summary["settled_usd"] == 0.75
assert summary["remaining_usd"] == 4.25
```

## 公开接口

- `errors`: `InputInvalidError`, `SourceUnavailableError`, `ContractViolationError`, `BudgetExceededError`
- `io.read_json(path) -> Any` — 读取 UTF-8 JSON，失败抛 `InputInvalidError`
- `io.write_json(path, data) -> Path` — 原子落盘（`.tmp` + `fsync` + `os.replace`）
- `io.write_text(path, text) -> Path` — 原子写入 UTF-8 文本
- `io.append_jsonl(path, record) -> Path` / `io.read_jsonl(path) -> list[dict]` — 只追加结构化 JSONL 事件流读写
- `io.validate_json_schema(data, schema, error_cls=InputInvalidError) -> None` — Draft 2020-12 校验
- `cache.cache_key(namespace, payload) -> str` / `cache.ContentCache(root, max_total_bytes=None)` — 确定性内容寻址产物缓存（原子写入 + LRU 容量淘汰）
- `BudgetLedger(*, limit_usd=None, approval_threshold_usd=None, log_path=None)` / `BudgetReservation` / `BudgetSummary` — 外部调用预算账本及[返回类型](#预算账本)
- `text.clean_text(raw, max_len=None) -> str` — 剥离 CDATA/HTML/占位符/模板废话
- `text.parse_as_of(as_of) -> datetime` / `text.format_utc(dt) -> str` — UTC 锚点时钟
- `text.parse_datetime_to_utc(raw, *, default_tz=None) -> datetime` — 解析带时区或本地时间为 UTC；无时区输入必须提供 `default_tz`（IANA 时区），否则抛 `InputInvalidError`
- `text.resolve_time_window(start, end, *, tz="UTC") -> tuple[datetime, datetime]` / `text.in_time_window(ts, start, end, *, tz="UTC") -> bool` — 业务时区下的 `[start, end)` 半开周期窗口换算与归属判断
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
