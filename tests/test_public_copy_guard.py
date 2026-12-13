from __future__ import annotations

import pytest

from libs.core.errors import InputInvalidError
from libs.guard_kit import (
    load_sensitive_env_literals,
    redact_public_copy,
    scan_public_copy,
)


def test_scan_public_copy_blocks_secrets_and_internal_topology(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        'OPENAI_API_KEY="my-super-secret-value-999"\nPUBLIC_NAME=hello\n',
        encoding="utf-8",
    )
    literals = load_sensitive_env_literals(env_file)
    assert literals == ["my-super-secret-value-999"]

    leaky = (
        "接口地址 http://192.168.1.20:8080 路径 /Users/alice/work/app.py "
        "真值 my-super-secret-value-999 域名 api.corp.internal"
    )
    res = scan_public_copy(leaky, env_literals=literals)
    assert res["allowed"] is False
    cats = {f["category"] for f in res["blocked"]}
    assert {"proxy_ip", "internal_path", "env_value", "internal_host"} <= cats
    # Never echo full secret in snippet
    for finding in res["blocked"]:
        assert "my-super-secret-value-999" not in finding["snippet"]


def test_scan_public_copy_warn_only_and_no_semver_false_positive():
    tech_post = "在 macOS 10.15.7 上对比了 claude-3-5-sonnet 与其他模型，本段由 AI 生成用于演示。"
    res = scan_public_copy(tech_post)
    assert res["allowed"] is True
    assert res["blocked"] == []
    warn_cats = {f["category"] for f in res["warnings"]}
    assert {"model_name", "ai_disclosure"} <= warn_cats


def test_redact_public_copy_replaces_only_blocked_by_default():
    text = "使用 OPENAI_API_KEY 并由 AI 生成，测试地址 localhost:7860"
    redacted, hits = redact_public_copy(text)
    assert "[REDACTED]" in redacted
    assert "OPENAI_API_KEY" not in redacted
    assert "localhost:7860" not in redacted
    assert "由 AI 生成" in redacted
    assert len(hits) == 2

    with pytest.raises(InputInvalidError):
        scan_public_copy(None)  # type: ignore[arg-type]
