# 测试验证与回归领域说明

公开入口位于 `libs.verify_kit`。支持 JUnit 测试报告归一和基线对比，也支持发布产物的成员校验与跨版本差分。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## JUnit 报告解析与回归差分

- `parse_junit_cases()` 兼容 pytest（`<testsuites>`）与 Maven Surefire（单 `<testsuite>`）等常见 JUnit XML 格式；强制限制字节上限并拒绝 `DOCTYPE` / `ENTITY` 声明；遇到重复 `case_key` 时记录在 `diagnostics["duplicate_keys"]`。
- `diff_test_runs()` 严格按精确 `case_key` 对比，不做模糊名称匹配：
  - 基线中存在或 `expected_scope` 要求但当前缺失的用例归入 `not_run`（避免把漏跑当成修好）；
  - 任一侧存在重复键的用例归入 `incomparable`；
  - `summary["has_regression"]` 在存在 `new_failures` 或 `not_run` 时为 `True`。

相关入口为 `parse_junit_cases`、`diff_test_runs`。

## 测试尝试归并

`diff_test_runs()` 处理「两次运行之间」的对比，任一侧出现重复 `case_key` 就归入 `incomparable`。当同一份报告里存在自动重试产生的多条记录时，用 `summarize_test_attempts()` 在单次运行内按显式尝试号解释重复，保留首败与终态证据。

每条尝试记录需要 `case_key`、`attempt`（`>= 1` 的整数）和 `outcome`（`passed/failed/error/skipped`），可选 `run_id`、`shard_id`（缺省视为同一次运行、同一分片）、`message` 与 `terminal`（缺省 `True`，`False` 表示该次尝试尚未收尾）。JUnit XML 本身不带尝试号，尝试号与运行标识由调用方从 CI 或测试框架的事件流补齐；只导出最终 JUnit 的系统无法补回第一次失败。

- `policy="terminal_attempt"`（默认）以每个 `(run_id, shard_id)` 分组的最大尝试号为终态：终态全部通过且此前出现过失败归入 `passed_on_retry`，从未失败归入 `clean_pass`。
- `policy="any_failure"` 用于不允许重试掩盖首败的门禁：任意一次尝试失败即归入 `failed`。
- 终态为 `skipped`（且无失败）的用例单列在 `skipped`，不混入通过或失败。
- 证据不足的用例归入 `incomplete` 并在 `reasons` 说明：同一 `(case_key, run_id, shard_id, attempt)` 的重复记录内容不一致（`conflicting_duplicates`）、缺少终态记录（`missing_terminal`）、运行数少于 `expected_runs`（`missing_runs`）或完全没有记录（`no_records`）。内容完全一致的重复记录会被合并，并记入 `diagnostics.collapsed_duplicates`。
- 结果只由记录内容决定，与事件到达顺序无关；各分组按 `case_key` 升序。

## 发布产物清单

从实际构建的 wheel、JAR 或其他交付物取得完整文件清单，再传入 `ArtifactMember` 序列。`path` 是使用 `/` 分隔的相对文件路径，不含空段、`.` 或 `..` 段。采集时跳过目录条目并保留重复文件名。可选 `sha256` 为文件内容的 64 位十六进制 SHA-256，大小写等价，缺失可省略或传 `None`。

- `check_artifact_manifest(members, *, required=(), allowed=None, excluded=()) -> dict` 检查单份清单。规则按大小写匹配整个路径，使用 `*`、`?` 和字符组，通配符可匹配 `/`，也可以匹配点文件。每条 `required` 需匹配至少一个未被禁止的成员，同时隐式允许这些成员。`allowed=None` 接受其他成员，`allowed=()` 只接受必需成员。`excluded` 优先，禁止项可同时导致必需规则未满足。返回未满足的规则 `missing`、额外路径 `unexpected`、禁止路径 `forbidden`，以及 `diagnostics["duplicate_paths"]`。
- `diff_artifact_manifests(previous, current) -> dict` 按精确路径比较两份完整清单。`added`、`removed` 和 `changed` 返回路径。共同路径任一侧缺哈希时归入 `incomparable`，理由为 `missing_sha256`。任一侧有重复的路径也归入 `incomparable`，并注明 `duplicate_path_in_previous` 或 `duplicate_path_in_current`。

