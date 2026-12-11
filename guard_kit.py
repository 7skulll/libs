"""libs/guard_kit.py — AI Agent 运行安全与策略门禁领域标准能力库（仅依赖 libs.core）。

提供：路径越界与敏感文件校验、网络出口白名单与私网拦截、
数据信任度/敏感度与血缘追踪（CaMeL / FIDES 轻量化原语）、
确定性工具调用策略引擎、密钥扫描与脱敏、凭证代理（Credential Broker）鉴权、
沙箱配置生成与结构化安全审计事件构造。
"""
from __future__ import annotations

import fnmatch
import ipaddress
import pathlib
import re
import urllib.parse
from typing import Any

from libs.core.errors import InputInvalidError
from libs.core.text import clean_text, format_utc, parse_as_of

TRUST_LEVELS: tuple[str, ...] = ("untrusted", "semi_trusted", "trusted")
TRUST_RANK: dict[str, int] = {lvl: idx for idx, lvl in enumerate(TRUST_LEVELS)}

SENSITIVITY_LEVELS: tuple[str, ...] = ("public", "internal", "confidential", "secret")
SENSITIVITY_RANK: dict[str, int] = {lvl: idx for idx, lvl in enumerate(SENSITIVITY_LEVELS)}

VALID_DECISIONS: tuple[str, ...] = ("allow", "require_approval", "deny")
_DECISION_RANK: dict[str, int] = {d: idx for idx, d in enumerate(VALID_DECISIONS)}

DEFAULT_SENSITIVE_PATH_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*id_rsa*",
    "*id_ed25519*",
    ".ssh/*",
    "*/.ssh/*",
    ".aws/credentials",
    "*/.aws/credentials",
    ".git/config",
    "*/.git/config",
)

DEFAULT_SECRET_PATTERNS: dict[str, str] = {
    "anthropic_key": r"\bsk-ant-[A-Za-z0-9_-]{20,}\b",
    "openai_key": r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b",
    "github_token": r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b",
    "aws_access_key": r"\bAKIA[0-9A-Z]{16}\b",
    "slack_token": r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",
    "google_api_key": r"\bAIza[0-9A-Za-z_-]{35}\b",
    "pem_private_key": r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "bearer_token": r"(?i)\bBearer\s+[A-Za-z0-9._-]{20,}\b",
}

_LOCAL_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}


def _match_domain(host: str, pattern: str) -> bool:
    h = host.lower().strip(".")
    p = pattern.lower().strip(".")
    if not h or not p:
        return False
    if p.startswith("*."):
        suffix = p[2:]
        return h == suffix or h.endswith("." + suffix)
    return h == p


def validate_path_scope(
    path: pathlib.Path | str,
    allowed_roots: list[pathlib.Path | str],
    *,
    deny_patterns: list[str] | None = None,
    check_sensitive: bool = True,
) -> dict[str, Any]:
    """校验目标路径是否位于允许的根目录内，且未命中敏感路径黑名单（防 ``../`` 与软链逃逸）。

    输入：
        - ``path``：待校验文件路径（绝对或相对路径）。
        - ``allowed_roots``：非空允许根目录列表。
        - ``deny_patterns``：额外禁止的 glob 路径或文件名模式。
        - ``check_sensitive``：是否同时启用 ``DEFAULT_SENSITIVE_PATH_PATTERNS``（默认 True）。
    输出：``{allowed, resolved_path, matched_root, reason}``。
    副作用：调用 ``Path.resolve(strict=False)`` 解析系统符号链接（只读，不修改文件）。
    失败：``allowed_roots`` 为空或 ``path`` 为空时抛 ``InputInvalidError``。
    """
    if not str(path).strip():
        raise InputInvalidError("path must not be empty")
    if not allowed_roots:
        raise InputInvalidError("allowed_roots must be a non-empty list")

    target = pathlib.Path(path).expanduser().resolve(strict=False)
    resolved_str = str(target)

    matched_root: pathlib.Path | None = None
    for root in allowed_roots:
        r = pathlib.Path(root).expanduser().resolve(strict=False)
        if target.is_relative_to(r):
            matched_root = r
            break

    if matched_root is None:
        return {
            "allowed": False,
            "resolved_path": resolved_str,
            "matched_root": None,
            "reason": f"path escapes allowed_roots: {resolved_str}",
        }

    rel_posix = target.relative_to(matched_root).as_posix()
    name = target.name
    patterns: list[str] = list(deny_patterns or [])
    if check_sensitive:
        patterns.extend(DEFAULT_SENSITIVE_PATH_PATTERNS)

    for pat in patterns:
        norm_pat = pat.replace("\\", "/")
        if fnmatch.fnmatch(name, norm_pat) or fnmatch.fnmatch(rel_posix, norm_pat) or fnmatch.fnmatch(resolved_str, norm_pat):
            return {
                "allowed": False,
                "resolved_path": resolved_str,
                "matched_root": str(matched_root),
                "reason": f"path matched denied pattern {pat!r}",
            }

    return {
        "allowed": True,
        "resolved_path": resolved_str,
        "matched_root": str(matched_root),
        "reason": "ok",
    }


