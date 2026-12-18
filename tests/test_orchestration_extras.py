from __future__ import annotations

import pytest

from libs.core.errors import ContractViolationError, InputInvalidError
from libs.orchestration_kit import (
    ArtifactCheckpoints,
    ToolBudget,
    artifact_fingerprint,
    reconcile_external_effect,
)


def test_tool_budget_reservation_deadline_and_no_refund():
    now = [1000.0]
    budget = ToolBudget(max_calls=2, timeout_ms=500, clock=lambda: now[0])
    assert budget.remaining_ms() == 500

    assert budget.admit("c1") == {"allowed": True}
    assert budget.settle("c1", failed=True) is True  # Failed call does not refund quota
    assert budget.admit("c2") == {"allowed": True}
    assert budget.admit("c3") == {"allowed": False, "reason": "call_budget_exhausted"}

    snap = budget.snapshot()
    assert snap["admitted"] == 2
    assert snap["failed"] == 1
    assert snap["rejected"] == 1
    assert snap["stop_reason"] == "call_budget_exhausted"


def test_tool_budget_duplicate_call_id_and_clock_expiry():
    now = [0.0]
    b1 = ToolBudget(max_calls=5, timeout_ms=100, clock=lambda: now[0])
    assert b1.admit("dup") == {"allowed": True}
    assert b1.admit("dup") == {"allowed": False, "reason": "duplicate_call_identity"}

    b2 = ToolBudget(max_calls=5, timeout_ms=100, clock=lambda: now[0])
    now[0] = 100.0
    assert b2.remaining_ms() == 0
    assert b2.admit("c1") == {"allowed": False, "reason": "time_budget_exhausted"}

    # Backward clock is rejected
    now[0] = 500.0
    b3 = ToolBudget(max_calls=5, timeout_ms=1000, clock=lambda: now[0])
    now[0] = 400.0
    assert b3.expire() == "clock_invalid"

    with pytest.raises(InputInvalidError):
        ToolBudget(max_calls=-1, timeout_ms=100)


def test_artifact_checkpoints_reuse_and_invalidation(tmp_path):
    src = tmp_path / "input.txt"
    src.write_text("v1", encoding="utf-8")
    ckpt_dir = tmp_path / "ckpt"

    calls = 0

    def produce(dst):
        nonlocal calls
        calls += 1
        dst.write_text(f"rendered-{calls}", encoding="utf-8")

    with ArtifactCheckpoints(ckpt_dir) as ckpt:
        fp = lambda: artifact_fingerprint({"quality": 90}, [src])
        art1, reused1 = ckpt.run("render_card", fp, produce, suffix=".txt")
        assert reused1 is False
        assert calls == 1

        art2, reused2 = ckpt.run("render_card", fp, produce, suffix=".txt")
        assert reused2 is True
        assert art2 == art1
        assert calls == 1

        # Input change invalidates checkpoint
        src.write_text("v2", encoding="utf-8")
        art3, reused3 = ckpt.run("render_card", fp, produce, suffix=".txt")
        assert reused3 is False
        assert art3 != art1
        assert calls == 2

        # Mid-run input mutation aborts commit
        src.write_text("v3", encoding="utf-8")

        def mutating_produce(dst):
            src.write_text("v3-mutated", encoding="utf-8")
            dst.write_text("bad", encoding="utf-8")

        with pytest.raises(ContractViolationError):
            ckpt.run("render_card", fp, mutating_produce, suffix=".txt")


def test_reconcile_external_effect_completed_and_filtering():
    intent = {
        "operation_key": "pub-2026-12-18-01",
        "target_scope": "zhihu:article",
        "payload_digest": "sha256:aaa",
    }
    observations = [
        # Unrelated key/scope must be ignored
        {
            "receipt_id": "r-other",
            "operation_key": "pub-other",
            "target_scope": "zhihu:article",
            "status": "failed",
        },
        {
            "receipt_id": "r-1",
            "operation_key": "pub-2026-12-18-01",
            "target_scope": "zhihu:article",
            "status": "completed",
            "payload_digest": "sha256:aaa",
            "observed_at": "2026-12-18T05:00:00Z",
        },
        # Exact duplicate receipt collapses cleanly
        {
            "receipt_id": "r-1",
            "operation_key": "pub-2026-12-18-01",
            "target_scope": "zhihu:article",
            "status": "completed",
            "payload_digest": "sha256:aaa",
        },
    ]
    res = reconcile_external_effect(intent, observations)
    assert res == {
        "state": "completed",
        "reason": "terminal_completed_receipt",
        "receipt_ids": ["r-1"],
        "reuse_same_key": False,
    }


