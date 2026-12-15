"""libs/eval_kit.py — AI 与 Agent 评测统计、预登记协议、严格回放与 IR 指标原语（仅依赖标准库与 libs.core）。

提供：
1. ``align_eval_cases`` / ``paired_delta_interval``：A/B 严格配对对齐与固定种子配对 Bootstrap 置信区间；
2. ``wilson_interval`` / ``newcombe_diff_interval`` / ``compare_binary_arms``：二元通过率区间与三类缺失分离对比；
3. ``canonical_sha256`` / ``freeze_protocol`` / ``verify_protocol``：防篡改评测预登记协议冻结与校验；
4. ``fingerprint_request`` / ``ReplayCassette``：严格漂移检测的确定性录制/回放；
5. ``diff_prompt_prefix``：两次已渲染请求的有序块前缀差分，定位首个影响复用的变化区域；
6. ``compute_ir_metrics`` / ``compute_judgment_coverage`` / ``summarize_rag_eval``：RAG 检索 IR 指标与拒答口径汇总。
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import hashlib
import json
import math
import random
from typing import Any, Sequence

from libs.core.errors import ContractViolationError, InputInvalidError


def _finite_score(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return float(value)


def _index_eval_records(
    records: Sequence[dict[str, Any]],
    *,
    key_field: str,
    label: str,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
        raise InputInvalidError(f"{label} must be a sequence of record dicts")
    indexed: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for idx, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise InputInvalidError(f"{label}[{idx}] must be a dict")
        raw_key = rec.get(key_field)
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise InputInvalidError(f"{label}[{idx}] missing non-empty key field {key_field!r}")
        key = raw_key.strip()
        if key in indexed:
            duplicates.add(key)
        else:
            indexed[key] = rec
    for dup in duplicates:
        indexed.pop(dup, None)
    return indexed, sorted(duplicates)


def align_eval_cases(
    baseline: Sequence[dict[str, Any]],
    candidate: Sequence[dict[str, Any]],
    *,
    expected_keys: Sequence[str] | None = None,
    key_field: str = "case_id",
    score_field: str = "score",
    protocol_fields: Sequence[str] = ("dataset_version", "protocol"),
) -> dict[str, Any]:
    """按用例 ID 与评测协议严格配对 A/B 评测记录，缺失分值绝不静默补 0。

    输入：基线与候选评测记录序列；可选 ``expected_keys``（完整评测集 ID 列表）与需要严格一致的
    ``protocol_fields``。任何一侧存在重复键、缺失样本、协议字段不一致或非有限分值时，
    均单独列出且不混入 ``pairs``。
    输出：``{pairs, missing, missing_scores, duplicate_keys, mismatched, coverage}``。
    副作用：无（纯计算，不访问文件、网络或模型）。
    """
    base_map, base_dups = _index_eval_records(baseline, key_field=key_field, label="baseline")
    cand_map, cand_dups = _index_eval_records(candidate, key_field=key_field, label="candidate")

    dup_union = set(base_dups) | set(cand_dups)
    expected_set = {str(k).strip() for k in (expected_keys or ()) if str(k).strip()}
    universe = sorted((set(base_map) | set(cand_map) | expected_set) - dup_union)

    pairs: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    missing_scores: list[dict[str, Any]] = []
    mismatched: list[dict[str, Any]] = []

    for key in universe:
        b = base_map.get(key)
        c = cand_map.get(key)
        if b is None or c is None:
            missing_in: list[str] = []
            if b is None:
                missing_in.append("baseline")
            if c is None:
                missing_in.append("candidate")
            missing.append({"case_id": key, "missing_in": missing_in})
            continue

        proto_diffs: list[dict[str, Any]] = []
        for field in protocol_fields:
            if field in b or field in c:
                if b.get(field) != c.get(field):
                    proto_diffs.append(
                        {"field": field, "baseline": b.get(field), "candidate": c.get(field)}
                    )
        if proto_diffs:
            mismatched.append({"case_id": key, "differences": proto_diffs})
            continue

        b_score = _finite_score(b.get(score_field))
        c_score = _finite_score(c.get(score_field))
        if b_score is None or c_score is None:
            missing_score_in: list[str] = []
            if b_score is None:
                missing_score_in.append("baseline")
            if c_score is None:
                missing_score_in.append("candidate")
            missing_scores.append({"case_id": key, "missing_in": missing_score_in})
            continue

        pairs.append(
            {
                "case_id": key,
                "baseline_score": b_score,
                "candidate_score": c_score,
                "delta": round(c_score - b_score, 6),
            }
        )

    expected_count = len(expected_set) if expected_set else len(universe) + len(dup_union)
    coverage_ratio = round(len(pairs) / expected_count, 4) if expected_count > 0 else None
    is_complete = (
        expected_count > 0
        and not missing
        and not missing_scores
        and not mismatched
        and not base_dups
        and not cand_dups
    )
    return {
        "pairs": pairs,
        "missing": missing,
        "missing_scores": missing_scores,
        "duplicate_keys": {"baseline": base_dups, "candidate": cand_dups},
        "mismatched": mismatched,
        "coverage": {
            "expected_count": expected_count,
            "paired_count": len(pairs),
            "coverage_ratio": coverage_ratio,
            "is_complete": is_complete,
        },
    }


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    weight = pos - lo
    return sorted_values[lo] * (1.0 - weight) + sorted_values[hi] * weight


def paired_delta_interval(
    pairs: Sequence[dict[str, Any]],
    *,
    seed: int = 0,
    resamples: int = 2000,
    confidence: float = 0.95,
    min_pairs: int = 5,
) -> dict[str, Any]:
    """对配对评测样本计算平均差分（candidate - baseline）与固定种子配对 bootstrap 置信区间。

    参考 SciPy ``stats.bootstrap(..., paired=True)`` 语义：每次重采样抽取同一批样本对索引，
    不独立重采样两组。样本数小于 ``min_pairs`` 时保守返回 ``verdict="insufficient_data"``。

    输入：``align_eval_cases()["pairs"]`` 或含 ``baseline_score``/``candidate_score``（或 ``delta``）的字典列表。
    输出：``{n, delta, interval, confidence, resamples, seed, wins, verdict, diagnostics}``。
    副作用：无（纯计算，固定 ``seed`` 下结果完全可复现）。
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise InputInvalidError(f"seed must be an integer, got: {seed!r}")
    if isinstance(resamples, bool) or not isinstance(resamples, int) or resamples < 100:
        raise InputInvalidError(f"resamples must be an integer >= 100, got: {resamples!r}")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not (0 < float(confidence) < 1):
        raise InputInvalidError(f"confidence must be in (0, 1), got: {confidence!r}")
    if isinstance(min_pairs, bool) or not isinstance(min_pairs, int) or min_pairs < 1:
        raise InputInvalidError(f"min_pairs must be an integer >= 1, got: {min_pairs!r}")

    deltas: list[float] = []
    cand_wins = 0
    base_wins = 0
    ties = 0

    for idx, pair in enumerate(pairs):
        if not isinstance(pair, dict):
            raise InputInvalidError(f"pairs[{idx}] must be a dict")
        if "baseline_score" in pair and "candidate_score" in pair:
            b = _finite_score(pair["baseline_score"])
            c = _finite_score(pair["candidate_score"])
            if b is None or c is None:
                raise InputInvalidError(f"pairs[{idx}] contains non-finite baseline/candidate score")
            d = c - b
        elif "delta" in pair:
            d_val = _finite_score(pair["delta"])
            if d_val is None:
                raise InputInvalidError(f"pairs[{idx}] contains non-finite delta")
            d = d_val
        else:
            raise InputInvalidError(
                f"pairs[{idx}] must contain ('baseline_score', 'candidate_score') or 'delta'"
            )
        deltas.append(d)
        if d > 0:
            cand_wins += 1
        elif d < 0:
            base_wins += 1
        else:
            ties += 1

    n = len(deltas)
    if n == 0:
        return {
            "n": 0,
            "delta": None,
            "interval": None,
            "confidence": float(confidence),
            "resamples": resamples,
            "seed": seed,
            "wins": {"candidate": 0, "baseline": 0, "ties": 0},
            "verdict": "insufficient_data",
            "diagnostics": ["no_valid_pairs"],
        }

    mean_delta = sum(deltas) / n
    diagnostics: list[str] = []
    if n < min_pairs:
        diagnostics.append(f"small_sample: n={n} < min_pairs={min_pairs}")
    if min(deltas) == max(deltas):
        diagnostics.append("zero_variance")
        ci_low = mean_delta
        ci_high = mean_delta
    else:
        rng = random.Random(seed)
        boot_means: list[float] = []
        for _ in range(resamples):
            total = 0.0
            for _ in range(n):
                total += deltas[rng.randrange(n)]
            boot_means.append(total / n)
        boot_means.sort()
        alpha = (1.0 - float(confidence)) / 2.0
        ci_low = _percentile(boot_means, alpha)
        ci_high = _percentile(boot_means, 1.0 - alpha)

    if n < min_pairs:
        verdict = "insufficient_data"
    elif ci_low > 0:
        verdict = "candidate_better"
    elif ci_high < 0:
        verdict = "baseline_better"
    else:
        verdict = "inconclusive"

    return {
        "n": n,
        "delta": round(mean_delta, 6),
        "interval": [round(ci_low, 6), round(ci_high, 6)],
        "confidence": float(confidence),
        "resamples": resamples,
        "seed": seed,
        "wins": {"candidate": cand_wins, "baseline": base_wins, "ties": ties},
        "verdict": verdict,
        "diagnostics": diagnostics,
    }


