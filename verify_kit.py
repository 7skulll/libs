"""libs/verify_kit.py — 测试报告回归与发布产物验证（仅依赖标准库与 libs.core）。

提供：
1. ``parse_junit_cases``：安全解析 pytest / Maven Surefire 等 JUnit XML 报告为标准用例记录；
2. ``diff_test_runs``：对比基线与当前测试运行，明确区分新增失败、恢复、持续失败、新增跳过、未运行与不可比用例；
3. ``check_artifact_manifest`` / ``diff_artifact_manifests``：校验发布包成员契约并对比成员变化。
"""
from __future__ import annotations

from collections.abc import Mapping
from fnmatch import fnmatchcase
import re
import xml.etree.ElementTree as ET
from typing import Any, Sequence, TypedDict

from libs.core.errors import BudgetExceededError, InputInvalidError

MAX_JUNIT_BYTES = 10 * 1024 * 1024  # 10 MiB
TEST_OUTCOMES = frozenset({"passed", "failed", "error", "skipped"})
_FAILING_OUTCOMES = frozenset({"failed", "error"})


class _ArtifactPath(TypedDict):
    path: str


class ArtifactMember(_ArtifactPath, total=False):
    """发布产物中的文件成员，``path`` 必填，``sha256`` 可省略。"""

    sha256: str | None


