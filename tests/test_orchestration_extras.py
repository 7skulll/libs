from __future__ import annotations

import pytest

from libs.core.errors import ContractViolationError, InputInvalidError
from libs.orchestration_kit import (
    ArtifactCheckpoints,
    ToolBudget,
    artifact_fingerprint,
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