# ---------------------------------------------------------------------------
# 2. Binary Pass-Rate Intervals (Wilson / Newcombe) & Arm Comparison
# ---------------------------------------------------------------------------

VALID_TRIAL_VERDICTS: frozenset[str] = frozenset({"pass", "fail", "inconclusive", "infra_error"})


def wilson_interval(successes: int, total: int, *, z: float = 1.96) -> tuple[float, float] | None:
    """计算单个二元通过率的 Wilson 得分区间；无有效分母时返回 ``None``。"""
    if type(successes) is not int or type(total) is not int or successes < 0 or total < 0 or successes > total:
        raise InputInvalidError("successes and total must be non-negative ints with successes <= total")
    if isinstance(z, bool) or not isinstance(z, (int, float)) or not math.isfinite(z) or z <= 0:
        raise InputInvalidError("z must be a positive finite number")
    if total == 0:
        return None
    phat = successes / total
    z2 = z * z
    denom = 1.0 + z2 / total
    centre = (phat + z2 / (2.0 * total)) / denom
    spread = z * math.sqrt(phat * (1.0 - phat) / total + z2 / (4.0 * total * total)) / denom
    return (round(max(0.0, centre - spread), 4), round(min(1.0, centre + spread), 4))


def newcombe_diff_interval(
    baseline_successes: int,
    baseline_total: int,
    candidate_successes: int,
    candidate_total: int,
    *,
    z: float = 1.96,
) -> dict[str, Any]:
    """计算两独立臂二元通过率差（``candidate - baseline``）的 Newcombe 混合得分区间。"""
    w_base = wilson_interval(baseline_successes, baseline_total, z=z)
    w_cand = wilson_interval(candidate_successes, candidate_total, z=z)
    if w_base is None or w_cand is None:
        return {
            "baseline_rate": None if baseline_total == 0 else round(baseline_successes / baseline_total, 4),
            "candidate_rate": None if candidate_total == 0 else round(candidate_successes / candidate_total, 4),
            "delta": None,
            "interval": None,
            "baseline_interval": w_base,
            "candidate_interval": w_cand,
        }
    r_base = baseline_successes / baseline_total
    r_cand = candidate_successes / candidate_total
    delta = r_cand - r_base
    lo_b, hi_b = w_base
    lo_c, hi_c = w_cand
    lower = delta - math.sqrt((r_cand - lo_c) ** 2 + (hi_b - r_base) ** 2)
    upper = delta + math.sqrt((hi_c - r_cand) ** 2 + (r_base - lo_b) ** 2)
    return {
        "baseline_rate": round(r_base, 4),
        "candidate_rate": round(r_cand, 4),
        "delta": round(delta, 4),
        "interval": (round(max(-1.0, lower), 4), round(min(1.0, upper), 4)),
        "baseline_interval": w_base,
        "candidate_interval": w_cand,
    }


