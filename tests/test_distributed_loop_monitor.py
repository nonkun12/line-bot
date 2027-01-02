import base64
import hashlib
import json
import unittest
import os
import sys
import tempfile
from unittest.mock import patch

from scripts.distributed_loop_monitor import evaluate, evaluate_schedule_slots


def valid_state():
    return {
        "version": 1,
        "completed": [],
        "recovery_ai": {
            "schema_version": 1,
            "tasks": {},
            "checkpoint": None,
            "state_updated_at": "2026-11-13T23:30:00Z",
        },
    }


def contents_response(state=None):
    raw = json.dumps(valid_state() if state is None else state, separators=(",", ":")).encode()
    blob_sha = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    return {
        "encoding": "base64",
        "content": base64.b64encode(raw).decode(),
        "sha": blob_sha,
    }


def valid_meta(response=None):
    response = contents_response() if response is None else response
    return {
        "branch_tip_sha": "b" * 40,
        "state_commit_sha": "b" * 40,
        "state_commit_timestamp": "2026-11-13T23:30:00Z",
        "contents_blob_sha": response["sha"],
    }


def valid_runs():
    return {"workflow_runs": []}


class DistributedLoopMonitorTests(unittest.TestCase):
    def evaluate(self, runs=None, state=None, meta=None, response=None):
        state = valid_state() if state is None else state
        response = contents_response(state) if response is None else response
        return evaluate(
            valid_runs() if runs is None else runs,
            state,
            run_id="123",
            head_sha="a" * 40,
            started_at="2026-11-14T00:00:00Z",
            state_meta=valid_meta(response) if meta is None else meta,
            state_response=response,
        )

    def test_blocked_main_writes_report_and_returns_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            runs_path = f"{directory}/runs.json"
            state_path = f"{directory}/state.json"
            meta_path = f"{directory}/meta.json"
            output_path = f"{directory}/report.json"
            with open(runs_path, "w", encoding="utf-8") as handle:
                json.dump({}, handle)
            with open(state_path, "w", encoding="utf-8") as handle:
                json.dump({}, handle)
            with open(meta_path, "w", encoding="utf-8") as handle:
                json.dump({}, handle)
            argv = [
                "distributed_loop_monitor.py",
                "--runs-json", runs_path,
                "--state-json", state_path,
                "--state-meta-json", meta_path,
                "--output", output_path,
            ]
            with patch.object(sys, "argv", argv), patch.dict(os.environ, {"GITHUB_SHA": "a" * 40}):
                from scripts.distributed_loop_monitor import main
                self.assertEqual(main(), 1)
            with open(output_path, encoding="utf-8") as handle:
                report = json.load(handle)
            self.assertEqual(report["status"], "BLOCKED")
            self.assertIs(report["dispatch_allowed"], False)

    def test_valid_state_provenance_passes_but_never_dispatches(self):
        report = self.evaluate()
        self.assertEqual(report["schedule_expression"], "17,47 * * * * (UTC)")
        self.assertEqual(report["status"], "PASS")
        self.assertIs(report["dispatch_allowed"], False)
        self.assertEqual(report["checks"]["state_provenance"]["status"], "PASS")
        self.assertEqual(report["checks"]["queue_and_approval"]["status"], "NOT_EVALUATED")

    def test_missing_actions_evidence_blocks(self):
        report = self.evaluate(runs={})
        self.assertEqual(report["status"], "BLOCKED")

    def test_paginated_actions_pages_are_flattened(self):
        pages = [
            {"workflow_runs": [
                {"workflow_id": 369890295, "status": "in_progress"},
                {"workflow_id": 111111111, "status": "completed"},
            ]},
            {"workflow_runs": [
                {"workflow_id": 222222222, "status": "queued"},
            ]},
        ]
        report = self.evaluate(runs=pages)
        activity = report["checks"]["main_loop_activity"]
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(activity["status"], "PASS")
        self.assertEqual(activity["active_run_count"], 1)
        self.assertIs(report["dispatch_allowed"], False)

    def test_malformed_paginated_actions_page_blocks(self):
        pages = [
            {"workflow_runs": [{"workflow_id": 369890295, "status": "in_progress"}]},
            {"workflow_runs": "not-a-list"},
        ]
        report = self.evaluate(runs=pages)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["actions_api"]["status"], "BLOCKED")
        self.assertEqual(report["checks"]["main_loop_activity"]["outcome"], "UNVERIFIED")
        self.assertIs(report["dispatch_allowed"], False)

    def test_missing_recovery_schema_blocks(self):
        report = self.evaluate(state={"version": 1})
        self.assertEqual(report["status"], "BLOCKED")

    def test_missing_state_metadata_blocks(self):
        report = self.evaluate(meta={})
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["state_provenance"]["status"], "BLOCKED")

    def test_state_blob_sha_mismatch_blocks(self):
        response = contents_response()
        meta = valid_meta(response)
        meta["contents_blob_sha"] = "c" * 40
        self.assertEqual(self.evaluate(meta=meta, response=response)["status"], "BLOCKED")

    def test_state_branch_tip_and_pinned_commit_must_match(self):
        response = contents_response()
        meta = valid_meta(response)
        meta["state_commit_sha"] = "d" * 40
        self.assertEqual(self.evaluate(meta=meta, response=response)["status"], "BLOCKED")

    def test_stale_state_blocks(self):
        response = contents_response()
        meta = valid_meta(response)
        meta["state_commit_timestamp"] = "2026-11-12T22:00:00Z"
        self.assertEqual(self.evaluate(meta=meta, response=response)["status"], "BLOCKED")

    def test_null_checkpoint_is_valid_initial_state(self):
        self.assertEqual(self.evaluate()["status"], "PASS")

    def test_unverified_checkpoint_blocks(self):
        state = valid_state()
        state["recovery_ai"]["checkpoint"] = {
            "task_id": "task-1", "checkpoint_id": "cp-1",
            "verified": False, "saved_at": "2026-11-13T23:00:00Z",
        }
        self.assertEqual(self.evaluate(state=state)["status"], "BLOCKED")

    def test_held_task_is_hold_not_system_failure(self):
        state = valid_state()
        state["recovery_ai"]["tasks"]["task-1"] = {"held": True}
        report = self.evaluate(state=state)
        self.assertEqual(report["status"], "HOLD")
        self.assertEqual(report["checks"]["recovery_safety"]["status"], "HOLD")
        self.assertIs(report["dispatch_allowed"], False)

    def test_pending_resume_review_is_hold_without_dispatch_permission(self):
        state = valid_state()
        state["recovery_ai"]["tasks"]["task-1"] = {
            "held": False, "resume_requires_review": True
        }
        report = self.evaluate(state=state)
        self.assertEqual(report["status"], "HOLD")
        self.assertIs(report["dispatch_allowed"], False)

    def test_malformed_task_flag_type_blocks(self):
        state = valid_state()
        state["recovery_ai"]["tasks"]["task-1"] = {"held": "false"}
        self.assertEqual(self.evaluate(state=state)["status"], "BLOCKED")

    def test_malformed_task_record_blocks(self):
        state = valid_state()
        state["recovery_ai"]["tasks"]["task-1"] = "invalid"
        self.assertEqual(self.evaluate(state=state)["status"], "BLOCKED")

    def test_active_main_run_is_identified_by_fixed_workflow_id_not_name(self):
        runs = {"workflow_runs": [{
            "workflow_id": 369890295,
            "name": "Renamed workflow must still be identified by ID",
            "status": "in_progress",
        }]}
        report = self.evaluate(runs=runs)
        activity = report["checks"]["main_loop_activity"]
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(activity["status"], "PASS")
        self.assertEqual(activity["outcome"], "ACTIVE")
        self.assertEqual(activity["workflow_id"], 369890295)
        self.assertEqual(activity["active_run_count"], 1)
        self.assertIs(report["dispatch_allowed"], False)

    def test_zero_active_main_runs_is_info_no_change(self):
        report = self.evaluate(runs={"workflow_runs": []})
        activity = report["checks"]["main_loop_activity"]
        self.assertEqual(activity["status"], "INFO")
        self.assertEqual(activity["outcome"], "NO_CHANGE")
        self.assertEqual(activity["active_run_count"], 0)
        self.assertIs(report["dispatch_allowed"], False)

    def test_completed_main_run_is_not_reported_as_active(self):
        runs = {"workflow_runs": [{
            "workflow_id": 369890295,
            "status": "completed",
            "conclusion": "success",
        }]}
        activity = self.evaluate(runs=runs)["checks"]["main_loop_activity"]
        self.assertEqual(activity["status"], "INFO")
        self.assertEqual(activity["outcome"], "NO_CHANGE")
        self.assertEqual(activity["active_run_count"], 0)

    def test_unrelated_active_workflow_is_not_counted_as_main_loop(self):
        runs = {"workflow_runs": [{
            "workflow_id": 999999999,
            "name": "Some other active workflow",
            "status": "in_progress",
        }]}
        activity = self.evaluate(runs=runs)["checks"]["main_loop_activity"]
        self.assertEqual(activity["status"], "INFO")
        self.assertEqual(activity["outcome"], "NO_CHANGE")
        self.assertEqual(activity["active_run_count"], 0)

    def test_held_task_with_invalid_provenance_remains_blocked(self):
        state = valid_state()
        state["recovery_ai"]["tasks"]["task-1"] = {"held": True}
        self.assertEqual(self.evaluate(state=state, meta={})["status"], "BLOCKED")

    def test_old_scheduler_run_does_not_extend_first_observed_slot_before_24h_window(self):
        runs = [
            {
                "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml",
                "workflow_id": 435072823, "id": 100, "run_attempt": 1,
                "head_sha": "a" * 40, "event": "schedule", "status": "completed",
                "created_at": "2026-11-25T10:50:00Z",
            },
            {
                "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml",
                "workflow_id": 435072823, "id": 101, "run_attempt": 1,
                "head_sha": "a" * 40, "event": "schedule", "status": "completed",
                "created_at": "2026-11-26T10:50:00Z",
            },
        ]
        report = evaluate_schedule_slots(runs, "2026-11-26T11:00:00Z")
        self.assertEqual(report["checked_slots"], 1)
        self.assertTrue(report["missing_slots"])
        self.assertFalse(any(
            item["slot"] < "2026-11-26T10:47:00+00:00"
            for item in report["missing_slots"]
        ))

    def test_scheduler_run_one_minute_early_matches_configured_half_hour_slot(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml",
            "workflow_id": 435072823, "id": 110, "run_attempt": 1,
            "head_sha": "a" * 40, "event": "schedule", "status": "completed",
            "created_at": "2026-11-26T10:17:00Z",
        }]
        report = evaluate_schedule_slots(runs, "2026-11-26T10:20:00Z")
        target = next(item for item in report["missing_slots"] if item["scheduler_run_id"] == 110)
        self.assertEqual(target["slot"], "2026-11-26T10:17:00+00:00")
        self.assertEqual(target["status"], "LEGACY_UNVERIFIED")

    def test_schedule_slot_checker_detects_missing_scheduler(self):
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
        report = evaluate_schedule_slots([], (now + timedelta(hours=1)).isoformat())
        self.assertEqual(report["status"], "BLOCKED")
        self.assertTrue(report["missing_slots"])

    def test_schedule_slot_checker_correlates_child_run_by_scheduler_id(self):
        runs = [
            {"path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1, "head_sha": "a" * 40,
             "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:50:00Z"},
            {"workflow_id": 369890295, "id": 222, "display_title": "Distributed Loop (request_id=111)",
             "status": "completed", "conclusion": "failure"},
        ]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "DISPATCHED", "request_id": "111", "active_loop_run_id": None,
            "active_loop_status_at_decision": None, "child_loop_run_id": "222",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["confirmed_slots"], [])
        failure = next(item for item in report["missing_slots"] if item["scheduler_run_id"] == 111)
        self.assertEqual(failure["status"], "CHILD_LOOP_FAILED")
        self.assertEqual(failure["loop_run_id"], 222)
        self.assertEqual(failure["loop_conclusion"], "failure")

    def test_active_loop_skip_is_verified_and_not_counted_as_work(self):
        runs = [
            {"path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1, "head_sha": "a" * 40,
             "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:50:00Z"},
            {"workflow_id": 369890295, "id": 333, "status": "completed",
             "created_at": "2026-11-26T10:47:00Z",
             "completed_at": "2026-11-26T11:00:00Z"},
        ]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_ACTIVE_LOOP", "request_id": "111",
            "active_loop_run_id": "333", "active_loop_status_at_decision": "in_progress",
            "active_loop_workflow_id": 369890295,
            "active_loop_created_at": "2026-11-26T10:47:00Z",
            "active_loop_observed_at": "2026-11-26T10:50:02Z",
            "child_loop_run_id": None, "execution_approval": "DENY",
            "policy_dispatch": "30m_scheduler", "head_sha": "a" * 40,
            "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        target_slot = "2026-11-26T10:47:00+00:00"
        self.assertEqual(len(report["safe_skips"]), 1)
        self.assertEqual(report["safe_skips"][0]["decision"], "SKIPPED_ACTIVE_LOOP")
        self.assertEqual(report["confirmed_slots"], [])
        self.assertNotIn(target_slot, [item["slot"] for item in report["missing_slots"]])

    def test_kill_switch_skip_is_hold_not_dispatch_failure(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1, "head_sha": "a" * 40,
            "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_KILL_SWITCH", "request_id": "111",
            "kill_switch_active": True, "skip_reason": "CONTROL_TOWER_KILL_SWITCH",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        target_slot = "2026-11-26T10:47:00+00:00"
        self.assertEqual(report["held_slots"][0]["decision"], "SKIPPED_KILL_SWITCH")
        self.assertNotIn(target_slot, [item["slot"] for item in report["missing_slots"]])

    def test_missing_decision_artifact_is_legacy_unverified_and_blocked(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "event": "schedule",
            "status": "completed", "created_at": "2026-11-26T10:50:00Z",
        }]
        report = evaluate_schedule_slots(runs, "2026-11-26T10:55:00Z")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "LEGACY_UNVERIFIED")

    def test_decision_artifact_run_id_or_head_mismatch_blocks(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1, "head_sha": "a" * 40,
            "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "999", "run_attempt": 1,
            "decision": "SKIPPED_BILLING_GUARD", "request_id": "111",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "DECISION_ARTIFACT_INVALID")

    def test_dispatched_decision_without_matching_child_blocks(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1, "head_sha": "a" * 40,
            "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "DISPATCHED", "request_id": "111", "child_loop_run_id": "222",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "DISPATCH_UNCONFIRMED")

    def test_schedule_slot_checker_marks_current_slot_pending_but_history_blocked(self):
        report = evaluate_schedule_slots([], "2026-11-26T08:20:00Z")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertIn("2026-11-26T08:17:00+00:00", report["pending_slots"])
        self.assertTrue(report["missing_slots"])

    def test_missing_or_invalid_workflow_id_blocks(self):
        invalid_records = [
            {"status": "in_progress"},
            {"workflow_id": 0, "status": "in_progress"},
            {"workflow_id": True, "status": "in_progress"},
            {"workflow_id": "369890295", "status": "in_progress"},
        ]
        for record in invalid_records:
            with self.subTest(record=record):
                report = self.evaluate(runs={"workflow_runs": [record]})
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["checks"]["actions_api"]["status"], "BLOCKED")
                self.assertEqual(report["checks"]["main_loop_activity"]["status"], "BLOCKED")
                self.assertEqual(report["checks"]["main_loop_activity"]["outcome"], "UNVERIFIED")
                self.assertIs(report["dispatch_allowed"], False)


    def test_missing_recovery_update_timestamp_blocks(self):
        state = valid_state()
        del state["recovery_ai"]["state_updated_at"]
        report = self.evaluate(state=state)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["recovery_freshness"]["status"], "BLOCKED")


    def test_stale_recovery_update_timestamp_blocks_even_if_outer_commit_is_fresh(self):
        state = valid_state()
        state["recovery_ai"]["state_updated_at"] = "2026-11-12T00:00:00Z"
        report = self.evaluate(state=state)
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["checks"]["recovery_freshness"]["status"], "BLOCKED")


    def test_future_recovery_update_timestamp_blocks(self):
        state = valid_state()
        state["recovery_ai"]["state_updated_at"] = "2026-11-14T00:10:00Z"
        report = self.evaluate(state=state)
        self.assertEqual(report["status"], "BLOCKED")


    def test_billing_guard_skip_is_hold_only_for_nonpublic_repository(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1,
            "head_sha": "a" * 40, "event": "schedule", "status": "completed",
            "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_BILLING_GUARD", "request_id": "111",
            "repository_visibility": "private", "execution_approval": "DENY",
            "policy_dispatch": "30m_scheduler", "head_sha": "a" * 40,
            "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        target_slot = "2026-11-26T10:47:00+00:00"
        self.assertEqual(report["held_slots"][0]["decision"], "SKIPPED_BILLING_GUARD")
        self.assertNotIn(target_slot, [item["slot"] for item in report["missing_slots"]])

    def test_billing_guard_claim_for_public_repository_blocks(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1,
            "head_sha": "a" * 40, "event": "schedule", "status": "completed",
            "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_BILLING_GUARD", "request_id": "111",
            "repository_visibility": "public", "execution_approval": "DENY",
            "policy_dispatch": "30m_scheduler", "head_sha": "a" * 40,
            "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "UNVERIFIED_BILLING_GUARD_SKIP")

    def test_active_loop_skip_for_run_completed_before_slot_blocks(self):
        runs = [
            {
                "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 111, "run_attempt": 1,
                "head_sha": "a" * 40, "event": "schedule", "status": "completed",
                "created_at": "2026-11-26T10:50:00Z",
            },
            {
                "workflow_id": 369890295, "id": 333, "status": "completed",
                "created_at": "2026-11-26T10:47:00Z",
                "completed_at": "2026-11-26T10:47:00Z",
            },
        ]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_ACTIVE_LOOP", "request_id": "111",
            "active_loop_run_id": "333", "active_loop_status_at_decision": "in_progress",
            "active_loop_workflow_id": 369890295,
            "active_loop_created_at": "2026-11-26T10:47:00Z",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "UNVERIFIED_ACTIVE_LOOP_SKIP")


    def test_global_hold_active_skip_is_verified_hold_not_missing(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml",
            "workflow_id": 432823813, "id": 111, "run_attempt": 1,
            "head_sha": "a" * 40, "event": "schedule", "status": "completed",
            "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_GLOBAL_HOLD_ACTIVE", "request_id": "111",
            "global_hold_state": "HOLD", "execution_approval": "DENY",
            "policy_dispatch": "30m_scheduler", "head_sha": "a" * 40,
            "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        target_slot = "2026-11-26T10:47:00+00:00"
        self.assertEqual(report["status"], "HOLD")
        self.assertEqual(report["held_slots"][0]["decision"], "SKIPPED_GLOBAL_HOLD_ACTIVE")
        self.assertIn(target_slot, [item["slot"] for item in report["safe_skips"]])
        self.assertNotIn(target_slot, [item["slot"] for item in report["missing_slots"]])

    def test_unreadable_global_hold_remains_blocked(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml",
            "workflow_id": 432823813, "id": 111, "run_attempt": 1,
            "head_sha": "a" * 40, "event": "schedule", "status": "completed",
            "created_at": "2026-11-26T10:50:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "111", "run_attempt": 1,
            "decision": "SKIPPED_GLOBAL_HOLD_UNREADABLE", "request_id": "111",
            "global_hold_state": "UNKNOWN_BLOCKED", "execution_approval": "DENY",
            "policy_dispatch": "30m_scheduler", "head_sha": "a" * 40,
            "created_at": "2026-11-26T10:50:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T10:55:00Z",
            scheduler_decisions={"111": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "GLOBAL_HOLD_UNVERIFIED")



    def test_thirty_minute_slot_accepts_only_run_bound_recent_scheduler_skip(self):
        runs = [
            {"path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 101, "run_attempt": 1, "head_sha": "a" * 40,
             "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:47:00Z"},
            {"path": ".github/workflows/distributed-autonomous-loop.yml", "workflow_id": 369890295, "id": 100,
             "event": "workflow_dispatch", "display_title": "Distributed Loop (policy_dispatch=30m_scheduler, request_id=99)",
             "status": "completed", "created_at": "2026-11-26T10:40:00Z"},
        ]
        decision = {
            "schema_version": 1, "scheduler_run_id": "101", "run_attempt": 1,
            "decision": "SKIPPED_RECENT_SCHEDULER_RUN", "request_id": "101",
            "recent_child_loop_run_id": "100",
            "recent_child_loop_created_at": "2026-11-26T10:40:00Z",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:48:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T11:00:00Z",
            scheduler_decisions={"101": {"artifact_status": "available", "record": decision}},
        )
        self.assertIn("2026-11-26T10:47:00+00:00", [item["slot"] for item in report["safe_skips"]])
        self.assertFalse(any(item["status"] == "UNVERIFIED_RECENT_SCHEDULER_SKIP" for item in report["missing_slots"]))

    def test_recent_scheduler_skip_without_matching_run_evidence_blocks(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml", "workflow_id": 435072823, "id": 101, "run_attempt": 1, "head_sha": "a" * 40,
            "event": "schedule", "status": "completed", "created_at": "2026-11-26T10:47:00Z",
        }]
        decision = {
            "schema_version": 1, "scheduler_run_id": "101", "run_attempt": 1,
            "decision": "SKIPPED_RECENT_SCHEDULER_RUN", "request_id": "101",
            "recent_child_loop_run_id": "100",
            "recent_child_loop_created_at": "2026-11-26T10:50:00Z",
            "execution_approval": "DENY", "policy_dispatch": "30m_scheduler",
            "head_sha": "a" * 40, "created_at": "2026-11-26T10:48:05Z",
        }
        report = evaluate_schedule_slots(
            runs, "2026-11-26T11:00:00Z",
            scheduler_decisions={"101": {"artifact_status": "available", "record": decision}},
        )
        self.assertEqual(report["status"], "BLOCKED")
        self.assertEqual(report["missing_slots"][0]["status"], "UNVERIFIED_RECENT_SCHEDULER_SKIP")

class FrozenV2SchedulerTests(unittest.TestCase):
    def test_frozen_v2_runs_are_not_counted_as_current_scheduler_evidence(self):
        runs = [{
            "path": ".github/workflows/distributed-loop-30m-scheduler-v2.yml",
            "workflow_id": 419124193, "id": 111, "event": "schedule",
            "status": "completed", "created_at": "2026-11-26T10:50:00Z",
        }]
        report = evaluate_schedule_slots(runs, "2026-11-26T10:55:00Z")
        self.assertEqual(report["status"], "BLOCKED")
        self.assertFalse(any(item.get("scheduler_run_id") == 111 for item in report["missing_slots"]))
        self.assertTrue(any(item["status"] == "SCHEDULER_MISSING" for item in report["missing_slots"]))


class PausedSchedulerMonitorTests(unittest.TestCase):
    def test_intentionally_paused_schedule_is_not_reported_as_missed_slots(self):
        report = evaluate_schedule_slots(
            [], "2026-11-26T10:55:00Z", schedule_enabled=False,
        )
        self.assertEqual(report["status"], "PAUSED")
        self.assertEqual(report["missing_slots"], [])
        self.assertEqual(report["pending_slots"], [])

    def test_full_monitor_reports_pause_without_failing_scheduler_health(self):
        state = valid_state()
        response = contents_response(state)
        report = evaluate(
            valid_runs(), state,
            run_id="123",
            head_sha="a" * 40,
            started_at="2026-11-14T00:00:00Z",
            state_meta=valid_meta(response),
            state_response=response,
            schedule_evidence=True,
            schedule_enabled=False,
        )
        self.assertEqual(report["checks"]["schedule_slot_coverage"]["status"], "PAUSED")
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(
            report["schedule_expression"],
            "PAUSED_PENDING_STRICT_SINGLE_WORKER_PROOF",
        )


if __name__ == "__main__":
    unittest.main()

