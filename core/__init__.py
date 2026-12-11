"""libs/core — Scaffold 公共底座（统一异常、原子读写、内容缓存、预算账本、通用文本/时间工具）。"""
from libs.core.budget import BudgetLedger
from libs.core.cache import ContentCache, cache_key
from libs.core.errors import (
    BudgetExceededError,
    ContractViolationError,
    InputInvalidError,
    ScaffoldError,
    SourceUnavailableError,
)
from libs.core.io import (
    append_jsonl,
    make_envelope,
    read_json,
    read_jsonl,
    run_scaffold_checks,
    validate_json_schema,
    write_json,
)
from libs.core.text import (
    BOILERPLATE_TEXTS,
    PLACEHOLDERS,
    canonical_link_key,
    clean_text,
    fingerprint,
    format_utc,
    host_identity,
    is_placeholder,
    normalize_url,
    parse_as_of,
)

__all__ = [
    "ScaffoldError",
    "InputInvalidError",
    "SourceUnavailableError",
    "ContractViolationError",
    "BudgetExceededError",
    "read_json",
    "write_json",
    "append_jsonl",
    "read_jsonl",
    "validate_json_schema",
    "make_envelope",
    "run_scaffold_checks",
    "cache_key",
    "ContentCache",
    "BudgetLedger",
    "PLACEHOLDERS",
    "BOILERPLATE_TEXTS",
    "is_placeholder",
    "clean_text",
    "parse_as_of",
    "format_utc",
    "normalize_url",
    "canonical_link_key",
    "host_identity",
    "fingerprint",
]