def _summarize_binary_arm(verdicts: Sequence[str], planned: int | None, z: float) -> dict[str, Any]:
    if isinstance(verdicts, (str, bytes)) or not isinstance(verdicts, Sequence):
        raise InputInvalidError("verdicts must be a sequence of verdict strings")
    counts = {"pass": 0, "fail": 0, "inconclusive": 0, "infra_error": 0}
    for v in verdicts:
        if v not in VALID_TRIAL_VERDICTS:
            raise InputInvalidError(f"Unknown verdict {v!r}; expected one of {sorted(VALID_TRIAL_VERDICTS)}")
        counts[v] += 1
    denom = counts["pass"] + counts["fail"]
    rate = counts["pass"] / denom if denom else None
    missing = max(0, planned - len(verdicts)) if planned is not None else 0
    return {
        "planned": planned,
        "observed": len(verdicts),
        "missing": missing,
        "pass": counts["pass"],
        "fail": counts["fail"],
        "inconclusive": counts["inconclusive"],
        "infra_error": counts["infra_error"],
        "denominator": denom,
        "rate": None if rate is None else round(rate, 4),
        "interval": wilson_interval(counts["pass"], denom, z=z),
    }


def compare_binary_arms(
    baseline_verdicts: Sequence[str],
    candidate_verdicts: Sequence[str],
    *,
    planned: int | None = None,
    improve_threshold: float = 0.0,
    regress_threshold: float = 0.0,
    z: float = 1.96,
) -> dict[str, Any]:
    """比较基线与候选臂的重复二元试验结果，显式分离 ``missing`` / ``infra_error`` / ``inconclusive``。

    仅当 Newcombe 区间排除 0 且差值达到预登记门槛时才给出 ``improved`` 或 ``regressed`` 方向。
    """
    if planned is not None and (type(planned) is not int or planned < 0):
        raise InputInvalidError("planned must be a non-negative integer or None")
    base = _summarize_binary_arm(baseline_verdicts, planned, z)
    cand = _summarize_binary_arm(candidate_verdicts, planned, z)
    diff = newcombe_diff_interval(
        base["pass"], base["denominator"], cand["pass"], cand["denominator"], z=z
    )
    delta = diff["delta"]
    interval = diff["interval"]
    if delta is None or interval is None:
        direction = "inconclusive"
    else:
        lo, hi = interval
        if lo > 0 and delta >= improve_threshold:
            direction = "improved"
        elif hi < 0 and -delta >= regress_threshold:
            direction = "regressed"
        elif lo > 0:
            direction = "higher_but_below_threshold"
        elif hi < 0:
            direction = "lower_but_below_threshold"
        else:
            direction = "no_difference_observed"

    return {
        "baseline": base,
        "candidate": cand,
        "delta": delta,
        "interval": interval,
        "direction": direction,
    }


