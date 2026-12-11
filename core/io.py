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