def _validate_artifact_path(value: object, label: str) -> str:
    if (
        not isinstance(value, str)
        or any(char in value for char in ("\\", "\x00"))
        or re.match(r"^[a-zA-Z]:", value)
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise InputInvalidError(f"{label} must be a canonical relative POSIX path or pattern")
    return value


def _artifact_patterns(patterns: Sequence[str], label: str) -> list[str]:
    if not isinstance(patterns, Sequence) or isinstance(patterns, (str, bytes, bytearray)):
        raise InputInvalidError(f"{label} must be a sequence of path patterns")
    return sorted({_validate_artifact_path(pattern, label) for pattern in patterns})


def _index_artifact_members(
    members: Sequence[ArtifactMember], label: str,
) -> tuple[dict[str, str | None], set[str]]:
    if not isinstance(members, Sequence) or isinstance(members, (str, bytes, bytearray)):
        raise InputInvalidError(f"{label} must be a sequence of artifact members")
    indexed: dict[str, str | None] = {}
    duplicates: set[str] = set()
    for index, member in enumerate(members):
        field = f"{label}[{index}]"
        if not isinstance(member, Mapping):
            raise InputInvalidError(f"{field} must be an artifact member mapping")
        path = _validate_artifact_path(member.get("path"), f"{field}.path")
        digest = member.get("sha256")
        if digest is not None and (
            not isinstance(digest, str) or re.fullmatch(r"[0-9a-fA-F]{64}", digest) is None
        ):
            raise InputInvalidError(f"{field}.sha256 must be a 64-digit hexadecimal string or None")
        if path in indexed:
            duplicates.add(path)
        indexed[path] = digest.lower() if digest is not None else None
    return indexed, duplicates


def check_artifact_manifest(
    members: Sequence[ArtifactMember],
    *,
    required: Sequence[str] = (),
    allowed: Sequence[str] | None = None,
    excluded: Sequence[str] = (),
) -> dict[str, Any]:
    """校验发布产物的文件路径契约。模式按大小写匹配整个相对路径，``*`` 可跨目录。

    每条 ``required`` 至少匹配一个未被禁止的成员，并隐式允许该成员。``allowed=None``
    允许额外成员，空序列只允许必需成员。``excluded`` 优先于允许和必需规则。
    返回排序后的 ``missing``（模式）、``unexpected`` 和 ``forbidden``（路径），以及
    ``diagnostics.duplicate_paths``。非法成员或规则抛出 ``InputInvalidError``。无 I/O。
    """
    paths, duplicates = _index_artifact_members(members, "members")
    required_patterns = _artifact_patterns(required, "required")
    allowed_patterns = None if allowed is None else _artifact_patterns(allowed, "allowed")
    excluded_patterns = _artifact_patterns(excluded, "excluded")
    forbidden: list[str] = []
    unexpected: list[str] = []
    matched_required: set[str] = set()
    for path in sorted(paths):
        if any(fnmatchcase(path, pattern) for pattern in excluded_patterns):
            forbidden.append(path)
            continue
        matching = {pattern for pattern in required_patterns if fnmatchcase(path, pattern)}
        matched_required.update(matching)
        if not matching and allowed_patterns is not None and not any(
            fnmatchcase(path, pattern) for pattern in allowed_patterns
        ):
            unexpected.append(path)
    return {
        "missing": sorted(set(required_patterns) - matched_required),
        "unexpected": unexpected,
        "forbidden": forbidden,
        "diagnostics": {"duplicate_paths": sorted(duplicates)},
    }


def diff_artifact_manifests(
    previous: Sequence[ArtifactMember], current: Sequence[ArtifactMember],
) -> dict[str, Any]:
    """按精确路径对比两份完整的发布产物成员清单，不读文件。

    ``added``、``removed`` 和 ``changed`` 返回排序后的路径。共同路径缺 SHA-256，
    或任一侧的路径重复时，按路径列入 ``incomparable`` 并附带原因。新增和删除无需哈希。
    非法成员抛出 ``InputInvalidError``。
    """
    old, old_duplicates = _index_artifact_members(previous, "previous")
    new, new_duplicates = _index_artifact_members(current, "current")
    duplicates = old_duplicates | new_duplicates
    incomparable: list[dict[str, Any]] = []
    changed: list[str] = []
    for path in sorted((old.keys() & new.keys()) | duplicates):
        reasons = []
        if path in duplicates:
            if path in old_duplicates:
                reasons.append("duplicate_path_in_previous")
            if path in new_duplicates:
                reasons.append("duplicate_path_in_current")
        elif old[path] is None or new[path] is None:
            reasons.append("missing_sha256")
        elif old[path] != new[path]:
            changed.append(path)
        if reasons:
            incomparable.append({"path": path, "reasons": reasons})
    return {
        "added": sorted(new.keys() - old.keys() - duplicates),
        "removed": sorted(old.keys() - new.keys() - duplicates),
        "changed": changed,
        "incomparable": incomparable,
    }


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _parse_duration(raw: str | None) -> float | None:
    if raw is None or not str(raw).strip():
        return None
    try:
        val = float(str(raw).strip().replace(",", ""))
    except ValueError:
        return None
    return val if val >= 0 else None


def _extract_outcome_and_message(elem: ET.Element) -> tuple[str, str | None]:
    for child in elem:
        tag = _local_tag(child.tag).lower()
        if tag == "error":
            msg = (child.attrib.get("message") or child.text or "").strip() or None
            return "error", msg
        if tag == "failure":
            msg = (child.attrib.get("message") or child.text or "").strip() or None
            return "failed", msg
        if tag == "skipped":
            msg = (child.attrib.get("message") or child.text or "").strip() or None
            return "skipped", msg
    return "passed", None


def _iter_suite_cases(
    node: ET.Element,
    *,
    inherited_suite: str | None = None,
) -> list[tuple[str | None, ET.Element]]:
    tag = _local_tag(node.tag).lower()
    out: list[tuple[str | None, ET.Element]] = []
    if tag == "testsuite":
        suite_name = (node.attrib.get("name") or "").strip() or inherited_suite
        for child in node:
            ctag = _local_tag(child.tag).lower()
            if ctag == "testcase":
                out.append((suite_name, child))
            elif ctag == "testsuite":
                out.extend(_iter_suite_cases(child, inherited_suite=suite_name))
    elif tag == "testsuites":
        for child in node:
            if _local_tag(child.tag).lower() in ("testsuite", "testsuites"):
                out.extend(_iter_suite_cases(child, inherited_suite=inherited_suite))
    return out


def parse_junit_cases(
    xml_bytes: bytes | str,
    *,
    producer: str = "generic",
    run_scope: str | None = None,
    max_bytes: int = MAX_JUNIT_BYTES,
) -> dict[str, Any]:
    """解析 JUnit XML（兼容 pytest、Maven Surefire 等）为标准化用例列表与诊断信息。

    输入：JUnit XML 字节串或 UTF-8 字符串，可选 ``producer`` 与 ``run_scope`` 标签。
    输出：``{producer, run_scope, cases, summary, diagnostics}``；每条用例含稳定 ``case_key``
    （``classname::name`` 或 ``name``）、``outcome``（``passed/failed/error/skipped``）、
    ``duration_seconds``、``suite``、``message``。重复键记录于 ``diagnostics["duplicate_keys"]``。
    失败：超过 ``max_bytes`` 抛 ``BudgetExceededError``；包含 DOCTYPE/ENTITY、XML 损坏或根节点非
    ``testsuite``/``testsuites`` 时抛 ``InputInvalidError``。
    副作用：无（纯计算，不读文件、不联网、不执行测试）。
    """
    if isinstance(xml_bytes, str):
        raw_bytes = xml_bytes.encode("utf-8")
    elif isinstance(xml_bytes, (bytes, bytearray)):
        raw_bytes = bytes(xml_bytes)
    else:
        raise InputInvalidError(f"xml_bytes must be bytes or str, got: {type(xml_bytes).__name__}")

    if len(raw_bytes) > max_bytes:
        raise BudgetExceededError(
            f"JUnit XML payload ({len(raw_bytes)} bytes) exceeds max_bytes ({max_bytes})"
        )
    if not raw_bytes.strip():
        raise InputInvalidError("JUnit XML payload must not be empty")

    lowered_head = raw_bytes[:4096].lower()
    if b"<!doctype" in lowered_head or b"<!entity" in lowered_head:
        raise InputInvalidError("DOCTYPE and ENTITY declarations are not allowed in JUnit XML")

    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as exc:
        raise InputInvalidError(f"Invalid JUnit XML: {exc}") from exc

    root_tag = _local_tag(root.tag).lower()
    if root_tag not in ("testsuite", "testsuites"):
        raise InputInvalidError(f"Expected root tag <testsuite> or <testsuites>, got <{root.tag}>")

    cases: list[dict[str, Any]] = []
    seen_counts: dict[str, int] = {}
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}

    for suite_name, tc in _iter_suite_cases(root):
        classname = (tc.attrib.get("classname") or "").strip()
        name = (tc.attrib.get("name") or "").strip()
        if not name and not classname:
            raise InputInvalidError("Found <testcase> missing both classname and name attributes")
        case_key = f"{classname}::{name}" if classname and name else (name or classname)
        seen_counts[case_key] = seen_counts.get(case_key, 0) + 1
        outcome, message = _extract_outcome_and_message(tc)
        counts[outcome] += 1
        cases.append(
            {
                "case_key": case_key,
                "suite": suite_name,
                "classname": classname or None,
                "name": name or None,
                "outcome": outcome,
                "duration_seconds": _parse_duration(tc.attrib.get("time")),
                "message": message,
            }
        )

    duplicate_keys = sorted(k for k, cnt in seen_counts.items() if cnt > 1)
    return {
        "producer": producer,
        "run_scope": run_scope,
        "cases": cases,
        "summary": {
            "total": len(cases),
            **counts,
        },
        "diagnostics": {
            "duplicate_keys": duplicate_keys,
            "empty_report": len(cases) == 0,
        },
    }


