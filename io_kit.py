"""libs/io_kit.py — 统一语义异常、安全文件读写与契约校验基础。

只提供底层 I/O 与契约零件；不写业务逻辑，不直接读取 input.json。
"""
from __future__ import annotations

import json
import pathlib
from typing import Any

VALID_STATUSES = ("ok", "degraded", "failed")


class ScaffoldError(Exception):
    """Base semantic error with a fixed Scaffold v1.1 error code."""

    code: str = "CONTRACT_VIOLATION"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class InputInvalid(ScaffoldError):
    code = "INPUT_INVALID"


class SourceUnavailable(ScaffoldError):
    code = "SOURCE_UNAVAILABLE"


class ContractViolation(ScaffoldError):
    code = "CONTRACT_VIOLATION"


class BudgetExceeded(ScaffoldError):
    code = "BUDGET_EXCEEDED"


def read_json(path: pathlib.Path | str) -> Any:
    p = pathlib.Path(path)
    if not p.exists():
        raise InputInvalid(f"file not found: {p}")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise InputInvalid(f"invalid JSON in {p}: {exc}") from exc


def write_json(path: pathlib.Path | str, data: Any) -> pathlib.Path:
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    p.write_text(text, encoding="utf-8")
    return p


def validate_json_schema(
    data: Any,
    schema: dict[str, Any],
    error_cls: type[ScaffoldError] = InputInvalid,
) -> None:
    """Validate data against a JSON Schema, raising the given semantic exception."""
    try:
        import jsonschema
    except ImportError as exc:
        raise ContractViolation(f"jsonschema library is required: {exc}") from exc

    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    if errors:
        first = errors[0]
        field_path = ".".join(str(part) for part in first.absolute_path) or "$"
        raise error_cls(f"{field_path}: {first.message}")


def make_envelope(
    status: str,
    artifacts: list[str] | None = None,
    evidence: dict[str, Any] | None = None,
    error: dict[str, str] | None = None,
) -> dict[str, Any]:
    if status not in VALID_STATUSES:
        raise ContractViolation(f"invalid status: {status}")
    return {
        "status": status,
        "artifacts": list(artifacts or []),
        "evidence": dict(evidence or {}),
        "error": error,
    }
