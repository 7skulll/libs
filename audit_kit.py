"""libs/audit_kit.py — 代码审计与漏洞归一领域标准能力库（仅依赖 libs.core）。

提供：严重度与仓库路径归一化、标准漏洞发现卡（Finding Card）构造、
SARIF 2.1.0 报告解析、跨工具去重合并、Git Diff 增量范围裁剪、
确定性降噪过滤、防路径穿越的源码上下文提取、CI 门禁判定与外部扫描器受控执行。
"""
from __future__ import annotations

import fnmatch
import hashlib
import pathlib
import re
import subprocess
import time
from typing import Any

from libs.core.errors import BudgetExceededError, InputInvalidError, SourceUnavailableError
from libs.core.text import clean_text

SEVERITY_ORDER: tuple[str, ...] = ("info", "low", "medium", "high", "critical")
SEVERITY_RANK: dict[str, int] = {level: idx for idx, level in enumerate(SEVERITY_ORDER)}

_SEVERITY_ALIASES: dict[str, str] = {
    "critical": "critical",
    "crit": "critical",
    "blocker": "critical",
    "high": "high",
    "error": "high",
    "important": "high",
    "severe": "high",
    "medium": "medium",
    "med": "medium",
    "moderate": "medium",
    "warning": "medium",
    "warn": "medium",
    "low": "low",
    "note": "low",
    "minor": "low",
    "info": "info",
    "informational": "info",
    "none": "info",
}

_CWE_RE = re.compile(r"\bCWE-(\d+)\b", re.IGNORECASE)
_DIFF_FILE_RE = re.compile(r"^\+\+\+\s+(?:b/)?(.+)$")
_DIFF_HUNK_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,(\d+))?\s+@@")


def normalize_severity(raw: Any) -> str:
    """将常见扫描器严重度（SARIF/Semgrep/Trivy/CVSS 文本）归一为 5 档标准值。

    输入：任意字符串或 None；支持 critical/high/medium/low/info 及 error/warning/note/moderate 等别名。
    输出：``info`` | ``low`` | ``medium`` | ``high`` | ``critical`` 之一；无法识别时返回 ``info``。
    副作用：无（纯计算）。
    """
    text = clean_text(raw).lower()
    if not text:
        return "info"
    return _SEVERITY_ALIASES.get(text, "info")


def normalize_repo_path(path: Any) -> str:
    """将仓库内文件路径归一为 POSIX 相对路径风格（无前导 ``./`` 或 ``file://``）。

    输入：路径字符串或 Path。
    输出：规范化后的路径字符串；空输入返回 ``""``。
    副作用：无（纯计算，不访问文件系统）。
    """
    if path is None:
        return ""
    text = str(path).strip()
    if not text:
        return ""
    if text.startswith("file://"):
        text = text[len("file://") :]
    text = text.replace("\\", "/")
    text = re.sub(r"/+", "/", text)
    while text.startswith("./"):
        text = text[2:]
    return text.strip()


def _normalize_cwe_list(raw_cwes: Any) -> list[str]:
    """提取并去重标准 CWE 编号列表（如 ``['CWE-89']``）。"""
    if not raw_cwes:
        return []
    candidates = [raw_cwes] if isinstance(raw_cwes, str) else list(raw_cwes)
    seen: list[str] = []
    for item in candidates:
        for m in _CWE_RE.finditer(str(item)):
            code = f"CWE-{m.group(1)}"
            if code not in seen:
                seen.append(code)
    return seen


def _parse_positive_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val >= 1 else None


def finding_fingerprint(
    rule_id: str,
    file_path: str,
    start_line: int | None = None,
    cwe: str = "",
) -> str:
    """基于规则 ID、规范化文件路径、起始行号与可选 CWE 生成确定性指纹（``finding_<12hex>``）。

    输入：``rule_id`` 与 ``file_path`` 为字符串；``start_line`` 为 1-based 行号或 None。
    输出：形如 ``finding_a1b2c3d4e5f6`` 的 12 位十六进制摘要 ID。
    副作用：无（纯计算）。
    """
    norm_rule = clean_text(rule_id).lower()
    norm_path = normalize_repo_path(file_path).lower()
    line_part = str(start_line) if start_line is not None else ""
    cwe_part = clean_text(cwe).upper()
    payload = "|".join([norm_rule, norm_path, line_part, cwe_part])
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"finding_{digest}"


