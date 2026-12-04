import hashlib
import json
import math
import shutil
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from typing import Iterable

from bench.runner import run_regime
import bench.regime as regime_config
from platform.app.algorithm import (
    dump_frozen_state,
    ontology_from_yaml,
    run_production,
    write_production_metrics,
)
from platform.app.alerts import persist_alert_decisions

from platform.app import store
from platform.app.config import load_performance_config
from platform.app.trace_source import JsonlTraceSource


ROOT = Path(__file__).resolve().parents[2]
VAR_ROOT = ROOT / "platform" / "var"
DIMENSION_MAP = {
    "O": "result",
    "P": "process",
    "L": "latency",
    "C": "cost",
    "R": "robustness",
}


def resolve_r2_training_plan(
    trace_count: int,
    requested_limit: int,
    performance: dict,
) -> tuple[int, dict]:
    if requested_limit < 0 or requested_limit == 1:
        raise ValueError("R2 training limit must be 0 for auto mode or at least 2 for manual mode")
    if requested_limit > 0:
        effective_limit = max(2, min(requested_limit, trace_count))
        full_seconds = _estimate_r2_full_seconds(trace_count, performance)
        return effective_limit, {
            "mode": "manual",
            "strategy": "manual",
            "requestedTrainingLimit": requested_limit,
            "effectiveTrainingLimit": effective_limit,
            "estimatedFullSeconds": full_seconds,
            "budgetSeconds": performance["r2AutoBudgetSeconds"],
        }

    full_seconds = _estimate_r2_full_seconds(trace_count, performance)
    budget = float(performance["r2AutoBudgetSeconds"])
    if full_seconds <= budget:
        effective_limit = max(2, trace_count)
        return effective_limit, {
            "mode": "auto",
            "strategy": "auto_full",
            "requestedTrainingLimit": 0,
            "effectiveTrainingLimit": effective_limit,
            "estimatedFullSeconds": full_seconds,
            "budgetSeconds": budget,
        }

    # Training-only budget (DESIGN.md 7.14/7.16): the estimate covers fixed
    # pipeline overhead + encode (linear) + structure learning (quadratic
    # guard) of the training set alone, so the auto sample cap is constant
    # for any window larger than the cap -- it no longer shrinks as the
    # window grows.
    full_cost = float(performance["r2FullCostPerTraceSeconds"])
    training_cost = float(performance["r2TrainingQuadraticCostSeconds"])
    fixed_seconds = float(performance.get("r2TrainingFixedSeconds", 0.0))
    effective_budget = budget - fixed_seconds
    if effective_budget <= 0:
        # Budget does not even cover the fixed overhead: fall back to the
        # minimum training set rather than refusing the run.
        effective_limit = 2
    elif training_cost <= 0:
        effective_limit = int(math.floor(effective_budget / full_cost))
    else:
        effective_limit = int(math.floor(
            (-full_cost + math.sqrt(
                full_cost * full_cost + 4.0 * training_cost * effective_budget
            ))
            / (2.0 * training_cost)
        ))
    effective_limit = max(2, min(trace_count, effective_limit))
    estimated_seconds = _estimate_r2_full_seconds(effective_limit, performance)
    return effective_limit, {
        "mode": "auto",
        "strategy": "auto_budget",
        "requestedTrainingLimit": 0,
        "effectiveTrainingLimit": effective_limit,
        "estimatedFullSeconds": full_seconds,
        "estimatedTrainingSeconds": estimated_seconds,
        "budgetSeconds": budget,
    }


def _estimate_r2_full_seconds(trace_count: int, performance: dict) -> float:
    full_cost = float(performance["r2FullCostPerTraceSeconds"])
    training_cost = float(performance["r2TrainingQuadraticCostSeconds"])
    fixed_seconds = float(performance.get("r2TrainingFixedSeconds", 0.0))
    return round(
        fixed_seconds + full_cost * trace_count + training_cost * trace_count * trace_count,
        3,
    )