# ---------------------------------------------------------------------------
# 3. Tamper-Evident Protocol Preregistration
# ---------------------------------------------------------------------------


def canonical_sha256(value: Any) -> str:
    """对 JSON 可序列化对象计算规范化 SHA-256 摘要（排序键、紧凑分隔、保留非 ASCII）。"""
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def freeze_protocol(protocol: dict[str, Any], *, hash_field: str = "sha256") -> dict[str, Any]:
    """冻结评测预登记协议：返回带规范化 ``sha256`` 摘要的新字典，不修改原输入。"""
    if not isinstance(protocol, dict):
        raise InputInvalidError("protocol must be a dict")
    if not isinstance(hash_field, str) or not hash_field.strip():
        raise InputInvalidError("hash_field must be a non-empty string")
    body = {k: deepcopy(v) for k, v in protocol.items() if k != hash_field}
    frozen = deepcopy(body)
    frozen[hash_field] = canonical_sha256(body)
    return frozen


def verify_protocol(document: dict[str, Any], *, hash_field: str = "sha256") -> bool:
    """校验已冻结的预登记协议是否被篡改；摘要缺失或不匹配时抛 ``ContractViolationError``。"""
    if not isinstance(document, dict):
        raise InputInvalidError("document must be a dict")
    expected = document.get(hash_field)
    if not isinstance(expected, str) or not expected.strip():
        raise ContractViolationError(f"Protocol missing non-empty {hash_field!r} digest")
    body = {k: v for k, v in document.items() if k != hash_field}
    actual = canonical_sha256(body)
    if actual != expected:
        raise ContractViolationError(
            f"Protocol digest mismatch: expected {expected!r}, computed {actual!r}"
        )
    return True


# ---------------------------------------------------------------------------
# 4. Strict-Drift Replay Cassette
# ---------------------------------------------------------------------------