def build_finding_card(
    *,
    rule_id: str,
    title: str,
    severity: str,
    file_path: str,
    tool: str,
    start_line: int | None = None,
    end_line: int | None = None,
    message: str = "",
    cwe: list[str] | str | None = None,
    confidence: float | None = None,
    snippet: str | None = None,
    source_ref: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """构造标准漏洞发现卡（Finding Card）；必填项缺失时返回 None。

    输入：
        - 必填：``rule_id``、``title``、``severity``、``file_path``、``tool``。
        - 行号：``start_line`` / ``end_line`` 为 1-based 闭区间；若仅提供 ``start_line``，``end_line`` 默认等于 ``start_line``。
        - ``confidence``：可选 0.0–1.0 置信度；超出范围将抛 ``InputInvalidError``。
    输出：标准 Finding Card 字典；若必填项清洗后为空则返回 ``None``。
    副作用：无（不修改传入的字典或列表）。
    """
    clean_rule = clean_text(rule_id)
    clean_title = clean_text(title)
    clean_path = normalize_repo_path(file_path)
    clean_tool = clean_text(tool)
    if not clean_rule or not clean_title or not clean_path or not clean_tool:
        return None

    s_line = _parse_positive_int(start_line)
    e_line = _parse_positive_int(end_line)
    if s_line is not None and (e_line is None or e_line < s_line):
        e_line = s_line

    norm_conf: float | None = None
    if confidence is not None:
        if isinstance(confidence, bool):
            raise InputInvalidError("confidence must be a float in [0.0, 1.0], got bool")
        try:
            norm_conf = float(confidence)
        except (TypeError, ValueError) as exc:
            raise InputInvalidError(f"confidence must be numeric, got {confidence!r}") from exc
        if not (0.0 <= norm_conf <= 1.0):
            raise InputInvalidError(f"confidence must be in [0.0, 1.0], got {norm_conf}")
        norm_conf = round(norm_conf, 4)

    cwes = _normalize_cwe_list(cwe)
    card: dict[str, Any] = {
        "id": finding_fingerprint(clean_rule, clean_path, s_line, cwes[0] if cwes else ""),
        "rule_id": clean_rule,
        "title": clean_title,
        "severity": normalize_severity(severity),
        "file_path": clean_path,
        "start_line": s_line,
        "end_line": e_line,
        "tool": clean_tool,
        "tools": [clean_tool],
        "message": clean_text(message) or clean_title,
        "cwe": cwes,
        "confidence": norm_conf,
        "snippet": snippet.rstrip("\n") if isinstance(snippet, str) and snippet.strip() else None,
        "source_ref": clean_text(source_ref),
    }
    if extra:
        card["extra"] = dict(extra)
    return card


def _finding_sort_key(item: dict[str, Any]) -> tuple[int, str, int, str]:
    rank = SEVERITY_RANK.get(normalize_severity(item.get("severity")), 0)
    path = normalize_repo_path(item.get("file_path"))
    line = item.get("start_line")
    line_num = int(line) if isinstance(line, int) else 0
    return (-rank, path, line_num, str(item.get("id", "")))


def parse_sarif(
    sarif_data: dict[str, Any],
    *,
    tool_override: str | None = None,
    source_ref: str = "",
) -> list[dict[str, Any]]:
    """将 SARIF 2.1.0 JSON 字典解析为标准 Finding Card 列表。

    输入：已反序列化的 SARIF 字典（如 Semgrep、CodeQL、Trivy、Gitleaks 输出）；
          ``tool_override`` 可覆盖驱动工具名；``source_ref`` 记录报告来源。
    输出：按严重度降序、文件路径升序、起始行号升序排列的标准 Finding Card 列表。
    副作用：无（纯计算，不修改 ``sarif_data``）。
    失败：当 ``sarif_data`` 非字典或缺少列表类型的 ``runs`` 字段时抛 ``InputInvalidError``。
    """
    if not isinstance(sarif_data, dict) or not isinstance(sarif_data.get("runs"), list):
        raise InputInvalidError("sarif_data must be a dict containing a 'runs' list")

    findings: list[dict[str, Any]] = []
    for run in sarif_data["runs"]:
        if not isinstance(run, dict):
            continue
        driver = (run.get("tool") or {}).get("driver") or {}
        tool_name = clean_text(tool_override) or clean_text(driver.get("name")) or "sarif"

        rule_index: dict[str, dict[str, Any]] = {}
        for rule in driver.get("rules") or []:
            if isinstance(rule, dict) and rule.get("id"):
                rule_index[str(rule["id"])] = rule

        for res in run.get("results") or []:
            if not isinstance(res, dict):
                continue
            rule_id = str(res.get("ruleId") or "unknown-rule")
            rule_meta = rule_index.get(rule_id, {})

            props = res.get("properties") or {}
            rule_props = rule_meta.get("properties") or {}
            raw_sev = (
                props.get("security-severity")
                or props.get("severity")
                or res.get("level")
                or (rule_meta.get("defaultConfiguration") or {}).get("level")
                or rule_props.get("severity")
                or "medium"
            )
            severity = _severity_from_sarif_value(raw_sev)

            msg_obj = res.get("message") or {}
            message = msg_obj.get("text") or msg_obj.get("markdown") or ""
            short_desc = (rule_meta.get("shortDescription") or {}).get("text") or ""
            title = short_desc or message or rule_id

            cwe_sources: list[Any] = []
            for container in (props, rule_props):
                for key in ("tags", "cwe", "cwes"):
                    val = container.get(key)
                    if isinstance(val, list):
                        cwe_sources.extend(val)
                    elif val:
                        cwe_sources.append(val)
            for taxon in res.get("taxa") or []:
                if isinstance(taxon, dict) and taxon.get("id"):
                    cwe_sources.append(taxon["id"])

            locations = res.get("locations") or []
            if not locations:
                continue
            phys = (locations[0] or {}).get("physicalLocation") or {}
            artifact = phys.get("artifactLocation") or {}
            file_path = artifact.get("uri") or ""
            region = phys.get("region") or {}
            start_line = region.get("startLine")
            end_line = region.get("endLine")
            snippet = (region.get("snippet") or {}).get("text")

            card = build_finding_card(
                rule_id=rule_id,
                title=title,
                severity=severity,
                file_path=file_path,
                tool=tool_name,
                start_line=start_line,
                end_line=end_line,
                message=message,
                cwe=cwe_sources,
                snippet=snippet,
                source_ref=source_ref,
            )
            if card is not None:
                findings.append(card)

    findings.sort(key=_finding_sort_key)
    return findings


def _severity_from_sarif_value(raw: Any) -> str:
    """支持 SARIF 文本级别或 CVSS 数值型 security-severity（0.0–10.0）。"""
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        score = float(raw)
    else:
        text = str(raw).strip()
        try:
            score = float(text)
        except ValueError:
            return normalize_severity(text)
    if score >= 9.0:
        return "critical"
    if score >= 7.0:
        return "high"
    if score >= 4.0:
        return "medium"
    if score > 0.0:
        return "low"
    return "info"


def _ranges_close(
    a_start: int | None,
    a_end: int | None,
    b_start: int | None,
    b_end: int | None,
    tolerance: int,
) -> bool:
    if a_start is None and b_start is None:
        return True
    if a_start is None or b_start is None:
        return False
    ae = a_end if a_end is not None else a_start
    be = b_end if b_end is not None else b_start
    return a_start <= be + tolerance and b_start <= ae + tolerance


def _same_vuln_signal(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if clean_text(a.get("rule_id")).lower() == clean_text(b.get("rule_id")).lower():
        return True
    a_cwes = set(_normalize_cwe_list(a.get("cwe")))
    b_cwes = set(_normalize_cwe_list(b.get("cwe")))
    if a_cwes and b_cwes and (a_cwes & b_cwes):
        return True
    a_title = re.sub(r"\s+", "", clean_text(a.get("title")).lower())
    b_title = re.sub(r"\s+", "", clean_text(b.get("title")).lower())
    return bool(a_title) and a_title == b_title


def dedupe_findings(
    findings: list[dict[str, Any]],
    *,
    line_tolerance: int = 3,
) -> tuple[list[dict[str, Any]], int]:
    """跨工具确定性去重并合并同一位置的重复漏洞发现。

    输入：Finding Card 列表；``line_tolerance`` 为行号重叠容差（非负整数，默认 3 行）。
          当两条发现位于同一路径、行号区间在容差内重叠，且规则 ID 相同、CWE 有交集或标题一致时合并。
    输出：``(unique_findings, removed_count)``；结果按严重度降序、路径、起始行号、ID 稳定排序。
          合并时保留较高严重度、较高置信度、并集 ``tools`` 与 ``cwe`` 以及较宽行号范围。
    副作用：无（返回浅拷贝合并后的新字典，不修改传入列表）。
    """
    if line_tolerance < 0:
        raise InputInvalidError(f"line_tolerance must be >= 0, got {line_tolerance}")

    merged: list[dict[str, Any]] = []
    removed = 0
    for item in findings:
        path = normalize_repo_path(item.get("file_path"))
        s_line = _parse_positive_int(item.get("start_line"))
        e_line = _parse_positive_int(item.get("end_line")) or s_line

        match_idx: int | None = None
        for idx, existing in enumerate(merged):
            if normalize_repo_path(existing.get("file_path")) != path:
                continue
            if not _ranges_close(
                existing.get("start_line"),
                existing.get("end_line"),
                s_line,
                e_line,
                line_tolerance,
            ):
                continue
            if _same_vuln_signal(existing, item):
                match_idx = idx
                break

        if match_idx is None:
            copy_item = dict(item)
            tools = list(copy_item.get("tools") or [])
            primary_tool = clean_text(copy_item.get("tool"))
            if primary_tool and primary_tool not in tools:
                tools.insert(0, primary_tool)
            copy_item["tools"] = tools
            copy_item["cwe"] = _normalize_cwe_list(copy_item.get("cwe"))
            copy_item["severity"] = normalize_severity(copy_item.get("severity"))
            copy_item["file_path"] = path
            merged.append(copy_item)
        else:
            removed += 1
            target = merged[match_idx]
            new_sev = normalize_severity(item.get("severity"))
            if SEVERITY_RANK[new_sev] > SEVERITY_RANK[target["severity"]]:
                target["severity"] = new_sev

            new_conf = item.get("confidence")
            if new_conf is not None:
                if target.get("confidence") is None or float(new_conf) > float(target["confidence"]):
                    target["confidence"] = round(float(new_conf), 4)

            if s_line is not None:
                target["start_line"] = min(target["start_line"], s_line) if target["start_line"] is not None else s_line
            if e_line is not None:
                target["end_line"] = max(target["end_line"], e_line) if target["end_line"] is not None else e_line

            for t in list(item.get("tools") or []) + [clean_text(item.get("tool"))]:
                if t and t not in target["tools"]:
                    target["tools"].append(t)
            for code in _normalize_cwe_list(item.get("cwe")):
                if code not in target["cwe"]:
                    target["cwe"].append(code)
            if not target.get("snippet") and item.get("snippet"):
                target["snippet"] = item["snippet"]

    merged.sort(key=_finding_sort_key)
    return merged, removed


def parse_git_diff_hunks(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """解析标准 Unified Diff（如 ``git diff -U0``），提取各文件变更的新增/修改行号闭区间。

    输入：Unified Diff 字符串。
    输出：``{normalized_file_path: [(start_line, end_line), ...]}``（1-based 闭区间）。
          已删除文件（``+++ /dev/null``）与纯删除 hunk（``+line,0``）不会收录。
    副作用：无（纯计算）。
    """
    hunks: dict[str, list[tuple[int, int]]] = {}
    current_file: str | None = None
    for raw_line in (diff_text or "").splitlines():
        if raw_line.startswith("+++ "):
            m = _DIFF_FILE_RE.match(raw_line)
            if not m:
                current_file = None
                continue
            target = m.group(1).strip()
            if target == "/dev/null":
                current_file = None
            else:
                current_file = normalize_repo_path(target)
                hunks.setdefault(current_file, [])
            continue
        if current_file and raw_line.startswith("@@ "):
            hm = _DIFF_HUNK_RE.match(raw_line)
            if not hm:
                continue
            start = int(hm.group(1))
            count = int(hm.group(2)) if hm.group(2) is not None else 1
            if count <= 0:
                continue
            end = start + count - 1
            hunks[current_file].append((start, end))
    return {path: ranges for path, ranges in hunks.items() if ranges}


def scope_findings_to_diff(
    findings: list[dict[str, Any]],
    hunks: dict[str, list[tuple[int, int]]],
    *,
    line_margin: int = 0,
) -> list[dict[str, Any]]:
    """仅保留命中本次 Git Diff 变更行号范围的漏洞发现（PR 增量审计）。

    输入：Finding 列表、``parse_git_diff_hunks()`` 返回的变更区间字典；
          ``line_margin`` 为上下扩展行数（非负整数，默认 0）。
    输出：命中变更区间的 Finding 新列表（保持原顺序；无行号的文件级发现只要文件在 ``hunks`` 中即保留）。
    副作用：无（纯计算，不修改传入列表）。
    """
    if line_margin < 0:
        raise InputInvalidError(f"line_margin must be >= 0, got {line_margin}")

    norm_hunks = {normalize_repo_path(k): v for k, v in hunks.items()}
    scoped: list[dict[str, Any]] = []
    for item in findings:
        path = normalize_repo_path(item.get("file_path"))
        ranges = norm_hunks.get(path)
        if not ranges:
            continue
        s_line = _parse_positive_int(item.get("start_line"))
        e_line = _parse_positive_int(item.get("end_line")) or s_line
        if s_line is None:
            scoped.append(dict(item))
            continue
        for h_start, h_end in ranges:
            if s_line <= h_end + line_margin and e_line >= max(1, h_start - line_margin):
                scoped.append(dict(item))
                break
    return scoped


def filter_findings(
    findings: list[dict[str, Any]],
    *,
    exclude_paths: list[str] | None = None,
    exclude_rules: list[str] | None = None,
    baseline_fingerprints: set[str] | list[str] | None = None,
    min_severity: str | None = None,
    min_confidence: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """按路径排除、规则排除、基线指纹抑制、严重度与置信度门槛做确定性降噪过滤。

    输入：
        - ``exclude_paths``：glob 模式列表（如 ``["tests/*", "*.min.js"]``）。
        - ``exclude_rules``：精确规则 ID 或 glob 模式列表。
        - ``baseline_fingerprints``：已知基线 ``id`` 集合，命中即抑制。
        - ``min_severity``：最低保留严重度（含该级别）。
        - ``min_confidence``：最低保留置信度（含该值；``confidence`` 为 None 时不受此门槛过滤）。
    输出：``(kept_findings, suppressed_counts)``，其中 ``suppressed_counts`` 统计各原因抑制条数。
    副作用：无（纯计算，不修改传入数据）。
    """
    path_globs = [normalize_repo_path(p) for p in (exclude_paths or []) if p]
    rule_globs = [clean_text(r).lower() for r in (exclude_rules or []) if r]
    baseline = {str(fp).strip() for fp in (baseline_fingerprints or []) if fp}
    min_rank = SEVERITY_RANK[normalize_severity(min_severity)] if min_severity else 0

    counts: dict[str, int] = {
        "exclude_paths": 0,
        "exclude_rules": 0,
        "baseline": 0,
        "min_severity": 0,
        "min_confidence": 0,
        "total_suppressed": 0,
    }
    kept: list[dict[str, Any]] = []

    for item in findings:
        path = normalize_repo_path(item.get("file_path"))
        rule_id = clean_text(item.get("rule_id")).lower()
        fid = str(item.get("id") or "")
        sev_rank = SEVERITY_RANK[normalize_severity(item.get("severity"))]
        conf = item.get("confidence")

        if any(fnmatch.fnmatch(path, pat) for pat in path_globs):
            counts["exclude_paths"] += 1
            counts["total_suppressed"] += 1
            continue
        if any(fnmatch.fnmatch(rule_id, pat) for pat in rule_globs):
            counts["exclude_rules"] += 1
            counts["total_suppressed"] += 1
            continue
        if fid and fid in baseline:
            counts["baseline"] += 1
            counts["total_suppressed"] += 1
            continue
        if min_severity and sev_rank < min_rank:
            counts["min_severity"] += 1
            counts["total_suppressed"] += 1
            continue
        if min_confidence is not None and conf is not None and float(conf) < float(min_confidence):
            counts["min_confidence"] += 1
            counts["total_suppressed"] += 1
            continue

        kept.append(dict(item))

    return kept, counts


def extract_code_context(
    repo_root: pathlib.Path | str,
    file_path: str,
    start_line: int,
    end_line: int | None = None,
    *,
    context_lines: int = 15,
    max_file_bytes: int = 2_000_000,
) -> dict[str, Any]:
    """安全读取仓库内指定行号范围的带行号源码上下文（内置路径穿越与大文件防护）。

    输入：
        - ``repo_root``：仓库根目录。
        - ``file_path``：相对于 ``repo_root`` 的路径。
        - ``start_line`` / ``end_line``：1-based 闭区间；``context_lines`` 为上下扩展行数（默认 15）。
        - ``max_file_bytes``：单文件读取上限（默认 2MB）。
    输出：包含 ``file_path``、``context_start``、``context_end``、``total_lines``、``lines`` 与带行号标记的 ``formatted`` 文本。
    副作用：读取本地文件系统（只读）。
    失败：路径逃逸 ``repo_root``、文件不存在或行号非法抛 ``InputInvalidError``；文件超限抛 ``BudgetExceededError``。
    """
    if start_line < 1:
        raise InputInvalidError(f"start_line must be >= 1, got {start_line}")
    if context_lines < 0:
        raise InputInvalidError(f"context_lines must be >= 0, got {context_lines}")
    target_end = end_line if (end_line is not None and end_line >= start_line) else start_line

    root = pathlib.Path(repo_root).resolve()
    if not root.is_dir():
        raise InputInvalidError(f"repo_root does not exist or is not a directory: {repo_root}")

    norm_rel = normalize_repo_path(file_path)
    if not norm_rel:
        raise InputInvalidError("file_path must not be empty")
    candidate = (root / norm_rel).resolve()
    if not candidate.is_relative_to(root):
        raise InputInvalidError(f"path escapes repo_root: {file_path!r}")
    if not candidate.is_file():
        raise InputInvalidError(f"file not found: {candidate}")

    size = candidate.stat().st_size
    if size > max_file_bytes:
        raise BudgetExceededError(f"file exceeds max_file_bytes ({size} > {max_file_bytes}): {norm_rel}")

    all_lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    total_lines = len(all_lines)
    ctx_start = max(1, start_line - context_lines)
    ctx_end = min(total_lines, target_end + context_lines)

    line_records: list[dict[str, Any]] = []
    formatted_rows: list[str] = []
    for lineno in range(ctx_start, ctx_end + 1):
        text = all_lines[lineno - 1]
        is_target = start_line <= lineno <= target_end
        line_records.append({"line_number": lineno, "text": text, "is_target": is_target})
        marker = ">" if is_target else " "
        formatted_rows.append(f"{marker} {lineno:4d} | {text}")

    return {
        "file_path": norm_rel,
        "start_line": start_line,
        "end_line": target_end,
        "context_start": ctx_start,
        "context_end": ctx_end,
        "total_lines": total_lines,
        "lines": line_records,
        "formatted": "\n".join(formatted_rows),
    }


def evaluate_security_gate(
    findings: list[dict[str, Any]],
    *,
    fail_on: tuple[str, ...] | list[str] = ("critical", "high"),
    max_total: int | None = None,
) -> dict[str, Any]:
    """根据严重度阈值与总条数上限计算确定性安全门禁结果。

    输入：Finding 列表；``fail_on`` 为触发阻断的严重度集合（默认 critical/high）；
          ``max_total`` 为可选总条数上限（超过即阻断）。
    输出：``{passed, total, by_severity, blocking_count, blocking_ids, reasons}``。
    副作用：无（纯计算）。
    """
    blocking_levels = {normalize_severity(s) for s in fail_on}
    by_severity = {level: 0 for level in SEVERITY_ORDER}
    blocking_ids: list[str] = []

    for item in findings:
        sev = normalize_severity(item.get("severity"))
        by_severity[sev] += 1
        if sev in blocking_levels:
            blocking_ids.append(str(item.get("id") or ""))

    reasons: list[str] = []
    if blocking_ids:
        reasons.append(f"{len(blocking_ids)} finding(s) matched blocking severities {sorted(blocking_levels)}")
    if max_total is not None and len(findings) > max_total:
        reasons.append(f"total findings ({len(findings)}) exceeded max_total ({max_total})")

    return {
        "passed": not reasons,
        "total": len(findings),
        "by_severity": by_severity,
        "blocking_count": len(blocking_ids),
        "blocking_ids": blocking_ids,
        "reasons": reasons,
    }


def run_scanner(
    cmd: list[str],
    *,
    cwd: pathlib.Path | str,
    timeout_seconds: float = 120.0,
    max_output_bytes: int = 10_000_000,
    ok_returncodes: tuple[int, ...] = (0, 1),
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """受控执行外部确定性扫描器 CLI（如 Semgrep/Gitleaks/Trivy），统一超时、输出上限与错误语义。

    输入：
        - ``cmd``：参数列表（不使用 shell=True，防命令注入）。
        - ``cwd``：工作目录。
        - ``timeout_seconds``：单次执行超时秒数（默认 120s）。
        - ``max_output_bytes``：stdout 字节上限（默认 10MB）。
        - ``ok_returncodes``：视为正常完成的退出码集合（默认 ``(0, 1)``，兼容多数扫描器发现漏洞返回 1）。
    输出：``{returncode, stdout, stderr, elapsed_ms, cmd}``。
    副作用：启动外部子进程。
    失败：参数非法抛 ``InputInvalidError``；工具缺失或异常退出抛 ``SourceUnavailableError``；
          超时或输出超限抛 ``BudgetExceededError``。
    """
    if not cmd or not all(isinstance(arg, str) and arg for arg in cmd):
        raise InputInvalidError("cmd must be a non-empty list of non-empty strings")
    if timeout_seconds <= 0:
        raise InputInvalidError(f"timeout_seconds must be > 0, got {timeout_seconds}")
    work_dir = pathlib.Path(cwd)
    if not work_dir.is_dir():
        raise InputInvalidError(f"cwd does not exist or is not a directory: {cwd}")

    started = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            timeout=timeout_seconds,
            env=env,
            shell=False,
        )
    except FileNotFoundError as exc:
        raise SourceUnavailableError(f"scanner binary not found: {cmd[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise BudgetExceededError(f"scanner timed out after {timeout_seconds}s: {cmd[0]}") from exc
    except OSError as exc:
        raise SourceUnavailableError(f"failed to execute scanner {cmd[0]}: {exc}") from exc

    elapsed_ms = int((time.monotonic() - started) * 1000)
    if len(proc.stdout) > max_output_bytes:
        raise BudgetExceededError(
            f"scanner stdout exceeded max_output_bytes ({len(proc.stdout)} > {max_output_bytes})"
        )

    stdout = proc.stdout.decode("utf-8", errors="replace")
    stderr = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode not in ok_returncodes:
        raise SourceUnavailableError(
            f"scanner {cmd[0]} exited with rc={proc.returncode}: {stderr.strip()[:300]}"
        )

    return {
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "elapsed_ms": elapsed_ms,
        "cmd": list(cmd),
    }
