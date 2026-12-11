# 代码审计领域说明

公开入口位于 `libs.audit_kit`。用于整理已有扫描报告、复核项目代码和配置 CI 检查。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 报告解析与归一

`parse_sarif()` 接收已读入的 SARIF 2.1.0 JSON 对象。其他报告可以用 `build_finding_card()` 构造统一记录，再按规范化路径、严重度和指纹处理。

相关入口为 `parse_sarif`、`build_finding_card`、`normalize_severity`、`normalize_repo_path`、`finding_fingerprint`。

## 去重与过滤

可先合并同一位置的重复发现，再按路径、规则、指纹基线和阈值应用项目的筛选规则。返回值分别提供合并条数或过滤计数。

相关入口为 `dedupe_findings`、`filter_findings`。

## 变更范围与上下文

`parse_git_diff_hunks()` 读入 Unified Diff 文本，提取变更行区间。`scope_findings_to_diff()` 据此筛选发现。需要看实际代码时，`extract_code_context()` 只读给定仓库中的带行号片段。

相关入口为 `parse_git_diff_hunks`、`scope_findings_to_diff`、`extract_code_context`。

## 门禁与扫描器

`evaluate_security_gate()` 对已有发现按阈值计算结果。`run_scanner()` 启动项目已经配置的外部扫描程序，调用方提供命令参数、工作目录和适用的退出码。扫描器及其规则由项目管理。

相关入口为 `evaluate_security_gate`、`run_scanner`。

## 公开接口

- `normalize_severity(raw) -> str` / `normalize_repo_path(path) -> str` — 5 档严重度与仓库路径归一化
- `finding_fingerprint(rule_id, file_path, start_line=None, cwe="") -> str` — 确定性漏洞指纹 `finding_<12hex>`
- `build_finding_card(*, rule_id, title, severity, file_path, tool, ...) -> dict | None` — 构造标准漏洞发现卡（Finding Card）
- `parse_sarif(sarif_data, *, tool_override=None, source_ref="") -> list[dict]` — 解析 SARIF 2.1.0 报告为标准 Finding 列表
- `dedupe_findings(findings, *, line_tolerance=3) -> tuple[list[dict], int]` — 跨工具按路径/行号区间/规则或 CWE 去重合并
- `parse_git_diff_hunks(diff_text) -> dict[str, list[tuple[int, int]]]` / `scope_findings_to_diff(findings, hunks, *, line_margin=0) -> list[dict]` — PR 增量变更范围解析与裁剪
- `filter_findings(findings, *, exclude_paths=None, exclude_rules=None, baseline_fingerprints=None, min_severity=None, min_confidence=None) -> tuple[list[dict], dict[str, int]]` — 排除清单、基线抑制与门槛过滤
- `extract_code_context(repo_root, file_path, start_line, end_line=None, *, context_lines=15, max_file_bytes=2_000_000) -> dict` — 防路径穿越的带行号源码切片（只读文件）
- `evaluate_security_gate(findings, *, fail_on=("critical", "high"), max_total=None) -> dict` — 确定性 CI 安全门禁判定
- `run_scanner(cmd, *, cwd, timeout_seconds=120.0, max_output_bytes=10_000_000, ok_returncodes=(0, 1), env=None) -> dict` — 受控执行外部扫描器 CLI（子进程，禁止 shell=True）

## 组合示例

### 跨扫描器去重、按变更范围过滤与 CI 门禁

```python
from libs.audit_kit import (
    build_finding_card,
    dedupe_findings,
    evaluate_security_gate,
    filter_findings,
    parse_git_diff_hunks,
    scope_findings_to_diff,
)
from libs.core import write_json

findings = [
    build_finding_card(
        rule_id="python.db-query", title="数据库查询需复核", severity="high",
        file_path="app/db.py", start_line=42, tool="semgrep", cwe=["CWE-89"], confidence=0.9,
    ),
    build_finding_card(
        rule_id="codeql/db-query", title="Database query review", severity="critical",
        file_path="app/db.py", start_line=43, tool="codeql", cwe=["CWE-89"], confidence=0.95,
    ),
]
unique, removed = dedupe_findings([f for f in findings if f])
diff = "+++ b/app/db.py\n@@ -40,2 +41,5 @@\n+result = load_records()\n"
scoped = scope_findings_to_diff(unique, parse_git_diff_hunks(diff))
kept, suppressed = filter_findings(scoped, exclude_paths=["tests/*"], min_severity="medium")
gate = evaluate_security_gate(kept, fail_on=("critical", "high"))
write_json("out/audit_gate.json", {"deduped": removed, "suppressed": suppressed, "gate": gate, "findings": kept})
```

[查看 audit_kit 实现](../audit_kit.py)