DEFAULT_NON_SEMANTIC_FIELDS: frozenset[str] = frozenset({
    "timestamp", "usage", "response_id", "response_model", "duration_ms",
    "error_message", "details", "artifact", "run_id",
})


def _strip_non_semantic(value: Any, ignored: frozenset[str]) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_non_semantic(v, ignored)
            for k, v in value.items()
            if k not in ignored
        }
    if isinstance(value, list):
        return [_strip_non_semantic(item, ignored) for item in value]
    return value


def fingerprint_request(
    request: dict[str, Any],
    *,
    ignore_fields: Sequence[str] = tuple(DEFAULT_NON_SEMANTIC_FIELDS),
) -> dict[str, str]:
    """剔除非语义字段后，为请求的每个顶层组件计算确定性 SHA-256 指纹。"""
    if not isinstance(request, dict):
        raise InputInvalidError("request must be a dict")
    ignored = frozenset(ignore_fields)
    cleaned = _strip_non_semantic(request, ignored)
    return {key: canonical_sha256(val) for key, val in sorted(cleaned.items())}


class ReplayCassette:
    """严格漂移检测的顺序录制/回放盒：遇到任何请求组件漂移或耗尽即抛 ``ContractViolationError``，绝不静默回退。"""

    VERSION = 2

    def __init__(self, entries: Sequence[dict[str, Any]]) -> None:
        if isinstance(entries, (str, bytes)) or not isinstance(entries, Sequence) or not entries:
            raise InputInvalidError("entries must be a non-empty sequence of dicts")
        validated: list[dict[str, Any]] = []
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise InputInvalidError(f"entries[{idx}] must be a dict")
            fp = entry.get("fingerprint")
            resp = entry.get("response")
            if not isinstance(fp, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in fp.items()):
                raise InputInvalidError(f"entries[{idx}].fingerprint must be dict[str, str]")
            if not isinstance(resp, dict):
                raise InputInvalidError(f"entries[{idx}].response must be a dict")
            validated.append({"fingerprint": dict(fp), "response": deepcopy(resp)})
        self._entries = tuple(validated)
        self._cursor = 0

    @property
    def remaining(self) -> int:
        return len(self._entries) - self._cursor

    def replay(
        self,
        request: dict[str, Any],
        *,
        ignore_fields: Sequence[str] = tuple(DEFAULT_NON_SEMANTIC_FIELDS),
    ) -> dict[str, Any]:
        if self._cursor >= len(self._entries):
            raise ContractViolationError(
                f"Cassette exhausted at request index {self._cursor} (total {len(self._entries)})"
            )
        actual_fp = fingerprint_request(request, ignore_fields=ignore_fields)
        expected_entry = self._entries[self._cursor]
        expected_fp = expected_entry["fingerprint"]
        drifts: list[dict[str, Any]] = []
        for key in sorted(set(expected_fp) | set(actual_fp)):
            if expected_fp.get(key) != actual_fp.get(key):
                drifts.append(
                    {"component": key, "expected": expected_fp.get(key), "actual": actual_fp.get(key)}
                )
        if drifts:
            first = drifts[0]
            raise ContractViolationError(
                f"Cassette drift at request {self._cursor} component {first['component']!r}: "
                f"expected {first['expected']!r}, got {first['actual']!r}"
            )
        self._cursor += 1
        return deepcopy(expected_entry["response"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "cassette_version": self.VERSION,
            "entries": [deepcopy(e) for e in self._entries],
        }

    @classmethod
    def from_dict(cls, document: dict[str, Any]) -> "ReplayCassette":
        if not isinstance(document, dict) or document.get("cassette_version") != cls.VERSION:
            raise InputInvalidError(f"Unsupported cassette_version; expected {cls.VERSION}")
        return cls(document.get("entries", []))


# ---------------------------------------------------------------------------
# 5. Rendered Prompt Prefix Drift Diagnosis
# ---------------------------------------------------------------------------


def _normalize_prefix_side(side: Any, label: str, block_size: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if isinstance(side, Mapping):
        blocks = side.get("blocks")
        identity = side.get("identity", {})
        if not isinstance(identity, Mapping):
            raise InputInvalidError(f"{label}.identity must be a mapping")
    elif isinstance(side, Sequence) and not isinstance(side, (str, bytes, bytearray)):
        blocks = side
        identity = {}
    else:
        raise InputInvalidError(f"{label} must be a mapping with 'blocks' or a sequence of blocks")
    if isinstance(blocks, (str, bytes, bytearray)) or not isinstance(blocks, Sequence):
        raise InputInvalidError(f"{label}.blocks must be a sequence of block mappings")

    normalized: list[dict[str, Any]] = []
    for idx, block in enumerate(blocks):
        field = f"{label}.blocks[{idx}]"
        if not isinstance(block, Mapping):
            raise InputInvalidError(f"{field} must be a mapping")
        digest = block.get("digest")
        if not isinstance(digest, str) or not digest.strip():
            raise InputInvalidError(f"{field}.digest must be a non-empty string")
        region = block.get("region")
        if region is not None and not isinstance(region, str):
            raise InputInvalidError(f"{field}.region must be a string or None")
        tokens = block.get("tokens")
        if tokens is not None:
            if isinstance(tokens, bool) or not isinstance(tokens, int) or tokens < 1:
                raise InputInvalidError(f"{field}.tokens must be an integer >= 1 or None")
            if tokens > block_size:
                raise InputInvalidError(
                    f"{field}.tokens ({tokens}) exceeds block_size ({block_size}); blocks must share one alignment"
                )
        normalized.append({"digest": digest, "region": region, "tokens": tokens})
    return normalized, dict(identity)


def diff_prompt_prefix(
    before: Any,
    after: Any,
    *,
    block_size: int,
    identity_fields: Sequence[str] = (),
) -> dict[str, Any]:
    """比较两次已渲染请求的有序块前缀，定位首个影响前缀复用的变化区域。

    输入：``before`` / ``after`` 为 ``{"blocks": [...], "identity": {...}}``，也可直接传块序列
    （此时身份信息为空）。每块含 ``digest``（调用方用同一 tokenizer、模板和对齐协议算出的非空摘要），
    可选 ``region``（如 ``system``、``tools``、``messages[0]``）与 ``tokens``（`1..block_size` 的整数，
    缺省视为满块）。``block_size`` 是块对齐粒度；``identity_fields`` 指定要比较的身份字段
    （建议包含模型版本、适配器、tokenizer 与模板标识）。

    输出：``{block_size, block_counts, shared_blocks, shared_full_blocks, shared_tokens,
    first_divergence, incompatible, unknown}``。``shared_blocks`` 是摘要相同的连续前缀块数，
    ``shared_full_blocks`` 只统计其中的满块（前缀缓存只复用完整块，遇到非满块即停止累计），
    ``shared_tokens`` 按声明的块 token 数求和，缺声明时按 ``block_size`` 推算。
    ``first_divergence`` 给出首个不同块的下标、原因（``digest_mismatch`` / ``missing_in_after`` /
    ``missing_in_before``）与两侧块证据；两侧完全一致时为 ``None``。
    ``incompatible`` 列出取值不同的身份字段；``unknown`` 列出缺失的身份字段证据。
    ``incompatible`` 非空时 ``shared_full_blocks`` 与 ``shared_tokens`` 归零，避免被误当作可复用前缀。

    失败：``block_size`` 不是正整数、块不是映射、缺少 ``digest``、``tokens`` 越界或
    ``identity_fields`` 不是非空字符串序列时抛 ``InputInvalidError``。
    副作用：无（纯计算，不请求模型，不读写文件）。本接口只比较调用方提供的块摘要，
    不代表托管端真实序列化，也不能推断实际缓存命中；相同前缀仍可能因淘汰、路由或隔离而未命中。
    """
    if isinstance(block_size, bool) or not isinstance(block_size, int) or block_size < 1:
        raise InputInvalidError("block_size must be an integer >= 1")
    if isinstance(identity_fields, (str, bytes, bytearray)) or not isinstance(identity_fields, Sequence):
        raise InputInvalidError("identity_fields must be a sequence of non-empty strings")
    fields: list[str] = []
    for idx, name in enumerate(identity_fields):
        if not isinstance(name, str) or not name.strip():
            raise InputInvalidError(f"identity_fields[{idx}] must be a non-empty string")
        fields.append(name.strip())

    before_blocks, before_identity = _normalize_prefix_side(before, "before", block_size)
    after_blocks, after_identity = _normalize_prefix_side(after, "after", block_size)

    incompatible: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    for name in fields:
        missing_sides = [
            side for side, ident in (("before", before_identity), ("after", after_identity))
            if name not in ident
        ]
        for side in missing_sides:
            unknown.append({"reason": "missing_identity_field", "field": name, "side": side})
        if missing_sides:
            continue
        left, right = before_identity[name], after_identity[name]
        if canonical_sha256(left) != canonical_sha256(right):
            incompatible.append({"field": name, "before": left, "after": right})

    block_counts = {"before": len(before_blocks), "after": len(after_blocks)}
    if incompatible:
        return {
            "block_size": block_size,
            "block_counts": block_counts,
            "shared_blocks": 0,
            "shared_full_blocks": 0,
            "shared_tokens": 0,
            "first_divergence": None,
            "incompatible": incompatible,
            "unknown": unknown,
        }

    shared_blocks = 0
    shared_full_blocks = 0
    counting_full = True
    for left, right in zip(before_blocks, after_blocks):
        if left["digest"] != right["digest"]:
            break
        shared_blocks += 1
        is_full = all(
            block["tokens"] is None or block["tokens"] == block_size for block in (left, right)
        )
        if counting_full and is_full:
            shared_full_blocks += 1
        else:
            counting_full = False

    full_before = before_blocks[:shared_full_blocks]
    full_after = after_blocks[:shared_full_blocks]
    if full_before and all(b["tokens"] is not None for b in full_before) and all(
        b["tokens"] is not None for b in full_after
    ):
        shared_tokens = sum(b["tokens"] for b in full_before)
    else:
        shared_tokens = shared_full_blocks * block_size

    first_divergence: dict[str, Any] | None = None
    if shared_blocks < max(block_counts["before"], block_counts["after"]):
        index = shared_blocks
        left = before_blocks[index] if index < block_counts["before"] else None
        right = after_blocks[index] if index < block_counts["after"] else None
        if left is not None and right is not None:
            reason = "digest_mismatch"
        elif right is None:
            reason = "missing_in_after"
        else:
            reason = "missing_in_before"
        first_divergence = {"index": index, "reason": reason, "before": left, "after": right}

    return {
        "block_size": block_size,
        "block_counts": block_counts,
        "shared_blocks": shared_blocks,
        "shared_full_blocks": shared_full_blocks,
        "shared_tokens": shared_tokens,
        "first_divergence": first_divergence,
        "incompatible": incompatible,
        "unknown": unknown,
    }


# ---------------------------------------------------------------------------
# 6. RAG / IR Retrieval Metrics & Judgment Coverage
# ---------------------------------------------------------------------------


def compute_ir_metrics(
    ranked_ids: Sequence[str],
    relevant_ids: Sequence[str],
    *,
    k: int,
) -> dict[str, Any] | None:
    """计算二元检索排序指标（Precision@K / Recall@K / Hit@K / MRR / NDCG@K）。

    按首次出现顺序对 ``ranked_ids`` 去重后截断至 ``k``；若 ``relevant_ids`` 为空返回 ``None``。
    """
    if isinstance(ranked_ids, (str, bytes)) or not isinstance(ranked_ids, Sequence):
        raise InputInvalidError("ranked_ids must be a sequence")
    if isinstance(relevant_ids, (str, bytes)) or not isinstance(relevant_ids, Sequence):
        raise InputInvalidError("relevant_ids must be a sequence")
    if type(k) is not int or k < 1:
        raise InputInvalidError("k must be a positive integer")
    gold = {str(x) for x in relevant_ids if str(x)}
    if not gold:
        return None
    ranked = list(dict.fromkeys(str(x) for x in ranked_ids if str(x)))[:k]
    hits = [i for i, doc_id in enumerate(ranked, start=1) if doc_id in gold]
    found = len(hits)
    dcg = sum(1.0 / math.log2(i + 1) for i in hits)
    ideal = sum(1.0 / math.log2(i + 1) for i in range(1, min(k, len(gold)) + 1))
    return {
        "precision": round(found / k, 6),
        "recall": round(found / len(gold), 6),
        "hit": int(bool(hits)),
        "mrr": round(1.0 / hits[0], 6) if hits else 0.0,
        "ndcg": round(dcg / ideal, 6) if ideal > 0 else 0.0,
        "relevant_found": found,
        "relevant_total": len(gold),
        "returned": len(ranked),
        "k": k,
    }


def compute_judgment_coverage(
    ranked_ids: Sequence[str],
    positive_ids: Sequence[str],
    *,
    negative_ids: Sequence[str] = (),
    judgment_scope: str = "full",
    k: int,
) -> dict[str, Any]:
    """计算前 K 返回结果的标注覆盖率与已标注精确率（支持 ``full`` 与 ``partial`` 局部标注）。"""
    if type(k) is not int or k < 1:
        raise InputInvalidError("k must be a positive integer")
    if judgment_scope not in ("full", "partial"):
        raise InputInvalidError("judgment_scope must be 'full' or 'partial'")
    ranked = list(dict.fromkeys(str(x) for x in ranked_ids if str(x)))[:k]
    positives = {str(x) for x in positive_ids if str(x)}
    negatives = {str(x) for x in negative_ids if str(x)}
    judged = set(ranked) if judgment_scope == "full" else (set(ranked) & (positives | negatives))
    return {
        "judged": len(judged),
        "returned": len(ranked),
        "coverage": round(len(judged) / len(ranked), 6) if ranked else None,
        "judged_precision": round(len(positives & judged) / len(judged), 6) if judged else None,
    }


def summarize_rag_eval(records: Sequence[dict[str, Any]], *, k: int) -> dict[str, Any]:
    """汇总 RAG 评测结果集的 IR 指标均值、拒答正确率与误拒率。

    每条记录支持字段：``status``（``completed``/``failed``/``cancelled``）、``expected``（``answerable``/``unanswerable``）、
    ``judgment_scope``（默认 ``full``）、``ranked_ids``、``relevant_ids``、``answer_status``。
    """
    if isinstance(records, (str, bytes)) or not isinstance(records, Sequence):
        raise InputInvalidError("records must be a sequence of dicts")
    if type(k) is not int or k < 1:
        raise InputInvalidError("k must be a positive integer")

    metric_keys = ("precision", "recall", "hit", "mrr", "ndcg")
    ir_values: list[dict[str, float]] = []
    completed = failed = cancelled = 0
    refusal_correct = refusal_total = 0
    false_refusals = answerable_total = 0
    partial_label_queries = 0

    for rec in records:
        if not isinstance(rec, dict):
            raise InputInvalidError("each record must be a dict")
        status = rec.get("status", "completed")
        expected = rec.get("expected", "answerable")
        scope = rec.get("judgment_scope", "full")
        if scope == "partial":
            partial_label_queries += 1
        if status == "completed":
            completed += 1
        elif status == "failed":
            failed += 1
        elif status == "cancelled":
            cancelled += 1

        if expected == "answerable" and scope == "full" and status in ("completed", "failed"):
            m = compute_ir_metrics(
                rec.get("ranked_ids", ()), rec.get("relevant_ids", ()), k=k
            )
            ir_values.append(m if m is not None else dict.fromkeys(metric_keys, 0.0))

        if status == "completed" and "answer_status" in rec:
            ans_status = rec["answer_status"]
            if expected == "unanswerable" and scope == "full":
                refusal_total += 1
                if ans_status == "insufficient_evidence":
                    refusal_correct += 1
            elif expected == "answerable":
                answerable_total += 1
                if ans_status == "insufficient_evidence":
                    false_refusals += 1

    mean_metrics = {
        key: round(sum(v[key] for v in ir_values) / len(ir_values), 6) if ir_values else None
        for key in metric_keys
    }
    return {
        "k": k,
        "metrics": mean_metrics,
        "metric_queries": len(ir_values),
        "completed": completed,
        "failed": failed,
        "cancelled": cancelled,
        "refusal_correct": refusal_correct,
        "refusal_total": refusal_total,
        "false_refusals": false_refusals,
        "answerable_total": answerable_total,
        "partial_label_queries": partial_label_queries,
    }


__all__ = [
    "DEFAULT_NON_SEMANTIC_FIELDS",
    "ReplayCassette",
    "VALID_TRIAL_VERDICTS",
    "align_eval_cases",
    "canonical_sha256",
    "compare_binary_arms",
    "compute_ir_metrics",
    "compute_judgment_coverage",
    "diff_prompt_prefix",
    "fingerprint_request",
    "freeze_protocol",
    "newcombe_diff_interval",
    "paired_delta_interval",
    "summarize_rag_eval",
    "verify_protocol",
    "wilson_interval",
]
