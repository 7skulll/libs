# RAG 检索与上下文装配领域说明

公开入口位于 `libs.rag_kit`。本库全部为纯计算原语（仅依赖 Python 标准库与 `libs.core`），不包含向量库、数据库或大模型客户端调用。

## Token 估算与中间截断

- `estimate_tokens(text) -> int`：零依赖启发式估算 token 数（ASCII 按 4 字节/token，非 ASCII 如中文按 1 字符/token），避免将中文按 UTF-8 字节高估 3 倍以上。
- `truncate_middle(text, max_tokens, *, marker_template=..., line_snap_chars=200, count_tokens=None) -> tuple[str, int]`：按 token 预算二分保留头尾（头部通常为报错信息、尾部通常为总结或退出码），在 200 字符窗口内对齐换行符，返回 `(截断文本, 省略字符数)`；未超限时原样返回且省略字符数为 0。

```python
from libs.rag_kit import estimate_tokens, truncate_middle

assert estimate_tokens("hello world") == 3
assert estimate_tokens("你好世界") == 4
clipped, omitted = truncate_middle("\n".join(f"line {i}" for i in range(200)), max_tokens=60)
assert omitted > 0 and "omitted" in clipped
```

## 结构感知文档切片

- `split_text(text, *, size, overlap=0, max_chunks=None, count_tokens=None) -> list[str]`：按段落/换行/中英文句末/标点递归切分，预留重叠预算、自动回并末尾碎片并在句界对齐重叠前缀。
- `chunk_blocks(blocks, *, size, overlap=0, max_chunks=None, count_tokens=None, embedding_limit=0, document_name="") -> list[TextChunk]`：接受 `libs.document_kit.DocumentBlock` 或兼容字典序列，合并相邻同标题同页正文；表格、列表与代码块按完整行原子切分（代码块自动补齐围栏，不加字符重叠）；可传入 `embedding_limit` 对拼接文件名与标题后的最终输入复检。

```python
from libs.document_kit import parse_document
from libs.rag_kit import chunk_blocks

blocks = parse_document("guide.md", "# 规范\n第一句。第二句。第三句。\n".encode("utf-8"))
chunks = chunk_blocks(blocks, size=20, overlap=4, document_name="guide.md")
assert chunks and chunks[0].heading == "规范"
```

## 多路召回融合与近重复软降权

- `unique_queries(values) -> list[str]`：折叠空白与大小写去重查询词，保留原文本与顺序。
- `fuse_ranked_lists(weighted_lists, *, rrf_k=60) -> list[tuple[str, float]]`：加权 RRF 融合；忽略零权重或空列表，仅有一路有效时原样透传。
- `dedupe_candidates(candidates) -> list[dict]`：对正文空白归一化精确去重，代码块保留内部空白，被归并项记录在 `alternatives` 中。
- `diversify_candidates(candidates, *, similarity_threshold=0.6, max_penalty=4.0) -> list[dict]`：基于 5-gram 字符重合度的近重复软降权，不删除证据，并保证 `rank_source == "rerank"` 的候选始终排在未重排尾部之前。

```python
from libs.rag_kit import fuse_ranked_lists

fused = fuse_ranked_lists([
    (0.7, [("c1", 0.9), ("c2", 0.8)]),
    (0.3, [("c2", 12.0), ("c3", 9.0)]),
])
assert fused[0][0] in ("c1", "c2")
```

## KMP 片段重叠拼接

- `exact_overlap(left, right, *, min_overlap=16) -> int`：用 KMP 求确定性后缀/前缀重叠长度，短巧合（小于 `min_overlap`）返回 0。
- `join_fragments(fragments, *, min_overlap=16, omission_marker="\n\n[…原文省略…]\n\n") -> dict`：按原文顺序拼接 `Fragment`，自动去除相邻重叠并在非连续处插入省略标记，返回 `{text, included, overlap_chars}`。

## 严格来源引用协议与渲染

- `parse_grounded_answer(raw_text, allowed_citation_ids, ...) -> dict`：严格解析模型输出的 JSON 回答，拒绝重复键、`NaN`/`Infinity`、控制字符、非法 `source_ids` 及状态矛盾；校验不通过抛 `ContractViolationError`。
- `render_grounded_answer(payload, sources, *, refusal_texts=None) -> dict`：由服务端渲染 `[1][2]` 引用标记（代码块围栏后自动换行）并只返回实际被引用的来源。

## 版本绑定与精确文本锚点核验

`parse_grounded_answer()` 校验回答格式与来源 ID 存在性，而 `check_quote_anchors(snapshots, citations, *, coordinate_profile="unicode_codepoint", max_matches=20) -> dict` 进一步核验每条直接引文是否真实锚定在指定来源版本快照的唯一位置：

- **严格版本绑定**：先按 `source_id` 与 `version_digest` 绑定快照；缺快照、缺版本摘要或坐标体系不一致归入 `unknown`，版本摘要不符归入 `version_mismatch`。
- **显式坐标与前后文消歧**：提供半开区间 `[start, end)` 时直接核对区间文本与可选 `prefix`/`suffix`；未提供坐标时在快照内做严格精确匹配，多处命中时仅通过 `prefix`/`suffix` 消歧，无法唯一确定或超过 `max_matches` 上限时归入 `ambiguous`，不擅自择一，不做模糊匹配。
- **统一坐标单位**：支持 `unicode_codepoint`（默认）、`utf8_byte` 与 `utf16_code_unit`（`COORDINATE_PROFILES`），拒绝隐式混用；落于多字节字符或代理对中间的区间归入 `missing`（`invalid_coordinate_boundary`）。
- **无 I/O**：不抓网页、不修改原文或输入、不调用模型。

```python
from libs.rag_kit import check_quote_anchors

text = "第一章：仅限工作日生效。\n第二章：仅限工作日生效。例外见附录。"
report = check_quote_anchors(
    [{"source_id": "policy", "version_digest": "v2", "text": text}],
    [
        {"citation_id": "c1", "source_id": "policy", "version_digest": "v2", "quote": "仅限工作日生效。", "suffix": "例外见附录"},
        {"citation_id": "c2", "source_id": "policy", "version_digest": "v1", "quote": "仅限工作日生效。"},
    ],
)
assert [item["citation_id"] for item in report["verified"]] == ["c1"]
assert [item["citation_id"] for item in report["version_mismatch"]] == ["c2"]
```