def _extract_case_list(
    run: dict[str, Any] | Sequence[dict[str, Any]],
    label: str,
) -> list[dict[str, Any]]:
    if isinstance(run, dict):
        cases = run.get("cases")
        if not isinstance(cases, list):
            raise InputInvalidError(f"{label} dict must contain a 'cases' list")
        return cases
    if isinstance(run, Sequence) and not isinstance(run, (str, bytes)):
        return list(run)
    raise InputInvalidError(f"{label} must be a parse_junit_cases result dict or list of cases")


def _index_cases(
    cases: Sequence[dict[str, Any]],
    label: str,
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    indexed: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for idx, item in enumerate(cases):
        if not isinstance(item, dict):
            raise InputInvalidError(f"{label}[{idx}] must be a dict")
        key = item.get("case_key")
        if not isinstance(key, str) or not key.strip():
            raise InputInvalidError(f"{label}[{idx}] missing non-empty 'case_key'")
        key = key.strip()
        outcome = item.get("outcome")
        if outcome not in TEST_OUTCOMES:
            raise InputInvalidError(
                f"{label}[{idx}] has invalid outcome {outcome!r}; expected one of {sorted(TEST_OUTCOMES)}"
            )
        if key in indexed:
            duplicates.add(key)
        else:
            indexed[key] = item
    for dup in duplicates:
        indexed.pop(dup, None)
    return indexed, duplicates


def diff_test_runs(
    baseline: dict[str, Any] | Sequence[dict[str, Any]],
    current: dict[str, Any] | Sequence[dict[str, Any]],
    *,
    expected_scope: Sequence[str] | None = None,
) -> dict[str, Any]:
    """按精确 ``case_key`` 对比基线与当前测试运行，显式识别未运行与不可比用例。

    输入：``parse_junit_cases()`` 返回值或标准化用例字典列表；可选 ``expected_scope``（必须运行的
    ``case_key`` 列表）。不靠模糊名称匹配；任何一侧存在重复键时归入 ``incomparable``。
    输出：含 ``new_failures``、``recovered``、``persistent_failures``、``newly_skipped``、
    ``not_run``、``incomparable``、``new_passes`` 与 ``summary`` 的字典。
    副作用：无（纯计算）。
    """
    base_map, base_dups = _index_cases(_extract_case_list(baseline, "baseline"), "baseline")
    curr_map, curr_dups = _index_cases(_extract_case_list(current, "current"), "current")

    incomparable: list[dict[str, Any]] = []
    excluded_keys = base_dups | curr_dups
    for key in sorted(excluded_keys):
        reasons: list[str] = []
        if key in base_dups:
            reasons.append("duplicate_key_in_baseline")
        if key in curr_dups:
            reasons.append("duplicate_key_in_current")
        incomparable.append({"case_key": key, "reasons": reasons})

    expected_set = {str(k).strip() for k in (expected_scope or ()) if str(k).strip()}
    all_keys = sorted((set(base_map) | set(curr_map) | expected_set) - excluded_keys)

    new_failures: list[dict[str, Any]] = []
    recovered: list[dict[str, Any]] = []
    persistent_failures: list[dict[str, Any]] = []
    newly_skipped: list[dict[str, Any]] = []
    not_run: list[dict[str, Any]] = []
    new_passes: list[dict[str, Any]] = []

    for key in all_keys:
        b = base_map.get(key)
        c = curr_map.get(key)
        if c is None:
            not_run.append(
                {
                    "case_key": key,
                    "baseline_outcome": b["outcome"] if b else None,
                    "in_expected_scope": key in expected_set,
                }
            )
            continue

        c_out = c["outcome"]
        if b is None:
            if c_out in _FAILING_OUTCOMES:
                new_failures.append(
                    {
                        "case_key": key,
                        "baseline_outcome": None,
                        "current_outcome": c_out,
                        "message": c.get("message"),
                    }
                )
            elif c_out == "passed":
                new_passes.append({"case_key": key, "current_outcome": c_out})
            elif c_out == "skipped":
                newly_skipped.append(
                    {
                        "case_key": key,
                        "baseline_outcome": None,
                        "current_outcome": c_out,
                        "message": c.get("message"),
                    }
                )
            continue

        b_out = b["outcome"]
        b_fail = b_out in _FAILING_OUTCOMES
        c_fail = c_out in _FAILING_OUTCOMES

        if not b_fail and c_fail:
            new_failures.append(
                {
                    "case_key": key,
                    "baseline_outcome": b_out,
                    "current_outcome": c_out,
                    "message": c.get("message"),
                }
            )
        elif b_fail and c_out == "passed":
            recovered.append(
                {
                    "case_key": key,
                    "baseline_outcome": b_out,
                    "current_outcome": c_out,
                }
            )
        elif b_fail and c_fail:
            persistent_failures.append(
                {
                    "case_key": key,
                    "baseline_outcome": b_out,
                    "current_outcome": c_out,
                    "message": c.get("message"),
                }
            )
        elif b_out != "skipped" and c_out == "skipped":
            newly_skipped.append(
                {
                    "case_key": key,
                    "baseline_outcome": b_out,
                    "current_outcome": c_out,
                    "message": c.get("message"),
                }
            )

    return {
        "new_failures": new_failures,
        "recovered": recovered,
        "persistent_failures": persistent_failures,
        "newly_skipped": newly_skipped,
        "not_run": not_run,
        "incomparable": incomparable,
        "new_passes": new_passes,
        "summary": {
            "new_failure_count": len(new_failures),
            "recovered_count": len(recovered),
            "persistent_failure_count": len(persistent_failures),
            "newly_skipped_count": len(newly_skipped),
            "not_run_count": len(not_run),
            "incomparable_count": len(incomparable),
            "new_pass_count": len(new_passes),
            "has_regression": bool(new_failures or not_run),
        },
    }


__all__ = [
    "MAX_JUNIT_BYTES",
    "TEST_OUTCOMES",
    "parse_junit_cases",
    "diff_test_runs",
    "ArtifactMember",
    "check_artifact_manifest",
    "diff_artifact_manifests",
]