def validate_egress_url(
    url: str,
    *,
    allowed_domains: list[str] | None = None,
    denied_domains: list[str] | None = None,
    allowed_schemes: tuple[str, ...] = ("https",),
    block_private_ips: bool = True,
) -> dict[str, Any]:
    """校验 Agent 外发请求 URL 的协议、域名白/黑名单与私网 IP 字面量拦截（防 SSRF 与外泄）。

    输入：
        - ``url``：待校验目标 URL。
        - ``allowed_domains``：允许域名白名单（支持精确域名或 ``*.example.com``）；为 None 时不做白名单限制。
        - ``denied_domains``：禁止域名黑名单（优先于白名单）。
        - ``allowed_schemes``：允许协议元组（默认仅 ``("https",)``）。
        - ``block_private_ips``：是否拦截 ``localhost`` 及私网/回环/链路本地（如 ``169.254.169.254``）IP 字面量。
    输出：``{allowed, scheme, host, port, reason}``。
    副作用：无（纯字符串与 IP 解析，**不执行 DNS 查询**；防 DNS Rebinding 需在网络层/代理层配合执行）。
    """
    raw = clean_text(url)
    if not raw:
        return {"allowed": False, "scheme": "", "host": "", "port": None, "reason": "empty url"}

    parsed = urllib.parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        return {"allowed": False, "scheme": scheme, "host": host, "port": None, "reason": "invalid port"}

    if scheme not in tuple(s.lower() for s in allowed_schemes):
        return {
            "allowed": False,
            "scheme": scheme,
            "host": host,
            "port": port,
            "reason": f"scheme {scheme!r} not in allowed_schemes {allowed_schemes}",
        }
    if not host:
        return {"allowed": False, "scheme": scheme, "host": "", "port": port, "reason": "missing hostname"}

    if block_private_ips:
        if host in _LOCAL_HOSTNAMES or host.endswith(".localhost"):
            return {
                "allowed": False,
                "scheme": scheme,
                "host": host,
                "port": port,
                "reason": f"blocked local hostname: {host}",
            }
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return {
                "allowed": False,
                "scheme": scheme,
                "host": host,
                "port": port,
                "reason": f"blocked non-public IP literal: {host}",
            }

    for pat in denied_domains or []:
        if _match_domain(host, pat):
            return {
                "allowed": False,
                "scheme": scheme,
                "host": host,
                "port": port,
                "reason": f"host matched denied domain {pat!r}",
            }

    if allowed_domains is not None:
        if not any(_match_domain(host, pat) for pat in allowed_domains):
            return {
                "allowed": False,
                "scheme": scheme,
                "host": host,
                "port": port,
                "reason": f"host {host!r} not in allowed_domains",
            }

    return {"allowed": True, "scheme": scheme, "host": host, "port": port, "reason": "ok"}


