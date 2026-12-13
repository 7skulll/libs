"""Unit tests for libs.orchestration_kit."""
from __future__ import annotations

import pathlib
import subprocess
import tempfile
import unittest

from libs.core.errors import ContractViolationError, InputInvalidError
from libs.orchestration_kit import (
    DecisionStore,
    EventLog,
    StepMemo,
    TaskLedger,
    build_dispatch_envelope,
    build_worker_result,
    check_merge_cleanliness,
    create_task_worktree,
    detect_branch_overlaps,
    detect_orchestration_stall,
    find_ready_tasks,
    inspect_worktree_state,
    remove_task_worktree,
    step_key,
    validate_scope_isolation,
    validate_task_dag,
    verify_worktree_scope,
)


class OrchestrationPureAndStateTests(unittest.TestCase):
    def test_validate_dag_and_find_ready_tasks(self) -> None:
        tasks = [
            {"task_id": "t3", "depends_on": ["t1", "t2"]},
            {"task_id": "t2", "depends_on": ["t1"]},
            {"task_id": "t1", "depends_on": []},
        ]
        self.assertEqual(validate_task_dag(tasks), ["t1", "t2", "t3"])
        self.assertEqual(find_ready_tasks(tasks, {}), ["t1"])
        self.assertEqual(find_ready_tasks(tasks, {"t1": "done"}), ["t2"])
        self.assertEqual(find_ready_tasks(tasks, {"t1": "done", "t2": "done"}), ["t3"])

        # Missing dependency and cycle rejected
        with self.assertRaises(ContractViolationError):
            validate_task_dag([{"task_id": "a", "depends_on": ["missing"]}])
        with self.assertRaises(ContractViolationError):
            validate_task_dag([
                {"task_id": "a", "depends_on": ["b"]},
                {"task_id": "b", "depends_on": ["a"]},
            ])
        with self.assertRaises(InputInvalidError):
            validate_task_dag([{"task_id": "a"}, {"task_id": "a"}])

    def test_task_ledger_leases_retries_decisions_and_persistence(self) -> None:
        tasks = [
            {"task_id": "setup", "depends_on": []},
            {"task_id": "impl", "depends_on": ["setup"]},
        ]
        with tempfile.TemporaryDirectory() as td:
            state_path = pathlib.Path(td) / "ledger.json"
            ledger = TaskLedger(tasks, state_path=state_path)
            self.assertEqual(ledger.ready_tasks(), ["setup"])

            # Cannot claim task with unmet dependency
            with self.assertRaises(ContractViolationError):
                ledger.claim("impl", "worker-1", now="2026-12-12T00:00:00Z")

            c1 = ledger.claim("setup", "worker-1", lease_seconds=60, now="2026-12-12T00:00:00Z")
            self.assertEqual(c1["status"], "in_progress")
            # Active lease blocks second worker
            with self.assertRaises(ContractViolationError):
                ledger.claim("setup", "worker-2", lease_seconds=60, now="2026-12-12T00:00:30Z")

            # Heartbeat extends lease
            hb = ledger.heartbeat("setup", c1["dispatch_id"], lease_seconds=120, now="2026-12-12T00:00:50Z")
            self.assertEqual(hb["lease_expires_at"], "2026-12-12T00:02:50Z")

            # Expired lease can be reclaimed
            reclaimed = ledger.reclaim_expired(now="2026-12-12T00:03:00Z")
            self.assertEqual(reclaimed, ["setup"])
            self.assertEqual(ledger.ready_tasks(), ["setup"])

            # Claim again, pause on decision gate, resume, and complete
            c2 = ledger.claim("setup", "worker-2", now="2026-12-12T00:03:10Z")
            ledger.mark_waiting_decision("setup", c2["dispatch_id"], "gate_001", now="2026-12-12T00:03:20Z")
            self.assertEqual(ledger.snapshot()["waiting_decision"], ["setup"])
            ledger.resume_from_decision("setup", "gate_001", now="2026-12-12T00:04:00Z")
            c3 = ledger.claim("setup", "worker-2", now="2026-12-12T00:04:10Z")
            res = build_worker_result("setup", c3["dispatch_id"], status="done", summary="Setup complete")
            ledger.complete("setup", c3["dispatch_id"], res, now="2026-12-12T00:05:00Z")

            # Downstream task now ready; test retry circuit-breaker (max_retries=1)
            self.assertEqual(ledger.ready_tasks(), ["impl"])
            f1 = ledger.claim("impl", "worker-3", now="2026-12-12T00:06:00Z")
            after_first_fail = ledger.fail("impl", f1["dispatch_id"], "timeout", max_retries=1, now="2026-12-12T00:06:30Z")
            self.assertEqual(after_first_fail["status"], "pending")

            f2 = ledger.claim("impl", "worker-3", now="2026-12-12T00:07:00Z")
            after_second_fail = ledger.fail("impl", f2["dispatch_id"], "timeout again", max_retries=1, now="2026-12-12T00:07:30Z")
            self.assertEqual(after_second_fail["status"], "blocked")

            # Reload from persisted JSON in a fresh session
            reloaded = TaskLedger(state_path=state_path)
            snap = reloaded.snapshot()
            self.assertEqual(snap["done"], ["setup"])
            self.assertEqual(snap["blocked"], ["impl"])
            self.assertEqual(snap["total_tasks"], 2)

    def test_event_log_idempotency_state_derivation_and_step_memo(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log = EventLog(pathlib.Path(td) / "events.jsonl")
            e1 = log.append(
                "task_claimed",
                {"worker": "w1"},
                request_id="req-1",
                task_id="t1",
                dispatch_id="disp_1",
                timestamp="2026-12-12T00:00:00Z",
            )
            # Duplicate request_id returns original event without duplicating line
            e1_dup = log.append(
                "task_claimed",
                {"worker": "w1"},
                request_id="req-1",
                task_id="t1",
                dispatch_id="disp_1",
                timestamp="2026-12-12T00:00:05Z",
            )
            self.assertEqual(e1["event_id"], e1_dup["event_id"])
            self.assertEqual(len(log.replay()), 1)

            log.append(
                "task_completed",
                {"summary": "ok"},
                request_id="req-2",
                task_id="t1",
                dispatch_id="disp_1",
                timestamp="2026-12-12T00:01:00Z",
            )
            derived = log.derive_task_states()
            self.assertEqual(derived["t1"]["status"], "done")
            self.assertEqual(derived["t1"]["event_count"], 2)

            # StepMemo deterministic key and reload
            memo_path = pathlib.Path(td) / "memo.json"
            memo = StepMemo(memo_path)
            k1 = step_key("t1", "llm_plan", {"a": 1, "b": 2})
            k2 = step_key("t1", "llm_plan", {"b": 2, "a": 1})
            self.assertEqual(k1, k2)
            self.assertIsNone(memo.get(k1))
            memo.record(k1, {"plan": ["step1"]}, timestamp="2026-12-12T00:02:00Z")

            reloaded_memo = StepMemo(memo_path)
            hit = reloaded_memo.get(k1)
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit["result"], {"plan": ["step1"]})

    def test_envelopes_and_decision_store(self) -> None:
        env = build_dispatch_envelope(
            "t1",
            "disp_1",
            goal="Implement parser",
            acceptance_criteria=["Unit tests pass"],
            mode="read_only",
            budget_usd=1.5,
        )
        self.assertEqual(env["mode"], "read_only")
        with self.assertRaises(InputInvalidError):
            build_dispatch_envelope("t1", "disp_1", goal="x", acceptance_criteria=[])

        with tempfile.TemporaryDirectory() as td:
            store_path = pathlib.Path(td) / "gates.json"
            store = DecisionStore(store_path)
            gate = store.open_gate(
                "t1",
                "disp_1",
                question="Keep legacy API?",
                options=["Keep", "Remove"],
                recommended="Keep",
                impact="Affects existing callers",
                now="2026-12-12T00:00:00Z",
            )
            self.assertEqual(len(store.list_pending(task_id="t1")), 1)

            resolved = store.resolve_gate(
                gate["gate_id"],
                decision="Keep",
                resolved_by="human",
                rationale="Backward compatibility",
                now="2026-12-12T00:10:00Z",
            )
            self.assertEqual(resolved["status"], "resolved")
            self.assertEqual(store.list_pending(), [])
            with self.assertRaises(ContractViolationError):
                store.resolve_gate(gate["gate_id"], decision="Remove", resolved_by="human")

            reloaded = DecisionStore(store_path)
            fetched = reloaded.get_gate(gate["gate_id"])
            assert fetched is not None
            self.assertEqual(fetched["decision"], "Keep")

    def test_scope_isolation_and_worktree_scope_verification(self) -> None:
        clean = validate_scope_isolation({
            "t1": ["metrics/**", "tests/test_metrics.py"],
            "t2": ["reviews/", "docs/review.md"],
        })
        self.assertTrue(clean["is_isolated"])
        self.assertEqual(clean["conflicts"], [])

        overlapping = validate_scope_isolation({
            "t1": ["metrics/**"],
            "t2": ["metrics/engine.py"],
        })
        self.assertFalse(overlapping["is_isolated"])
        self.assertEqual(overlapping["conflicts"][0]["tasks"], ["t1", "t2"])

        check = verify_worktree_scope(
            ["metrics/engine.py", "metrics/sub/helper.py", "core/io.py"],
            ["metrics/**"],
        )
        self.assertFalse(check["within_scope"])
        self.assertEqual(check["in_scope"], ["metrics/engine.py", "metrics/sub/helper.py"])
        self.assertEqual(check["out_of_scope"], ["core/io.py"])

    def test_detect_orchestration_stall_signals(self) -> None:
        # 1. Global deadlock
        deadlock = detect_orchestration_stall(
            {
                "total_tasks": 2,
                "done": [],
                "in_progress": [],
                "ready_tasks": [],
                "waiting_decision": ["t1"],
                "blocked": ["t2"],
            },
            [],
            now="2026-12-12T01:00:00Z",
        )
        self.assertTrue(deadlock["stalled"])
        self.assertEqual(deadlock["signals"][0]["kind"], "global_deadlock")

        # 2. Task idle + repeated failure loop
        events = [
            {"task_id": "t1", "event_type": "task_claimed", "timestamp": "2026-12-12T00:00:00Z", "payload": {}},
            {"task_id": "t1", "event_type": "tool_error", "timestamp": "2026-12-12T00:01:00Z", "payload": {"error": "HTTP 503"}},
            {"task_id": "t1", "event_type": "tool_error", "timestamp": "2026-12-12T00:02:00Z", "payload": {"error": "HTTP 503"}},
            {"task_id": "t1", "event_type": "tool_error", "timestamp": "2026-12-12T00:03:00Z", "payload": {"error": "HTTP 503"}},
        ]
        stalled = detect_orchestration_stall(
            {
                "total_tasks": 2,
                "done": [],
                "in_progress": ["t1"],
                "ready_tasks": [],
                "waiting_decision": [],
                "blocked": [],
            },
            events,
            now="2026-12-12T00:30:00Z",
            idle_seconds=600,
            repeat_threshold=3,
        )
        self.assertTrue(stalled["stalled"])
        kinds = {s["kind"] for s in stalled["signals"]}
        self.assertEqual(kinds, {"task_idle", "repeated_failure_loop"})


