"""公共错误、读写、缓存、预算及文本与时间工具。"""

from libs.core.budget import BudgetLedger, BudgetReservation, BudgetSummary
from libs.core.cache import ContentCache, cache_key
from libs.core.errors import (
    BudgetExceededError,
    ContractViolationError,
    InputInvalidError,
    LibraryError,
    SourceUnavailableError,
)
from libs.core.io import (
    append_jsonl,
    read_json,
    read_jsonl,
    validate_json_schema,
    write_json,
    write_text,
)
from libs.core.text import (
    BOILERPLATE_TEXTS,
    PLACEHOLDERS,
    canonical_link_key,
    clean_text,
    fingerprint,
    format_utc,
    host_identity,
    in_time_window,
    is_placeholder,
    normalize_url,
    parse_as_of,
    parse_datetime_to_utc,
    resolve_time_window,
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
    "append_jsonl",
    "read_jsonl",
    "validate_json_schema",
    "cache_key",
    "ContentCache",
    "BudgetLedger",
    "BudgetReservation",
    "BudgetSummary",
    "PLACEHOLDERS",
    "BOILERPLATE_TEXTS",
    "is_placeholder",
    "clean_text",
    "parse_as_of",
    "parse_datetime_to_utc",
    "resolve_time_window",
    "in_time_window",
    "format_utc",
    "normalize_url",
    "canonical_link_key",
    "host_identity",
    "fingerprint",
]
