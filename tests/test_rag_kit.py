"""Tests for libs.rag_kit."""
from __future__ import annotations

import pytest

from libs.core.errors import ContractViolationError, InputInvalidError
from libs.document_kit import parse_document
from libs.rag_kit import (
    Fragment,
    check_quote_anchors,
    chunk_blocks,
    dedupe_candidates,
    diversify_candidates,
    estimate_tokens,
    exact_overlap,
    fuse_ranked_lists,
    join_fragments,
    parse_grounded_answer,
    render_grounded_answer,
    split_text,
    truncate_middle,
    unique_queries,
)


def test_estimate_tokens_and_truncate_middle():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("abcde") == 2
    assert estimate_tokens("中文测试") == 4

    short, omitted = truncate_middle("short text", 20)
    assert short == "short text" and omitted == 0

    lines = "\n".join(f"log-entry-{i:04d}: payload-data-here" for i in range(120))
    clipped, omitted = truncate_middle(lines, 80)
    assert omitted > 0
    assert clipped.startswith("log-entry-0000")
    assert "log-entry-0119" in clipped
    assert estimate_tokens(clipped) <= 85

    with pytest.raises(InputInvalidError):
        truncate_middle("abc", 0)


def test_split_text_and_chunk_blocks():
    text = "第一段介绍核心背景。包含多个中文句子。\n\n第二段讨论实施步骤。包含详细参数说明。\n\n第三段给出收尾总结。"
    pieces = split_text(text, size=20, overlap=5)
    assert len(pieces) >= 2
    assert all(estimate_tokens(p) <= 20 for p in pieces)

    md = (
        "# 报销规范\n"
        "员工出差需提前申请。超出标准需审批。\n\n"
        "```python\n"
        "a = 1\n"
        "b = 2\n"
        "c = 3\n"
        "```\n"
    ).encode("utf-8")
    blocks = parse_document("policy.md", md)
    chunks = chunk_blocks(blocks, size=25, overlap=4, document_name="policy.md", embedding_limit=40)
    assert any(c.kind == "code" and c.content.startswith("```python") and c.content.endswith("```") for c in chunks)
    assert all(c.heading == "报销规范" for c in chunks)


def test_fusion_dedupe_and_diversify():
    assert unique_queries(["  Hello   World ", "hello world", "Alpha"]) == ["Hello   World", "Alpha"]

    single = fuse_ranked_lists([(1.0, [("a", 0.9), ("b", 0.5)]), (0.0, [("c", 1.0)])])
    assert single == [("a", 0.9), ("b", 0.5)]

    fused = fuse_ranked_lists([
        (0.7, [("a", 0.9), ("b", 0.8)]),
        (0.3, [("b", 10.0), ("c", 5.0)]),
    ])
    ids = [k for k, _ in fused]
    assert set(ids) == {"a", "b", "c"}
    assert ids[0] == "b" or ids[0] == "a"

    deduped = dedupe_candidates([
        {"chunk_id": "1", "file_id": "f1", "name": "a.md", "kind": "text", "content": "Hello   world"},
        {"chunk_id": "2", "file_id": "f2", "name": "b.md", "kind": "text", "content": "Hello world"},
    ])
    assert len(deduped) == 1
    assert len(deduped[0]["alternatives"]) == 1

    base = "The quarterly engineering budget report covers cloud compute, storage, observability, and security audits for 2026."
    near = "The quarterly engineering budget report covers cloud compute, storage, observability, and security audits for 2027."
    other = "Employee travel reimbursement requires original receipts submitted within seven business days after returning home."
    div = diversify_candidates([
        {"chunk_id": "1", "kind": "text", "content": base, "rank_source": "rerank"},
        {"chunk_id": "2", "kind": "text", "content": near, "rank_source": "rerank"},
        {"chunk_id": "3", "kind": "text", "content": other, "rank_source": "rerank"},
        {"chunk_id": "4", "kind": "text", "content": "D" * 100, "rank_source": "recall"},
    ])
    assert [c["chunk_id"] for c in div] == ["1", "3", "2", "4"]


