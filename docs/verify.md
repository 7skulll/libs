# 测试验证与回归领域说明

公开入口位于 `libs.verify_kit`。用于将不同测试框架产出的 JUnit XML 报告归一为标准用例结构，并按精确用例键与基线对比，明确区分新增失败、恢复、新增跳过、未运行与不可比用例。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## JUnit 报告解析与回归差分

- `parse_junit_cases()` 兼容 pytest（`<testsuites>`）与 Maven Surefire（单 `<testsuite>`）等常见 JUnit XML 格式；强制限制字节上限并拒绝 `DOCTYPE` / `ENTITY` 声明；遇到重复 `case_key` 时记录在 `diagnostics["duplicate_keys"]`。
- `diff_test_runs()` 严格按精确 `case_key` 对比，不做模糊名称匹配：
  - 基线中存在或 `expected_scope` 要求但当前缺失的用例归入 `not_run`（避免把漏跑当成修好）；
  - 任一侧存在重复键的用例归入 `incomparable`；
  - `summary["has_regression"]` 在存在 `new_failures` 或 `not_run` 时为 `True`。

相关入口为 `parse_junit_cases`、`diff_test_runs`。

## 公开接口

- `parse_junit_cases(xml_bytes, *, producer="generic", run_scope=None, max_bytes=MAX_JUNIT_BYTES) -> dict` — 安全解析 JUnit XML，返回标准化用例列表、汇总计数与重复键/空报告诊断
- `diff_test_runs(baseline, current, *, expected_scope=None) -> dict` — 对比基线与当前测试运行，输出 `new_failures`、`recovered`、`persistent_failures`、`newly_skipped`、`not_run`、`incomparable`、`new_passes` 与 `summary`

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

[查看 verify_kit 实现](../verify_kit.py)
