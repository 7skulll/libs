"""UTF-8 文件读写、原子落盘与 JSON Schema 校验。"""
from __future__ import annotations

import json
import os
import pathlib
import tempfile
from typing import Any

from libs.core.errors import ContractViolationError, InputInvalidError, LibraryError


def read_json(path: pathlib.Path | str) -> Any:
    """读取 UTF-8 JSON 文件；文件缺失或格式错误抛出 InputInvalidError。

    Example:
        data = read_json("input.json")
    """
    p = pathlib.Path(path)
    if not p.exists():
        raise InputInvalidError(f"file not found: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InputInvalidError(f"invalid JSON in {p}: {exc}") from exc


def write_json(path: pathlib.Path | str, data: Any) -> pathlib.Path:
    """原子写 JSON（先写同目录 .tmp 再 os.replace），防止半成品落盘。

    Example:
        write_json("out/items.json", {"items": []})
    """
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    return write_text(path, text)


def write_text(path: pathlib.Path | str, text: str) -> pathlib.Path:
    """原子写入 UTF-8 文本，按调用方传入的文本保留结尾换行。"""
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", suffix=".tmp", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, p)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return p


def append_jsonl(path: pathlib.Path | str, record: dict[str, Any]) -> pathlib.Path:
    """向 UTF-8 JSONL 文件追加单条结构化记录（自动创建父目录）。

    输入：``path`` 为目标文件路径，``record`` 为可 JSON 序列化的字典。
    输出：写入后的 ``Path``。
    副作用：追加写入文件并 flush。
    失败：``record`` 不是 dict 或无法序列化时抛出 ``InputInvalidError``。
    """
    if not isinstance(record, dict):
        raise InputInvalidError("jsonl record must be a dict")
    try:
        line = json.dumps(record, ensure_ascii=False) + "\n"
    except (TypeError, ValueError) as exc:
        raise InputInvalidError(f"jsonl record is not JSON-serializable: {exc}") from exc
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
    return p


def read_jsonl(path: pathlib.Path | str) -> list[dict[str, Any]]:
    """读取 UTF-8 JSONL 文件并返回记录列表；文件不存在时返回空列表。

    输入：``path`` 为 JSONL 文件路径。
    输出：按行顺序排列的字典列表；忽略纯空行。
    副作用：只读文件。
    失败：任一非空行不是合法 JSON 对象时抛出 ``InputInvalidError``（含行号）。
    """
    p = pathlib.Path(path)
    if not p.exists():
        return []
    records: list[dict[str, Any]] = []
    for lineno, raw in enumerate(p.read_text(encoding="utf-8").splitlines(), start=1):
        text = raw.strip()
        if not text:
            continue
        try:
            item = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InputInvalidError(f"invalid JSONL in {p}:{lineno}: {exc}") from exc
        if not isinstance(item, dict):
            raise InputInvalidError(f"expected JSON object in {p}:{lineno}")
        records.append(item)
    return records


def validate_json_schema(
    data: Any,
    schema: dict[str, Any],
    error_cls: type[LibraryError] = InputInvalidError,
) -> None:
    """用 Draft 2020-12 校验数据，失败时抛出指定语义异常并附带字段路径。"""
    try:
        import jsonschema
    except ImportError as exc:
        raise ContractViolationError(f"jsonschema library is required: {exc}") from exc

    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        field_path = ".".join(str(part) for part in first.absolute_path) or "$"
        raise error_cls(f"{field_path}: {first.message}")