def tag_value(
    value: Any,
    *,
    trust_level: str = "untrusted",
    sources: list[str] | tuple[str, ...] = (),
    sensitivity: str = "public",
    labels: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """为数据附着信任度、敏感度与来源血缘标签（CaMeL / FIDES 信息流追踪原语）。

    输入：
        - ``value``：原始数据值。
        - ``trust_level``：``untrusted`` | ``semi_trusted`` | ``trusted``（默认 ``untrusted``）。
        - ``sources``：数据来源标识列表（如 ``["web:https://...", "github:issue#42"]``）。
        - ``sensitivity``：``public`` | ``internal`` | ``confidential`` | ``secret``（默认 ``public``）。
        - ``labels``：可选业务自定义安全标签（如 ``["pii", "external_prompt"]``）。
    输出：标准带污点标签字典 ``{value, trust_level, sensitivity, sources, labels}``。
    副作用：无（纯计算）。
    失败：``trust_level`` 或 ``sensitivity`` 不合法时抛 ``InputInvalidError``。
    """
    if trust_level not in TRUST_RANK:
        raise InputInvalidError(f"invalid trust_level {trust_level!r}; expected one of {TRUST_LEVELS}")
    if sensitivity not in SENSITIVITY_RANK:
        raise InputInvalidError(f"invalid sensitivity {sensitivity!r}; expected one of {SENSITIVITY_LEVELS}")

    dedup_sources = list(dict.fromkeys(str(s).strip() for s in sources if str(s).strip()))
    dedup_labels = list(dict.fromkeys(str(lb).strip() for lb in labels if str(lb).strip()))
    return {
        "value": value,
        "trust_level": trust_level,
        "sensitivity": sensitivity,
        "sources": dedup_sources,
        "labels": dedup_labels,
    }


def propagate_taint(*items: dict[str, Any], value: Any = None) -> dict[str, Any]:
    """按保守格（Lattice）规则合并多个上游数据的血缘与污点标签。

    输入：一个或多个由 ``tag_value()`` 生成的字典，以及合成后的新 ``value``。
    输出：新带标签字典，取所有上游中**最低** ``trust_level``、**最高** ``sensitivity``，
          并保留去重后的 ``sources`` 与 ``labels`` 并集。
    副作用：无（不修改传入字典）。
    失败：未传入任何上游项或上游项缺少合法标签字段时抛 ``InputInvalidError``。
    """
    if not items:
        raise InputInvalidError("propagate_taint requires at least one tagged item")

    min_trust_rank = max(TRUST_RANK.values())
    max_sens_rank = 0
    merged_sources: list[str] = []
    merged_labels: list[str] = []

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise InputInvalidError(f"item[{idx}] must be a tagged dict")
        trust = item.get("trust_level")
        sens = item.get("sensitivity")
        if trust not in TRUST_RANK:
            raise InputInvalidError(f"item[{idx}] has invalid trust_level: {trust!r}")
        if sens not in SENSITIVITY_RANK:
            raise InputInvalidError(f"item[{idx}] has invalid sensitivity: {sens!r}")

        min_trust_rank = min(min_trust_rank, TRUST_RANK[trust])
        max_sens_rank = max(max_sens_rank, SENSITIVITY_RANK[sens])
        for src in item.get("sources") or []:
            s = str(src).strip()
            if s and s not in merged_sources:
                merged_sources.append(s)
        for lb in item.get("labels") or []:
            l_str = str(lb).strip()
            if l_str and l_str not in merged_labels:
                merged_labels.append(l_str)

    return {
        "value": value,
        "trust_level": TRUST_LEVELS[min_trust_rank],
        "sensitivity": SENSITIVITY_LEVELS[max_sens_rank],
        "sources": merged_sources,
        "labels": merged_labels,
    }


def check_flow_policy(
    tainted_item: dict[str, Any],
    *,
    min_trust: str = "trusted",
    max_sensitivity: str = "internal",
    blocked_labels: list[str] | None = None,
) -> dict[str, Any]:
    """在工具调用边界（Sink）校验数据流是否满足最低信任度、最高敏感度与禁用标签策略。

    输入：
        - ``tainted_item``：由 ``tag_value()`` 或 ``propagate_taint()`` 生成的字典。
        - ``min_trust``：Sink 要求的最低信任级别（默认 ``trusted``，防止不可信输入控制高危参数）。
        - ``max_sensitivity``：Sink 允许流出的最高敏感度（默认 ``internal``，防止机密数据外泄）。
        - ``blocked_labels``：禁止流入该 Sink 的标签列表。
    输出：``{allowed, violations, trust_level, sensitivity, sources}``。
    副作用：无（纯计算）。
    失败：策略级别或 ``tainted_item`` 标签不合法时抛 ``InputInvalidError``。
    """
    if min_trust not in TRUST_RANK:
        raise InputInvalidError(f"invalid min_trust: {min_trust!r}")
    if max_sensitivity not in SENSITIVITY_RANK:
        raise InputInvalidError(f"invalid max_sensitivity: {max_sensitivity!r}")
    if not isinstance(tainted_item, dict):
        raise InputInvalidError("tainted_item must be a dict")

    trust = tainted_item.get("trust_level")
    sens = tainted_item.get("sensitivity")
    if trust not in TRUST_RANK or sens not in SENSITIVITY_RANK:
        raise InputInvalidError("tainted_item missing valid trust_level or sensitivity")

    violations: list[str] = []
    if TRUST_RANK[trust] < TRUST_RANK[min_trust]:
        violations.append(f"trust_level {trust!r} is below required min_trust {min_trust!r}")
    if SENSITIVITY_RANK[sens] > SENSITIVITY_RANK[max_sensitivity]:
        violations.append(f"sensitivity {sens!r} exceeds allowed max_sensitivity {max_sensitivity!r}")

    item_labels = set(tainted_item.get("labels") or [])
    for blocked in blocked_labels or []:
        if blocked in item_labels:
            violations.append(f"blocked label present: {blocked!r}")

    return {
        "allowed": not violations,
        "violations": violations,
        "trust_level": trust,
        "sensitivity": sens,
        "sources": list(tainted_item.get("sources") or []),
    }


def _mask_secret(secret: str) -> str:
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}...{secret[-4:]}"