def test_kmp_overlap_and_join_fragments():
    shared = "0123456789abcdefghij"
    assert exact_overlap("prefix-" + shared, shared + "-suffix") == len(shared)
    assert exact_overlap("short", "short", min_overlap=16) == 0

    joined = join_fragments([
        Fragment("c1", 0, "head-" + shared),
        Fragment("c2", 1, shared + "-tail"),
        Fragment("c5", 4, "later-section"),
    ])
    assert joined["overlap_chars"] == len(shared)
    assert "head-" + shared + "\n\n-tail" in joined["text"]
    assert "[…原文省略…]" in joined["text"]


def test_grounded_answer_protocol():
    raw = '{"status":"answered","segments":[{"text":"结论如下。","source_ids":[2,1,2]}],"reason":null}'
    parsed = parse_grounded_answer(raw, allowed_citation_ids=[1, 2, 3])
    assert parsed["segments"][0]["source_ids"] == [2, 1]

    rendered = render_grounded_answer(
        parsed,
        [{"citation_id": 1, "name": "a.md"}, {"citation_id": 2, "name": "b.md"}, {"citation_id": 3, "name": "c.md"}],
    )
    assert rendered["answer"] == "结论如下。[2][1]"
    assert [s["citation_id"] for s in rendered["sources"]] == [1, 2]

    # Duplicate key rejected
    with pytest.raises(ContractViolationError):
        parse_grounded_answer('{"status":"answered","status":"answered","segments":[],"reason":null}', [1])

    # Unknown citation rejected
    with pytest.raises(ContractViolationError):
        parse_grounded_answer('{"status":"answered","segments":[{"text":"ok","source_ids":[99]}],"reason":null}', [1])

    # Insufficient evidence
    insuff = parse_grounded_answer(
        '{"status":"insufficient_evidence","segments":[],"reason":"missing_fact"}', [1]
    )
    ref = render_grounded_answer(insuff, [{"citation_id": 1}])
    assert ref["answer_status"] == "insufficient_evidence"
    assert ref["sources"] == []


def test_check_quote_anchors_explicit_and_context_disambiguation():
    text = "第一章：仅限工作日生效。\n第二章：仅限工作日生效。例外条款见附录。"
    snapshots = [
        {"source_id": "policy", "version_digest": "v2", "text": text},
    ]
    second_start = text.rfind("仅限工作日生效。")
    second_end = second_start + len("仅限工作日生效。")

    citations = [
        # Explicit span verified
        {
            "citation_id": "c1",
            "source_id": "policy",
            "version_digest": "v2",
            "quote": "仅限工作日生效。",
            "start": second_start,
            "end": second_end,
            "prefix": "第二章：",
        },
        # Ambiguous without context
        {
            "citation_id": "c2",
            "source_id": "policy",
            "version_digest": "v2",
            "quote": "仅限工作日生效。",
        },
        # Disambiguated by suffix
        {
            "citation_id": "c3",
            "source_id": "policy",
            "version_digest": "v2",
            "quote": "仅限工作日生效。",
            "suffix": "例外条款",
        },
        # Version mismatch
        {
            "citation_id": "c4",
            "source_id": "policy",
            "version_digest": "v1",
            "quote": "仅限工作日生效。",
        },
        # Missing snapshot
        {
            "citation_id": "c5",
            "source_id": "other",
            "version_digest": "v2",
            "quote": "仅限工作日生效。",
        },
        # Missing quote in text
        {
            "citation_id": "c6",
            "source_id": "policy",
            "version_digest": "v2",
            "quote": "全年无休",
        },
    ]

    result = check_quote_anchors(snapshots, citations)
    assert [r["citation_id"] for r in result["verified"]] == ["c1", "c3"]
    assert result["verified"][0]["match_mode"] == "explicit_span"
    assert result["verified"][1]["match_mode"] == "disambiguated_by_context"
    assert result["verified"][1]["start"] == second_start
    assert result["verified"][1]["end"] == second_end

    assert [r["citation_id"] for r in result["ambiguous"]] == ["c2"]
    assert len(result["ambiguous"][0]["candidate_spans"]) == 2
    assert [r["citation_id"] for r in result["version_mismatch"]] == ["c4"]
    assert result["version_mismatch"][0]["snapshot_version_digest"] == "v2"
    assert [r["citation_id"] for r in result["unknown"]] == ["c5"]
    assert [r["citation_id"] for r in result["missing"]] == ["c6"]
    assert result["summary"]["all_verified"] is False