class WorktreeLifecycleTests(unittest.TestCase):
    def _init_repo(self, root: pathlib.Path) -> None:
        subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(root), check=True)
        (root / "README.md").write_text("hello\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(root), check=True)
        subprocess.run(["git", "commit", "-m", "Initial commit"], cwd=str(root), check=True, capture_output=True)

    def test_create_inspect_and_safe_remove_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            self._init_repo(repo)

            # Path traversal task_id rejected
            with self.assertRaises(InputInvalidError):
                create_task_worktree(repo, "../escape")

            wt_info = create_task_worktree(repo, "task-01", base_ref="main")
            wt_path = pathlib.Path(wt_info["path"])
            self.assertTrue(wt_path.is_dir())
            self.assertEqual(wt_info["branch"], "agent/task-01")

            clean_state = inspect_worktree_state(wt_path, base_ref="main")
            self.assertTrue(clean_state["is_clean"])
            self.assertEqual(clean_state["changed_vs_base"], [])

            # Dirty worktree blocks non-forced removal
            (wt_path / "feature.py").write_text("x = 1\n", encoding="utf-8")
            dirty_state = inspect_worktree_state(wt_path, base_ref="main")
            self.assertFalse(dirty_state["is_clean"])
            self.assertEqual(dirty_state["untracked"], ["feature.py"])
            with self.assertRaises(ContractViolationError):
                remove_task_worktree(repo, wt_path)

            # Commit change -> clean state & visible in changed_vs_base
            subprocess.run(["git", "add", "feature.py"], cwd=str(wt_path), check=True)
            subprocess.run(
                ["git", "commit", "-m", "Add feature"],
                cwd=str(wt_path),
                check=True,
                capture_output=True,
            )
            committed_state = inspect_worktree_state(wt_path, base_ref="main")
            self.assertTrue(committed_state["is_clean"])
            self.assertEqual(
                committed_state["changed_vs_base"],
                [{"status": "A", "path": "feature.py"}],
            )

            # Clean removal with force=True deletes unmerged feature branch too
            removed = remove_task_worktree(repo, wt_path, delete_branch=True, force=True)
            self.assertTrue(removed["branch_deleted"])
            self.assertFalse(wt_path.exists())

    def test_detect_branch_overlaps_and_check_merge_cleanliness(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = pathlib.Path(td) / "repo"
            repo.mkdir()
            self._init_repo(repo)

            wt_a = create_task_worktree(repo, "worker-a", base_ref="main")
            wt_b = create_task_worktree(repo, "worker-b", base_ref="main")
            wt_c = create_task_worktree(repo, "worker-c", base_ref="main")

            # worker-a and worker-b both edit README.md on the same line (conflict)
            (pathlib.Path(wt_a["path"]) / "README.md").write_text("from A\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=wt_a["path"], check=True)
            subprocess.run(["git", "commit", "-m", "Edit A"], cwd=wt_a["path"], check=True, capture_output=True)

            (pathlib.Path(wt_b["path"]) / "README.md").write_text("from B\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md"], cwd=wt_b["path"], check=True)
            subprocess.run(["git", "commit", "-m", "Edit B"], cwd=wt_b["path"], check=True, capture_output=True)

            # worker-c adds a disjoint file (clean merge)
            (pathlib.Path(wt_c["path"]) / "disjoint.py").write_text("ok = True\n", encoding="utf-8")
            subprocess.run(["git", "add", "disjoint.py"], cwd=wt_c["path"], check=True)
            subprocess.run(["git", "commit", "-m", "Add C"], cwd=wt_c["path"], check=True, capture_output=True)

            overlaps = detect_branch_overlaps(
                repo,
                [wt_a["branch"], wt_b["branch"], wt_c["branch"]],
                base_ref="main",
            )
            self.assertTrue(overlaps["has_overlaps"])
            self.assertEqual(
                overlaps["overlaps"],
                {"README.md": [wt_a["branch"], wt_b["branch"]]},
            )

            # Read-only merge preflight: A vs B conflicts on README.md; A vs C is clean
            conflict_check = check_merge_cleanliness(repo, wt_b["branch"], target_ref=wt_a["branch"])
            self.assertFalse(conflict_check["can_merge_cleanly"])
            self.assertEqual(conflict_check["conflict_files"], ["README.md"])

            clean_check = check_merge_cleanliness(repo, wt_c["branch"], target_ref=wt_a["branch"])
            self.assertTrue(clean_check["can_merge_cleanly"])
            self.assertEqual(clean_check["conflict_files"], [])
            self.assertIsNotNone(clean_check["tree_oid"])


class TestOrchestrationExtensions(unittest.TestCase):
    def test_workspace_manifest_incremental_and_diff(self):
        import tempfile
        from pathlib import Path
        from libs.orchestration_kit import (
            ManifestCache,
            diff_workspace_manifests,
            snapshot_workspace_manifest,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_text("v1", encoding="utf-8")
            (root / "b.txt").write_text("keep", encoding="utf-8")
            (root / "link.txt").symlink_to(root / "a.txt")

            cache = ManifestCache()
            before = snapshot_workspace_manifest(root, cache=cache)
            self.assertTrue(before["complete"])
            self.assertEqual(before["skipped_symlinks"], 1)
            self.assertEqual(len(cache), 2)

            (root / "a.txt").write_text("v2-updated", encoding="utf-8")
            (root / "c.txt").write_text("added", encoding="utf-8")
            (root / "b.txt").unlink()

            after = snapshot_workspace_manifest(root, cache=cache)
            diff = diff_workspace_manifests(before, after)
            self.assertTrue(diff["complete"])
            self.assertEqual([x["path"] for x in diff["added"]], ["c.txt"])
            self.assertEqual([x["path"] for x in diff["modified"]], ["a.txt"])
            self.assertEqual([x["path"] for x in diff["deleted"]], ["b.txt"])

            # Bounded scan marks complete=False
            partial = snapshot_workspace_manifest(root, max_files=1)
            self.assertFalse(partial["complete"])
            self.assertEqual(partial["issues"][0]["reason"], "scan_limit")

    def test_repeat_call_guard_resets_after_mutation(self):
        from libs.orchestration_kit import RepeatCallGuard

        guard = RepeatCallGuard(limit=3, stop_after=2)
        rid = "run-1"
        args = {"cmd": "pytest"}

        d1 = guard.check(rid, "run_tests", args)
        self.assertTrue(d1["execute"])
        guard.record_outcome(rid, "run_tests", args, summary="1 failed")

        d2 = guard.check(rid, "run_tests", args)
        self.assertTrue(d2["execute"])

        # 3rd identical call is refused with last summary
        d3 = guard.check(rid, "run_tests", args)
        self.assertFalse(d3["execute"])
        self.assertFalse(d3["stop"])
        self.assertIn("1 failed", d3["reason"])

        # 4th identical call hits stop_after
        d4 = guard.check(rid, "run_tests", args)
        self.assertFalse(d4["execute"])
        self.assertTrue(d4["stop"])

        # Successful workspace mutation resets the counter
        guard.record_outcome(rid, "edit_file", {"path": "a.py"}, mutates_workspace=True)
        d5 = guard.check(rid, "run_tests", args)
        self.assertTrue(d5["execute"])
        self.assertEqual(d5["count"], 1)


if __name__ == "__main__":
    unittest.main()
