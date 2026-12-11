"""libs/core/io.py — 原子 JSON 落盘、Schema 校验与内置 checks 执行器。"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
from typing import Any

from libs.core.errors import ContractViolationError, InputInvalidError, ScaffoldError

VALID_STATUSES = ("ok", "degraded", "failed")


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
    error_cls: type[ScaffoldError] = InputInvalidError,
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


def make_envelope(
    status: str,
    artifacts: list[str] | None = None,
    evidence: dict[str, Any] | None = None,
    error: dict[str, str] | None = None,
) -> dict[str, Any]:
    """构造 Scaffold v2.3 唯一标准返回包。"""
    if status not in VALID_STATUSES:
        raise ContractViolationError(f"invalid status: {status}")
    return {
        "status": status,
        "artifacts": list(artifacts or []),
        "evidence": dict(evidence or {}),
        "error": error,
    }


def run_scaffold_checks(
    checks_dir: pathlib.Path | str,
    *,
    skip_idempotent: bool = True,
) -> list[dict[str, Any]]:
    """依次运行 checks/c*.py 并收集单行 JSON 质检结果。

    默认跳过 c004* 防止 run.py -> c004 -> run.py 无限递归；
    L2 验收时由外部显式执行 c004_idempotent.py。
    """
    cdir = pathlib.Path(checks_dir)
    results: list[dict[str, Any]] = []
    for chk in sorted(cdir.glob("c*.py")):
        if skip_idempotent and chk.name.startswith("c004"):
            continue
        res = subprocess.run([sys.executable, str(chk)], capture_output=True, text=True)
        raw_out = res.stdout.strip()
        if raw_out:
            try:
                parsed = json.loads(raw_out.splitlines()[-1])
            except json.JSONDecodeError:
                parsed = {
                    "check": chk.stem,
                    "ok": False,
                    "detail": {"bad_fields": [f"invalid check json output: {raw_out[:200]}"]},
                }
        else:
            parsed = {
                "check": chk.stem,
                "ok": False,
                "detail": {"bad_fields": [f"empty stdout (rc={res.returncode}): {res.stderr.strip()[:200]}"]},
            }
        results.append(parsed)
    return results
