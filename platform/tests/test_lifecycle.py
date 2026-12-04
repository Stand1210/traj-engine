import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from platform.app import store
from platform.app.config import load_performance_config
from platform.app.engine import resolve_r2_training_plan
from platform.app.lifecycle import evaluate_lifecycle_state, get_lifecycle_schedule
from platform.app.service import LifecycleEvaluateInput, LifecycleInput, RunInput
from platform.app.service import (
    configure_lifecycle,
    create_run,
    evaluate_lifecycle,
    list_lifecycle_evaluations,
    serialize_run,
)


class LifecycleTest(unittest.TestCase):
    def test_r2_training_plan_uses_auto_budget(self):
        performance = load_performance_config()
        self.assertEqual(0, performance["r2TrainingLimit"])

        full_limit, full_plan = resolve_r2_training_plan(300, 0, performance)
        single_limit, _ = resolve_r2_training_plan(1, 0, performance)
        self.assertEqual(2, single_limit)
        self.assertEqual(300, full_limit)
        self.assertEqual("auto_full", full_plan["strategy"])

        sampled_limit, sampled_plan = resolve_r2_training_plan(20000, 0, performance)
        self.assertLessEqual(
            sampled_plan["estimatedTrainingSeconds"], sampled_plan["budgetSeconds"]
        )
        self.assertGreaterEqual(sampled_limit, 2)
        self.assertLess(sampled_limit, 20000)
        self.assertEqual("auto_budget", sampled_plan["strategy"])

        manual_limit, manual_plan = resolve_r2_training_plan(10000, 300, performance)
        self.assertEqual(300, manual_limit)
        self.assertEqual("manual", manual_plan["strategy"])

    def test_r2_training_plan_bge_m3_calibration_keeps_440_full(self):
        # Regression anchors for the 2026-12-03 three-coefficient calibration
        # (DESIGN.md 7.16): fixed=500s + 0.18s/trace + 1e-5s/trace^2 on the
        # development laptop. A 440-trace window must stay auto_full, and the
        # 2h budget caps training at a window-independent 18404 traces.
        performance = load_performance_config()

        limit, plan = resolve_r2_training_plan(440, 0, performance)

        self.assertEqual("auto_full", plan["strategy"])
        self.assertEqual(440, limit)
        self.assertLessEqual(plan["estimatedFullSeconds"], plan["budgetSeconds"])
        # The boundary is exactly 18404: estimated(18404) = 7199.8s fits the
        # 7200s budget, estimated(18405) = 7200.1s does not.
        edge_limit, edge_plan = resolve_r2_training_plan(18404, 0, performance)
        self.assertEqual("auto_full", edge_plan["strategy"])
        self.assertEqual(18404, edge_limit)
        over_limit, over_plan = resolve_r2_training_plan(18405, 0, performance)
        self.assertEqual("auto_budget", over_plan["strategy"])
        self.assertEqual(18404, over_limit)
        # The budget-derived cap is window-independent: any larger window keeps
        # the same training limit (DESIGN.md 7.14).
        far_limit, far_plan = resolve_r2_training_plan(100000, 0, performance)
        self.assertEqual("auto_budget", far_plan["strategy"])
        self.assertEqual(18404, far_limit)

    def test_lifecycle_decisions_and_thresholds(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                configure_lifecycle(
                    ontology_id,
                    LifecycleInput(
                        enabled=True,
                        source="langfuse",
                        sourceRef="lifecycle",
                        intervalHours=24,
                        windowHours=24,
                        r2NoveltyThreshold=0.15,
                        r2MinNoveltyTraces=0,
                        r2TrainingLimit=300,
                        r2AlertRateThreshold=0.20,
                    ),
                    connection,
                )

                cold_start = evaluate_lifecycle_state(connection, ontology_id)
                self.assertEqual("created_r2", cold_start["decision"])
                self.assertEqual("cold_start", cold_start["reason"])

                run_id = store.create_run(
                    connection, tenant_id, ontology_id, "langfuse", "lifecycle", "R1",
                    "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", 1.0, "test", None,
                )
                ontology_version = connection.execute(
                    "SELECT id FROM ontology_versions WHERE ontology_id = ? LIMIT 1",
                    (ontology_id,),
                ).fetchone()["id"]
                structure_id = store.new_id("structure")
                connection.execute(
                    """INSERT INTO structure_versions
                       (id, ontology_id, version, code_hash, state_json, created_at, active)
                       VALUES (?, ?, 1, 'hash', '{}', '2026-01-01T00:00:00Z', 1)""",
                    (structure_id, ontology_id),
                )
                connection.execute(
                    """INSERT INTO trace_scores
                       (id, run_id, tenant_id, trace_id, total_score, result_score,
                        process_score, latency_score, cost_score, robustness_score,
                        deduction_total, evidence_sum, is_alert, is_abstain,
                        ontology_version_id, structure_version_id, code_hash, created_at)
                       VALUES
                       ('score-1', ?, ?, 'trace-1', 80, 80, 80, 80, 80, 80,
                        20, 20, 1, 0, ?, ?, 'hash', '2026-01-01T00:00:00Z'),
                       ('score-2', ?, ?, 'trace-2', 80, 80, 80, 80, 80, 80,
                        20, 20, 0, 1, ?, ?, 'hash', '2026-01-01T00:00:00Z')""",
                    (run_id, tenant_id, ontology_version, structure_id,
                     run_id, tenant_id, ontology_version, structure_id),
                )
                store.set_run_status(connection, run_id, "succeeded", ended=True)
                connection.commit()
                failed_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "langfuse", "lifecycle", "R1",
                    "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z", 1.0, "failed-test", None,
                )
                store.set_run_status(
                    connection, failed_run_id, "failed", "test failure", ended=True
                )
                connection.commit()

                novelty = evaluate_lifecycle_state(connection, ontology_id)
                self.assertEqual("created_r2", novelty["decision"])
                self.assertEqual("novelty_threshold", novelty["reason"])
                self.assertEqual(0.5, novelty["metrics"]["noveltyRate"])

                schedule = get_lifecycle_schedule(connection, ontology_id)
                store.upsert_lifecycle_schedule(
                    connection, ontology_id, False, schedule["source"],
                    schedule["source_ref"], schedule["interval_hours"],
                    schedule["window_hours"], schedule["sampling_rate"],
                    schedule["max_traces"], 1.0, 1.0, False,
                )
                disabled = evaluate_lifecycle_state(connection, ontology_id)
                self.assertEqual("skipped", disabled["decision"])
                self.assertEqual("schedule_disabled", disabled["reason"])
            finally:
                connection.close()

    def test_manual_langfuse_run_reads_lifecycle_schedule(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                ids = store.create_tenant_with_tier0_ontology(
                    connection, "Owner", "org", "project", "pk", "sk", "Agent"
                )
                configure_lifecycle(
                    ids["ontology_id"],
                    LifecycleInput(
                        enabled=True,
                        source="langfuse",
                        sourceRef="lifecycle",
                        r2TrainingLimit=300,
                    ),
                    connection,
                )
                with patch("platform.app.service.ENGINE.submit") as submit:
                    run = create_run(
                        RunInput(
                            tenantId=ids["tenant_id"],
                            ontologyId=ids["ontology_id"],
                            source="langfuse",
                            sourceRef="lifecycle",
                            runType="R2",
                            windowStart="2026-01-01T00:00:00Z",
                            windowEnd="2026-01-02T00:00:00Z",
                        ),
                        connection,
                    )

                self.assertEqual("queued", run["status"])
                submit.assert_called_once()
                self.assertEqual(300, submit.call_args.kwargs["r2_training_limit"])

                # R1 is detection-only (DESIGN.md 7.14): without an active
                # structure version it is rejected with 409 no_active_structure.
                with self.assertRaises(HTTPException) as raised:
                    create_run(
                        RunInput(
                            tenantId=ids["tenant_id"],
                            ontologyId=ids["ontology_id"],
                            source="langfuse",
                            sourceRef="lifecycle",
                            runType="R1",
                            windowStart="2026-01-01T00:00:00Z",
                            windowEnd="2026-01-02T00:00:00Z",
                        ),
                        connection,
                    )
                self.assertEqual(409, raised.exception.status_code)
                self.assertEqual("no_active_structure", raised.exception.detail["code"])
            finally:
                connection.close()

    def test_invalid_lifecycle_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                with self.assertRaises(Exception):
                    configure_lifecycle(
                        ontology_id,
                        LifecycleInput(intervalHours=24, r2MinNoveltyTraces=-1),
                        connection,
                    )
            finally:
                connection.close()

    def test_lifecycle_evaluation_is_recorded_without_run_when_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                configure_lifecycle(
                    ontology_id,
                    LifecycleInput(enabled=False, source="jsonl", sourceRef="R1"),
                    connection,
                )

                result = evaluate_lifecycle(
                    ontology_id, LifecycleEvaluateInput(forceR2=False), connection
                )

                self.assertEqual("skipped", result["decision"])
                self.assertEqual("schedule_disabled", result["reason"])
                self.assertIsNone(result["run"])
                row = connection.execute(
                    "SELECT COUNT(*) AS n FROM lifecycle_evaluations WHERE ontology_id = ?",
                    (ontology_id,),
                ).fetchone()
                self.assertEqual(1, row["n"])
            finally:
                connection.close()

    def test_repeated_evaluation_reuses_run_in_same_bucket(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                configure_lifecycle(
                    ontology_id,
                    LifecycleInput(
                        enabled=True, source="jsonl", sourceRef="R1", intervalHours=24
                    ),
                    connection,
                )

                calls = []

                def create_test_run(input_data, current_connection):
                    calls.append(input_data)
                    run_id = store.create_run(
                        current_connection,
                        input_data.tenantId,
                        input_data.ontologyId,
                        input_data.source,
                        input_data.sourceRef,
                        input_data.runType,
                        input_data.windowStart,
                        input_data.windowEnd,
                        input_data.samplingRate,
                        input_data.triggerReason,
                        input_data.idempotencyKey,
                    )
                    row = current_connection.execute(
                        "SELECT * FROM cohort_runs WHERE id = ?", (run_id,)
                    ).fetchone()
                    return serialize_run(row)

                with patch("platform.app.service.create_run", side_effect=create_test_run):
                    first = evaluate_lifecycle(
                        ontology_id, LifecycleEvaluateInput(forceR2=False), connection
                    )
                    store.set_run_status(connection, first["run"]["id"], "succeeded", ended=True)
                    second = evaluate_lifecycle(
                        ontology_id, LifecycleEvaluateInput(forceR2=False), connection
                    )

                self.assertEqual("created_r2", first["decision"])
                self.assertEqual(first["run"]["id"], second["run"]["id"])
                self.assertEqual(1, len(calls))
                self.assertEqual(first["id"], second["id"])
                evaluation_count = connection.execute(
                    "SELECT COUNT(*) AS n FROM lifecycle_evaluations WHERE ontology_id = ?",
                    (ontology_id,),
                ).fetchone()["n"]
                self.assertEqual(1, evaluation_count)
            finally:
                connection.close()

    def test_recent_evaluation_history_collapses_repeated_not_due(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                created_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "jsonl", "lifecycle", "R1",
                    "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", 1.0, "test", None,
                )

                def insert_evaluation(
                    decision: str, reason: str, created_at: str, run_id: str | None = None
                ) -> None:
                    connection.execute(
                        """INSERT INTO lifecycle_evaluations
                           (id, ontology_id, decision, reason, metrics_json,
                            created_run_id, created_at)
                           VALUES (?, ?, ?, ?, '{}', ?, ?)""",
                        (store.new_id("evaluation"), ontology_id, decision, reason,
                         run_id, created_at),
                    )

                base_time = datetime.now(timezone.utc).replace(microsecond=0)
                timestamps = [
                    (base_time + timedelta(minutes=minute)).isoformat()
                    for minute in range(7)
                ]
                insert_evaluation("skipped", "not_due", timestamps[0])
                insert_evaluation("skipped", "not_due", timestamps[1])
                insert_evaluation("skipped", "not_due", timestamps[2])
                insert_evaluation("created_r2", "alert_rate_threshold", timestamps[3], created_run_id)
                insert_evaluation("created_r2", "alert_rate_threshold", timestamps[4], created_run_id)
                insert_evaluation("created_r1", "interval_due", timestamps[5])
                insert_evaluation("skipped", "not_due", timestamps[6])
                connection.commit()

                result = list_lifecycle_evaluations(
                    ontology_id, limit=10, cursor=None, connection=connection
                )

                self.assertEqual(
                    [
                        ("skipped", "not_due", 1),
                        ("created_r1", "interval_due", 1),
                        ("created_r2", "alert_rate_threshold", 2),
                        ("skipped", "not_due", 3),
                    ],
                    [
                        (item["decision"], item["reason"], item["repeatCount"])
                        for item in result["data"]
                    ],
                )
                self.assertEqual(
                    timestamps[4],
                    result["data"][2]["lastSeenAt"],
                )
                self.assertEqual(
                    timestamps[3],
                    result["data"][2]["firstSeenAt"],
                )
                self.assertEqual(timestamps[2], result["data"][3]["lastSeenAt"])
                self.assertEqual(timestamps[0], result["data"][3]["firstSeenAt"])
                self.assertEqual(created_run_id, result["data"][2]["run"]["id"])
                self.assertIsNone(result["data"][0]["run"])
            finally:
                connection.close()

    def test_r2_waits_for_accumulated_novelty_traces(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                configure_lifecycle(
                    ontology_id,
                    LifecycleInput(
                        enabled=True,
                        source="jsonl",
                        sourceRef="lifecycle",
                        intervalHours=24,
                        r2NoveltyThreshold=0.15,
                        r2MinNoveltyTraces=2,
                        r2TrainingLimit=300,
                    ),
                    connection,
                )
                ontology_version = connection.execute(
                    "SELECT id FROM ontology_versions WHERE ontology_id = ? LIMIT 1",
                    (ontology_id,),
                ).fetchone()["id"]

                anchor_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "jsonl", "lifecycle", "R2",
                    "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", 1.0,
                    "cold_start", None,
                )
                structure_id = store.new_id("structure")
                connection.execute(
                    """INSERT INTO structure_versions
                       (id, ontology_id, version, code_hash, state_json, created_at, active)
                       VALUES (?, ?, 1, 'hash', '{}', '2026-01-01T00:00:00Z', 1)""",
                    (structure_id, ontology_id),
                )
                connection.execute(
                    "UPDATE cohort_runs SET structure_version_id = ? WHERE id = ?",
                    (structure_id, anchor_run_id),
                )
                store.set_run_status(connection, anchor_run_id, "succeeded", ended=True)

                first_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "jsonl", "lifecycle", "R1",
                    "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z", 1.0,
                    "interval_due", None,
                )
                self._insert_score(
                    connection, first_run_id, tenant_id, "novel-trace-1",
                    ontology_version, structure_id, True,
                )
                store.set_run_status(connection, first_run_id, "succeeded", ended=True)

                below_minimum = evaluate_lifecycle_state(connection, ontology_id)
                self.assertEqual("skipped", below_minimum["decision"])
                self.assertEqual("novelty_below_minimum", below_minimum["reason"])
                self.assertEqual(1, below_minimum["metrics"]["accumulatedNoveltyTraces"])

                repeated_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "jsonl", "lifecycle", "R1",
                    "2026-01-03T00:00:00Z", "2026-01-04T00:00:00Z", 1.0,
                    "interval_due", None,
                )
                self._insert_score(
                    connection, repeated_run_id, tenant_id, "novel-trace-1",
                    ontology_version, structure_id, True,
                )
                store.set_run_status(connection, repeated_run_id, "succeeded", ended=True)

                still_below = evaluate_lifecycle_state(connection, ontology_id)
                self.assertEqual("skipped", still_below["decision"])
                self.assertEqual(1, still_below["metrics"]["accumulatedNoveltyTraces"])

                qualified_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "jsonl", "lifecycle", "R1",
                    "2026-01-04T00:00:00Z", "2026-01-05T00:00:00Z", 1.0,
                    "interval_due", None,
                )
                self._insert_score(
                    connection, qualified_run_id, tenant_id, "novel-trace-2",
                    ontology_version, structure_id, True,
                )
                store.set_run_status(connection, qualified_run_id, "succeeded", ended=True)

                triggered = evaluate_lifecycle_state(connection, ontology_id)
                self.assertEqual("created_r2", triggered["decision"])
                self.assertEqual("novelty_threshold", triggered["reason"])
                self.assertEqual(2, triggered["metrics"]["accumulatedNoveltyTraces"])
            finally:
                connection.close()

    def test_accumulated_novelty_uses_latest_r2_anchor(self):
        with tempfile.TemporaryDirectory() as directory:
            connection = store.connect(Path(directory) / "test.db", initialize=True)
            try:
                tenant_id = store.create_tenant(connection, "Owner", "org", "project", "pk", "sk")
                ontology_id = store.create_ontology(connection, tenant_id, "Agent", "tier0")
                configure_lifecycle(
                    ontology_id,
                    LifecycleInput(
                        enabled=True,
                        source="langfuse",
                        sourceRef="lifecycle",
                        r2NoveltyThreshold=0.15,
                        r2MinNoveltyTraces=2,
                    ),
                    connection,
                )
                ontology_version = connection.execute(
                    """SELECT id FROM ontology_versions WHERE ontology_id = ?
                       ORDER BY version LIMIT 1""",
                    (ontology_id,),
                ).fetchone()["id"]
                r2_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "langfuse", "lifecycle", "R2",
                    "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z", 1.0,
                    "cold_start", None,
                )
                structure_id = store.new_id("structure")
                connection.execute(
                    """INSERT INTO structure_versions
                       (id, ontology_id, version, code_hash, state_json, created_at, active)
                       VALUES (?, ?, 1, 'hash', '{}', '2026-01-01T00:00:00Z', 1)""",
                    (structure_id, ontology_id),
                )
                connection.execute(
                    "UPDATE cohort_runs SET structure_version_id = ? WHERE id = ?",
                    (structure_id, r2_run_id),
                )
                store.set_run_status(connection, r2_run_id, "succeeded", ended=True)

                r1_run_id = store.create_run(
                    connection, tenant_id, ontology_id, "langfuse", "lifecycle", "R1",
                    "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z", 1.0,
                    "interval_due", None,
                )
                connection.execute(
                    "UPDATE cohort_runs SET structure_version_id = ? WHERE id = ?",
                    (structure_id, r1_run_id),
                )
                self._insert_score(
                    connection, r1_run_id, tenant_id, "novel-trace-1",
                    ontology_version, structure_id, True,
                )
                store.set_run_status(connection, r1_run_id, "succeeded", ended=True)

                result = evaluate_lifecycle_state(connection, ontology_id)

                self.assertEqual(
                    1, result["metrics"]["accumulatedNoveltyTraces"]
                )
                self.assertEqual(
                    2, result["metrics"]["r2MinNoveltyTraces"]
                )
            finally:
                connection.close()

    def _insert_score(
        self,
        connection,
        run_id: str,
        tenant_id: str,
        trace_id: str,
        ontology_version_id: str,
        structure_id: str,
        is_abstain: bool,
    ) -> None:
        connection.execute(
            """INSERT INTO trace_scores
               (id, run_id, tenant_id, trace_id, total_score, result_score,
                process_score, latency_score, cost_score, robustness_score,
                deduction_total, evidence_sum, is_alert, is_abstain,
                ontology_version_id, structure_version_id, code_hash, created_at)
               VALUES (?, ?, ?, ?, 80, 80, 80, 80, 80, 80, 20, 20, 0, ?,
                       ?, ?, 'hash', '2026-01-01T00:00:00Z')""",
            (store.new_id("score"), run_id, tenant_id, trace_id,
             int(is_abstain), ontology_version_id, structure_id),
        )
        connection.commit()
