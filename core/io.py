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
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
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