结果按路径或模式排序。空清单可用于校验必需规则，也可表示没有文件的版本。路径、规则或哈希格式无效时抛 `InputInvalidError`。两个接口仅依赖标准库和 `libs.core`，无 I/O，不修改输入。按同一平台和构建配置比较清单，安装与运行验证由调用方执行。

```python
from libs.verify_kit import check_artifact_manifest, diff_artifact_manifests

previous = [{"path": "demo/templates/base.html", "sha256": "a" * 64}]
current = [
    {"path": "demo/templates/base.html", "sha256": "b" * 64},
    {"path": "demo/debug.log"},
]
report = check_artifact_manifest(
    current, required=["demo/templates/*.html"], allowed=(), excluded=["*.log"],
)
assert report["missing"] == []
assert report["forbidden"] == ["demo/debug.log"]
assert diff_artifact_manifests(previous, current)["changed"] == ["demo/templates/base.html"]
```

## 公开接口

- `parse_junit_cases(xml_bytes, *, producer="generic", run_scope=None, max_bytes=MAX_JUNIT_BYTES) -> dict` — 安全解析 JUnit XML，返回标准化用例列表、汇总计数与重复键/空报告诊断
- `diff_test_runs(baseline, current, *, expected_scope=None) -> dict` — 对比基线与当前测试运行，输出 `new_failures`、`recovered`、`persistent_failures`、`newly_skipped`、`not_run`、`incomparable`、`new_passes` 与 `summary`
- `summarize_test_attempts(records, *, expected_runs=None, policy="terminal_attempt") -> dict` — 单次运行内按尝试号归并重复记录，输出 `clean_pass`、`passed_on_retry`、`failed`、`skipped`、`incomplete`、`diagnostics` 与 `summary`（`ATTEMPT_POLICIES` 为合法策略集合）
- `ArtifactMember`、`check_artifact_manifest`、`diff_artifact_manifests` — [发布产物成员校验与差分](#发布产物清单)

## 组合示例

```python
from libs.verify_kit import diff_test_runs, parse_junit_cases

base_xml = b"""<testsuite name="unit">
  <testcase classname="app.auth" name="test_login" time="0.1"/>
  <testcase classname="app.pay" name="test_refund" time="0.2"><failure message="timeout"/></testcase>
</testsuite>"""
curr_xml = b"""<testsuite name="unit">
  <testcase classname="app.auth" name="test_login" time="0.1"><failure message="500"/></testcase>
</testsuite>"""

diff = diff_test_runs(parse_junit_cases(base_xml), parse_junit_cases(curr_xml))
assert [c["case_key"] for c in diff["new_failures"]] == ["app.auth::test_login"]
assert [c["case_key"] for c in diff["not_run"]] == ["app.pay::test_refund"]
assert diff["summary"]["has_regression"] is True
```

## 测试尝试归并示例

```python
from libs.verify_kit import summarize_test_attempts

attempts = [
    {"case_key": "app.pay::test_refund", "run_id": "ci-42", "attempt": 1, "outcome": "failed", "message": "timeout"},
    {"case_key": "app.pay::test_refund", "run_id": "ci-42", "attempt": 2, "outcome": "passed"},
    {"case_key": "app.auth::test_login", "run_id": "ci-42", "attempt": 1, "outcome": "passed"},
]

result = summarize_test_attempts(attempts, expected_runs={"app.auth::test_login": 2})
assert [c["case_key"] for c in result["passed_on_retry"]] == ["app.pay::test_refund"]
assert result["passed_on_retry"][0]["first_failure"]["message"] == "timeout"
assert [c["case_key"] for c in result["incomplete"]] == ["app.auth::test_login"]
assert result["incomplete"][0]["reasons"] == ["missing_runs"]

strict = summarize_test_attempts(attempts, policy="any_failure")
assert [c["case_key"] for c in strict["failed"]] == ["app.pay::test_refund"]
```

[查看 verify_kit 实现](../verify_kit.py)