def test_check_quote_anchors_coordinate_profiles_and_limits():
    # '中' = 3 UTF-8 bytes, 1 UTF-16 unit; '🚀' = 4 UTF-8 bytes, 2 UTF-16 units
    text = "中🚀AB"
    snapshots = [{"source_id": "doc", "version_digest": "sha256:1", "text": text}]

    # UTF-8 byte offsets: '中'(0..3), '🚀'(3..7), 'AB'(7..9)
    utf8_res = check_quote_anchors(
        snapshots,
        [
            {"citation_id": "ok", "source_id": "doc", "version_digest": "sha256:1", "quote": "AB", "start": 7, "end": 9},
            {"citation_id": "bad_boundary", "source_id": "doc", "version_digest": "sha256:1", "quote": "中", "start": 1, "end": 3},
            {"citation_id": "profile_mismatch", "source_id": "doc", "version_digest": "sha256:1", "quote": "AB", "coordinate_profile": "unicode_codepoint"},
        ],
        coordinate_profile="utf8_byte",
    )
    assert [r["citation_id"] for r in utf8_res["verified"]] == ["ok"]
    assert utf8_res["missing"][0]["reason"] == "invalid_coordinate_boundary"
    assert utf8_res["unknown"][0]["reason"] == "coordinate_profile_mismatch"

    # UTF-16 code units: '中'(0..1), '🚀'(1..3), 'AB'(3..5)
    utf16_res = check_quote_anchors(
        snapshots,
        [
            {"citation_id": "ok16", "source_id": "doc", "version_digest": "sha256:1", "quote": "AB"},
            {"citation_id": "bad_surrogate", "source_id": "doc", "version_digest": "sha256:1", "quote": "🚀", "start": 1, "end": 2},
        ],
        coordinate_profile="utf16_code_unit",
    )
    assert utf16_res["verified"][0]["start"] == 3
    assert utf16_res["verified"][0]["end"] == 5
    assert utf16_res["missing"][0]["reason"] == "invalid_coordinate_boundary"

    # max_matches truncation
    rep_res = check_quote_anchors(
        [{"source_id": "r", "version_digest": "v1", "text": "a" * 10}],
        [{"citation_id": "many", "source_id": "r", "version_digest": "v1", "quote": "a"}],
        max_matches=3,
    )
    assert rep_res["ambiguous"][0]["reason"] == "match_limit_exceeded"
    assert rep_res["ambiguous"][0]["truncated"] is True


def test_check_quote_anchors_validation_errors():
    snaps = [{"source_id": "s1", "version_digest": "v1", "text": "hello"}]
    with pytest.raises(InputInvalidError):
        check_quote_anchors(snaps, [], coordinate_profile="invalid")
    with pytest.raises(InputInvalidError):
        check_quote_anchors(snaps, [], max_matches=0)
    with pytest.raises(InputInvalidError):
        check_quote_anchors([snaps[0], snaps[0]], [])
    with pytest.raises(InputInvalidError):
        check_quote_anchors(snaps, [{"source_id": "s1", "version_digest": "v1", "quote": "he", "start": 0}])
