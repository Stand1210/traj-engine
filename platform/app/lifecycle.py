import json
import math
from datetime import datetime, timedelta, timezone

from platform.app import store


def evaluate_lifecycle_state(connection, ontology_id: str, force_r2: bool = False) -> dict:
    schedule = get_lifecycle_schedule(connection, ontology_id)
    if schedule is None:
        raise ValueError("lifecycle schedule not found")
    if not int(schedule["enabled"]):
        return _result("skipped", "schedule_disabled", schedule, None, {})

    active_structure = store.get_active_structure(connection, ontology_id)
    # Detection metrics and the R1 heartbeat come from the latest succeeded R1
    # (detection) run only; training-only R2 runs produce no window scores
    # (DESIGN.md 7.14).
    latest_run = connection.execute(
        """SELECT * FROM cohort_runs
           WHERE ontology_id = ? AND status = 'succeeded' AND run_type = 'R1'
           ORDER BY COALESCE(ended_at, created_at) DESC, id LIMIT 1""",
        (ontology_id,),
    ).fetchone()
    if latest_run is not None and latest_run["status"] in {"queued", "running"}:
        return _result("skipped", "run_in_progress", schedule, latest_run, {})

    metrics = _latest_metrics(connection, latest_run, active_structure)
    metrics["r2MinNoveltyTraces"] = int(schedule["r2_min_novelty_traces"])
    now = datetime.now(timezone.utc)
    elapsed_hours = None
    if latest_run is not None:
        reference = latest_run["ended_at"] or latest_run["created_at"]
        elapsed_hours = max(0.0, (now - _parse_time(reference)).total_seconds() / 3600.0)
    metrics["elapsedHours"] = round(elapsed_hours, 3) if elapsed_hours is not None else None

    if active_structure is None:
        return _result("created_r2", "cold_start", schedule, latest_run, metrics)
    if force_r2:
        return _result("created_r2", "forced_r2", schedule, latest_run, metrics)
    if metrics["noveltyRate"] is not None and metrics["noveltyRate"] >= float(schedule["r2_novelty_threshold"]):
        minimum = int(schedule["r2_min_novelty_traces"])
        if metrics["accumulatedNoveltyTraces"] < minimum:
            if elapsed_hours is None or elapsed_hours >= float(schedule["interval_hours"]):
                return _result("created_r1", "interval_due", schedule, latest_run, metrics)
            return _result("skipped", "novelty_below_minimum", schedule, latest_run, metrics)
        return _result("created_r2", "novelty_threshold", schedule, latest_run, metrics)
    if metrics["alertRate"] is not None and metrics["alertRate"] >= float(schedule["r2_alert_rate_threshold"]):
        return _result("created_r2", "alert_rate_threshold", schedule, latest_run, metrics)
    if elapsed_hours is None or elapsed_hours >= float(schedule["interval_hours"]):
        return _result("created_r1", "interval_due", schedule, latest_run, metrics)
    return _result("skipped", "not_due", schedule, latest_run, metrics)


def get_lifecycle_schedule(connection, ontology_id: str) -> dict | None:
    row = connection.execute(
        "SELECT * FROM lifecycle_schedules WHERE ontology_id = ?", (ontology_id,)
    ).fetchone()
    return dict(row) if row is not None else None


def serialize_schedule(row: dict) -> dict:
    from platform.app.config import load_performance_config

    return {
        "id": row["id"],
        "ontologyId": row["ontology_id"],
        "enabled": bool(row["enabled"]),
        "source": row["source"],
        "sourceRef": row["source_ref"],
        "intervalHours": row["interval_hours"],
        "windowHours": row["window_hours"],
        "samplingRate": row["sampling_rate"],
        "maxTraces": row["max_traces"],
        "r2NoveltyThreshold": row["r2_novelty_threshold"],
        "r2MinNoveltyTraces": row["r2_min_novelty_traces"],
        "r2TrainingLimit": row["r2_training_limit"],
        "r2AlertRateThreshold": row["r2_alert_rate_threshold"],
        # Read-only view of the performance-config training budget (DESIGN.md
        # 7.14); not settable via the lifecycle API, shown so the console never
        # hardcodes the budget hours.
        "r2AutoBudgetSeconds": float(load_performance_config()["r2AutoBudgetSeconds"]),
        "writebackToLangfuse": bool(row["writeback_to_langfuse"]),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def serialize_evaluation(row: dict) -> dict:
    return {
        "id": row["id"],
        "ontologyId": row["ontology_id"],
        "decision": row["decision"],
        "reason": row["reason"],
        "metrics": json.loads(row["metrics_json"] or "{}"),
        "createdRunId": row["created_run_id"],
        "createdAt": row["created_at"],
    }


def _latest_metrics(connection, latest_run, active_structure) -> dict:
    if latest_run is None:
        return {
            "runId": None,
            "traceCount": 0,
            "noveltyRate": None,
            "alertRate": None,
            "accumulatedNoveltyTraces": 0,
        }
    row = connection.execute(
        """SELECT COUNT(*) AS trace_count,
                  SUM(is_abstain) AS novelty_count,
                  SUM(is_alert) AS alert_count
           FROM trace_scores WHERE run_id = ?""",
        (latest_run["id"],),
    ).fetchone()
    trace_count = int(row["trace_count"] or 0)
    return {
        "runId": latest_run["id"],
        "traceCount": trace_count,
        "noveltyRate": _ratio(row["novelty_count"], trace_count),
        "alertRate": _ratio(row["alert_count"], trace_count),
        "accumulatedNoveltyTraces": _accumulated_novelty_traces(
            connection, latest_run["ontology_id"], active_structure
        ),
    }


def _accumulated_novelty_traces(connection, ontology_id: str, active_structure) -> int:
    if active_structure is None:
        return 0
    anchor = connection.execute(
        """SELECT id, created_at FROM cohort_runs
           WHERE ontology_id = ? AND status = 'succeeded' AND run_type = 'R2'
           ORDER BY COALESCE(ended_at, created_at) DESC, id DESC
           LIMIT 1""",
        (ontology_id,),
    ).fetchone()
    if anchor is None:
        return 0
    row = connection.execute(
        """SELECT COUNT(DISTINCT ts.trace_id) AS novelty_count
           FROM trace_scores AS ts
           JOIN cohort_runs AS r ON r.id = ts.run_id
           WHERE r.ontology_id = ? AND r.status = 'succeeded' AND r.run_type = 'R1'
             AND r.created_at > ? AND ts.is_abstain = 1""",
        (ontology_id, anchor["created_at"]),
    ).fetchone()
    return int(row["novelty_count"] or 0)


def _result(decision: str, reason: str, schedule: dict, latest_run, metrics: dict) -> dict:
    now = datetime.now(timezone.utc)
    interval_seconds = max(1.0, float(schedule["interval_hours"]) * 3600.0)
    bucket_timestamp = math.floor(now.timestamp() / interval_seconds) * interval_seconds
    evaluation_bucket = datetime.fromtimestamp(bucket_timestamp, timezone.utc).isoformat()
    return {
        "decision": decision,
        "reason": reason,
        "schedule": schedule,
        "latestRunId": latest_run["id"] if latest_run is not None else None,
        "metrics": metrics,
        "windowStart": (now - timedelta(hours=float(schedule["window_hours"]))).isoformat(),
        "windowEnd": now.isoformat(),
        "evaluationBucket": evaluation_bucket,
    }


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _ratio(numerator, denominator: int) -> float | None:
    if denominator == 0 or numerator is None:
        return None
    return round(int(numerator) / denominator, 6)
