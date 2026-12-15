"""libs/verify_kit.py — 测试报告回归与发布产物验证（仅依赖标准库与 libs.core）。

提供：
1. ``parse_junit_cases``：安全解析 pytest / Maven Surefire 等 JUnit XML 报告为标准用例记录；
2. ``diff_test_runs``：对比基线与当前测试运行，明确区分新增失败、恢复、持续失败、新增跳过、未运行与不可比用例；
3. ``summarize_test_attempts``：在单次运行内按显式尝试号归并重复记录，保留首败与终态证据；
4. ``check_artifact_manifest`` / ``diff_artifact_manifests``：校验发布包成员契约并对比成员变化。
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
ATTEMPT_POLICIES = frozenset({"terminal_attempt", "any_failure"})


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


def _normalize_attempt_record(record: Any, index: int) -> dict[str, Any]:
    field = f"records[{index}]"
    if not isinstance(record, Mapping):
        raise InputInvalidError(f"{field} must be a mapping")
    case_key = record.get("case_key")
    if not isinstance(case_key, str) or not case_key.strip():
        raise InputInvalidError(f"{field} missing non-empty 'case_key'")
    outcome = record.get("outcome")
    if outcome not in TEST_OUTCOMES:
        raise InputInvalidError(
            f"{field} has invalid outcome {outcome!r}; expected one of {sorted(TEST_OUTCOMES)}"
        )
    attempt = record.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1:
        raise InputInvalidError(f"{field}.attempt must be an integer >= 1")
    run_id = record.get("run_id", "")
    if not isinstance(run_id, str):
        raise InputInvalidError(f"{field}.run_id must be a string")
    shard_id = record.get("shard_id", "")
    if not isinstance(shard_id, str):
        raise InputInvalidError(f"{field}.shard_id must be a string")
    terminal = record.get("terminal", True)
    if not isinstance(terminal, bool):
        raise InputInvalidError(f"{field}.terminal must be a bool")
    message = record.get("message")
    if message is not None and not isinstance(message, str):
        raise InputInvalidError(f"{field}.message must be a string or None")
    return {
        "case_key": case_key.strip(),
        "run_id": run_id.strip(),
        "shard_id": shard_id.strip(),
        "attempt": attempt,
        "outcome": outcome,
        "message": message,
        "terminal": terminal,
    }


def _attempt_evidence(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": record["run_id"],
        "shard_id": record["shard_id"],
        "attempt": record["attempt"],
        "outcome": record["outcome"],
        "message": record["message"],
    }


def _attempt_sort_key(record: dict[str, Any]) -> tuple[int, str, str]:
    return (record["attempt"], record["run_id"], record["shard_id"])


def summarize_test_attempts(
    records: Sequence[dict[str, Any]],
    *,
    expected_runs: Mapping[str, int] | None = None,
    policy: str = "terminal_attempt",
) -> dict[str, Any]:
    """在单次运行内按显式尝试号归并同一用例的多次尝试，保留首败与终态证据。

    输入：``records`` 为标准化尝试记录序列，每条含 ``case_key``、``attempt``（>= 1 的整数）、
    ``outcome``（``passed/failed/error/skipped``），可选 ``run_id``、``shard_id``（缺省视为同一次运行、
    同一分片）、``message``、``terminal``（缺省 ``True``；``False`` 表示该次尝试尚未收尾）。
    ``expected_runs`` 为 ``case_key -> 预期运行数``（``run_id``/``shard_id`` 组合数），用于识别缺失运行。
    ``policy`` 决定终态判定：``terminal_attempt`` 以每个运行分组的最大尝试号为终态，
    ``any_failure`` 则任一次失败即判失败（不允许重试掩盖首败）。

    输出：``{clean_pass, passed_on_retry, failed, skipped, incomplete, diagnostics, summary}``。
    前四个分组按 ``case_key`` 升序，每条附 ``observed_runs``、``expected_runs``、``missing_runs``、
    ``attempt_count``、``first_failure``（最早失败尝试的证据或 ``None``）、``terminals``（各运行分组终态证据）
    与 ``reasons``。``incomplete`` 收录证据不足的用例：同一 ``(case_key, run_id, shard_id, attempt)``
    出现内容不一致的重复、缺少终态记录、运行数不足预期或完全没有记录。
    ``diagnostics`` 含 ``policy``、``conflicting_duplicates``（冲突重复的完整证据）与
    ``collapsed_duplicates``（内容一致而已合并的重复标识）。结果只由记录内容决定，与到达顺序无关。

    失败：记录不是映射、缺少 ``case_key``/``attempt``、``outcome`` 非法、``expected_runs`` 值不是
    正整数或 ``policy`` 未知时抛 ``InputInvalidError``。空 ``records`` 是有效输入，返回空分组。
    副作用：无（纯计算，不读文件、不启动测试、不触发重试）。
    """
    if isinstance(records, (str, bytes, bytearray)) or not isinstance(records, Sequence):
        raise InputInvalidError("records must be a sequence of attempt records")
    if policy not in ATTEMPT_POLICIES:
        raise InputInvalidError(
            f"Unknown policy {policy!r}; expected one of {sorted(ATTEMPT_POLICIES)}"
        )
    if expected_runs is not None:
        if not isinstance(expected_runs, Mapping):
            raise InputInvalidError("expected_runs must be a mapping of case_key to positive int")
        for key, value in expected_runs.items():
            if not isinstance(key, str) or not key.strip():
                raise InputInvalidError("expected_runs keys must be non-empty strings")
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise InputInvalidError(
                    f"expected_runs[{key!r}] must be an integer >= 1, got: {value!r}"
                )

    by_case: dict[str, dict[tuple[str, str, int], list[dict[str, Any]]]] = {}
    for index, raw in enumerate(records):
        record = _normalize_attempt_record(raw, index)
        identity = (record["run_id"], record["shard_id"], record["attempt"])
        by_case.setdefault(record["case_key"], {}).setdefault(identity, []).append(record)

    buckets: dict[str, list[dict[str, Any]]] = {
        "clean_pass": [], "passed_on_retry": [], "failed": [], "skipped": [], "incomplete": [],
    }
    conflicting: list[dict[str, Any]] = []
    collapsed: list[dict[str, Any]] = []

    for case_key in sorted(set(by_case) | set(expected_runs or {})):
        expected = (expected_runs or {}).get(case_key)
        identities = by_case.get(case_key, {})
        case_conflicts: list[dict[str, Any]] = []
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        attempt_count = 0
        for identity in sorted(identities):
            dupes = identities[identity]
            signatures = {
                (r["outcome"], r["message"], r["terminal"]) for r in dupes
            }
            if len(signatures) > 1:
                entry = {
                    "case_key": case_key,
                    "run_id": identity[0],
                    "shard_id": identity[1],
                    "attempt": identity[2],
                    "records": [_attempt_evidence(r) for r in sorted(dupes, key=_attempt_sort_key)],
                }
                case_conflicts.append(entry)
                conflicting.append(entry)
                continue
            if len(dupes) > 1:
                collapsed.append({
                    "case_key": case_key,
                    "run_id": identity[0],
                    "shard_id": identity[1],
                    "attempt": identity[2],
                    "copies": len(dupes),
                })
            record = dupes[0]
            attempt_count += 1
            groups.setdefault((identity[0], identity[1]), []).append(record)

        observed_runs = len(groups)
        missing_runs = max(0, expected - observed_runs) if expected is not None else 0
        all_records = sorted(
            (r for group in groups.values() for r in group), key=_attempt_sort_key
        )
        first_failure = next(
            (r for r in all_records if r["outcome"] in _FAILING_OUTCOMES), None
        )
        terminals: list[dict[str, Any]] = []
        groups_without_terminal: list[dict[str, str]] = []
        for group_key in sorted(groups):
            terminal_records = [r for r in groups[group_key] if r["terminal"]]
            if not terminal_records:
                groups_without_terminal.append({"run_id": group_key[0], "shard_id": group_key[1]})
                continue
            terminals.append(_attempt_evidence(max(terminal_records, key=_attempt_sort_key)))

        reasons: list[str] = []
        if not identities:
            reasons.append("no_records")
        if case_conflicts:
            reasons.append("conflicting_duplicates")
        if groups_without_terminal:
            reasons.append("missing_terminal")
        if missing_runs:
            reasons.append("missing_runs")

        entry = {
            "case_key": case_key,
            "observed_runs": observed_runs,
            "expected_runs": expected,
            "missing_runs": missing_runs,
            "attempt_count": attempt_count,
            "first_failure": _attempt_evidence(first_failure) if first_failure else None,
            "terminals": terminals,
            "reasons": reasons,
        }
        if reasons:
            if groups_without_terminal:
                entry["groups_without_terminal"] = groups_without_terminal
            buckets["incomplete"].append(entry)
            continue

        has_failure = first_failure is not None
        terminal_outcomes = {t["outcome"] for t in terminals}
        if policy == "any_failure":
            if has_failure:
                buckets["failed"].append(entry)
            elif terminal_outcomes == {"passed"}:
                buckets["clean_pass"].append(entry)
            else:
                entry["reasons"] = ["terminal_skipped"]
                buckets["skipped"].append(entry)
        else:
            if terminal_outcomes & _FAILING_OUTCOMES:
                buckets["failed"].append(entry)
            elif terminal_outcomes != {"passed"}:
                entry["reasons"] = ["terminal_skipped"]
                buckets["skipped"].append(entry)
            elif has_failure:
                buckets["passed_on_retry"].append(entry)
            else:
                buckets["clean_pass"].append(entry)

    return {
        **buckets,
        "diagnostics": {
            "policy": policy,
            "conflicting_duplicates": conflicting,
            "collapsed_duplicates": collapsed,
        },
        "summary": {
            "case_count": sum(len(v) for v in buckets.values()),
            "clean_pass_count": len(buckets["clean_pass"]),
            "passed_on_retry_count": len(buckets["passed_on_retry"]),
            "failed_count": len(buckets["failed"]),
            "skipped_count": len(buckets["skipped"]),
            "incomplete_count": len(buckets["incomplete"]),
            "has_failure": bool(buckets["failed"]),
            "has_incomplete": bool(buckets["incomplete"]),
        },
    }


__all__ = [
    "MAX_JUNIT_BYTES",
    "TEST_OUTCOMES",
    "ATTEMPT_POLICIES",
    "parse_junit_cases",
    "diff_test_runs",
    "summarize_test_attempts",
    "ArtifactMember",
    "check_artifact_manifest",
    "diff_artifact_manifests",
]
