"""libs/rag_kit.py — RAG 检索、切片、上下文拼接与引用协议原语（仅依赖标准库与 libs.core）。

提供：
1. 零依赖启发式 Token 估算与头尾保留中间截断（``estimate_tokens`` / ``truncate_middle``）；
2. 结构感知文档切片（``split_text`` / ``chunk_blocks``）；
3. 多路加权 RRF 融合、精确去重与近重复软降权（``unique_queries`` / ``fuse_ranked_lists`` / ``dedupe_candidates`` / ``diversify_candidates``）；
4. KMP 确定性切片重叠拼接（``exact_overlap`` / ``join_fragments``）；
5. 严格来源引用协议解析与服务端渲染（``parse_grounded_answer`` / ``render_grounded_answer``）。
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from itertools import islice
import json
import math
import re
from typing import Any
import unicodedata

from libs.core.errors import ContractViolationError, InputInvalidError

# ---------------------------------------------------------------------------
# 1. Heuristic Token Estimation & Middle Truncation
# ---------------------------------------------------------------------------

ASCII_BYTES_PER_TOKEN = 4
WIDE_CHAR_TOKENS = 1
DEFAULT_TRUNCATION_MARKER = (
    "\n\n[... {omitted} characters omitted from the middle. "
    "Request a narrower range or more specific path to read the omitted part ...]\n\n"
)
LINE_SNAP_CHARS = 200


def estimate_tokens(text: str) -> int:
    """零依赖启发式估算文本 token 数（ASCII 按 4 字节/token，非 ASCII 按 1 字符/token）。

    输入：字符串 ``text``。
    输出：非负整数估算 token 数。
    副作用：无（纯计算）。
    失败：``text`` 不是 ``str`` 时抛 ``InputInvalidError``。
    """
    if not isinstance(text, str):
        raise InputInvalidError("text must be a string")
    if not text:
        return 0
    if text.isascii():
        return -(-len(text) // ASCII_BYTES_PER_TOKEN)
    ascii_bytes = len(text.encode("ascii", "ignore"))
    wide_chars = len(text) - ascii_bytes
    return -(-ascii_bytes // ASCII_BYTES_PER_TOKEN) + wide_chars * WIDE_CHAR_TOKENS


def truncate_middle(
    text: str,
    max_tokens: int,
    *,
    marker_template: str = DEFAULT_TRUNCATION_MARKER,
    line_snap_chars: int = LINE_SNAP_CHARS,
    count_tokens: Callable[[str], int] | None = None,
) -> tuple[str, int]:
    """按 token 预算保留头尾并截断中间，尽量在换行边界对齐。

    输入：待截断文本 ``text``、正整数 ``max_tokens``、可选省略标记模板与自定义计数函数。
    输出：``(result_text, omitted_chars)``；未超限时原样返回且 ``omitted_chars == 0``。
    副作用：无（纯计算）。
    失败：参数类型非法或 ``max_tokens < 1`` 时抛 ``InputInvalidError``。
    """
    if not isinstance(text, str):
        raise InputInvalidError("text must be a string")
    if type(max_tokens) is not int or max_tokens < 1:
        raise InputInvalidError("max_tokens must be a positive integer")
    if type(line_snap_chars) is not int or line_snap_chars < 0:
        raise InputInvalidError("line_snap_chars must be a non-negative integer")
    counter = count_tokens or estimate_tokens
    if counter(text) <= max_tokens:
        return text, 0

    budget = max(1, max_tokens - counter(marker_template.format(omitted=len(text))))
    low, high = 0, len(text) // 2
    while low < high:
        middle = (low + high + 1) // 2
        if counter(text[:middle] + text[-middle:]) <= budget:
            low = middle
        else:
            high = middle - 1
    keep = low
    head = text[:keep]
    tail = text[-keep:] if keep else ""
    if line_snap_chars > 0:
        if head and (nl := head.rfind("\n", max(0, len(head) - line_snap_chars))) != -1:
            head = head[:nl]
        if tail and (nl := tail.find("\n", 0, line_snap_chars)) != -1:
            tail = tail[nl + 1:]
    omitted = len(text) - len(head) - len(tail)
    if omitted <= 0:
        return text, 0
    return head + marker_template.format(omitted=omitted) + tail, omitted


# ---------------------------------------------------------------------------
# 2. Structure-Aware Document Chunking
# ---------------------------------------------------------------------------

_SEPARATORS = ("\n\n", "\n", "。", "！", "？", "；", ". ", "! ", "? ", "; ", "，", ", ", " ", "")
_OVERLAP_BOUNDARIES = ("\n\n", "\n", "。", "！", "？", "；", ". ", "! ", "? ", "; ")
_MIN_CHUNK_RATIO = 0.25
_STRUCTURED_KINDS = frozenset({"table", "list", "code"})
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})[^\n]*$")


@dataclass(frozen=True)
class TextChunk:
    """结构感知切片输出。"""

    content: str
    tokens: int
    heading: str | None = None
    kind: str = "text"
    page: int | None = None
    heading_level: int | None = None
    order: int = 0


def _take_within_budget(
    text: str,
    max_tokens: int,
    counter: Callable[[str], int],
    *,
    suffix: bool = False,
    format_text: Callable[[str], str] | None = None,
) -> str:
    if not text or max_tokens <= 0:
        return ""
    fmt = format_text or (lambda s: s)
    if counter(fmt(text)) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = text[-mid:] if suffix else text[:mid]
        if counter(fmt(candidate)) <= max_tokens:
            low = mid
        else:
            high = mid - 1
    if low == 0:
        return ""
    return text[-low:] if suffix else text[:low]


def _split_keep_separator(text: str, separator: str) -> Iterator[str]:
    start = 0
    while (pos := text.find(separator, start)) >= 0:
        end = pos + len(separator)
        yield text[start:end]
        start = end
    if start < len(text):
        yield text[start:]


def _hard_split(text: str, size: int, counter: Callable[[str], int]) -> Iterator[str]:
    start = 0
    while start < len(text):
        window = text[start:start + max(32, size * 32)]
        piece = _take_within_budget(window, size, counter)
        if not piece:
            raise InputInvalidError("Single character exceeds chunk token budget")
        yield piece
        start += len(piece)


def _split_recursive(
    text: str,
    size: int,
    depth: int,
    counter: Callable[[str], int],
) -> Iterator[str]:
    if counter(text) <= size:
        yield text
        return
    for index in range(depth, len(_SEPARATORS) - 1):
        sep = _SEPARATORS[index]
        pos = text.find(sep)
        if pos < 0 or pos + len(sep) == len(text):
            continue
        for part in _split_keep_separator(text, sep):
            yield from _split_recursive(part, size, index + 1, counter)
        return
    yield from _hard_split(text, size, counter)


def _split_structured(
    text: str,
    size: int,
    kind: str,
    counter: Callable[[str], int],
) -> Iterator[str]:
    lines = text.splitlines(keepends=True)
    opening = closing = ""
    if kind == "code" and lines:
        fence = _FENCE_RE.match(lines[0].rstrip("\r\n"))
        if fence:
            opening = lines.pop(0).rstrip("\r\n") + "\n"
            closing = "\n" + fence.group(1)
            if lines:
                end = lines[-1].strip()
                marker = fence.group(1)
                if len(end) >= len(marker) and set(end) == {marker[0]}:
                    lines.pop()
    current = ""
    for line in lines:
        candidate = current + line
        if counter(opening + candidate + closing) <= size:
            current = candidate
            continue
        if current:
            yield opening + current + closing
            current = ""
        if counter(opening + line + closing) > size:
            raise InputInvalidError(f"{kind} line exceeds chunk token budget {size}")
        current = line
    if current or opening:
        result = opening + current + closing
        if counter(result) > size:
            raise InputInvalidError(f"{kind} block wrapper exceeds chunk token budget {size}")
        yield result


def _greedy_groups(
    pieces: Iterator[str],
    cap: int,
    counter: Callable[[str], int],
    max_groups: int | None,
) -> list[list[str]]:
    groups: list[list[str]] = []
    current: list[str] = []
    for piece in pieces:
        if current and counter("".join([*current, piece])) > cap:
            groups.append(current)
            if max_groups is not None and len(groups) >= max_groups:
                raise InputInvalidError("Chunk count exceeds max_chunks limit")
            current = []
        current.append(piece)
    if current:
        groups.append(current)
    return groups


def _rebalance_tail(
    groups: list[list[str]],
    cap: int,
    counter: Callable[[str], int],
) -> list[list[str]]:
    if len(groups) < 2:
        return groups
    min_size = max(1, int(cap * _MIN_CHUNK_RATIO))
    last = groups[-1]
    if counter("".join(last)) >= min_size:
        return groups

    previous = groups[-2]
    if counter("".join(previous + last)) <= cap:
        groups[-2] = previous + last
        groups.pop()
        return groups

    moved: list[str] = []
    last_tokens = counter("".join(last))
    while len(previous) > 1 and last_tokens < min_size:
        candidate = previous[-1]
        if (
            counter("".join(previous[:-1])) < min_size
            or counter("".join([candidate, *moved, *last])) > cap
        ):
            break
        previous.pop()
        moved.insert(0, candidate)
        last_tokens = counter("".join(moved + last))
    if moved:
        groups[-1] = moved + last
    return groups


def _overlap_prefix(text: str, max_tokens: int, counter: Callable[[str], int]) -> str:
    if max_tokens <= 0:
        return ""
    raw = _take_within_budget(text, max_tokens, counter, suffix=True)
    if not raw:
        return ""
    boundaries = [(raw.find(sep), len(sep)) for sep in _OVERLAP_BOUNDARIES]
    boundaries = [(idx, length) for idx, length in boundaries if idx != -1]
    if boundaries:
        idx, length = min(boundaries)
        candidate = raw[idx + length:]
        if candidate.strip() and max(1, max_tokens // 2) <= counter(candidate) <= max_tokens:
            return candidate
    start = len(text) - len(raw)
    if start and text[start - 1].isalnum() and raw[0].isascii() and raw[0].isalnum():
        match = re.search(r"\s+", raw)
        if match and raw[match.end():].strip():
            candidate = raw[match.end():]
            if counter(candidate) <= max_tokens:
                return candidate
    return raw


def _apply_overlap(
    texts: list[str],
    size: int,
    overlap: int,
    counter: Callable[[str], int],
) -> list[str]:
    if overlap <= 0 or len(texts) < 2:
        return texts
    result = [texts[0]]
    for text in texts[1:]:
        budget = min(overlap, max(0, size - counter(text)))
        prefix = _overlap_prefix(texts[len(result) - 1], budget, counter)
        if prefix and counter(prefix + text) > size:
            prefix = _take_within_budget(
                prefix, size, counter, suffix=True, format_text=lambda p, t=text: p + t
            )
        result.append(prefix + text)
    return result


def split_text(
    text: str,
    *,
    size: int,
    overlap: int = 0,
    max_chunks: int | None = None,
    count_tokens: Callable[[str], int] | None = None,
) -> list[str]:
    """按 token 预算递归切分正文，自动消除尾块碎片并在句界对齐重叠前缀。

    输入：正文 ``text``、目标块 token 上限 ``size``、重叠预算 ``overlap``、可选 ``max_chunks`` 与自定义计数函数。
    输出：字符串切片列表（空或纯空白文本返回 ``[]``）。
    副作用：无（纯计算）。
    失败：``size <= 0``、``overlap < 0`` 或超出 ``max_chunks`` 时抛 ``InputInvalidError``。
    """
    if not isinstance(text, str):
        raise InputInvalidError("text must be a string")
    if type(size) is not int or size <= 0:
        raise InputInvalidError("size must be a positive integer")
    if type(overlap) is not int or overlap < 0:
        raise InputInvalidError("overlap must be a non-negative integer")
    if max_chunks is not None and (type(max_chunks) is not int or max_chunks < 1):
        raise InputInvalidError("max_chunks must be a positive integer or None")
    if not text.strip():
        return []

    counter = count_tokens or estimate_tokens
    if counter(text) <= size:
        return [text]
    effective_overlap = min(overlap, size - 1)
    cap = size - effective_overlap
    groups = _greedy_groups(
        _split_recursive(text, cap, 0, counter),
        cap,
        counter,
        max_groups=None if max_chunks is None else max_chunks + 1,
    )
    groups = _rebalance_tail(groups, cap, counter)
    result = _apply_overlap(["".join(group) for group in groups], size, effective_overlap, counter)
    if max_chunks is not None and len(result) > max_chunks:
        raise InputInvalidError(f"Chunk count {len(result)} exceeds max_chunks {max_chunks}")
    return result


def _block_attr(block: Any, field: str, default: Any = None) -> Any:
    if isinstance(block, dict):
        return block.get(field, default)
    return getattr(block, field, default)


def _format_embedding_input(document_name: str, heading: str | None, content: str) -> str:
    parts = [p for p in (document_name, heading or "", content) if p]
    return "\n".join(parts)


def chunk_blocks(
    blocks: Sequence[Any],
    *,
    size: int,
    overlap: int = 0,
    max_chunks: int | None = None,
    count_tokens: Callable[[str], int] | None = None,
    embedding_limit: int = 0,
    document_name: str = "",
) -> list[TextChunk]:
    """先按结构合并同标题同页正文，再按 token 预算切分为 ``TextChunk`` 列表。

    表格、列表与代码块按完整行原子切分（代码块自动补齐围栏，不加字符重叠）。
    支持通过 ``embedding_limit`` 对拼接文档名与标题后的最终输入做精确预算复检。
    """
    if isinstance(blocks, (str, bytes)) or not isinstance(blocks, Sequence):
        raise InputInvalidError("blocks must be a sequence")
    if type(size) is not int or size <= 0:
        raise InputInvalidError("size must be a positive integer")
    if type(overlap) is not int or overlap < 0:
        raise InputInvalidError("overlap must be a non-negative integer")
    if type(embedding_limit) is not int or embedding_limit < 0:
        raise InputInvalidError("embedding_limit must be a non-negative integer")

    counter = count_tokens or estimate_tokens
    effective_overlap_base = min(overlap, size - 1)

    grouped: list[dict[str, Any]] = []
    current_texts: list[str] = []
    current_meta: dict[str, Any] | None = None

    def flush_group() -> None:
        nonlocal current_meta
        if current_texts and current_meta is not None:
            grouped.append({**current_meta, "text": "\n\n".join(current_texts)})
        current_texts.clear()
        current_meta = None

    for idx, block in enumerate(blocks):
        text = _block_attr(block, "text", "")
        if not isinstance(text, str) or not text.strip():
            continue
        meta = {
            "heading": _block_attr(block, "heading", None),
            "heading_level": _block_attr(block, "heading_level", None),
            "kind": _block_attr(block, "kind", "text") or "text",
            "page": _block_attr(block, "page", None),
            "order": _block_attr(block, "order", idx),
        }
        if current_meta is not None:
            same = (
                meta["kind"] == current_meta["kind"] == "text"
                and (meta["heading"], meta["heading_level"], meta["page"])
                == (current_meta["heading"], current_meta["heading_level"], current_meta["page"])
            )
            if not same:
                flush_group()
        if current_meta is None:
            current_meta = meta
        current_texts.append(text)
    flush_group()

    chunks: list[TextChunk] = []
    for group in grouped:
        remaining = None if max_chunks is None else max_chunks - len(chunks)
        if remaining is not None and remaining < 1:
            raise InputInvalidError(f"Chunk count exceeds max_chunks {max_chunks}")
        cap = size
        if embedding_limit:
            prefix = _format_embedding_input(document_name, group["heading"], "")
            cap = min(cap, embedding_limit - counter(prefix) - 1)
            if cap <= 0:
                raise InputInvalidError("Document name or heading exceeds embedding_limit")
        while True:
            if group["kind"] in _STRUCTURED_KINDS:
                structured = _split_structured(group["text"], cap, group["kind"], counter)
                pieces = list(structured if remaining is None else islice(structured, remaining + 1))
                if remaining is not None and len(pieces) > remaining:
                    raise InputInvalidError(f"Chunk count exceeds max_chunks {max_chunks}")
            else:
                eff_overlap = effective_overlap_base * cap // size
                pieces = split_text(
                    group["text"],
                    size=cap,
                    overlap=eff_overlap,
                    max_chunks=remaining,
                    count_tokens=counter,
                )
            overflow = (
                max(
                    (
                        counter(_format_embedding_input(document_name, group["heading"], piece))
                        - embedding_limit
                        for piece in pieces
                    ),
                    default=0,
                )
                if embedding_limit
                else 0
            )
            if overflow <= 0:
                break
            cap -= max(1, overflow)
            if cap <= 0:
                raise InputInvalidError("Chunk cannot fit within embedding_limit")

        for piece in pieces:
            if max_chunks is not None and len(chunks) >= max_chunks:
                raise InputInvalidError(f"Chunk count exceeds max_chunks {max_chunks}")
            chunks.append(
                TextChunk(
                    content=piece,
                    tokens=counter(piece),
                    heading=group["heading"],
                    kind=group["kind"],
                    page=group["page"],
                    heading_level=group["heading_level"],
                    order=group["order"],
                )
            )
    if not chunks:
        raise InputInvalidError("No chunkable content in blocks")
    return chunks


# ---------------------------------------------------------------------------
# 3. Retrieval Fusion, Dedup & Soft Diversification
# ---------------------------------------------------------------------------


def unique_queries(values: Sequence[str]) -> list[str]:
    """按空白折叠与小写去重查询词，保留原始大小写、标点与首次出现顺序。"""
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence):
        raise InputInvalidError("values must be a sequence of strings")
    result: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise InputInvalidError("each query must be a string")
        cleaned = raw.strip()
        key = " ".join(cleaned.lower().split())
        if cleaned and key not in seen:
            result.append(cleaned)
            seen.add(key)
    return result


def fuse_ranked_lists(
    weighted_lists: Sequence[tuple[float, Sequence[tuple[str, float]]]],
    *,
    rrf_k: int = 60,
) -> list[tuple[str, float]]:
    """多路加权倒数排名融合（RRF）。忽略零权重或空列表；仅有一路有效时原样透传。

    输入：``[(weight, [(item_id, score), ...]), ...]`` 与平滑常数 ``rrf_k``（默认 60）。
    输出：按融合分降序排列的 ``[(item_id, rrf_score), ...]``（同分按 ``item_id`` 字典序确定性打破平局）。
    """
    if type(rrf_k) is not int or rrf_k < 1:
        raise InputInvalidError("rrf_k must be a positive integer")
    active: list[tuple[float, list[tuple[str, float]]]] = []
    for weight, items in weighted_lists:
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight):
            raise InputInvalidError("weight must be a finite number")
        if weight < 0:
            raise InputInvalidError("weight must be non-negative")
        item_list = list(items)
        if weight > 0 and item_list:
            active.append((float(weight), item_list))
    if not active:
        return []
    if len(active) == 1:
        return list(active[0][1])

    scores: dict[str, float] = {}
    for weight, items in active:
        for rank, (key, _orig_score) in enumerate(items, start=1):
            scores[key] = scores.get(key, 0.0) + weight / (rrf_k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def dedupe_candidates(candidates: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """按归一化内容对召回候选精确去重，将重复项记入主候选的 ``alternatives`` 而不丢失出处。

    正文（``kind == 'text'``）折叠连续空白；代码块保留内部空白。纯计算，不修改输入。
    """
    if isinstance(candidates, (str, bytes)) or not isinstance(candidates, Sequence):
        raise InputInvalidError("candidates must be a sequence of dicts")

    def _norm(text: str) -> str:
        return text.replace("\r\n", "\n").replace("\r", "\n")

    result: list[dict[str, Any]] = []
    seen: dict[tuple[str, str, str], dict[str, Any]] = {}
    for item in candidates:
        if not isinstance(item, dict):
            raise InputInvalidError("each candidate must be a dict")
        copied = deepcopy(item)
        kind = str(copied.get("kind") or "text")
        content = _norm(str(copied.get("content") or ""))
        if kind == "text":
            content = re.sub(r"\s+", " ", content).strip()
        heading = _norm(str(copied.get("heading") or ""))
        key = (kind, heading, content if kind == "code" else content.strip())
        if key in seen:
            alts = seen[key].setdefault("alternatives", [])
            alts.append(
                {
                    "chunk_id": copied.get("chunk_id"),
                    "file_id": copied.get("file_id"),
                    "name": copied.get("name"),
                    "heading": copied.get("heading"),
                    "page": copied.get("page"),
                }
            )
            continue
        copied.setdefault("alternatives", [])
        seen[key] = copied
        result.append(copied)
    return result


def diversify_candidates(
    candidates: Sequence[dict[str, Any]],
    *,
    similarity_threshold: float = 0.6,
    max_penalty: float = 4.0,
    shingle_size: int = 5,
    min_chars: int = 80,
) -> list[dict[str, Any]]:
    """对同类型近重复候选做 5-gram 字符重合度软降权（不删除证据）。

    保留 ``rank_source == 'rerank'`` 候选始终排在未重排尾部之前。不修改输入。
    """
    if isinstance(candidates, (str, bytes)) or not isinstance(candidates, Sequence):
        raise InputInvalidError("candidates must be a sequence of dicts")
    if not (0.0 <= similarity_threshold < 1.0):
        raise InputInvalidError("similarity_threshold must be in [0.0, 1.0)")
    if max_penalty < 0:
        raise InputInvalidError("max_penalty must be non-negative")

    items = [deepcopy(c) for c in candidates]

    def _shingles(src: dict[str, Any]) -> set[str]:
        text = re.sub(r"\s+", " ", str(src.get("content") or "")).strip()
        if len(text) < min_chars:
            return set()
        return {text[i:i + shingle_size] for i in range(len(text) - shingle_size + 1)}

    features = [_shingles(src) for src in items]

    def _similarity(i: int, j: int) -> float:
        if (items[i].get("kind") or "text") != (items[j].get("kind") or "text"):
            return 0.0
        a, b = features[i], features[j]
        if not a or not b:
            return 0.0
        inter = len(a & b)
        return inter / (len(a) + len(b) - inter)

    chosen_indices: list[int] = []
    span = 1.0 - similarity_threshold
    for reranked in (True, False):
        pool = [
            idx for idx, src in enumerate(items) if (src.get("rank_source") == "rerank") == reranked
        ]
        redundancy = {
            idx: max((_similarity(idx, other) for other in chosen_indices), default=0.0)
            for idx in pool
        }
        while pool:
            def _priority(idx: int) -> tuple[float, int]:
                penalty = max_penalty * max(0.0, (redundancy[idx] - similarity_threshold) / span)
                return idx + penalty, idx

            best = min(pool, key=_priority)
            pool.remove(best)
            chosen_indices.append(best)
            for idx in pool:
                redundancy[idx] = max(redundancy[idx], _similarity(idx, best))

    return [items[idx] for idx in chosen_indices]


# ---------------------------------------------------------------------------
# 4. KMP Deterministic Overlap & Fragment Joining
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Fragment:
    """带原文位置信息的切片片段。"""

    chunk_id: str
    index: int
    text: str
    page: int | None = None
    start: int = 0
    end: int | None = None
    role: str = "main"
    extracted: bool = False

    @property
    def stop(self) -> int:
        return len(self.text) if self.end is None else self.end

    @property
    def content(self) -> str:
        return self.text[self.start:self.stop]


def exact_overlap(left: str, right: str, *, min_overlap: int = 16) -> int:
    """用 KMP 算法求 ``left`` 后缀与 ``right`` 前缀的最大精确重叠长度；小于 ``min_overlap`` 返回 0。"""
    if not isinstance(left, str) or not isinstance(right, str):
        raise InputInvalidError("left and right must be strings")
    if type(min_overlap) is not int or min_overlap < 1:
        raise InputInvalidError("min_overlap must be a positive integer")
    width = min(len(left), len(right))
    if width < min_overlap:
        return 0
    sequence: list[str | None] = [*right[:width], None, *left[-width:]]
    prefix = [0] * len(sequence)
    for i in range(1, len(sequence)):
        j = prefix[i - 1]
        while j and sequence[i] != sequence[j]:
            j = prefix[j - 1]
        if sequence[i] == sequence[j]:
            j += 1
        prefix[i] = j
    return prefix[-1] if prefix[-1] >= min_overlap else 0


def join_fragments(
    fragments: Sequence[Fragment],
    *,
    min_overlap: int = 16,
    omission_marker: str = "\n\n[…原文省略…]\n\n",
) -> dict[str, Any]:
    """按原文位置拼接切片片段，自动去除相邻片段的 KMP 重叠并在非连续处插入省略标记。

    输出：``{text, included, overlap_chars}``。纯计算，不修改输入。
    """
    ordered = sorted(fragments, key=lambda f: (f.index, f.start))
    text = ""
    included: list[Fragment] = []
    overlap_chars = 0
    previous: Fragment | None = None

    for fragment in ordered:
        current = fragment
        consecutive = previous is not None and fragment.index == previous.index + 1
        if consecutive and previous is not None and previous.stop == len(previous.text) and fragment.start == 0:
            overlap = exact_overlap(previous.content, fragment.content, min_overlap=min_overlap)
            overlap_chars += overlap
            current = replace(fragment, start=overlap)
        if not current.content.strip():
            continue
        if text and previous is not None:
            adjacent = (
                consecutive and previous.stop == len(previous.text) and fragment.start == 0
            ) or (previous.chunk_id == current.chunk_id and previous.stop == current.start)
            text += "\n\n" if adjacent else omission_marker
        text += current.content
        included.append(current)
        previous = current

    return {"text": text, "included": included, "overlap_chars": overlap_chars}


# ---------------------------------------------------------------------------
# 5. Grounded Citation Answer Protocol
# ---------------------------------------------------------------------------

ANSWER_PROTOCOL_VERSION = "rag-answer-v2"
VALID_ANSWER_STATUSES = frozenset({"answered", "insufficient_evidence"})
VALID_INSUFFICIENT_REASONS = frozenset({"missing_fact", "conflicting_sources"})
DEFAULT_REFUSAL_TEXTS: dict[str, str] = {
    "missing_fact": "现有资料不足以确认该问题的答案，请补充包含所需信息的资料。",
    "conflicting_sources": "检索到的资料存在冲突，暂时无法确认答案，请核对资料后重试。",
    "no_retrieval_hits": "未找到足够的知识库资料，暂时无法回答该问题。",
    "no_context_fit": "已检索到资料，但当前上下文预算无法容纳可用片段，请缩小问题范围或调整资料预算。",
}


def _unique_json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant: {value!r}")


def parse_grounded_answer(
    raw_text: str,
    allowed_citation_ids: Sequence[int],
    *,
    max_raw_chars: int = 64_000,
    max_segments: int = 32,
    max_segment_chars: int = 6_000,
    max_total_chars: int = 24_000,
    max_sources_per_segment: int = 20,
) -> dict[str, Any]:
    """严格解析并校验带来源引用的结构化 RAG 回答 JSON。

    规则：
    - 拒绝重复 JSON 键、``NaN``/``Infinity``、非空白控制字符与多余字段；
    - ``answered`` 必须包含非空 ``segments`` 且 ``reason`` 为 ``None``；
    - ``insufficient_evidence`` 必须 ``segments == []`` 且 ``reason`` 在合法集合内；
    - 每段 ``source_ids`` 必须全为正整数且属于 ``allowed_citation_ids``，自动保序去重。
    失败：格式或协议不合法抛 ``ContractViolationError``；参数非法抛 ``InputInvalidError``。
    """
    if not isinstance(raw_text, str):
        raise InputInvalidError("raw_text must be a string")
    allowed = {cid for cid in allowed_citation_ids if type(cid) is int and cid > 0}

    if len(raw_text) > max_raw_chars:
        raise ContractViolationError("raw_text exceeds max_raw_chars")
    try:
        obj = json.loads(
            raw_text,
            object_pairs_hook=_unique_json_pairs,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ContractViolationError(f"invalid answer JSON: {exc}") from exc

    if not isinstance(obj, dict):
        raise ContractViolationError("answer payload must be a JSON object")
    extra_keys = set(obj) - {"status", "segments", "reason"}
    if extra_keys or not {"status", "segments", "reason"}.issubset(obj):
        raise ContractViolationError("answer payload must contain exactly status, segments, reason")

    status = obj["status"]
    segments_raw = obj["segments"]
    reason = obj["reason"]
    if status not in VALID_ANSWER_STATUSES:
        raise ContractViolationError(f"invalid status: {status!r}")
    if not isinstance(segments_raw, list) or len(segments_raw) > max_segments:
        raise ContractViolationError("segments must be a list within max_segments")

    if status == "answered":
        if not segments_raw or reason is not None:
            raise ContractViolationError("answered status requires non-empty segments and reason=None")
    else:
        if segments_raw or reason not in VALID_INSUFFICIENT_REASONS:
            raise ContractViolationError(
                "insufficient_evidence requires empty segments and valid reason"
            )

    normalized_segments: list[dict[str, Any]] = []
    total_chars = 0
    for idx, seg in enumerate(segments_raw):
        if not isinstance(seg, dict) or set(seg) != {"text", "source_ids"}:
            raise ContractViolationError(f"segments[{idx}] must contain exactly text and source_ids")
        text = seg["text"]
        source_ids = seg["source_ids"]
        if not isinstance(text, str) or not text.strip() or len(text) > max_segment_chars:
            raise ContractViolationError(f"segments[{idx}].text is empty or too long")
        try:
            text.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ContractViolationError(f"segments[{idx}].text is not valid UTF-8") from exc
        if any(unicodedata.category(ch) == "Cc" and ch not in "\n\r\t" for ch in text):
            raise ContractViolationError(f"segments[{idx}].text contains invalid control characters")
        if (
            not isinstance(source_ids, list)
            or not (1 <= len(source_ids) <= max_sources_per_segment)
            or any(type(cid) is not int or cid <= 0 for cid in source_ids)
        ):
            raise ContractViolationError(f"segments[{idx}].source_ids must be a list of positive ints")
        if any(cid not in allowed for cid in source_ids):
            raise ContractViolationError(f"segments[{idx}].source_ids references unknown citation_id")

        total_chars += len(text)
        if total_chars > max_total_chars:
            raise ContractViolationError("total answer length exceeds max_total_chars")
        normalized_segments.append(
            {"text": text, "source_ids": list(dict.fromkeys(source_ids))}
        )

    return {
        "status": status,
        "segments": normalized_segments,
        "reason": reason,
        "protocol": ANSWER_PROTOCOL_VERSION,
    }


def render_grounded_answer(
    payload: dict[str, Any],
    sources: Sequence[dict[str, Any]],
    *,
    refusal_texts: dict[str, str] | None = None,
) -> dict[str, Any]:
    """根据已校验的回答载荷由服务端渲染 ``[1][2]`` 引用标记，并过滤实际使用的来源。"""
    if not isinstance(payload, dict) or payload.get("status") not in VALID_ANSWER_STATUSES:
        raise InputInvalidError("payload must be a validated answer dict")
    texts_map = {**DEFAULT_REFUSAL_TEXTS, **(refusal_texts or {})}

    if payload["status"] == "insufficient_evidence":
        reason = payload.get("reason") or "missing_fact"
        return {
            "answer": texts_map.get(reason, DEFAULT_REFUSAL_TEXTS["missing_fact"]),
            "answer_status": "insufficient_evidence",
            "answer_reason": reason,
            "answer_segments": [],
            "answer_protocol": ANSWER_PROTOCOL_VERSION,
            "sources": [],
        }

    segments = [deepcopy(seg) for seg in payload.get("segments", [])]
    parts: list[str] = []
    for seg in segments:
        body = seg["text"].rstrip()
        sep = "\n\n" if body.endswith(("```", "~~~")) else ""
        parts.append(body + sep + "".join(f"[{cid}]" for cid in seg["source_ids"]))
    used = {cid for seg in segments for cid in seg["source_ids"]}
    return {
        "answer": "\n\n".join(parts),
        "answer_status": "answered",
        "answer_reason": None,
        "answer_segments": segments,
        "answer_protocol": ANSWER_PROTOCOL_VERSION,
        "sources": [deepcopy(src) for src in sources if src.get("citation_id") in used],
    }


# ---------------------------------------------------------------------------
# 6. Version-Bound Exact Quote Anchor Verification
# ---------------------------------------------------------------------------

COORDINATE_PROFILES = frozenset({"unicode_codepoint", "utf8_byte", "utf16_code_unit"})


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputInvalidError(f"{field} must be a non-empty string")
    return value.strip()


def _text_unit_length(text: str, profile: str) -> int:
    if profile == "unicode_codepoint":
        return len(text)
    if profile == "utf8_byte":
        return len(text.encode("utf-8"))
    return len(text.encode("utf-16-le")) // 2


def _codepoint_span_to_profile(text: str, cp_start: int, cp_end: int, profile: str) -> tuple[int, int]:
    if profile == "unicode_codepoint":
        return cp_start, cp_end
    if profile == "utf8_byte":
        start_u = len(text[:cp_start].encode("utf-8"))
        end_u = start_u + len(text[cp_start:cp_end].encode("utf-8"))
        return start_u, end_u
    start_u = len(text[:cp_start].encode("utf-16-le")) // 2
    end_u = start_u + len(text[cp_start:cp_end].encode("utf-16-le")) // 2
    return start_u, end_u


def _profile_span_to_codepoint(
    text: str,
    start: int,
    end: int,
    profile: str,
) -> tuple[int, int] | None:
    """将指定坐标体系下的半开区间 ``[start, end)`` 映射到 Unicode 码点区间；若落在多字节/代理对中间则返回 ``None``。"""
    if profile == "unicode_codepoint":
        return start, end
    if profile == "utf8_byte":
        raw = text.encode("utf-8")
        try:
            prefix_text = raw[:start].decode("utf-8")
            slice_text = raw[start:end].decode("utf-8")
        except UnicodeDecodeError:
            return None
        cp_start = len(prefix_text)
        return cp_start, cp_start + len(slice_text)
    raw = text.encode("utf-16-le")
    try:
        prefix_text = raw[: start * 2].decode("utf-16-le")
        slice_text = raw[start * 2 : end * 2].decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    cp_start = len(prefix_text)
    return cp_start, cp_start + len(slice_text)


def _context_matches(text: str, cp_start: int, cp_end: int, prefix: str | None, suffix: str | None) -> bool:
    if prefix is not None and not text[:cp_start].endswith(prefix):
        return False
    if suffix is not None and not text[cp_end:].startswith(suffix):
        return False
    return True


def check_quote_anchors(
    snapshots: Sequence[Mapping[str, Any]],
    citations: Sequence[Mapping[str, Any]],
    *,
    coordinate_profile: str = "unicode_codepoint",
    max_matches: int = 20,
) -> dict[str, Any]:
    """核验直接引文是否严格锚定在指定来源版本快照的唯一文本位置。

    输入：
        - ``snapshots``：固定版本快照序列，每项需含 ``source_id``、``version_digest``（非空字符串）与 ``text``（字符串）；
          同一 ``source_id`` 不可重复出现。
        - ``citations``：待核验引文序列，每项需含 ``source_id`` 与非空 ``quote``；可选 ``citation_id``、
          ``version_digest``、半开区间 ``start``/``end``（须成对提供）、``prefix``/``suffix`` 与 ``coordinate_profile``。
        - ``coordinate_profile``：坐标单位，支持 ``"unicode_codepoint"``（默认）、``"utf8_byte"``、``"utf16_code_unit"``，
          禁止隐式混用。
        - ``max_matches``：无显式坐标时全文精确匹配上限（正整数，默认 20）；超过上限归入 ``ambiguous``。
    输出：
        ``{"verified", "ambiguous", "missing", "version_mismatch", "unknown", "summary"}``，
        每组按输入顺序保留详细核验结果与坐标区间。
    副作用：无（纯计算，不抓取网页、不修改原文或输入、不调用模型、不做模糊匹配）。
    失败：参数类型、``coordinate_profile``、``max_matches``、重复 ``source_id`` 或非法坐标格式抛 ``InputInvalidError``。
    """
    if coordinate_profile not in COORDINATE_PROFILES:
        raise InputInvalidError(
            f"coordinate_profile must be one of {sorted(COORDINATE_PROFILES)}, got: {coordinate_profile!r}"
        )
    if type(max_matches) is not int or max_matches < 1:
        raise InputInvalidError("max_matches must be a positive integer")
    if isinstance(snapshots, (str, bytes)) or not isinstance(snapshots, Sequence):
        raise InputInvalidError("snapshots must be a sequence of mappings")
    if isinstance(citations, (str, bytes)) or not isinstance(citations, Sequence):
        raise InputInvalidError("citations must be a sequence of mappings")

    snapshot_map: dict[str, dict[str, Any]] = {}
    for idx, snap in enumerate(snapshots):
        if not isinstance(snap, Mapping):
            raise InputInvalidError(f"snapshots[{idx}] must be a mapping")
        source_id = _require_non_empty_str(snap.get("source_id"), f"snapshots[{idx}].source_id")
        version_digest = _require_non_empty_str(snap.get("version_digest"), f"snapshots[{idx}].version_digest")
        text = snap.get("text")
        if not isinstance(text, str):
            raise InputInvalidError(f"snapshots[{idx}].text must be a string")
        if source_id in snapshot_map:
            raise InputInvalidError(f"Duplicate source_id in snapshots: {source_id!r}")
        snapshot_map[source_id] = {
            "source_id": source_id,
            "version_digest": version_digest,
            "text": text,
            "unit_len": _text_unit_length(text, coordinate_profile),
        }

    verified: list[dict[str, Any]] = []
    ambiguous: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    version_mismatch: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []

    for idx, cite in enumerate(citations):
        if not isinstance(cite, Mapping):
            raise InputInvalidError(f"citations[{idx}] must be a mapping")
        raw_cid = cite.get("citation_id")
        citation_id = (
            _require_non_empty_str(raw_cid, f"citations[{idx}].citation_id")
            if raw_cid is not None
            else f"citation_{idx}"
        )
        source_id = _require_non_empty_str(cite.get("source_id"), f"citations[{idx}].source_id")
        quote = cite.get("quote")
        if not isinstance(quote, str) or not quote:
            raise InputInvalidError(f"citations[{idx}].quote must be a non-empty string")

        raw_version = cite.get("version_digest")
        if raw_version is not None and (not isinstance(raw_version, str) or not raw_version.strip()):
            raise InputInvalidError(f"citations[{idx}].version_digest must be a non-empty string or None")
        cite_version = raw_version.strip() if isinstance(raw_version, str) else None

        raw_profile = cite.get("coordinate_profile")
        if raw_profile is not None and (not isinstance(raw_profile, str) or not raw_profile.strip()):
            raise InputInvalidError(f"citations[{idx}].coordinate_profile must be a non-empty string or None")
        cite_profile = raw_profile.strip() if isinstance(raw_profile, str) else None

        prefix = cite.get("prefix")
        if prefix is not None and not isinstance(prefix, str):
            raise InputInvalidError(f"citations[{idx}].prefix must be a string or None")
        suffix = cite.get("suffix")
        if suffix is not None and not isinstance(suffix, str):
            raise InputInvalidError(f"citations[{idx}].suffix must be a string or None")

        start = cite.get("start")
        end = cite.get("end")
        if (start is None) != (end is None):
            raise InputInvalidError(f"citations[{idx}] must provide both start and end or neither")
        if start is not None:
            if type(start) is not int or type(end) is not int or start < 0 or end <= start:
                raise InputInvalidError(
                    f"citations[{idx}] start/end must be integers with 0 <= start < end"
                )

        base_record = {
            "citation_id": citation_id,
            "source_id": source_id,
            "version_digest": cite_version,
            "quote": quote,
            "coordinate_profile": coordinate_profile,
        }

        if cite_profile is not None and cite_profile != coordinate_profile:
            unknown.append(
                {
                    **base_record,
                    "reason": "coordinate_profile_mismatch",
                    "citation_coordinate_profile": cite_profile,
                }
            )
            continue

        if cite_version is None:
            unknown.append({**base_record, "reason": "missing_version_digest"})
            continue

        snap = snapshot_map.get(source_id)
        if snap is None:
            unknown.append({**base_record, "reason": "missing_snapshot"})
            continue

        if snap["version_digest"] != cite_version:
            version_mismatch.append(
                {
                    **base_record,
                    "reason": "version_digest_mismatch",
                    "snapshot_version_digest": snap["version_digest"],
                }
            )
            continue

        text: str = snap["text"]
        if start is not None and end is not None:
            if end > snap["unit_len"]:
                missing.append(
                    {
                        **base_record,
                        "start": start,
                        "end": end,
                        "reason": "span_out_of_bounds",
                    }
                )
                continue
            cp_span = _profile_span_to_codepoint(text, start, end, coordinate_profile)
            if cp_span is None:
                missing.append(
                    {
                        **base_record,
                        "start": start,
                        "end": end,
                        "reason": "invalid_coordinate_boundary",
                    }
                )
                continue
            cp_start, cp_end = cp_span
            if text[cp_start:cp_end] != quote:
                missing.append(
                    {
                        **base_record,
                        "start": start,
                        "end": end,
                        "reason": "quote_mismatch_at_span",
                    }
                )
                continue
            if not _context_matches(text, cp_start, cp_end, prefix, suffix):
                missing.append(
                    {
                        **base_record,
                        "start": start,
                        "end": end,
                        "reason": "context_mismatch_at_span",
                    }
                )
                continue
            verified.append(
                {
                    **base_record,
                    "start": start,
                    "end": end,
                    "match_mode": "explicit_span",
                }
            )
            continue

        # 无显式坐标：全文严格匹配并用前后文消歧
        raw_hits: list[tuple[int, int]] = []
        search_from = 0
        truncated = False
        while True:
            pos = text.find(quote, search_from)
            if pos == -1:
                break
            if len(raw_hits) >= max_matches:
                truncated = True
                break
            raw_hits.append((pos, pos + len(quote)))
            search_from = pos + 1

        if not raw_hits:
            missing.append({**base_record, "reason": "quote_not_found"})
            continue

        if truncated:
            ambiguous.append(
                {
                    **base_record,
                    "reason": "match_limit_exceeded",
                    "match_count": len(raw_hits),
                    "truncated": True,
                }
            )
            continue

        has_context = prefix is not None or suffix is not None
        filtered = (
            [hit for hit in raw_hits if _context_matches(text, hit[0], hit[1], prefix, suffix)]
            if has_context
            else raw_hits
        )

        if not filtered:
            missing.append({**base_record, "reason": "context_mismatch"})
            continue

        if len(filtered) == 1:
            cp_start, cp_end = filtered[0]
            u_start, u_end = _codepoint_span_to_profile(text, cp_start, cp_end, coordinate_profile)
            mode = "disambiguated_by_context" if len(raw_hits) > 1 else "exact_quote"
            verified.append(
                {
                    **base_record,
                    "start": u_start,
                    "end": u_end,
                    "match_mode": mode,
                }
            )
            continue

        candidate_spans = [
            list(_codepoint_span_to_profile(text, s, e, coordinate_profile))
            for s, e in filtered
        ]
        ambiguous.append(
            {
                **base_record,
                "reason": "multiple_matches_after_context" if has_context else "multiple_matches",
                "match_count": len(filtered),
                "truncated": False,
                "candidate_spans": candidate_spans,
            }
        )

    total = len(citations)
    return {
        "verified": verified,
        "ambiguous": ambiguous,
        "missing": missing,
        "version_mismatch": version_mismatch,
        "unknown": unknown,
        "summary": {
            "total": total,
            "verified": len(verified),
            "ambiguous": len(ambiguous),
            "missing": len(missing),
            "version_mismatch": len(version_mismatch),
            "unknown": len(unknown),
            "coordinate_profile": coordinate_profile,
            "all_verified": total > 0 and len(verified) == total,
        },
    }
