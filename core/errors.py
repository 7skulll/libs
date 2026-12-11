"""公共错误类型。调用方可以按异常类型或错误码处理失败。"""
from __future__ import annotations


class LibraryError(Exception):
    """Base error with a machine-readable code and a diagnostic message."""

    code: str = "CONTRACT_VIOLATION"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class InputInvalidError(LibraryError):
    """入参不合 Schema 或输入素材损坏。"""

    code = "INPUT_INVALID"


class SourceUnavailableError(LibraryError):
    """外部网络、接口或限流故障（可重试或降级）。"""

    code = "SOURCE_UNAVAILABLE"


class ContractViolationError(LibraryError):
    """结果或外部回调的输出不符合接口约定。"""

    code = "CONTRACT_VIOLATION"


class BudgetExceededError(LibraryError):
    """超时或资源超限。"""

    code = "BUDGET_EXCEEDED"