def test_reconcile_external_effect_conflicts():
    intent = {
        "operation_key": "op-1",
        "target_scope": "wechat:draft",
        "payload_digest": "sha256:expected",
    }
    # Same key, different payload digest
    res_payload = reconcile_external_effect(
        intent,
        [
            {
                "receipt_id": "r-mismatch",
                "operation_key": "op-1",
                "target_scope": "wechat:draft",
                "status": "completed",
                "payload_digest": "sha256:other",
            }
        ],
    )
    assert res_payload["state"] == "conflict"
    assert res_payload["reason"] == "payload_digest_mismatch"
    assert res_payload["receipt_ids"] == ["r-mismatch"]
    assert res_payload["reuse_same_key"] is False

    # Conflicting duplicate receipt_id
    res_dup = reconcile_external_effect(
        intent,
        [
            {
                "receipt_id": "r-1",
                "operation_key": "op-1",
                "target_scope": "wechat:draft",
                "status": "completed",
            },
            {
                "receipt_id": "r-1",
                "operation_key": "op-1",
                "target_scope": "wechat:draft",
                "status": "failed",
            },
        ],
    )
    assert res_dup["state"] == "conflict"
    assert res_dup["reason"] == "conflicting_duplicate_receipt"

    # Conflicting statuses across receipts
    res_status = reconcile_external_effect(
        intent,
        [
            {
                "receipt_id": "r-1",
                "operation_key": "op-1",
                "target_scope": "wechat:draft",
                "status": "completed",
            },
            {
                "receipt_id": "r-2",
                "operation_key": "op-1",
                "target_scope": "wechat:draft",
                "status": "failed",
            },
        ],
    )
    assert res_status["state"] == "conflict"
    assert res_status["reason"] == "conflicting_receipt_statuses"
    assert res_status["receipt_ids"] == ["r-1", "r-2"]


def test_reconcile_external_effect_dedupe_and_unknown_semantics():
    intent = {
        "operation_key": "op-2",
        "target_scope": "github:issue",
        "payload_digest": "sha256:111",
    }
    # Empty observations without dedupe contract must NOT be treated as retryable
    res_empty = reconcile_external_effect(intent, [])
    assert res_empty == {
        "state": "unknown",
        "reason": "no_dedupe_contract",
        "receipt_ids": [],
        "reuse_same_key": False,
    }

    # Valid dedupe window (as_of < expires_at) allows retry with same key
    contract = {
        "supported": True,
        "scope": "github:issue",
        "expires_at": "2026-12-18T06:00:00Z",
    }
    res_valid = reconcile_external_effect(
        intent,
        [],
        dedupe_contract=contract,
        as_of="2026-12-18T05:59:59Z",
    )
    assert res_valid == {
        "state": "retryable",
        "reason": "protected_by_dedupe_contract",
        "receipt_ids": [],
        "reuse_same_key": True,
    }

    # Half-open boundary: as_of == expires_at is expired
    res_expired = reconcile_external_effect(
        intent,
        [],
        dedupe_contract=contract,
        as_of="2026-12-18T06:00:00Z",
    )
    assert res_expired["state"] == "unknown"
    assert res_expired["reason"] == "dedupe_contract_expired"

    # Missing as_of with expiring contract stays unknown (no implicit wall clock)
    res_no_clock = reconcile_external_effect(intent, [], dedupe_contract=contract)
    assert res_no_clock["state"] == "unknown"
    assert res_no_clock["reason"] == "dedupe_window_unknown"

    # Scope mismatch
    res_scope = reconcile_external_effect(
        intent,
        [],
        dedupe_contract={"supported": True, "scope": "github:pr", "never_expires": True},
    )
    assert res_scope["state"] == "unknown"
    assert res_scope["reason"] == "dedupe_scope_mismatch"

    # in_progress stays unknown even with valid dedupe contract
    res_running = reconcile_external_effect(
        intent,
        [
            {
                "receipt_id": "r-run",
                "operation_key": "op-2",
                "target_scope": "github:issue",
                "status": "in_progress",
            }
        ],
        dedupe_contract={"supported": True, "scope": "github:issue", "never_expires": True},
    )
    assert res_running["state"] == "unknown"
    assert res_running["reason"] == "execution_in_progress"

    # Confirmed not_executed is retryable even without dedupe contract
    res_not_exec = reconcile_external_effect(
        intent,
        [
            {
                "receipt_id": "r-none",
                "operation_key": "op-2",
                "target_scope": "github:issue",
                "status": "not_executed",
            }
        ],
    )
    assert res_not_exec == {
        "state": "retryable",
        "reason": "confirmed_not_executed",
        "receipt_ids": ["r-none"],
        "reuse_same_key": False,
    }


def test_reconcile_external_effect_validation_errors():
    intent = {
        "operation_key": "op-3",
        "target_scope": "api:send",
        "payload_digest": "sha256:xyz",
    }
    with pytest.raises(InputInvalidError):
        reconcile_external_effect({}, [])
    with pytest.raises(InputInvalidError):
        reconcile_external_effect(
            intent,
            [{"receipt_id": "r1", "operation_key": "op-3", "target_scope": "api:send", "status": "bogus"}],
        )
    with pytest.raises(InputInvalidError):
        reconcile_external_effect(intent, [], dedupe_contract={"supported": "yes"})