def scan_secrets(
    text: str,
    *,
    extra_patterns: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """扫描文本中的常见 API Key、Token 与私钥（返回脱敏预览，绝不回传完整明文）。

    输入：待扫描字符串；``extra_patterns`` 可追加 ``{pattern_name: regex}``。
    输出：按起始偏移排序的命中列表 ``[{pattern_name, masked_preview, start, end, length}]``。
    副作用：无（纯计算）。
    失败：自定义正则语法错误时抛 ``InputInvalidError``。
    """
    if not text:
        return []
    patterns = dict(DEFAULT_SECRET_PATTERNS)
    if extra_patterns:
        patterns.update(extra_patterns)

    hits: list[dict[str, Any]] = []
    for name, regex in patterns.items():
        try:
            compiled = re.compile(regex)
        except re.error as exc:
            raise InputInvalidError(f"invalid regex for pattern {name!r}: {exc}") from exc
        for m in compiled.finditer(text):
            matched = m.group(0)
            hits.append(
                {
                    "pattern_name": name,
                    "masked_preview": _mask_secret(matched),
                    "start": m.start(),
                    "end": m.end(),
                    "length": len(matched),
                }
            )
    hits.sort(key=lambda h: (h["start"], -h["length"], h["pattern_name"]))
    return hits


def _compile_secret_patterns(
    extra_patterns: dict[str, str] | None = None,
) -> list[tuple[str, re.Pattern[str]]]:
    patterns = dict(DEFAULT_SECRET_PATTERNS)
    if extra_patterns:
        patterns.update(extra_patterns)
    compiled_list: list[tuple[str, re.Pattern[str]]] = []
    for name, regex in patterns.items():
        try:
            compiled_list.append((name, re.compile(regex)))
        except re.error as exc:
            raise InputInvalidError(f"invalid regex for pattern {name!r}: {exc}") from exc
    return compiled_list


def _redact_text_compiled(
    text: str,
    compiled_patterns: list[tuple[str, re.Pattern[str]]],
    replacement_template: str,
) -> tuple[str, int]:
    if not text:
        return "", 0
    redacted = text
    total = 0
    for name, compiled in compiled_patterns:
        placeholder = replacement_template.format(name=name)
        redacted, count = compiled.subn(placeholder, redacted)
        total += count
    return redacted, total


def redact_secrets(
    text: str,
    *,
    extra_patterns: dict[str, str] | None = None,
    replacement_template: str = "[REDACTED:{name}]",
) -> tuple[str, int]:
    """将文本中命中的密钥替换为脱敏占位符（默认 ``[REDACTED:<pattern_name>]``）。

    输入：待脱敏字符串、可选 ``extra_patterns`` 与替换模板。
    输出：``(redacted_text, redacted_count)``。
    副作用：无（纯计算）。
    失败：自定义正则语法错误时抛 ``InputInvalidError``。
    """
    if not text:
        return "", 0
    compiled = _compile_secret_patterns(extra_patterns)
    return _redact_text_compiled(text, compiled, replacement_template)


def redact_structure(
    data: Any,
    *,
    extra_patterns: dict[str, str] | None = None,
    replacement_template: str = "[REDACTED:{name}]",
) -> tuple[Any, int]:
    """递归脱敏嵌套结构（``str`` / ``dict`` 值 / ``list`` / ``tuple``）中的明文密钥。

    输入：任意嵌套对象、可选 ``extra_patterns`` 与替换模板。
    输出：``(redacted_data, redacted_count)``；不修改传入对象，保留字典键与非字符串标量不变。
    副作用：无（纯计算）。
    失败：自定义正则语法错误时抛 ``InputInvalidError``。
    """
    compiled = _compile_secret_patterns(extra_patterns)

    def _walk(value: Any) -> tuple[Any, int]:
        if isinstance(value, str):
            return _redact_text_compiled(value, compiled, replacement_template)
        if isinstance(value, dict):
            total = 0
            out_dict: dict[Any, Any] = {}
            for k, v in value.items():
                cleaned, count = _walk(v)
                out_dict[k] = cleaned
                total += count
            return out_dict, total
        if isinstance(value, list):
            total = 0
            out_list: list[Any] = []
            for item in value:
                cleaned, count = _walk(item)
                out_list.append(cleaned)
                total += count
            return out_list, total
        if isinstance(value, tuple):
            total = 0
            out_items: list[Any] = []
            for item in value:
                cleaned, count = _walk(item)
                out_items.append(cleaned)
                total += count
            return tuple(out_items), total
        return value, 0

    return _walk(data)


def _iter_string_values(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            found.extend(_iter_string_values(v))
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            found.extend(_iter_string_values(v))
    return found


def evaluate_tool_call(
    tool_name: str,
    args: dict[str, Any],
    policy: dict[str, Any],
    *,
    tainted_args: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """确定性工具调用策略门禁（决策优先级：``deny`` > ``require_approval`` > ``allow``）。

    输入：
        - ``tool_name``：待调用工具名。
        - ``args``：工具参数字典。
        - ``policy``：声明式策略字典，支持以下可选键：
          - ``denied_tools`` / ``approval_required_tools`` / ``allowed_tools``（支持 glob）
          - ``denied_command_patterns`` / ``approval_command_patterns``（正则，校验 ``command``/``cmd``/``CommandLine``）
          - ``path_policy``：``{allowed_roots, deny_patterns?, check_sensitive?, arg_keys?}``
          - ``egress_policy``：``{allowed_domains?, denied_domains?, allowed_schemes?, block_private_ips?, arg_keys?}``
          - ``flow_policies``：``{arg_key: {min_trust?, max_sensitivity?, blocked_labels?}}``
          - ``block_secrets_in_args``：布尔值，为 True 时禁止参数中携带明文密钥
        - ``tainted_args``：可选参数污点字典 ``{arg_key: tagged_item}``。
    输出：``{decision, tool_name, matched_rules, reasons}``。
    副作用：若启用 ``path_policy`` 会只读解析路径符号链接；不修改传入字典。
    """
    name = clean_text(tool_name)
    if not name:
        raise InputInvalidError("tool_name must not be empty")
    if not isinstance(args, dict) or not isinstance(policy, dict):
        raise InputInvalidError("args and policy must be dicts")

    decision = "allow"
    matched_rules: list[str] = []
    reasons: list[str] = []

    def _escalate(new_decision: str, rule: str, reason: str) -> None:
        nonlocal decision
        if _DECISION_RANK[new_decision] > _DECISION_RANK[decision]:
            decision = new_decision
        matched_rules.append(rule)
        reasons.append(reason)

    for pat in policy.get("denied_tools") or []:
        if fnmatch.fnmatch(name, pat):
            _escalate("deny", f"denied_tools:{pat}", f"tool {name!r} matched denied pattern {pat!r}")

    allowed_tools = policy.get("allowed_tools")
    if allowed_tools is not None and not any(fnmatch.fnmatch(name, pat) for pat in allowed_tools):
        _escalate("deny", "allowed_tools", f"tool {name!r} is not in allowed_tools")

    for pat in policy.get("approval_required_tools") or []:
        if fnmatch.fnmatch(name, pat):
            _escalate("require_approval", f"approval_required_tools:{pat}", f"tool {name!r} requires approval")

    cmd_text = ""
    for k in ("command", "cmd", "CommandLine", "shell_command"):
        if isinstance(args.get(k), str) and args[k].strip():
            cmd_text = args[k]
            break

    if cmd_text:
        for regex in policy.get("denied_command_patterns") or []:
            if re.search(regex, cmd_text):
                _escalate("deny", f"denied_command_patterns:{regex}", f"command matched denied pattern {regex!r}")
        for regex in policy.get("approval_command_patterns") or []:
            if re.search(regex, cmd_text):
                _escalate(
                    "require_approval",
                    f"approval_command_patterns:{regex}",
                    f"command matched approval pattern {regex!r}",
                )

    path_pol = policy.get("path_policy")
    if isinstance(path_pol, dict) and path_pol.get("allowed_roots"):
        path_keys = path_pol.get("arg_keys") or ("path", "Path", "file_path", "target_path", "cwd")
        for key in path_keys:
            val = args.get(key)
            if isinstance(val, (str, pathlib.Path)) and str(val).strip():
                res = validate_path_scope(
                    val,
                    path_pol["allowed_roots"],
                    deny_patterns=path_pol.get("deny_patterns"),
                    check_sensitive=bool(path_pol.get("check_sensitive", True)),
                )
                if not res["allowed"]:
                    _escalate("deny", f"path_policy:{key}", res["reason"])

    egress_pol = policy.get("egress_policy")
    if isinstance(egress_pol, dict):
        url_keys = egress_pol.get("arg_keys") or ("url", "Url", "endpoint", "target_url")
        for key in url_keys:
            val = args.get(key)
            if isinstance(val, str) and val.strip():
                res = validate_egress_url(
                    val,
                    allowed_domains=egress_pol.get("allowed_domains"),
                    denied_domains=egress_pol.get("denied_domains"),
                    allowed_schemes=tuple(egress_pol.get("allowed_schemes") or ("https",)),
                    block_private_ips=bool(egress_pol.get("block_private_ips", True)),
                )
                if not res["allowed"]:
                    _escalate("deny", f"egress_policy:{key}", res["reason"])

    flow_pols = policy.get("flow_policies") or {}
    if isinstance(flow_pols, dict) and tainted_args:
        for arg_key, fpol in flow_pols.items():
            if arg_key not in tainted_args or not isinstance(fpol, dict):
                continue
            res = check_flow_policy(
                tainted_args[arg_key],
                min_trust=fpol.get("min_trust", "trusted"),
                max_sensitivity=fpol.get("max_sensitivity", "internal"),
                blocked_labels=fpol.get("blocked_labels"),
            )
            if not res["allowed"]:
                _escalate("deny", f"flow_policies:{arg_key}", "; ".join(res["violations"]))

    if policy.get("block_secrets_in_args"):
        for text in _iter_string_values(args):
            hits = scan_secrets(text)
            if hits:
                names = sorted({h["pattern_name"] for h in hits})
                _escalate("deny", "block_secrets_in_args", f"secret detected in tool arguments: {names}")
                break

    return {
        "decision": decision,
        "tool_name": name,
        "matched_rules": matched_rules,
        "reasons": reasons,
    }


def authorize_credential_use(
    credential_ref: str,
    target_url: str,
    broker_policy: dict[str, Any],
    *,
    method: str = "GET",
) -> dict[str, Any]:
    """凭证代理（Credential Broker）边界鉴权：校验密钥引用是否被授权注入到目标请求。

    输入：
        - ``credential_ref``：逻辑凭证标识（如 ``github_readonly``，非明文密钥）。
        - ``target_url``：即将注入鉴权头的目标 URL。
        - ``broker_policy``：``{credential_ref: {allowed_domains, allowed_methods?, allowed_path_prefixes?, allowed_schemes?}}``。
        - ``method``：HTTP 方法（默认 ``GET``）。
    输出：``{authorized, credential_ref, host, method, reason}``。
    副作用：无（纯计算，不接触明文密钥也不发起网络请求）。
    """
    ref = clean_text(credential_ref)
    verb = clean_text(method).upper() or "GET"
    if not ref or ref not in broker_policy:
        return {
            "authorized": False,
            "credential_ref": ref,
            "host": "",
            "method": verb,
            "reason": f"unknown credential_ref: {ref!r}",
        }

    rule = broker_policy[ref]
    if not isinstance(rule, dict):
        raise InputInvalidError(f"broker_policy[{ref!r}] must be a dict")

    egress = validate_egress_url(
        target_url,
        allowed_domains=rule.get("allowed_domains") or [],
        denied_domains=rule.get("denied_domains"),
        allowed_schemes=tuple(rule.get("allowed_schemes") or ("https",)),
        block_private_ips=bool(rule.get("block_private_ips", True)),
    )
    if not egress["allowed"]:
        return {
            "authorized": False,
            "credential_ref": ref,
            "host": egress["host"],
            "method": verb,
            "reason": egress["reason"],
        }

    allowed_methods = rule.get("allowed_methods")
    if allowed_methods is not None:
        norm_methods = {str(m).upper() for m in allowed_methods}
        if verb not in norm_methods:
            return {
                "authorized": False,
                "credential_ref": ref,
                "host": egress["host"],
                "method": verb,
                "reason": f"method {verb!r} not in allowed_methods {sorted(norm_methods)}",
            }

    path_prefixes = rule.get("allowed_path_prefixes")
    if path_prefixes is not None:
        req_path = urllib.parse.urlsplit(target_url).path or "/"
        if not any(req_path.startswith(prefix) for prefix in path_prefixes):
            return {
                "authorized": False,
                "credential_ref": ref,
                "host": egress["host"],
                "method": verb,
                "reason": f"path {req_path!r} not in allowed_path_prefixes",
            }

    return {
        "authorized": True,
        "credential_ref": ref,
        "host": egress["host"],
        "method": verb,
        "reason": "ok",
    }


def build_sandbox_profile(
    *,
    workspace_root: pathlib.Path | str,
    writable_paths: list[pathlib.Path | str] | None = None,
    read_only_paths: list[pathlib.Path | str] | None = None,
    denied_paths: list[str] | None = None,
    allowed_domains: list[str] | None = None,
    allow_network: bool = False,
) -> dict[str, Any]:
    """生成标准化沙箱隔离策略配置（可直接序列化对接 Seatbelt / bubblewrap / sandbox-runtime）。

    输入：
        - ``workspace_root``：工作区根目录（默认纳入可写路径）。
        - ``writable_paths`` / ``read_only_paths`` / ``denied_paths``：文件系统访问控制列表。
        - ``allowed_domains``：网络出口域名白名单；仅当 ``allow_network=True`` 或提供域名时开启出网。
    输出：JSON 可序列化的沙箱配置字典。
    副作用：调用 ``Path.resolve(strict=False)`` 规范化路径（只读，不创建目录）。
    """
    ws = str(pathlib.Path(workspace_root).expanduser().resolve(strict=False))
    writable = [ws]
    for p in writable_paths or []:
        rp = str(pathlib.Path(p).expanduser().resolve(strict=False))
        if rp not in writable:
            writable.append(rp)

    readonly: list[str] = []
    for p in read_only_paths or []:
        rp = str(pathlib.Path(p).expanduser().resolve(strict=False))
        if rp not in readonly:
            readonly.append(rp)

    deny_list = list(DEFAULT_SENSITIVE_PATH_PATTERNS)
    for pat in denied_paths or []:
        if pat not in deny_list:
            deny_list.append(pat)

    domains = list(dict.fromkeys(d.strip().lower() for d in (allowed_domains or []) if d.strip()))
    network_enabled = bool(allow_network or domains)

    return {
        "schema_version": "1.0",
        "filesystem": {
            "workspace_root": ws,
            "allow_write": writable,
            "allow_read_only": readonly,
            "deny_patterns": deny_list,
        },
        "network": {
            "enabled": network_enabled,
            "allowed_domains": domains,
            "block_private_ips": True,
        },
    }


def build_audit_event(
    *,
    action: str,
    decision: str,
    actor: str,
    tool_name: str = "",
    reason: str = "",
    timestamp: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造标准 UTC 安全审计事件（自动脱敏 ``reason`` 中可能残留的明文密钥）。

    输入：
        - ``action``：事件动作（如 ``tool_call``、``credential_broker``、``egress_check``）。
        - ``decision``：``allow`` | ``require_approval`` | ``deny``。
        - ``actor``：调用主体标识（如 ``agent:coder-1``）。
        - ``timestamp``：可选 ISO-8601 时间戳；为空时取当前 UTC 时间。
    输出：JSON 可序列化的安全审计事件字典。
    副作用：当 ``timestamp`` 为 None 时读取系统 UTC 时钟。
    失败：``decision`` 非法或 ``action`` / ``actor`` 为空时抛 ``InputInvalidError``。
    """
    clean_action = clean_text(action)
    clean_actor = clean_text(actor)
    if not clean_action or not clean_actor:
        raise InputInvalidError("action and actor must not be empty")
    if decision not in VALID_DECISIONS:
        raise InputInvalidError(f"invalid decision {decision!r}; expected one of {VALID_DECISIONS}")

    ts = format_utc(parse_as_of(timestamp))
    safe_reason, _ = redact_secrets(clean_text(reason))
    event: dict[str, Any] = {
        "timestamp": ts,
        "action": clean_action,
        "decision": decision,
        "actor": clean_actor,
        "tool_name": clean_text(tool_name),
        "reason": safe_reason,
    }
    if metadata:
        event["metadata"] = dict(metadata)
    return event