def select_r2_training_traces(traces: list[dict], limit: int) -> list[dict]:
    if limit < 2:
        raise ValueError("R2 training limit must be at least 2")
    count = len(traces)
    if count <= limit:
        return traces
    # Evenly spaced indices over [0, count-1]; strictly increasing when count > limit,
    # so exactly `limit` traces are picked, endpoints included. The previous stride
    # sampler (traces[::ceil(count/limit)]) roughly halved the sample when the limit
    # was just below the count (440 with cap 423 -> 221 trained).
    span = count - 1
    last = limit - 1
    return [traces[(index * span) // last] for index in range(limit)]


class RunEngine:
    def __init__(
        self,
        db_path: str | Path | None = None,
        max_workers: int = 1,
        var_root: str | Path | None = None,
        r2_training_limit: int | None = None,
        intent_encoder=None,
    ):
        self.db_path = Path(db_path or store.resolve_db_path())
        # Platform intent encoder (E2). Benchmark runs never use it: bench
        # traces carry their own synthetic embeddings by contract.
        self.intent_encoder = intent_encoder
        self.var_root = Path(var_root or VAR_ROOT)
        performance = load_performance_config()
        if r2_training_limit is None:
            r2_training_limit = int(performance["r2TrainingLimit"])
        if r2_training_limit < 0 or r2_training_limit == 1:
            raise ValueError("R2 training limit must be 0 for auto mode or at least 2 for manual mode")
        self.r2_training_limit = r2_training_limit
        self.r2_auto_budget = float(performance["r2AutoBudgetSeconds"])
        self.r2_full_cost = float(performance["r2FullCostPerTraceSeconds"])
        self.r2_training_cost = float(performance["r2TrainingQuadraticCostSeconds"])
        self.r2_training_fixed = float(performance.get("r2TrainingFixedSeconds", 0.0))
        self.persist_batch_size = int(performance["persistBatchSize"])
        self.score_batch_size = int(performance["scoreBatchSize"])
        self.intent_k_mode = str(performance["intentKMode"])
        self.executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="traj-run")
        self.canceled_runs: set[str] = set()

    def submit(
        self,
        run_id: str,
        source_ref: str,
        sampling_rate: float,
        limit: int | None,
        trace_source=None,
        window: dict | None = None,
        ontology_id: str | None = None,
        frozen_state: dict | None = None,
        r2_training_limit: int | None = None,
        score_writer=None,
        writeback_strict: bool = False,
    ) -> None:
        self.executor.submit(
            self._execute, run_id, source_ref, sampling_rate, limit,
            trace_source, window, ontology_id,
            frozen_state, r2_training_limit, score_writer, writeback_strict,
        )

    def cancel(self, run_id: str) -> None:
        self.canceled_runs.add(run_id)

    def _is_canceled(self, run_id: str) -> bool:
        return run_id in self.canceled_runs

    def _execute(
        self,
        run_id: str,
        source_ref: str,
        sampling_rate: float,
        limit: int | None,
        trace_source=None,
        window: dict | None = None,
        ontology_id: str | None = None,
        frozen_state: dict | None = None,
        r2_training_limit: int | None = None,
        score_writer=None,
        writeback_strict: bool = False,
    ) -> None:
        run_dir = self.var_root / "runs" / run_id
        data_root = run_dir / "data"
        out_root = run_dir / "reports"
        requested_r2_training_limit = (
            r2_training_limit if r2_training_limit is not None else self.r2_training_limit
        )
        try:
            data_root.mkdir(parents=True, exist_ok=True)
            out_root.mkdir(parents=True, exist_ok=True)
            with closing(store.connect(self.db_path)) as connection:
                store.set_run_status(connection, run_id, "running", started=True)

            with closing(store.connect(self.db_path)) as connection:
                store.upsert_run_step(connection, run_id, "load_source", "running")
            source = trace_source or JsonlTraceSource(source_ref, limit=limit)
            effective_window = window or {"start": None, "end": None}
            regime_dir = data_root / source_ref
            regime_dir.mkdir(parents=True, exist_ok=True)
            is_benchmark = isinstance(source, JsonlTraceSource)
            traces = list(source.list_traces(
                effective_window,
                {"rate": sampling_rate, "seed": 0, "strategy": "systematic"},
            ))
            if not traces:
                raise ValueError("selected trace source is empty")
            trace_count = len(traces)
            trace_path = regime_dir / "traces.jsonl"
            with trace_path.open("w", encoding="utf-8", newline="\n") as handle:
                for trace in traces:
                    handle.write(json.dumps(trace, ensure_ascii=False, sort_keys=True) + "\n")
            if is_benchmark:
                benchmark_root = ROOT / "data" / "bench_v1" / source_ref
                shutil.copy2(benchmark_root / "gt.jsonl", regime_dir / "gt.jsonl")
                shutil.copy2(benchmark_root / "meta.json", regime_dir / "meta.json")
            with closing(store.connect(self.db_path)) as connection:
                store.upsert_run_step(
                    connection, run_id, "load_source", "succeeded",
                    {"n_traces": trace_count, "source_ref": source_ref}, ended=True,
                )

            with closing(store.connect(self.db_path)) as connection:
                store.upsert_run_step(connection, run_id, "algorithm", "running")
                run_type = connection.execute(
                    "SELECT run_type FROM cohort_runs WHERE id = ?", (run_id,)
                ).fetchone()["run_type"]
            ontology_override = None
            degraded = None
            if is_benchmark:
                result = run_regime(source_ref, data_root=data_root, out_root=out_root)
            else:
                if frozen_state is None:
                    with closing(store.connect(self.db_path)) as connection:
                        active_yaml = store.get_active_ontology_yaml(
                            connection, ontology_id or source_ref
                        )
                    if active_yaml is None:
                        degraded = {
                            "reason": "no active ontology yaml; run uses the dynamic "
                            "zero-constraint ontology fallback",
                            "missing": ["active_ontology_yaml"],
                        }
                    else:
                        try:
                            ontology_override, missing = ontology_from_yaml(
                                active_yaml, ontology_id or source_ref, traces
                            )
                        except ValueError as error:
                            raise RuntimeError(
                                "active ontology yaml cannot drive production runs: "
                                f"{error}"
                            ) from error
                        if missing:
                            degraded = {
                                "reason": "active ontology yaml is incomplete; dynamic "
                                "discovery fills the listed gaps",
                                "missing": missing,
                            }
                training = None
                training_plan = None
                if frozen_state is None and run_type == "R2":
                    performance = {
                        "r2TrainingLimit": self.r2_training_limit,
                        "r2AutoBudgetSeconds": self.r2_auto_budget,
                        "r2FullCostPerTraceSeconds": self.r2_full_cost,
                        "r2TrainingQuadraticCostSeconds": self.r2_training_cost,
                        "r2TrainingFixedSeconds": self.r2_training_fixed,
                    }
                    effective_r2_training_limit, training_plan = resolve_r2_training_plan(
                        trace_count, requested_r2_training_limit, performance
                    )
                    training = select_r2_training_traces(
                        traces, effective_r2_training_limit
                    )
                    # R2 is training-only (DESIGN.md 7.14): encode + learn structure
                    # from the training sample alone. Window-wide detection is the
                    # R1's job against the structure this run activates.
                    result, training_rows = run_production(
                        training,
                        ontology_id or source_ref,
                        intent_encoder=self.intent_encoder,
                        intent_k_mode=self.intent_k_mode,
                        ontology_override=ontology_override,
                    )
                report_dir = out_root / source_ref
                report_dir.mkdir(parents=True, exist_ok=True)
                score_path = report_dir / "scores.jsonl"
                if training is not None:
                    # Persist the training sample's score rows as structure-learning
                    # evidence (cells/lineage derive from them); no window scoring.
                    with score_path.open("w", encoding="utf-8", newline="\n") as handle:
                        for row in training_rows:
                            handle.write(
                                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                            )
                else:
                    with score_path.open("w", encoding="utf-8", newline="\n") as handle:
                        result, _score_rows = run_production(
                            traces,
                            ontology_id or source_ref,
                            frozen_state=frozen_state,
                            intent_encoder=self.intent_encoder,
                            intent_k_mode=self.intent_k_mode,
                            ontology_override=ontology_override,
                            score_sink=lambda row: handle.write(
                                json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                            ),
                            score_batch_size=self.score_batch_size,
                        )
                if training is not None:
                    result["cold_start"] = trace_count < regime_config.COLD_START_MIN_TRACES
                    result["training"] = {
                        **training_plan,
                        "sampled": len(training) < trace_count,
                        "trainingTraceCount": len(training),
                        "fullTraceCount": trace_count,
                    }
                if degraded is not None:
                    result["degraded"] = degraded
                write_production_metrics(report_dir, result)
            if self._is_canceled(run_id):
                return
            with closing(store.connect(self.db_path)) as connection:
                store.upsert_run_step(
                    connection, run_id, "algorithm", "succeeded",
                    {"code_hash": result["code_hash"], "spec_hash": result["spec_hash"],
                     "n": result["n"], "cold_start": result.get("cold_start"),
                     "training": result.get("training"),
                     "model_assets": result.get("model_assets"),
                     "degraded": degraded},
                    ended=True,
                )

            with closing(store.connect(self.db_path)) as connection:
                store.upsert_run_step(connection, run_id, "persist", "running")
                self._persist_results(connection, run_id, result, out_root / source_ref)
                baseline_path = ROOT / "reports" / source_ref / "scores.jsonl"
                exact = None
                if is_benchmark and source_ref == "R1" and sampling_rate == 1.0 and limit is None:
                    generated = (out_root / source_ref / "scores.jsonl").read_bytes()
                    expected = baseline_path.read_bytes()
                    exact = generated == expected
                    if not exact:
                        raise RuntimeError("M1 reproducibility check failed: scores.jsonl differs")
                store.upsert_run_step(
                    connection, run_id, "persist", "succeeded",
                    {"benchmark_exact": exact}, ended=True,
                )
                is_training_run = (not is_benchmark) and training is not None
                if is_training_run:
                    # Training-only R2 (DESIGN.md 7.14): alerting and Langfuse
                    # writeback belong to R1 detection runs.
                    store.upsert_run_step(
                        connection, run_id, "alert_budget", "skipped",
                        {"reason": "training_run_detection_deferred_to_r1"}, ended=True,
                    )
                    store.upsert_run_step(
                        connection, run_id, "score_writeback", "skipped",
                        {"reason": "training_run_detection_deferred_to_r1"}, ended=True,
                    )
                    store.set_run_status(connection, run_id, "succeeded", ended=True)
                    self.canceled_runs.discard(run_id)
                    return
                alert_summary = persist_alert_decisions(connection, run_id)
                store.upsert_run_step(
                    connection, run_id, "alert_budget", "succeeded", alert_summary, ended=True,
                )
                if score_writer is None:
                    store.upsert_run_step(
                        connection, run_id, "score_writeback", "skipped",
                        {"reason": "not_requested"}, ended=True,
                    )
                else:
                    store.upsert_run_step(connection, run_id, "score_writeback", "running")
                    writeback = None
                    try:
                        score_rows = self._iter_score_rows_from_path(out_root / source_ref / "scores.jsonl")
                        run = store.get_run(connection, run_id)
                        writeback = score_writer.write_scores(score_rows, run)
                        writeback_status = "succeeded" if writeback["rejected"] == 0 else "failed"
                        store.upsert_run_step(
                            connection, run_id, "score_writeback", writeback_status, writeback, ended=True,
                        )
                        if writeback_status == "failed" and writeback_strict:
                            raise RuntimeError("Langfuse score writeback rejected at least one score")
                    except Exception as error:
                        payload = writeback if writeback is not None else {"error": str(error)}
                        if writeback_strict:
                            store.upsert_run_step(
                                connection, run_id, "score_writeback", "failed", payload, ended=True,
                            )
                            raise
                        store.upsert_run_step(
                            connection, run_id, "score_writeback", "failed",
                            payload, ended=True,
                        )
                store.set_run_status(connection, run_id, "succeeded", ended=True)
                self.canceled_runs.discard(run_id)
        except Exception as error:
            with closing(store.connect(self.db_path)) as connection:
                store.set_run_status(connection, run_id, "failed", error=str(error), ended=True)
                store.upsert_run_step(connection, run_id, "failure", "failed", {"error": str(error)}, ended=True)
            raise

    def _persist_results(
        self,
        connection: Any,
        run_id: str,
        result: dict,
        report_dir: Path,
    ) -> None:
        run = store.get_run(connection, run_id)
        if run is None:
            raise ValueError(f"run not found: {run_id}")
        frozen_state = result.get("frozen_state")
        reuse_structure_id = (
            frozen_state.get("structure_id")
            if result.get("run_mode") == "R1" and frozen_state is not None
            else None
        )
        if reuse_structure_id is not None:
            structure_row = connection.execute(
                "SELECT id FROM structure_versions WHERE id = ? AND ontology_id = ?",
                (reuse_structure_id, run["ontology_id"]),
            ).fetchone()
            if structure_row is None:
                raise ValueError("frozen structure version not found")
            structure_id = reuse_structure_id
        else:
            previous_run = connection.execute(
                """SELECT id FROM cohort_runs
                   WHERE ontology_id = ? AND id <> ? AND status = 'succeeded'
                   ORDER BY COALESCE(ended_at, created_at) DESC LIMIT 1""",
                (run["ontology_id"], run_id),
            ).fetchone()
            old_assignments = {}
            if previous_run is not None:
                old_assignments = {
                    row["trace_id"]: row["cell_id"]
                    for row in connection.execute(
                        """SELECT trace_id, cell_id FROM trace_scores
                           WHERE run_id = ? AND cell_id IS NOT NULL""",
                        (previous_run["id"],),
                    ).fetchall()
                }
            structure_id = store.new_id("structure")
            next_structure_version = 1 + int(
                connection.execute(
                    "SELECT COALESCE(MAX(version), 0) AS max_version FROM structure_versions WHERE ontology_id = ?",
                    (run["ontology_id"],),
                ).fetchone()["max_version"]
            )
            connection.execute(
                "UPDATE structure_versions SET active = 0 WHERE ontology_id = ? AND active = 1",
                (run["ontology_id"],),
            )
            persisted_state = dict(frozen_state or {})
            persisted_state["structure_id"] = structure_id
            tfidf_ctx = persisted_state.get("_tfidf_ctx") or {}
            connection.execute(
                """INSERT INTO structure_versions
                   (id, ontology_id, version, code_hash, state_json,
                    embedding_dim, structural_fingerprint, created_at, active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                (structure_id, run["ontology_id"], next_structure_version, result["code_hash"],
                 dump_frozen_state(persisted_state), persisted_state.get("embedding_dim"),
                 tfidf_ctx.get("fingerprint"), store.utcnow()),
            )
        connection.execute(
            "UPDATE cohort_runs SET structure_version_id = ? WHERE id = ?",
            (structure_id, run_id),
        )
        model_assets = result.get("model_assets")
        if model_assets is not None:
            connection.execute(
                "UPDATE cohort_runs SET model_assets_json = ? WHERE id = ?",
                (json.dumps(model_assets, ensure_ascii=False, sort_keys=True), run_id),
            )
        degraded = result.get("degraded")
        if degraded is not None:
            connection.execute(
                "UPDATE cohort_runs SET degraded_json = ? WHERE id = ?",
                (json.dumps(degraded, ensure_ascii=False, sort_keys=True), run_id),
            )

        cell_sizes: dict[str, int] = {}
        new_assignments: dict[str, str | None] = {}
        score_path = report_dir / "scores.jsonl"
        with (report_dir / "scores.jsonl").open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    row = json.loads(line)
                    cell_key = row.get("cell")
                    if cell_key is not None:
                        cell_sizes[cell_key] = cell_sizes.get(cell_key, 0) + 1
                    new_assignments[row["trace_id"]] = cell_key

        cell_ids: dict[str, str] = {}
        for cell_key, size in sorted(cell_sizes.items()):
            cell_id = store.new_id("cell")
            cell_ids[cell_key] = cell_id
            connection.execute(
                """INSERT INTO cells
                   (id, run_id, structure_version_id, cell_key, label, parent_id,
                    dominant_action, size, metrics_json, created_at)
                   VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)""",
                (cell_id, run_id, structure_id, cell_key, cell_key, size,
                 json.dumps({"size": size}, sort_keys=True), store.utcnow()),
            )

        if reuse_structure_id is None:
            self._record_cell_lineage(
                connection, run_id, old_assignments, new_assignments, cell_ids
            )
        connection.commit()

        persisted_count = 0
        with score_path.open(encoding="utf-8") as handle:
            for row in self._iter_score_rows(handle):
                self._persist_score_row(
                    connection, run_id, run, structure_id, result, cell_ids, row
                )
                persisted_count += 1
                if persisted_count % self.persist_batch_size == 0:
                    connection.commit()

        calibration = result.get("calibration") or {}
        connection.execute(
            """INSERT INTO calibration_runs
               (id, run_id, kind, model_version, label_count, ece, metrics_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (store.new_id("calibration"), run_id,
             calibration.get("kind") or "none", result.get("pipeline_version"),
             calibration.get("n_labels"), calibration.get("ece_oof"),
             json.dumps(calibration, ensure_ascii=False, sort_keys=True), store.utcnow()),
        )
        connection.commit()

    def _iter_score_rows(self, handle: Iterable[str]):
        for line in handle:
            if line.strip():
                yield json.loads(line)

    def _iter_score_rows_from_path(self, path: Path):
        with path.open(encoding="utf-8") as handle:
            yield from self._iter_score_rows(handle)

    def _persist_score_row(
        self,
        connection: Any,
        run_id: str,
        run: dict,
        structure_id: str,
        result: dict,
        cell_ids: dict[str, str],
        row: dict,
    ) -> None:
        trace_id = row["trace_id"]
        evidence_sum = float(sum(row.get("contrib", {}).values()))
        trace_score_id = store.new_id("score")
        connection.execute(
            """INSERT INTO trace_scores
               (id, run_id, tenant_id, trace_id, cell_id, total_score,
                result_score, process_score, latency_score, cost_score,
                robustness_score, deduction_total, evidence_sum, gates_json,
                trace_started_at, trace_ended_at, is_alert, is_abstain,
                ontology_version_id, structure_version_id,
                code_hash, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (trace_score_id, run_id, run["tenant_id"], trace_id,
             cell_ids.get(row.get("cell")), float(row["S"]),
             float(row["dims"]["O"]), float(row["dims"]["P"]),
             float(row["dims"]["L"]), float(row["dims"]["C"]),
             float(row["dims"]["R"]), evidence_sum, evidence_sum,
             json.dumps(row.get("gates") or {}, ensure_ascii=False, sort_keys=True),
             _iso_trace_time(row.get("ts_start")), _iso_trace_time(row.get("ts_end")),
             int(bool(row.get("alert"))), int(bool(row.get("novelty"))),
             run["ontology_version_id"], structure_id, result["code_hash"],
             store.utcnow()),
        )
        evidence_payload = row.get("evidence") or []
        primary_span_id = next(
            (item.get("span_id") for item in evidence_payload if item.get("span_id")),
            None,
        )
        for dimension_key, contribution in row.get("contrib", {}).items():
            dimension = DIMENSION_MAP[dimension_key]
            connection.execute(
                """INSERT INTO score_evidence
                   (id, trace_score_id, dimension, span_id, contribution,
                    explanation, payload_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (store.new_id("evidence"), trace_score_id, dimension,
                 primary_span_id, float(contribution),
                 f"Dimension {dimension} contribution for trace {trace_id}",
                 json.dumps({"kernel_evidence": evidence_payload}, ensure_ascii=False,
                            sort_keys=True), store.utcnow()),
            )
    def _record_cell_lineage(
        self,
        connection: Any,
        run_id: str,
        old_assignments: dict[str, str],
        new_assignments: dict[str, str | None],
        new_cell_ids: dict[str, str],
    ) -> None:
        if not old_assignments or not new_cell_ids:
            return
        overlap: dict[tuple[str, str], int] = {}
        for trace_id, old_cell_id in old_assignments.items():
            new_cell_key = new_assignments.get(trace_id)
            if new_cell_key is not None:
                key = (old_cell_id, new_cell_ids[new_cell_key])
                overlap[key] = overlap.get(key, 0) + 1
        if not overlap:
            return

        old_out: dict[str, int] = {}
        new_in: dict[str, int] = {}
        for (old_cell_id, new_cell_id), count in overlap.items():
            old_out[old_cell_id] = old_out.get(old_cell_id, 0) + 1
            new_in[new_cell_id] = new_in.get(new_cell_id, 0) + 1
        old_sizes = dict(Counter(old_assignments.values()))
        for (old_cell_id, new_cell_id), count in overlap.items():
            if old_out[old_cell_id] == 1 and new_in[new_cell_id] == 1:
                relation = "continued"
            elif old_out[old_cell_id] > 1:
                relation = "split"
            else:
                relation = "merged"
            connection.execute(
                """INSERT INTO cell_lineage
                   (id, run_id, old_cell_id, new_cell_id, relation, overlap, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (store.new_id("lineage"), run_id, old_cell_id, new_cell_id, relation,
                 count / max(old_sizes.get(old_cell_id, count), 1), store.utcnow()),
            )

    def close(self) -> None:
        self.executor.shutdown(wait=True)


ENGINE = RunEngine()


def _iso_trace_time(value) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
