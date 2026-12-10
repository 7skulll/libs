"""libs/core/errors.py — Scaffold v2.3 统一语义异常。

底层报错统一翻译为以下异常，禁止新增第五类失败码。
"""
from __future__ import annotations


class ScaffoldError(Exception):
    """Base semantic error carrying a fixed Scaffold v2.3 error code."""

    code: str = "CONTRACT_VIOLATION"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class InputInvalidError(ScaffoldError):
    """入参不合 Schema 或输入素材损坏。"""

    code = "INPUT_INVALID"


class SourceUnavailableError(ScaffoldError):
    """外部网络、接口或限流故障（可重试或降级）。"""

    code = "SOURCE_UNAVAILABLE"


class ContractViolationError(ScaffoldError):
    """交卷货不对板、checks 未通过或未捕获内部异常。"""

    code = "CONTRACT_VIOLATION"


class BudgetExceededError(ScaffoldError):
    """超时或资源超限。"""

    code = "BUDGET_EXCEEDED"
