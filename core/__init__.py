"""公共错误、原子读写、Schema 校验及文本与时间工具。"""
from libs.core.errors import (
    BudgetExceededError,
    ContractViolationError,
    InputInvalidError,
    LibraryError,
    SourceUnavailableError,
)
from libs.core.io import (
    read_json,
    validate_json_schema,
    write_json,
    write_text,
)
from libs.core.text import (
    BOILERPLATE_TEXTS,
    PLACEHOLDERS,
    clean_text,
    fingerprint,
    format_utc,
    is_placeholder,
    normalize_url,
    parse_as_of,
)

__all__ = [
    "LibraryError",
    "InputInvalidError",
    "SourceUnavailableError",
    "ContractViolationError",
    "BudgetExceededError",
    "read_json",
    "write_json",
    "write_text",
    "validate_json_schema",
    "PLACEHOLDERS",
    "BOILERPLATE_TEXTS",
    "is_placeholder",
    "clean_text",
    "parse_as_of",
    "format_utc",
    "normalize_url",
    "fingerprint",
]
