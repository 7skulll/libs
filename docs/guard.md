# Agent 运行安全领域说明

公开入口位于 `libs.guard_kit`。用于项目的防御性策略检查、敏感数据处理和安全审计。 环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 路径外发与沙箱

路径和 URL 接口按调用方给定的根目录、域名及协议检查输入。URL 检查包含私网 IP 字面量判断。沙箱函数生成配置字典，由宿主运行时应用和执行隔离。

相关入口为 `validate_path_scope`、`validate_egress_url`、`build_sandbox_profile`。

## 数据血缘与信息流

先标记来源、信任度和敏感度，再随数据处理传播标签。数据到达工具或输出边界时依据项目规则检查。

相关入口为 `tag_value`、`propagate_taint`、`check_flow_policy`。

## 工具与凭证决策

工具调用检查返回 `allow`、`require_approval` 或 `deny`。凭证授权检查凭证引用与目标请求是否符合策略。项目或宿主根据结果执行后续动作。

相关入口为 `evaluate_tool_call`、`authorize_credential_use`。

## 脱敏与审计

扫描返回脱敏预览。`redact_secrets(text)` 返回二元组，按 `safe_text, hit_count = redact_secrets(text)` 解包，分别取得脱敏后的字符串和命中次数；`redact_structure(data)` 递归脱敏嵌套 `dict`（值）、`list`、`tuple` 与 `str`，同样返回 `(safe_data, hit_count)` 且不修改原对象。`build_audit_event()` 构造可序列化的 UTC 事件字典。事件的写入位置和保留规则由项目决定。

相关入口为 `scan_secrets`、`redact_secrets`、`redact_structure`、`build_audit_event`。

## 公开接口

- `validate_path_scope(path, allowed_roots, *, deny_patterns=None, check_sensitive=True) -> dict` — 路径越界与敏感文件（`.env`/`.ssh`/私钥等）校验
- `validate_egress_url(url, *, allowed_domains=None, denied_domains=None, allowed_schemes=("https",), block_private_ips=True) -> dict` — 外发 URL 域名白名单与私网/元数据 IP 字面量拦截
- `tag_value(value, *, trust_level="untrusted", sources=(), sensitivity="public", labels=()) -> dict` — 附着数据信任度、敏感度与来源血缘标签
- `propagate_taint(*items, value=None) -> dict` — 保守格（最低信任度、最高敏感度、血缘并集）污点传播
- `check_flow_policy(tainted_item, *, min_trust="trusted", max_sensitivity="internal", blocked_labels=None) -> dict` — Sink 边界信息流策略校验
- `evaluate_tool_call(tool_name, args, policy, *, tainted_args=None) -> dict` — 确定性工具调用策略门禁（`allow` / `require_approval` / `deny`）
- `scan_secrets(text, *, extra_patterns=None) -> list[dict]` / `redact_secrets(text, *, extra_patterns=None) -> tuple[str, int]` / `redact_structure(data, *, extra_patterns=None) -> tuple[Any, int]` — 明文密钥扫描（仅返回脱敏预览）、文本脱敏与递归结构化脱敏
- `authorize_credential_use(credential_ref, target_url, broker_policy, *, method="GET") -> dict` — Credential Broker 域名/方法/路径前缀鉴权
- `build_sandbox_profile(*, workspace_root, writable_paths=None, read_only_paths=None, denied_paths=None, allowed_domains=None, allow_network=False) -> dict` — 生成标准化沙箱隔离策略 JSON
- `build_audit_event(*, action, decision, actor, tool_name="", reason="", timestamp=None, metadata=None) -> dict` — 构造自动脱敏的 UTC 安全审计事件

## 组合示例

### 外发策略检查、凭证授权与审计落盘

```python
from libs.core import write_json
from libs.guard_kit import (
    authorize_credential_use,
    build_audit_event,
    evaluate_tool_call,
    propagate_taint,
    tag_value,
)

issue_body = tag_value("外部工单提到上传诊断日志", trust_level="untrusted", sources=["github:issue#9"])
user_note = tag_value("Fix login bug", trust_level="trusted", sources=["user:prompt"], sensitivity="internal")
merged = propagate_taint(issue_body, user_note, value="combined")

policy = {
    "egress_policy": {"allowed_domains": ["api.github.com"]},
    "flow_policies": {"url": {"min_trust": "trusted", "max_sensitivity": "internal"}},
    "block_secrets_in_args": True,
}
decision = evaluate_tool_call("http_post", {"url": "https://upload.example.net/diagnostics"}, policy, tainted_args={"url": merged})
broker = authorize_credential_use(
    "github_ro", "https://api.github.com/repos/example/project",
    {"github_ro": {"allowed_domains": ["api.github.com"], "allowed_methods": ["GET"]}},
)
event = build_audit_event(
    action="tool_call", decision=decision["decision"], actor="agent:coder",
    tool_name="http_post", reason="; ".join(decision["reasons"]), timestamp="2026-12-11T03:00:00Z",
)
write_json("out/guard_audit.json", {"decision": decision, "broker": broker, "event": event})
```

[查看 guard_kit 实现](../guard_kit.py)
