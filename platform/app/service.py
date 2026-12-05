import base64
import json
import os
import tempfile
from datetime import datetime, timedelta, timezone
from contextlib import closing
from pathlib import Path
from typing import Any, Literal
from contextlib import asynccontextmanager

import yaml
from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from platform.app import store
from platform.app.config import (
    load_alert_config,
    load_calibration_config,
    load_endpoints,
    load_scheduler_config,
    load_performance_config,
    resolve_profile_from_args,
)
from platform.app.algorithm import load_frozen_state
from platform.app.alerts import (
    DEFAULT_ALERT_BUDGET,
    compute_alert_decisions,
    summarize_decisions,
)
from platform.app.calibration import (
    activate_review_calibration,
    active_review_calibration,
    create_review_calibration,
    serialize_review_calibration,
)
from platform.app.engine import ENGINE
from platform.app.intent_encoder import configure_engine_from_env
from platform.app.frontend import router as frontend_router
from platform.app.langfuse_source import LangfuseHttpError, LangfuseTraceSource
from platform.app.langfuse_admin import LangfuseAdminClient, LangfuseAdminError
from platform.app.langfuse_scores import LangfuseScoreWriter
from platform.app.langfuse_reviews import (
    COMMENT_SCORE_NAME,
    LABEL_SCORE_NAME,
    LangfuseAnnotationQueueClient,
    VERDICT_SCORE_NAME,
)
from platform.app.lifecycle import (
    evaluate_lifecycle_state,
    get_lifecycle_schedule,
    serialize_evaluation,
    serialize_schedule,
)
from platform.app.scheduler import LifecycleScheduler, scheduler_status
from platform.scripts.review_pack import ReviewPackError, import_review_pack


SCHEDULER = LifecycleScheduler(config=load_scheduler_config())


@asynccontextmanager
async def lifespan(app: FastAPI):
    profile = resolve_profile_from_args()
    langfuse_version, startup_note = _check_langfuse_version(profile)
    with closing(store.connect(initialize=True)) as connection:
        store.ensure_internal_benchmark(connection)
        store.record_startup(connection, profile, langfuse_version, startup_note)
    # E2: attach the offline intent encoder when TRAJ_INTENT_ENCODER names a
    # registry entry; load/hash failures abort startup with an actionable error.
    configure_engine_from_env(ENGINE)
    if os.environ.get("TRAJ_SCHEDULER") == "1":
        SCHEDULER.start()
    yield
    SCHEDULER.stop()


def _check_langfuse_version(profile: dict) -> tuple[str | None, str]:
    public_key = os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = os.environ.get("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        return None, "Langfuse health check skipped: platform keys are not configured"
    try:
        client = LangfuseAdminClient.from_config(
            profile,
            load_endpoints(),
            {"publicKey": public_key, "secretKey": secret_key},
            max_retries=1,
            request_timeout=10.0,
        )
        health = client.check_health()
        version = health.get("version")
        if health.get("status") != "OK" or not version:
            return None, "Langfuse health endpoint did not return status OK and version"
        return str(version), "Langfuse health check succeeded"
    except (LangfuseAdminError, OSError) as error:
        return None, f"Langfuse health check failed: {error}"


app = FastAPI(
    title="Traj Engine Platform API",
    version="0.1.0",
    description="M1 backend for agent trajectory quality evaluation.",
    lifespan=lifespan,
)


class RunInput(BaseModel):
    tenantId: str
    ontologyId: str
    source: Literal["jsonl", "langfuse"] = "jsonl"
    sourceRef: str = "R1"
    runType: Literal["R1", "R2", "R3"] = "R1"
    windowStart: str
    windowEnd: str
    samplingRate: float = Field(default=1.0, ge=0.0, le=1.0)
    limit: int | None = Field(default=None, ge=1)
    triggerReason: str | None = None
    idempotencyKey: str | None = None
    writebackToLangfuse: bool = False
    writebackStrict: bool = False


class ReviewInput(BaseModel):
    traceScoreId: str
    reviewer: str
    verdict: Literal["agree", "disagree", "uncertain"]
    label: str | None = None
    comment: str | None = None


class ReviewQueueInput(BaseModel):
    scope: Literal["alerts", "abstains", "all"] = "all"
    limit: int = Field(default=50, ge=1, le=100)
    queueName: str = Field(default="traj-engine-review", min_length=1, max_length=120)


class CalibrationTriggerInput(BaseModel):
    createdBy: str = Field(default="platform", min_length=1, max_length=120)


class ReviewPackImportInput(BaseModel):
    csv: str = Field(min_length=1, max_length=1000000)
    reviewer: str = Field(min_length=1, max_length=120)
    triggerCalibration: bool = False
    activate: bool = False


class TenantInput(BaseModel):
    orgId: str
    projectId: str
    displayName: str
    publicKey: str
    secretKey: str
    queueId: str | None = None
    maxTracesPerRun: int | None = Field(default=None, ge=1)


class LangfuseConnectionInput(BaseModel):
    publicKey: str = Field(min_length=1, max_length=500)
    secretKey: str = Field(min_length=1, max_length=500)
    projectId: str = Field(min_length=1, max_length=200)


class OnboardingInput(TenantInput):
    ontologyDisplayName: str = Field(default="Agent", min_length=1, max_length=200)


class ProjectQuotaInput(BaseModel):
    maxTracesPerRun: int = Field(ge=1)


class OntologyInput(BaseModel):
    tenantId: str
    tier: Literal["tier0", "tier1"]
    displayName: str = "Agent"


class OntologyVersionInput(BaseModel):
    yaml: str = Field(min_length=1, max_length=200000)
    activate: bool = False


class PrecheckInput(BaseModel):
    sampleSize: int = Field(default=100, ge=100)


class LifecycleInput(BaseModel):
    enabled: bool = True
    source: Literal["jsonl", "langfuse"] = "langfuse"
    sourceRef: str = Field(default="lifecycle", min_length=1, max_length=120)
    intervalHours: float = Field(default=24.0, gt=0.0)
    windowHours: float = Field(default=24.0, gt=0.0)
    samplingRate: float = Field(default=1.0, gt=0.0, le=1.0)
    maxTraces: int | None = Field(default=None, ge=1)
    r2NoveltyThreshold: float = Field(default=0.15, ge=0.0, le=1.0)
    r2MinNoveltyTraces: int = Field(default=50, ge=0)
    r2TrainingLimit: int = Field(default=0, ge=0)
    r2AlertRateThreshold: float = Field(default=0.20, ge=0.0, le=1.0)
    writebackToLangfuse: bool = False


class LifecycleEvaluateInput(BaseModel):
    forceR2: bool = False


SCHEDULER.evaluator = (
    lambda connection, ontology_id: evaluate_lifecycle(
        ontology_id, LifecycleEvaluateInput(forceR2=False), connection
    )
)


def get_connection() -> Any:
    connection = store.connect(initialize=False)
    try:
        yield connection
    finally:
        connection.close()


@app.get("/api/v1/health")
def health() -> dict:
    return {"status": "ok", "version": "0.1.0"}


@app.get("/api/v1/config/profile")
def current_profile() -> dict:
    profile = resolve_profile_from_args()
    return {
        "profile": profile["profile"],
        "baseUrl": profile["baseUrl"],
        "versionConstraint": profile["versionConstraint"],
    }


@app.get("/api/v1/startup-records/current")
def current_startup(connection=Depends(get_connection)) -> dict:
    row = connection.execute(
        "SELECT * FROM startup_records ORDER BY checked_at DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "startup_record_not_found"})
    return serialize_startup(row)


@app.get("/api/v1/tenants")
def list_tenants(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    offset = decode_cursor(cursor)
    rows = connection.execute(
        "SELECT * FROM tenants ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
        (limit, offset),
    ).fetchall()
    total = connection.execute("SELECT COUNT(*) AS n FROM tenants").fetchone()["n"]
    return page([serialize_tenant(row) for row in rows], limit, offset, total)


@app.post("/api/v1/langfuse/connection/check")
def check_langfuse_connection(input_data: LangfuseConnectionInput) -> dict:
    try:
        profile = resolve_profile_from_args()
        client = LangfuseAdminClient.from_config(
            profile,
            load_endpoints(),
            {"publicKey": input_data.publicKey, "secretKey": input_data.secretKey},
            max_retries=2,
            request_timeout=30.0,
        )
        return client.check_project(input_data.projectId)
    except LangfuseAdminError as error:
        raise HTTPException(
            status_code=400,
            detail={"code": "langfuse_connection_failed", "message": str(error)},
        )


@app.post("/api/v1/onboarding/register", status_code=201)
def register_langfuse_project(input_data: OnboardingInput, connection=Depends(get_connection)) -> dict:
    try:
        profile = resolve_profile_from_args()
        client = LangfuseAdminClient.from_config(
            profile,
            load_endpoints(),
            {"publicKey": input_data.publicKey, "secretKey": input_data.secretKey},
            max_retries=2,
            request_timeout=30.0,
        )
        check = client.check_project(input_data.projectId)
    except LangfuseAdminError as error:
        raise HTTPException(
            status_code=400,
            detail={"code": "langfuse_connection_failed", "message": str(error)},
        )

    default_max_traces = load_performance_config()["projectDefaultMaxTracesPerRun"]
    try:
        created = store.create_tenant_with_tier0_ontology(
            connection,
            input_data.displayName,
            input_data.orgId,
            input_data.projectId,
            input_data.publicKey,
            input_data.secretKey,
            input_data.ontologyDisplayName,
            input_data.queueId,
            input_data.maxTracesPerRun or default_max_traces,
        )
    except ValueError as error:
        if str(error) == "tenant org/project already registered":
            raise HTTPException(status_code=409, detail={"code": "tenant_already_exists"})
        raise HTTPException(status_code=400, detail={"code": "invalid_onboarding_request", "message": str(error)})

    tenant = connection.execute(
        "SELECT * FROM tenants WHERE id = ?", (created["tenant_id"],)
    ).fetchone()
    ontology = connection.execute(
        "SELECT * FROM ontologies WHERE id = ?", (created["ontology_id"],)
    ).fetchone()
    return {
        "tenant": serialize_tenant(tenant),
        "ontology": serialize_ontology(ontology),
        "langfuse": {
            "version": check["langfuseVersion"],
            "projectId": check["project"]["id"],
            "projectName": check["project"]["name"],
        },
    }


@app.get("/api/v1/tenants/{tenant_id}")
def get_tenant(tenant_id: str, connection=Depends(get_connection)) -> dict:
    row = connection.execute("SELECT * FROM tenants WHERE id = ?", (tenant_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "tenant_not_found"})
    return serialize_tenant(row)


@app.post("/api/v1/tenants", status_code=201)
def register_tenant(input_data: TenantInput, connection=Depends(get_connection)) -> dict:
    default_max_traces = load_performance_config()["projectDefaultMaxTracesPerRun"]
    try:
        tenant_id = store.create_tenant(
            connection,
            input_data.displayName,
            input_data.orgId,
            input_data.projectId,
            input_data.publicKey,
            input_data.secretKey,
            input_data.queueId,
            input_data.maxTracesPerRun or default_max_traces,
        )
    except ValueError:
        raise HTTPException(status_code=409, detail={"code": "tenant_already_exists"})
    row = connection.execute("SELECT * FROM tenants WHERE id = ?", (tenant_id,)).fetchone()
    return serialize_tenant(row)


@app.patch("/api/v1/tenants/{tenant_id}/quota")
def update_project_quota(
    tenant_id: str,
    input_data: ProjectQuotaInput,
    connection=Depends(get_connection),
) -> dict:
    try:
        store.update_project_quota(
            connection,
            tenant_id,
            input_data.maxTracesPerRun,
        )
    except ValueError as error:
        if str(error) == "tenant not found":
            raise HTTPException(status_code=404, detail={"code": "tenant_not_found"})
        raise HTTPException(status_code=400, detail={"code": "invalid_tenant_quota"})
    row = connection.execute("SELECT * FROM tenants WHERE id = ?", (tenant_id,)).fetchone()
    return serialize_tenant(row)


@app.get("/api/v1/ontologies")
def list_ontologies(
    tenantId: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    offset = decode_cursor(cursor)
    where = "WHERE tenant_id = ?" if tenantId else ""
    values = [tenantId] if tenantId else []
    rows = connection.execute(
        f"SELECT * FROM ontologies {where} ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
        values + [limit, offset],
    ).fetchall()
    count = connection.execute(
        f"SELECT COUNT(*) AS n FROM ontologies {where}", values
    ).fetchone()["n"]
    return page([serialize_ontology(row) for row in rows], limit, offset, count)


@app.get("/api/v1/ontologies/{ontology_id}")
def get_ontology(ontology_id: str, connection=Depends(get_connection)) -> dict:
    row = connection.execute("SELECT * FROM ontologies WHERE id = ?", (ontology_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "ontology_not_found"})
    return serialize_ontology(row)


@app.get("/api/v1/ontologies/{ontology_id}/versions/current")
def get_current_ontology_version(ontology_id: str, connection=Depends(get_connection)) -> dict:
    row = connection.execute(
        """SELECT v.* FROM ontologies o
           JOIN ontology_versions v ON v.ontology_id = o.id AND v.version = o.current_version
           WHERE o.id = ?""",
        (ontology_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "ontology_version_not_found"})
    return {
        "ontologyId": row["ontology_id"],
        "version": row["version"],
        "yaml": row["yaml"],
        "codeHash": row["code_hash"],
        "createdAt": row["created_at"],
    }


@app.get("/api/v1/ontologies/{ontology_id}/versions")
def list_ontology_versions(
    ontology_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    if connection.execute("SELECT id FROM ontologies WHERE id = ?", (ontology_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail={"code": "ontology_not_found"})
    offset = decode_cursor(cursor)
    rows = connection.execute(
        """SELECT * FROM ontology_versions WHERE ontology_id = ?
           ORDER BY version DESC LIMIT ? OFFSET ?""",
        (ontology_id, limit, offset),
    ).fetchall()
    total = connection.execute(
        "SELECT COUNT(*) AS n FROM ontology_versions WHERE ontology_id = ?",
        (ontology_id,),
    ).fetchone()["n"]
    return page([serialize_ontology_version(row) for row in rows], limit, offset, total)


@app.post("/api/v1/ontologies/{ontology_id}/versions", status_code=201)
def publish_ontology_version(
    ontology_id: str,
    input_data: OntologyVersionInput,
    connection=Depends(get_connection),
) -> dict:
    ontology = connection.execute(
        "SELECT id, tier FROM ontologies WHERE id = ?", (ontology_id,)
    ).fetchone()
    if ontology is None:
        raise HTTPException(status_code=404, detail={"code": "ontology_not_found"})
    try:
        _validate_ontology_yaml(input_data.yaml, ontology_id, ontology["tier"], connection)
        published = store.publish_ontology_version(
            connection, ontology_id, input_data.yaml, input_data.activate
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"code": "invalid_ontology_version", "message": str(error)})
    result = serialize_ontology_version(published["row"])
    result["activated"] = published["activated"]
    return result


@app.post("/api/v1/ontologies/{ontology_id}/versions/{version}/activate")
def activate_ontology_version(
    ontology_id: str,
    version: int,
    connection=Depends(get_connection),
) -> dict:
    try:
        store.activate_ontology_version(connection, ontology_id, version)
    except ValueError as error:
        if str(error) == "ontology version not found":
            raise HTTPException(status_code=404, detail={"code": "ontology_version_not_found"})
        raise HTTPException(status_code=400, detail={"code": "invalid_ontology_version"})
    row = connection.execute(
        "SELECT * FROM ontology_versions WHERE ontology_id = ? AND version = ?",
        (ontology_id, version),
    ).fetchone()
    return serialize_ontology_version(row)


@app.post("/api/v1/ontologies", status_code=201)
def create_ontology(input_data: OntologyInput, connection=Depends(get_connection)) -> dict:
    try:
        ontology_id = store.create_ontology(
            connection, input_data.tenantId, input_data.displayName, input_data.tier
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"code": str(error)})
    row = connection.execute("SELECT * FROM ontologies WHERE id = ?", (ontology_id,)).fetchone()
    return serialize_ontology(row)


@app.get("/api/v1/ontologies/{ontology_id}/prechecks")
def list_prechecks(
    ontology_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    offset = decode_cursor(cursor)
    rows = connection.execute(
        """SELECT * FROM prechecks WHERE ontology_id = ?
           ORDER BY created_at DESC, id LIMIT ? OFFSET ?""",
        (ontology_id, limit, offset),
    ).fetchall()
    total = connection.execute(
        "SELECT COUNT(*) AS n FROM prechecks WHERE ontology_id = ?", (ontology_id,)
    ).fetchone()["n"]
    return page([serialize_precheck(row) for row in rows], limit, offset, total)


@app.post("/api/v1/ontologies/{ontology_id}/prechecks", status_code=202)
def run_precheck(
    ontology_id: str,
    input_data: PrecheckInput,
    connection=Depends(get_connection),
) -> dict:
    row = connection.execute(
        """SELECT o.id AS ontology_id, t.* FROM ontologies o
           JOIN tenants t ON t.id = o.tenant_id WHERE o.id = ?""",
        (ontology_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "ontology_not_found"})
    try:
        precheck_id = store.create_precheck(connection, ontology_id, input_data.sampleSize)
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"code": str(error)})

    profile = resolve_profile_from_args()
    endpoints = load_endpoints()
    source = LangfuseTraceSource.from_config(
        profile,
        endpoints,
        {"publicKey": row["public_key"], "secretKey": row["secret_key"]},
        max_traces=input_data.sampleSize,
    )
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=7)
    try:
        traces = list(source.list_traces({"start": start, "end": end}, {}))
    except (LangfuseHttpError, ValueError, OSError) as error:
        report = {
            "error": {
                "type": type(error).__name__,
                "statusCode": getattr(error, "status_code", None),
                "message": str(error),
            },
            "checks": [],
        }
        store.finish_precheck(connection, precheck_id, "failed", report)
        raise HTTPException(status_code=502, detail={"code": "langfuse_precheck_failed"})

    report = build_precheck_report(
        traces,
        input_data.sampleSize,
        ontology_id=ontology_id,
        connection=connection,
        encoder_available=ENGINE.intent_encoder is not None,
    )
    report["sourceTraversal"] = source.traversal
    status = "failed" if any(item["status"] == "failed" for item in report["checks"]) else (
        "warning" if any(item["status"] == "warning" for item in report["checks"]) else "passed"
    )
    store.finish_precheck(connection, precheck_id, status, report)
    result = connection.execute("SELECT * FROM prechecks WHERE id = ?", (precheck_id,)).fetchone()
    return serialize_precheck(result)


@app.get("/api/v1/ontologies/{ontology_id}/lifecycle")
def get_lifecycle(ontology_id: str, connection=Depends(get_connection)) -> dict:
    row = get_lifecycle_schedule(connection, ontology_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "lifecycle_not_configured"})
    return serialize_schedule(row)


@app.put("/api/v1/ontologies/{ontology_id}/lifecycle")
def configure_lifecycle(
    ontology_id: str,
    input_data: LifecycleInput,
    connection=Depends(get_connection),
) -> dict:
    try:
        store.upsert_lifecycle_schedule(
            connection,
            ontology_id,
            input_data.enabled,
            input_data.source,
            input_data.sourceRef,
            input_data.intervalHours,
            input_data.windowHours,
            input_data.samplingRate,
            input_data.maxTraces,
            input_data.r2NoveltyThreshold,
            input_data.r2AlertRateThreshold,
            input_data.writebackToLangfuse,
            input_data.r2MinNoveltyTraces,
            input_data.r2TrainingLimit,
        )
    except ValueError as error:
        if str(error) == "ontology not found":
            raise HTTPException(status_code=404, detail={"code": "ontology_not_found"})
        raise HTTPException(status_code=400, detail={"code": "invalid_lifecycle_config"})
    row = get_lifecycle_schedule(connection, ontology_id)
    return serialize_schedule(row)


@app.post("/api/v1/ontologies/{ontology_id}/lifecycle/evaluate", status_code=201)
def evaluate_lifecycle(
    ontology_id: str,
    input_data: LifecycleEvaluateInput,
    connection=Depends(get_connection),
) -> dict:
    try:
        state = evaluate_lifecycle_state(connection, ontology_id, input_data.forceR2)
    except ValueError as error:
        if str(error) == "lifecycle schedule not found":
            raise HTTPException(status_code=404, detail={"code": "lifecycle_not_configured"})
        raise HTTPException(status_code=400, detail={"code": "lifecycle_evaluation_failed"})

    created_run = None
    if state["decision"] in {"created_r1", "created_r2"}:
        schedule = state["schedule"]
        ontology = connection.execute(
            "SELECT tenant_id FROM ontologies WHERE id = ?", (ontology_id,)
        ).fetchone()
        if ontology is None:
            raise HTTPException(status_code=404, detail={"code": "ontology_not_found"})
        run_type = "R2" if state["decision"] == "created_r2" else "R1"
        idempotency_key = (
            f"lifecycle:{ontology_id}:{state['evaluationBucket']}:{schedule['updated_at']}:{run_type}"
        )
        existing_run = connection.execute(
            """SELECT * FROM cohort_runs
               WHERE tenant_id = ? AND idempotency_key = ? AND run_type = ?""",
            (ontology["tenant_id"], idempotency_key, run_type),
        ).fetchone()
        if existing_run is not None:
            created_run = serialize_run(existing_run)
            existing_evaluation = connection.execute(
                """SELECT * FROM lifecycle_evaluations
                   WHERE ontology_id = ? AND created_run_id = ? AND decision = ?
                   ORDER BY created_at DESC, id LIMIT 1""",
                (ontology_id, existing_run["id"], state["decision"]),
            ).fetchone()
            if existing_evaluation is not None:
                result = serialize_evaluation(existing_evaluation)
                result["run"] = created_run
                result["windowStart"] = state["windowStart"]
                result["windowEnd"] = state["windowEnd"]
                return result
        else:
            run_input = RunInput(
                tenantId=ontology["tenant_id"],
                ontologyId=ontology_id,
                source=schedule["source"],
                sourceRef=schedule["source_ref"],
                runType=run_type,
                windowStart=state["windowStart"],
                windowEnd=state["windowEnd"],
                samplingRate=float(schedule["sampling_rate"]),
                limit=int(schedule["max_traces"]) if schedule["max_traces"] is not None else None,
                triggerReason=f"lifecycle:{state['reason']}",
                idempotencyKey=idempotency_key,
                writebackToLangfuse=bool(schedule["writeback_to_langfuse"]),
                writebackStrict=False,
            )
            created_run = create_run(run_input, connection)

    evaluation_id = store.record_lifecycle_evaluation(
        connection,
        ontology_id,
        state["decision"],
        state["reason"],
        state["metrics"],
        created_run["id"] if created_run is not None else None,
    )
    row = connection.execute(
        "SELECT * FROM lifecycle_evaluations WHERE id = ?", (evaluation_id,)
    ).fetchone()
    result = serialize_evaluation(row)
    result["run"] = created_run
    result["windowStart"] = state["windowStart"]
    result["windowEnd"] = state["windowEnd"]
    return result


@app.get("/api/v1/ontologies/{ontology_id}/lifecycle/evaluations")
def list_lifecycle_evaluations(
    ontology_id: str,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    offset = decode_cursor(cursor)
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    rows = connection.execute(
        """SELECT * FROM lifecycle_evaluations WHERE ontology_id = ?
           AND created_at >= ? ORDER BY created_at DESC, id""",
        (ontology_id, cutoff),
    ).fetchall()
    summarized = _summarize_lifecycle_evaluations(rows)
    run_ids = sorted(
        {item["createdRunId"] for item in summarized if item["createdRunId"] is not None}
    )
    runs = {}
    if run_ids:
        placeholders = ", ".join("?" for _ in run_ids)
        runs = {
            row["id"]: row
            for row in connection.execute(
                f"SELECT * FROM cohort_runs WHERE id IN ({placeholders})", tuple(run_ids)
            ).fetchall()
        }
    for item in summarized:
        run = runs.get(item["createdRunId"])
        item["run"] = serialize_run(run) if run is not None else None
    return page(summarized[offset : offset + limit], limit, offset, len(summarized))


def _summarize_lifecycle_evaluations(rows: list) -> list[dict]:
    summarized: list[dict] = []
    current_group: list = []

    def flush_group() -> None:
        if not current_group:
            return
        latest = current_group[0]
        item = serialize_evaluation(latest)
        item["repeatCount"] = len(current_group)
        item["firstSeenAt"] = current_group[-1]["created_at"]
        item["lastSeenAt"] = latest["created_at"]
        summarized.append(item)

    for row in rows:
        same_group = bool(
            current_group
            and current_group[0]["decision"] == row["decision"]
            and current_group[0]["reason"] == row["reason"]
            and current_group[0]["created_run_id"] == row["created_run_id"]
        )
        if same_group:
            current_group.append(row)
            continue
        flush_group()
        current_group = [row]
    flush_group()
    return summarized


@app.get("/api/v1/scheduler/status")
def get_scheduler_status() -> dict:
    return scheduler_status(scheduler=SCHEDULER)


@app.post("/api/v1/scheduler/evaluate-all", status_code=200)
def evaluate_all_lifecycles() -> dict:
    return SCHEDULER.execute_scan()


@app.post("/api/v1/runs", status_code=201)
def create_run(input_data: RunInput, connection=Depends(get_connection)) -> dict:
    if input_data.source == "jsonl" and input_data.sourceRef not in {f"R{i}" for i in range(1, 9)}:
        raise HTTPException(status_code=400, detail={"code": "invalid_source_ref"})
    langfuse_tenant = None
    if input_data.source == "langfuse":
        langfuse_tenant = connection.execute(
            """SELECT t.* FROM ontologies o
               JOIN tenants t ON t.id = o.tenant_id
               WHERE o.id = ? AND o.current_version > 0""",
            (input_data.ontologyId,),
        ).fetchone()
        if langfuse_tenant is None:
            raise HTTPException(status_code=400, detail={"code": "ontology_version_not_published"})
    if input_data.samplingRate <= 0:
        raise HTTPException(status_code=400, detail={"code": "sampling_rate_must_be_positive"})
    try:
        effective_limit = store.ensure_project_run_quota(
            connection, input_data.tenantId, input_data.limit
        )
    except store.ProjectQuotaExceeded as error:
        raise HTTPException(
            status_code=429,
            detail={"code": "project_quota_exceeded", "message": str(error)},
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"code": "invalid_run_request", "message": str(error)})
    if input_data.idempotencyKey:
        existing = connection.execute(
            "SELECT id FROM cohort_runs WHERE tenant_id = ? AND idempotency_key = ?",
            (input_data.tenantId, input_data.idempotencyKey),
        ).fetchone()
        if existing is not None:
            raise HTTPException(status_code=409, detail={"code": "idempotency_conflict"})
    try:
        run_id = store.create_run(
            connection, input_data.tenantId, input_data.ontologyId, input_data.source,
            input_data.sourceRef, input_data.runType, input_data.windowStart,
            input_data.windowEnd, input_data.samplingRate, input_data.triggerReason,
            input_data.idempotencyKey,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"code": "invalid_run_request", "message": str(error)})
    frozen_state = None
    if input_data.runType == "R1":
        active_structure = store.get_active_structure(connection, input_data.ontologyId)
        if active_structure is None:
            # R1 is detection-only (DESIGN.md 7.14): it must reuse the latest
            # completed structure instead of implicitly training one. Trigger an
            # R2 (training) run first.
            message = (
                "no active structure version; R1 detection requires a completed "
                "R2 training run first"
            )
            store.set_run_status(
                connection, run_id, "failed", error=message, ended=True
            )
            store.upsert_run_step(
                connection, run_id, "failure", "failed",
                {"error": "no_active_structure", "message": message}, ended=True,
            )
            raise HTTPException(
                status_code=409,
                detail={"code": "no_active_structure", "message": message},
            )
        if active_structure["state_json"]:
            try:
                frozen_state = load_frozen_state(active_structure["state_json"])
                frozen_state["structure_id"] = active_structure["id"]
            except ValueError as error:
                message = (
                    "active structure state cannot be parsed; R1 reuse is refused. "
                    "Trigger a new R2 run to rebuild the structure"
                )
                store.set_run_status(
                    connection, run_id, "failed", error=f"{message}: {error}", ended=True
                )
                store.upsert_run_step(
                    connection,
                    run_id,
                    "failure",
                    "failed",
                    {"error": "frozen_structure_unusable", "message": str(error)},
                    ended=True,
                )
                raise HTTPException(
                    status_code=409,
                    detail={"code": "frozen_structure_unusable", "message": message},
                )
    trace_source = None
    window = None
    score_writer = None
    writeback_strict = False
    if input_data.source == "langfuse":
        profile = resolve_profile_from_args()
        endpoints = load_endpoints()
        trace_source = LangfuseTraceSource.from_config(
            profile,
            endpoints,
            {
                "publicKey": langfuse_tenant["public_key"],
                "secretKey": langfuse_tenant["secret_key"],
            },
            max_traces=effective_limit,
            # Long windows pull hundreds of pages; the default retry budget
            # (3 x 0.1s exponential) cannot survive transient proxy outages.
            # The dev-LAN proxy flaps for minutes at a stretch (observed
            # 2-15min tunnel 504s), so allow ~20 minutes of retries per page.
            max_retries=15,
            retry_backoff_seconds=2.0,
        )
        window = {"start": input_data.windowStart, "end": input_data.windowEnd}
        # Writeback only makes sense for R1 detection runs; training-only R2 runs
        # produce no window scores (DESIGN.md 7.14).
        if input_data.writebackToLangfuse and input_data.runType == "R1":
            score_writer = LangfuseScoreWriter.from_config(
                profile,
                endpoints,
                {
                    "publicKey": langfuse_tenant["public_key"],
                    "secretKey": langfuse_tenant["secret_key"],
                },
            )
            writeback_strict = input_data.writebackStrict
    schedule_limit = None
    if input_data.source == "langfuse":
        schedule = get_lifecycle_schedule(connection, input_data.ontologyId)
        if schedule is not None:
            schedule_limit = int(schedule["r2_training_limit"])
    ENGINE.submit(
        run_id,
        input_data.sourceRef,
        input_data.samplingRate,
        effective_limit,
        trace_source=trace_source,
        window=window,
        ontology_id=input_data.ontologyId,
        frozen_state=frozen_state,
        r2_training_limit=schedule_limit,
        score_writer=score_writer,
        writeback_strict=writeback_strict,
    )
    row = connection.execute("SELECT * FROM cohort_runs WHERE id = ?", (run_id,)).fetchone()
    return serialize_run(row)


@app.get("/api/v1/runs")
def list_runs(
    tenantId: str | None = None,
    ontologyId: str | None = None,
    status: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    clauses, values = [], []
    if tenantId:
        clauses.append("tenant_id = ?")
        values.append(tenantId)
    if ontologyId:
        clauses.append("ontology_id = ?")
        values.append(ontologyId)
    if status:
        clauses.append("status = ?")
        values.append(status)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    offset = decode_cursor(cursor)
    rows = connection.execute(
        f"SELECT * FROM cohort_runs {where} ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
        values + [limit, offset],
    ).fetchall()
    total = connection.execute(
        f"SELECT COUNT(*) AS n FROM cohort_runs {where}", values
    ).fetchone()["n"]
    return page([serialize_run(row) for row in rows], limit, offset, total)


@app.get("/api/v1/runs/{run_id}")
def get_run(run_id: str, connection=Depends(get_connection)) -> dict:
    row = connection.execute("SELECT * FROM cohort_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "run_not_found"})
    result = serialize_run(row)
    coverage = connection.execute(
        """SELECT COUNT(*) AS trace_count,
                  MIN(trace_started_at) AS earliest_trace_at,
                  MAX(trace_ended_at) AS latest_trace_at
           FROM trace_scores WHERE run_id = ?""",
        (run_id,),
    ).fetchone()
    result["traceCount"] = int(coverage["trace_count"] or 0)
    result["earliestTraceAt"] = coverage["earliest_trace_at"]
    result["latestTraceAt"] = coverage["latest_trace_at"]
    return result


@app.post("/api/v1/runs/{run_id}/cancel")
def cancel_run(run_id: str, connection=Depends(get_connection)) -> dict:
    row = connection.execute("SELECT * FROM cohort_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "run_not_found"})
    if row["status"] not in {"queued", "running"}:
        raise HTTPException(status_code=409, detail={"code": "run_not_cancelable"})
    store.set_run_status(connection, run_id, "canceled", ended=True)
    ENGINE.cancel(run_id)
    row = connection.execute("SELECT * FROM cohort_runs WHERE id = ?", (run_id,)).fetchone()
    return serialize_run(row)


@app.get("/api/v1/runs/{run_id}/steps")
def list_run_steps(run_id: str, connection=Depends(get_connection)) -> list[dict]:
    ensure_run(connection, run_id)
    rows = connection.execute(
        "SELECT * FROM run_steps WHERE run_id = ? ORDER BY started_at, name", (run_id,)
    ).fetchall()
    return [serialize_step(row) for row in rows]


@app.get("/api/v1/runs/{run_id}/cells")
def list_cells(run_id: str, connection=Depends(get_connection)) -> list[dict]:
    ensure_run(connection, run_id)
    rows = connection.execute(
        "SELECT * FROM cells WHERE run_id = ? ORDER BY size DESC, cell_key", (run_id,)
    ).fetchall()
    return [serialize_cell(row) for row in rows]


@app.get("/api/v1/runs/{run_id}/traces")
def list_trace_scores(
    run_id: str,
    cellId: str | None = None,
    alertOnly: bool = False,
    abstainOnly: bool = False,
    minScore: float | None = None,
    maxScore: float | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    ensure_run(connection, run_id)
    clauses = ["s.run_id = ?"]
    values: list[Any] = [run_id]
    if cellId:
        clauses.append("s.cell_id = ?")
        values.append(cellId)
    if alertOnly:
        clauses.append("s.is_alert = 1")
    if abstainOnly:
        clauses.append("s.is_abstain = 1")
    if minScore is not None:
        clauses.append("s.total_score >= ?")
        values.append(minScore)
    if maxScore is not None:
        clauses.append("s.total_score <= ?")
        values.append(maxScore)
    where = "WHERE " + " AND ".join(clauses)
    offset = decode_cursor(cursor)
    rows = connection.execute(
        f"""SELECT s.*, d.status AS alert_status
            FROM trace_scores s
            LEFT JOIN alert_decisions d
              ON d.run_id = s.run_id AND d.trace_score_id = s.id
            {where} ORDER BY s.total_score ASC, s.trace_id LIMIT ? OFFSET ?""",
        values + [limit, offset],
    ).fetchall()
    total = connection.execute(
        f"""SELECT COUNT(*) AS n
            FROM trace_scores s {where}""",
        values,
    ).fetchone()["n"]
    return page([serialize_trace_score(row) for row in rows], limit, offset, total)


@app.get("/api/v1/runs/{run_id}/traces/{trace_id}")
def get_trace_score(run_id: str, trace_id: str, connection=Depends(get_connection)) -> dict:
    ensure_run(connection, run_id)
    row = connection.execute(
        "SELECT * FROM trace_scores WHERE run_id = ? AND trace_id = ?",
        (run_id, trace_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "trace_score_not_found"})
    evidence_rows = connection.execute(
        "SELECT * FROM score_evidence WHERE trace_score_id = ? ORDER BY dimension",
        (row["id"],),
    ).fetchall()
    result = serialize_trace_score(row)
    evidence_sum = float(row["evidence_sum"] or 0.0)
    base_score = float(row["total_score"]) - evidence_sum
    result.update({
        "baseScore": base_score,
        "gateMultiplier": base_score / 100.0,
        "gateDeduction": 100.0 - base_score,
        "gates": json.loads(row["gates_json"] or "{}"),
        "evidenceSum": evidence_sum,
        "attributionResidual": float(row["total_score"]) - base_score - evidence_sum,
        "evidence": [serialize_evidence(item) for item in evidence_rows],
    })
    return result


@app.get("/api/v1/runs/{run_id}/alerts")
def list_alerts(
    run_id: str,
    budget: int | None = Query(default=None, ge=0, le=100),
    limit: int = Query(default=50, ge=1, le=100),
    connection=Depends(get_connection),
) -> list[dict]:
    ensure_run(connection, run_id)
    decisions = _alert_decisions(connection, run_id, budget)
    decisions = [item for item in decisions if item["status"] == "alerted"][:limit]
    score_rows = _alert_score_rows(connection, run_id)
    return [_serialize_alert_score(score_rows[item["trace_score_id"]], item) for item in decisions]


@app.get("/api/v1/runs/{run_id}/alert-candidates")
def list_alert_candidates(
    run_id: str,
    budget: int | None = Query(default=None, ge=0, le=100),
    limit: int = Query(default=50, ge=1, le=100),
    connection=Depends(get_connection),
) -> list[dict]:
    ensure_run(connection, run_id)
    decisions = _alert_decisions(connection, run_id, budget)
    decisions = [
        item for item in decisions
        if item["status"] in {"candidate", "suppressed_duplicate"}
    ][:limit]
    score_rows = _alert_score_rows(connection, run_id)
    return [_serialize_alert_score(score_rows[item["trace_score_id"]], item) for item in decisions]


@app.get("/api/v1/runs/{run_id}/alerts/summary")
def get_alert_summary(
    run_id: str,
    budget: int | None = Query(default=None, ge=0, le=100),
    connection=Depends(get_connection),
) -> dict:
    ensure_run(connection, run_id)
    decisions = _alert_decisions(connection, run_id, budget)
    summary = summarize_decisions(decisions, _effective_budget(budget))
    trace_count = connection.execute(
        "SELECT COUNT(*) AS n FROM trace_scores WHERE run_id = ?", (run_id,)
    ).fetchone()["n"]
    summary["traceCount"] = int(trace_count or 0)
    summary["alertRate"] = (
        summary["totalAlerts"] / trace_count if int(trace_count) > 0 else None
    )
    top_groups: dict[str, dict] = {}
    for decision in decisions:
        group = top_groups.setdefault(decision["group_key"], {
            "groupKey": decision["group_key"],
            "cause": decision["cause"],
            "causeKind": decision["cause_kind"],
            "groupSize": decision["group_size"],
            "topPriority": decision["priority"],
            "status": decision["status"],
        })
        group["topPriority"] = max(group["topPriority"], decision["priority"])
    summary["topGroups"] = sorted(
        top_groups.values(), key=lambda item: (-item["topPriority"], item["groupKey"])
    )[:10]
    return summary


@app.get("/api/v1/config/alerts")
def get_alert_config() -> dict:
    return load_alert_config()


@app.get("/api/v1/runs/{run_id}/lineage")
def get_lineage(run_id: str, connection=Depends(get_connection)) -> list[dict]:
    ensure_run(connection, run_id)
    rows = connection.execute(
        """SELECT l.*,
                  old_cell.cell_key AS old_cell_key,
                  old_cell.size AS old_cell_size,
                  new_cell.cell_key AS new_cell_key,
                  new_cell.size AS new_cell_size
           FROM cell_lineage l
           LEFT JOIN cells old_cell ON old_cell.id = l.old_cell_id
           LEFT JOIN cells new_cell ON new_cell.id = l.new_cell_id
           WHERE l.run_id = ?
           ORDER BY l.relation, old_cell.cell_key, new_cell.cell_key""",
        (run_id,),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "runId": row["run_id"],
            "oldCellId": row["old_cell_id"],
            "newCellId": row["new_cell_id"],
            "relation": row["relation"],
            "overlap": row["overlap"],
            "oldCellKey": row["old_cell_key"],
            "newCellKey": row["new_cell_key"],
            "oldCellSize": row["old_cell_size"],
            "newCellSize": row["new_cell_size"],
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


@app.get("/api/v1/runs/{run_id}/calibration")
def get_calibration(run_id: str, connection=Depends(get_connection)) -> dict:
    ensure_run(connection, run_id)
    row = connection.execute(
        "SELECT * FROM calibration_runs WHERE run_id = ? ORDER BY created_at DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "calibration_not_found"})
    return serialize_calibration(row)


@app.get("/api/v1/runs/{run_id}/calibration/summary")
def get_calibration_summary(run_id: str, connection=Depends(get_connection)) -> dict:
    run = store.get_run(connection, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail={"code": "run_not_found"})
    run_calibration = connection.execute(
        """SELECT * FROM calibration_runs WHERE run_id = ?
           ORDER BY created_at DESC LIMIT 1""",
        (run_id,),
    ).fetchone()
    review_calibration = connection.execute(
        """SELECT * FROM review_calibrations WHERE source_run_id = ?
           ORDER BY created_at DESC, id LIMIT 1""",
        (run_id,),
    ).fetchone()
    review_rows = connection.execute(
        """SELECT r.*, s.trace_id, s.run_id FROM human_reviews r
           JOIN trace_scores s ON s.id = r.trace_score_id
           JOIN cohort_runs c ON c.id = s.run_id
           WHERE c.ontology_id = ?
           ORDER BY c.created_at DESC, r.created_at DESC, r.id""",
        (run["ontology_id"],),
    ).fetchall()
    reviewed_runs = {}
    for row in review_rows:
        reviewed_runs.setdefault(row["trace_id"], row["run_id"])
    preferred_runs = {
        row["trace_id"]: run_id
        for row in connection.execute(
            "SELECT trace_id FROM trace_scores WHERE run_id = ?", (run_id,)
        ).fetchall()
    }
    for trace_id, preferred_run_id in reviewed_runs.items():
        preferred_runs.setdefault(trace_id, preferred_run_id)
    normalized_reviews = [
        row for row in review_rows
        if row["run_id"] == preferred_runs.get(row["trace_id"])
    ]
    active = active_review_calibration(connection, run["tenant_id"])
    return {
        "runId": run_id,
        "calibration": serialize_calibration(run_calibration) if run_calibration is not None else None,
        "reviewCalibration": (
            serialize_review_calibration(review_calibration)
            if review_calibration is not None else None
        ),
        "activeCalibration": serialize_review_calibration(active) if active is not None else None,
        "ontologyLabelCount": len(normalized_reviews),
        "ontologyReviewedTraceCount": len({row["trace_id"] for row in normalized_reviews}),
    }


@app.post("/api/v1/runs/{run_id}/calibration/trigger", status_code=201)
def trigger_review_calibration(
    run_id: str,
    input_data: CalibrationTriggerInput,
    connection=Depends(get_connection),
) -> dict:
    try:
        row = create_review_calibration(
            connection, run_id, input_data.createdBy, load_calibration_config()
        )
    except ValueError as error:
        if str(error) == "run not found":
            raise HTTPException(status_code=404, detail={"code": "run_not_found"})
        counts = connection.execute(
            """SELECT COUNT(DISTINCT r.trace_score_id) AS traces,
                      COUNT(*) AS labels
               FROM human_reviews r
               JOIN trace_scores s ON s.id = r.trace_score_id
               WHERE s.run_id = ?""",
            (run_id,),
        ).fetchone()
        raise HTTPException(
            status_code=400,
            detail={
                "code": "calibration_insufficient_labels",
                "requiredLabels": load_calibration_config()["minimumLabels"],
                "requiredReviewedAlerts": load_calibration_config()["minimumReviewedAlerts"],
                "actualLabels": counts["labels"],
                "actualReviewedTraces": counts["traces"],
            },
        )
    return serialize_review_calibration(row)


@app.get("/api/v1/calibrations")
def list_review_calibrations(
    tenantId: str | None = None,
    runId: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    clauses, values = [], []
    if tenantId:
        clauses.append("tenant_id = ?")
        values.append(tenantId)
    if runId:
        clauses.append("source_run_id = ?")
        values.append(runId)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    offset = decode_cursor(cursor)
    rows = connection.execute(
        f"SELECT * FROM review_calibrations {where} ORDER BY created_at DESC, id LIMIT ? OFFSET ?",
        values + [limit, offset],
    ).fetchall()
    total = connection.execute(
        f"SELECT COUNT(*) AS n FROM review_calibrations {where}", values
    ).fetchone()["n"]
    return page([serialize_review_calibration(row) for row in rows], limit, offset, total)


@app.get("/api/v1/calibrations/{calibration_id}")
def get_review_calibration(calibration_id: str, connection=Depends(get_connection)) -> dict:
    row = connection.execute(
        "SELECT * FROM review_calibrations WHERE id = ?", (calibration_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "calibration_not_found"})
    return serialize_review_calibration(row)


@app.post("/api/v1/calibrations/{calibration_id}/activate")
def activate_calibration(calibration_id: str, connection=Depends(get_connection)) -> dict:
    try:
        row = activate_review_calibration(connection, calibration_id)
    except ValueError:
        raise HTTPException(status_code=404, detail={"code": "calibration_not_found"})
    return serialize_review_calibration(row)


@app.post("/api/v1/runs/{run_id}/reviews", status_code=201)
def submit_review(run_id: str, input_data: ReviewInput, connection=Depends(get_connection)) -> dict:
    ensure_run(connection, run_id)
    score = connection.execute(
        "SELECT id FROM trace_scores WHERE id = ? AND run_id = ?",
        (input_data.traceScoreId, run_id),
    ).fetchone()
    if score is None:
        raise HTTPException(status_code=404, detail={"code": "trace_score_not_found"})
    review_id = store.new_id("review")
    connection.execute(
        """INSERT INTO human_reviews
           (id, trace_score_id, reviewer, verdict, label, comment, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (review_id, input_data.traceScoreId, input_data.reviewer, input_data.verdict,
         input_data.label, input_data.comment, store.utcnow()),
    )
    connection.commit()
    row = connection.execute("SELECT * FROM human_reviews WHERE id = ?", (review_id,)).fetchone()
    return dict(row)


@app.post("/api/v1/runs/{run_id}/review-pack/import", status_code=201)
def import_review_pack_csv(
    run_id: str,
    input_data: ReviewPackImportInput,
) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        csv_path = Path(directory) / "review-pack.csv"
        csv_path.write_text(input_data.csv, encoding="utf-8-sig", newline="")
        try:
            result = import_review_pack(
                store.resolve_db_path(),
                run_id,
                csv_path,
                reviewer=input_data.reviewer,
                trigger_calibration=input_data.triggerCalibration,
                activate=input_data.activate,
            )
        except (ReviewPackError, ValueError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
    return result


@app.get("/api/v1/reviews")
def list_reviews(
    tenantId: str | None = None,
    runId: str | None = None,
    scope: str = Query(default="run", pattern="^(run|ontology)$"),
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str | None = None,
    connection=Depends(get_connection),
) -> dict:
    clauses, values = [], []
    if runId and scope == "ontology":
        run = connection.execute(
            "SELECT ontology_id FROM cohort_runs WHERE id = ?", (runId,)
        ).fetchone()
        if run is None:
            raise HTTPException(status_code=404, detail={"code": "run_not_found"})
        offset = decode_cursor(cursor)
        rows = connection.execute(
            """SELECT r.*, s.trace_id, s.run_id FROM human_reviews r
               JOIN trace_scores s ON s.id = r.trace_score_id
               JOIN cohort_runs c ON c.id = s.run_id
               WHERE c.ontology_id = ?
               ORDER BY c.created_at DESC, r.created_at DESC, r.id""",
            (run["ontology_id"],),
        ).fetchall()
        reviewed_runs = {}
        for row in rows:
            reviewed_runs.setdefault(row["trace_id"], row["run_id"])
        preferred_runs = {
            row["trace_id"]: runId
            for row in connection.execute(
                "SELECT trace_id FROM trace_scores WHERE run_id = ?", (runId,)
            ).fetchall()
        }
        for trace_id, run_id in reviewed_runs.items():
            preferred_runs.setdefault(trace_id, run_id)
        rows = [
            row for row in rows
            if row["run_id"] == preferred_runs.get(row["trace_id"])
        ]
        return page(
            [_serialize_review(row) for row in rows[offset : offset + limit]],
            limit,
            offset,
            len(rows),
        )
    if tenantId:
        clauses.append("s.tenant_id = ?")
        values.append(tenantId)
    if runId:
        clauses.append("s.run_id = ?")
        values.append(runId)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    offset = decode_cursor(cursor)
    rows = connection.execute(
        f"""SELECT r.* FROM human_reviews r
            JOIN trace_scores s ON s.id = r.trace_score_id
            JOIN cohort_runs c ON c.id = s.run_id
            {where} ORDER BY r.created_at DESC, r.id LIMIT ? OFFSET ?""",
        values + [limit, offset],
    ).fetchall()
    total = connection.execute(
        f"""SELECT COUNT(*) AS n FROM human_reviews r
            JOIN trace_scores s ON s.id = r.trace_score_id
            JOIN cohort_runs c ON c.id = s.run_id {where}""",
        values,
    ).fetchone()["n"]
    return page([_serialize_review(row) for row in rows], limit, offset, total)


def _serialize_review(row: dict) -> dict:
    return {
        "id": row["id"],
        "traceScoreId": row["trace_score_id"],
        "reviewer": row["reviewer"],
        "verdict": row["verdict"],
        "label": row["label"],
        "comment": row["comment"],
        "createdAt": row["created_at"],
    }


@app.post("/api/v1/runs/{run_id}/review-queue", status_code=201)
def create_review_queue(run_id: str, input_data: ReviewQueueInput, connection=Depends(get_connection)) -> dict:
    ensure_run(connection, run_id)
    tenant = _tenant_for_run(connection, run_id)
    client = _annotation_client(tenant)
    assets = client.ensure_review_assets(input_data.queueName)
    queue = assets["queue"]
    connection.execute(
        "UPDATE tenants SET queue_id = ?, updated_at = ? WHERE id = ?",
        (queue["id"], store.utcnow(), tenant["id"]),
    )
    conditions = {
        "alerts": "s.is_alert = 1",
        "abstains": "s.is_abstain = 1",
        "all": "(s.is_alert = 1 OR s.is_abstain = 1)",
    }
    rows = connection.execute(
        f"""SELECT s.id, s.trace_id FROM trace_scores s
            LEFT JOIN review_queue_items rqi ON rqi.trace_score_id = s.id
            WHERE s.run_id = ? AND rqi.id IS NULL AND {conditions[input_data.scope]}
            ORDER BY s.total_score ASC, s.trace_id LIMIT ?""",
        (run_id, input_data.limit),
    ).fetchall()
    items = client.push_items(queue["id"], [row["trace_id"] for row in rows])
    inserted = []
    for score_row, item in zip(rows, items):
        queue_item_id = store.new_id("review-item")
        connection.execute(
            """INSERT INTO review_queue_items
               (id, run_id, trace_score_id, trace_id, queue_id, item_id,
                status, pushed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (queue_item_id, run_id, score_row["id"], score_row["trace_id"],
             queue["id"], item["id"], item.get("status") or "PENDING", store.utcnow()),
        )
        inserted.append({
            "id": queue_item_id,
            "traceScoreId": score_row["id"],
            "traceId": score_row["trace_id"],
            "itemId": item["id"],
            "status": item.get("status") or "PENDING",
        })
    connection.commit()
    store.upsert_run_step(
        connection, run_id, "review_queue", "succeeded",
        {"queueId": queue["id"], "scope": input_data.scope, "pushed": len(inserted)},
        ended=True,
    )
    return {
        "runId": run_id,
        "queueId": queue["id"],
        "scope": input_data.scope,
        "selected": len(rows),
        "pushed": len(inserted),
        "items": inserted,
    }


@app.post("/api/v1/runs/{run_id}/review-queue/sync")
def sync_review_queue(run_id: str, connection=Depends(get_connection)) -> dict:
    ensure_run(connection, run_id)
    tenant = _tenant_for_run(connection, run_id)
    if not tenant["queue_id"]:
        raise HTTPException(status_code=400, detail={"code": "review_queue_not_created"})
    client = _annotation_client(tenant)
    remote_items = {item["id"]: item for item in client.list_items(tenant["queue_id"])}
    local_items = connection.execute(
        "SELECT * FROM review_queue_items WHERE queue_id = ?",
        (tenant["queue_id"],),
    ).fetchall()
    completed = 0
    for item in local_items:
        remote = remote_items.get(item["item_id"])
        if remote is None:
            continue
        if remote.get("status") != item["status"]:
            connection.execute(
                "UPDATE review_queue_items SET status = ?, completed_at = ? WHERE id = ?",
                (remote["status"], remote.get("completedAt"), item["id"]),
            )
            if remote["status"] == "COMPLETED":
                completed += 1

    pending_sync = connection.execute(
        """SELECT * FROM review_queue_items
           WHERE queue_id = ? AND status = 'COMPLETED'
             AND human_review_id IS NULL""",
        (tenant["queue_id"],),
    ).fetchall()
    trace_ids = list(dict.fromkeys(
        row["trace_id"]
        for row in connection.execute(
            """SELECT trace_id FROM review_queue_items
               WHERE queue_id = ? AND status = 'COMPLETED'""",
            (tenant["queue_id"],),
        ).fetchall()
    ))
    scores = client.list_annotation_scores(trace_ids, tenant["queue_id"]) if trace_ids else []
    scores_by_trace: dict[str, dict] = {}
    for score in scores:
        trace_id = score.get("traceId")
        if not trace_id or score.get("name") not in {VERDICT_SCORE_NAME, LABEL_SCORE_NAME, COMMENT_SCORE_NAME}:
            continue
        current = scores_by_trace.setdefault(trace_id, {})
        previous = current.get(score["name"])
        if previous is None or (score.get("updatedAt") or "") >= (previous.get("updatedAt") or ""):
            current[score["name"]] = score

    imported = 0
    for item in pending_sync:
        if item["run_id"] != run_id:
            continue
        annotations = scores_by_trace.get(item["trace_id"], {})
        verdict_score = annotations.get(VERDICT_SCORE_NAME)
        if not verdict_score:
            continue
        verdict_value = verdict_score.get("value")
        numeric_verdicts = {1: "agree", 2: "disagree", 3: "uncertain"}
        if isinstance(verdict_value, (int, float)):
            verdict = numeric_verdicts.get(int(verdict_value), "")
        else:
            verdict = str(verdict_value or "").lower()
        if verdict not in {"agree", "disagree", "uncertain"}:
            continue
        reviewer = verdict_score.get("authorUserId") or "langfuse-annotation"
        review_id = store.new_id("review")
        connection.execute(
            """INSERT INTO human_reviews
               (id, trace_score_id, reviewer, verdict, label, comment, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (review_id, item["trace_score_id"], reviewer, verdict,
             annotations.get(LABEL_SCORE_NAME, {}).get("value"),
             annotations.get(COMMENT_SCORE_NAME, {}).get("value"),
             store.utcnow()),
        )
        connection.execute(
            "UPDATE review_queue_items SET human_review_id = ?, synced_at = ? WHERE id = ?",
            (review_id, store.utcnow(), item["id"]),
        )
        imported += 1

    cross_run_imported = 0
    target_scores = connection.execute(
        "SELECT id, trace_id FROM trace_scores WHERE run_id = ?",
        (run_id,),
    ).fetchall()
    reviewed_pairs = {
        (row["trace_id"], row["reviewer"])
        for row in connection.execute(
            """SELECT s.trace_id, h.reviewer
               FROM human_reviews h
               JOIN trace_scores s ON s.id = h.trace_score_id
               WHERE s.run_id = ?""",
            (run_id,),
        ).fetchall()
    }
    score_ids_by_trace = {row["trace_id"]: row["id"] for row in target_scores}
    for trace_id, annotations in scores_by_trace.items():
        verdict_score = annotations.get(VERDICT_SCORE_NAME)
        verdict_value = verdict_score.get("value") if verdict_score else None
        numeric_verdicts = {1: "agree", 2: "disagree", 3: "uncertain"}
        if isinstance(verdict_value, (int, float)):
            verdict = numeric_verdicts.get(int(verdict_value), "")
        else:
            verdict = str(verdict_value or "").lower()
        reviewer = (verdict_score or {}).get("authorUserId") or "langfuse-annotation"
        trace_score_id = score_ids_by_trace.get(trace_id)
        if not verdict_score or verdict not in {"agree", "disagree", "uncertain"}:
            continue
        if trace_score_id is None or (trace_id, reviewer) in reviewed_pairs:
            continue
        review_id = store.new_id("review")
        connection.execute(
            """INSERT INTO human_reviews
               (id, trace_score_id, reviewer, verdict, label, comment, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (review_id, trace_score_id, reviewer, verdict,
             annotations.get(LABEL_SCORE_NAME, {}).get("value"),
             annotations.get(COMMENT_SCORE_NAME, {}).get("value"),
             store.utcnow()),
        )
        reviewed_pairs.add((trace_id, reviewer))
        cross_run_imported += 1
        imported += 1
    connection.commit()
    store.upsert_run_step(
        connection, run_id, "review_sync", "succeeded",
        {"queueId": tenant["queue_id"], "statusUpdates": completed, "imported": imported},
        ended=True,
    )
    return {
        "runId": run_id,
        "queueId": tenant["queue_id"],
        "statusUpdates": completed,
        "awaitingReview": len([item for item in pending_sync if item["run_id"] == run_id]),
        "imported": imported,
        "crossRunImported": cross_run_imported,
    }


@app.get("/api/v1/trace-scores/{trace_score_id}/evidence")
def list_evidence(trace_score_id: str, connection=Depends(get_connection)) -> list[dict]:
    rows = connection.execute(
        "SELECT * FROM score_evidence WHERE trace_score_id = ? ORDER BY dimension",
        (trace_score_id,),
    ).fetchall()
    if not rows:
        raise HTTPException(status_code=404, detail={"code": "evidence_not_found"})
    return [serialize_evidence(row) for row in rows]


def ensure_run(connection, run_id: str) -> None:
    row = connection.execute("SELECT id FROM cohort_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "run_not_found"})


def _effective_budget(budget: int | None) -> int:
    if budget is not None:
        return budget
    config = load_alert_config()
    return int(config.get("budgetPerRun", DEFAULT_ALERT_BUDGET))


def _alert_score_rows(connection, run_id: str) -> dict[str, dict]:
    return {
        row["id"]: dict(row)
        for row in connection.execute(
            "SELECT * FROM trace_scores WHERE run_id = ? AND is_alert = 1", (run_id,)
        ).fetchall()
    }


def _alert_decisions(connection, run_id: str, budget: int | None) -> list[dict]:
    effective_budget = _effective_budget(budget)
    persisted = [
        dict(row) for row in connection.execute(
            "SELECT * FROM alert_decisions WHERE run_id = ? ORDER BY priority_rank", (run_id,)
        ).fetchall()
    ]
    tenant = _tenant_for_run(connection, run_id)
    active = active_review_calibration(connection, tenant["id"])
    if persisted and effective_budget == _effective_budget(None) and active is None:
        return _decode_persisted_decisions(persisted)

    score_rows = list(_alert_score_rows(connection, run_id).values())
    evidence_rows = [
        dict(item) for item in connection.execute(
            """SELECT e.* FROM score_evidence e
               JOIN trace_scores t ON t.id = e.trace_score_id
               WHERE t.run_id = ? AND t.is_alert = 1
               ORDER BY e.trace_score_id, e.dimension""",
            (run_id,),
        ).fetchall()
    ]
    cell_sizes = {
        row["id"]: int(row["size"])
        for row in connection.execute("SELECT id, size FROM cells WHERE run_id = ?", (run_id,)).fetchall()
    }
    cause_adjustments = None
    if active is not None:
        parameters = json.loads(active["parameters_json"] or "{}")
        cause_adjustments = parameters.get("causeSeverityAdjustments")
    return compute_alert_decisions(
        score_rows, evidence_rows, cell_sizes, effective_budget, cause_adjustments
    )


def _decode_persisted_decisions(rows: list[dict]) -> list[dict]:
    decisions = []
    for row in rows:
        decisions.append({
            "trace_score_id": row["trace_score_id"],
            "group_key": row["group_key"],
            "cause": row["cause"],
            "cause_kind": row["cause_kind"],
            "priority": row["priority"],
            "group_rank": row["group_rank"],
            "group_size": row["group_size"],
            "status": row["status"],
            "rank": row["priority_rank"],
            "reasons": json.loads(row["reasons_json"] or "[]"),
        })
    return decisions


def _tenant_for_run(connection, run_id: str):
    tenant = connection.execute(
        """SELECT t.* FROM cohort_runs r
           JOIN ontologies o ON o.id = r.ontology_id
           JOIN tenants t ON t.id = o.tenant_id
           WHERE r.id = ?""",
        (run_id,),
    ).fetchone()
    if tenant is None:
        raise HTTPException(status_code=404, detail={"code": "tenant_not_found"})
    return tenant


def _annotation_client(tenant) -> LangfuseAnnotationQueueClient:
    return LangfuseAnnotationQueueClient.from_config(
        resolve_profile_from_args(),
        load_endpoints(),
        {"publicKey": tenant["public_key"], "secretKey": tenant["secret_key"]},
    )


def decode_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        return max(0, int(base64.urlsafe_b64decode(cursor.encode("ascii")).decode("ascii")))
    except Exception as error:
        raise HTTPException(status_code=400, detail={"code": "invalid_cursor"}) from error


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(str(offset).encode("ascii")).decode("ascii")


def page(data: list[dict], limit: int, offset: int, total: int) -> dict:
    next_offset = offset + limit
    return {
        "data": data,
        "page": {
            "nextCursor": encode_cursor(next_offset) if next_offset < total else None,
            "limit": limit,
            "total": total,
        },
    }


def build_precheck_report(
    traces: list[dict],
    requested_sample_size: int,
    ontology_id: str | None = None,
    connection=None,
    encoder_available: bool = False,
) -> dict:
    spans = [span for trace in traces for span in trace["spans"]]
    trace_ids = [trace["trace_id"] for trace in traces]
    duplicate_trace_ids = len(trace_ids) - len(set(trace_ids))
    root_errors = sum(1 for trace in traces if sum(span["kind"] == "agent" for span in trace["spans"]) != 1)
    parent_errors = sum(
        1
        for trace in traces
        for span in trace["spans"]
        if span["parent_id"] is not None
        and span["parent_id"] not in {item["span_id"] for item in trace["spans"]}
    )
    timestamp_missing = sum(
        1 for span in spans if span["ts_start"] is None or span["ts_end"] is None
    )
    timestamp_disordered = sum(
        1
        for span in spans
        if span["ts_start"] is not None
        and span["ts_end"] is not None
        and span["ts_end"] < span["ts_start"]
    )
    usage_present = sum(
        1
        for span in spans
        if any(span[key] is not None for key in (
            "tokens_prompt", "tokens_completion", "tokens_cache_read", "tokens_cache_write"
        ))
    )
    cost_present = sum(1 for span in spans if span.get("cost") is not None)
    ontology_present = sum(1 for trace in traces if trace["ontology_id"] is not None)
    action_present = sum(1 for span in spans if span["action"] is not None)
    intent_present = sum(
        1 for trace in traces if str(trace.get("intent_text") or "").strip()
    )
    with_embedding = sum(1 for trace in traces if trace.get("embedding"))
    embedding_dims = sorted(
        {len(trace["embedding"]) for trace in traces if trace.get("embedding")}
    )
    rich_identity = sum(
        1 for span in spans if span.get("agent") and span.get("operation")
    )
    named_actions = [span["action"] for span in spans if span["action"] is not None]
    distinct_actions = len(set(named_actions))
    action_uniqueness = distinct_actions / len(named_actions) if named_actions else 0.0

    checks = [
        _check("sample_available", "failed" if not traces else ("warning" if len(traces) < requested_sample_size else "passed"),
               {"requested": requested_sample_size, "actual": len(traces)}),
        _check("trace_id_unique", "failed" if duplicate_trace_ids else "passed", {"duplicates": duplicate_trace_ids}),
        _check("single_root", "failed" if root_errors else "passed", {"invalidTraces": root_errors}),
        _check("parent_closure", "failed" if parent_errors else "passed", {"orphanSpans": parent_errors}),
        _check("timestamps_ordered", "failed" if timestamp_disordered else ("warning" if timestamp_missing else "passed"),
               {"disordered": timestamp_disordered, "missing": timestamp_missing}),
        _check("usage_coverage", "warning" if spans and usage_present == 0 else "passed",
               {"present": usage_present, "total": len(spans)}),
        _check("cost_coverage", "warning" if spans and cost_present == 0 else "passed",
               {"present": cost_present, "total": len(spans)}),
        _check("ontology_metadata_coverage", "warning" if traces and ontology_present == 0 else "passed",
               {"present": ontology_present, "total": len(traces)}),
        _check("action_name_coverage", "failed" if spans and action_present == 0 else "passed",
               {"present": action_present, "total": len(spans)}),
        _check(
            "action_naming_stability",
            "failed" if len(named_actions) > 20 and distinct_actions == len(named_actions)
            else (
                "warning"
                if len(named_actions) >= 10 and action_uniqueness > 0.5
                else "passed"
            ),
            {"distinct": distinct_actions, "total": len(named_actions),
             "uniquenessRatio": round(action_uniqueness, 6)},
        ),
        _check(
            "intent_text_coverage",
            "failed" if traces and intent_present == 0
            else ("warning" if intent_present < len(traces) else "passed"),
            {"present": intent_present, "total": len(traces)},
        ),
        _check(
            "embedding_model_availability",
            "passed" if (encoder_available or (traces and with_embedding == len(traces)))
            else "failed",
            {"encoderConfigured": encoder_available,
             "tracesWithEmbedding": with_embedding, "total": len(traces)},
        ),
        _check(
            "embedding_dimension_consistency",
            "failed" if len(embedding_dims) > 1
            else ("warning" if not embedding_dims else "passed"),
            {"dimensions": embedding_dims, "tracesWithEmbedding": with_embedding},
        ),
        _check(
            "span_key_quality",
            "warning" if spans and rich_identity < len(spans) else "passed",
            {"richIdentity": rich_identity, "total": len(spans)},
        ),
        _ontology_price_check(ontology_id, connection),
    ]
    return {
        "requestedSampleSize": requested_sample_size,
        "actualTraces": len(traces),
        "actualSpans": len(spans),
        "checks": checks,
    }


def _ontology_price_check(ontology_id: str | None, connection) -> dict:
    if connection is None or ontology_id is None:
        return _check("ontology_price_validity", "warning", {"reason": "not_evaluated"})
    yaml_text = store.get_active_ontology_yaml(connection, ontology_id)
    if yaml_text is None:
        return _check(
            "ontology_price_validity", "warning",
            {"hasActiveVersion": False, "reason": "no_active_ontology_version"},
        )
    try:
        parsed = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return _check(
            "ontology_price_validity", "failed",
            {"hasActiveVersion": True, "reason": "active_yaml_not_parseable"},
        )
    unit_price = (parsed or {}).get("unit_price") or {}
    prompt = unit_price.get("prompt")
    completion = unit_price.get("completion")
    priced = all(
        isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        for value in (prompt, completion)
    )
    return _check(
        "ontology_price_validity",
        "passed" if priced else "warning",
        {"hasActiveVersion": True, "prompt": prompt, "completion": completion},
    )


def _check(name: str, status: str, metrics: dict) -> dict:
    return {"name": name, "status": status, "metrics": metrics}


def _validate_ontology_yaml(
    yaml_text: str,
    ontology_id: str,
    tier: str,
    connection,
) -> None:
    try:
        parsed = yaml.safe_load(yaml_text)
    except yaml.YAMLError as error:
        raise ValueError("ontology yaml is not valid YAML") from error
    if not isinstance(parsed, dict):
        raise ValueError("ontology yaml must be a mapping")
    if parsed.get("id") != ontology_id:
        raise ValueError("ontology yaml id must match the ontology")
    next_version = 1 + int(
        connection.execute(
            "SELECT COALESCE(MAX(version), 0) AS max_version FROM ontology_versions WHERE ontology_id = ?",
            (ontology_id,),
        ).fetchone()["max_version"]
    )
    declared_version = parsed.get("version")
    if declared_version is not None and int(declared_version) != next_version:
        raise ValueError(
            f"ontology yaml version must be {next_version} or omitted"
        )
    unit_price = parsed.get("unit_price")
    if not isinstance(unit_price, dict):
        raise ValueError("ontology yaml unit_price must be a mapping")
    for key in ("prompt", "completion"):
        value = unit_price.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
            raise ValueError(f"ontology yaml unit_price.{key} must be a non-negative number")
    forbidden_actions = parsed.get("forbidden_actions")
    if forbidden_actions is not None:
        if not isinstance(forbidden_actions, list) or not all(isinstance(item, str) and item for item in forbidden_actions):
            raise ValueError("ontology yaml forbidden_actions must be a list of non-empty strings")
    _validate_weighted_lists(parsed)
    if tier == "tier1" and "forbidden_actions" not in parsed:
        raise ValueError("tier1 ontology yaml requires forbidden_actions")


# Weighted-list governance keys and their required entry arity. The kernel
# consumes entries positionally (models carry a cost multiplier at index 2),
# so a short entry must fail at upload with an actionable message instead of
# surfacing as an IndexError deep inside a run.
_WEIGHTED_LIST_ARITY = {"models": 3, "query_langs": 2, "prompt_versions": 2}


def _validate_weighted_lists(parsed: dict) -> None:
    for key, arity in _WEIGHTED_LIST_ARITY.items():
        value = parsed.get(key)
        if value is None:
            continue
        if not isinstance(value, list):
            raise ValueError(f"ontology yaml {key} must be a list of lists")
        for entry in value:
            if not isinstance(entry, (list, tuple)) or len(entry) != arity:
                raise ValueError(
                    f"ontology yaml {key} entries must be lists of {arity} elements "
                    f"(name, weight{', multiplier' if arity == 3 else ''}); got {entry!r}"
                )
            if not isinstance(entry[0], str) or not entry[0]:
                raise ValueError(f"ontology yaml {key} entry name must be a non-empty string")
            for component in entry[1:]:
                if not isinstance(component, (int, float)) or isinstance(component, bool) or component < 0:
                    raise ValueError(
                        f"ontology yaml {key} entry weights must be non-negative numbers; got {entry!r}"
                    )


def serialize_startup(row) -> dict:
    return {
        "id": row["id"], "profile": row["profile_name"], "profileHash": row["profile_hash"],
        "langfuseVersion": row["langfuse_version"], "checkedAt": row["checked_at"],
        "skipped": bool(row["skipped"]), "note": row["note"],
    }


def serialize_tenant(row) -> dict:
    return {
        "id": row["id"], "orgId": row["org_id"], "projectId": row["project_id"],
        "queueId": row["queue_id"], "displayName": row["display_name"],
        "maxTracesPerRun": row["max_traces_per_run"],
        "createdAt": row["created_at"],
    }


def serialize_ontology(row) -> dict:
    return {
        "id": row["id"], "tenantId": row["tenant_id"], "currentVersion": row["current_version"],
        "tier": row["tier"], "createdAt": row["created_at"],
    }


def serialize_ontology_version(row) -> dict:
    return {
        "ontologyId": row["ontology_id"],
        "version": row["version"],
        "yaml": row["yaml"],
        "codeHash": row["code_hash"],
        "createdAt": row["created_at"],
    }


def serialize_precheck(row) -> dict:
    return {
        "id": row["id"], "ontologyId": row["ontology_id"], "status": row["status"],
        "report": json.loads(row["report_json"] or "{}"), "sampleSize": row["sample_size"],
        "createdAt": row["created_at"], "finishedAt": row["finished_at"],
    }


def serialize_run(row) -> dict:
    return {
        "id": row["id"], "tenantId": row["tenant_id"], "ontologyId": row["ontology_id"],
        "ontologyVersion": 1, "parentRunId": row["parent_run_id"],
        "runType": row["run_type"], "source": row["source"], "sourceRef": row["source_ref"],
        "windowStart": row["window_start"], "windowEnd": row["window_end"],
        "samplingRate": row["sampling_rate"], "status": row["status"],
        "structureVersion": row["structure_version_id"], "anchorVersion": None,
        "codeHash": row["code_hash"], "error": row["error"], "createdAt": row["created_at"],
        "startedAt": row["started_at"], "endedAt": row["ended_at"],
        "degraded": json.loads(row["degraded_json"]) if row["degraded_json"] else None,
    }


def serialize_step(row) -> dict:
    return {
        "id": row["id"], "runId": row["run_id"], "name": row["name"], "status": row["status"],
        "startedAt": row["started_at"], "endedAt": row["ended_at"],
        "payload": json.loads(row["payload_json"] or "null"),
    }


def serialize_cell(row) -> dict:
    return {
        "id": row["id"], "runId": row["run_id"], "structureVersion": row["structure_version_id"],
        "cellKey": row["cell_key"], "label": row["label"], "parentId": row["parent_id"],
        "dominantAction": row["dominant_action"], "size": row["size"],
        "metrics": json.loads(row["metrics_json"] or "{}"),
    }


def serialize_trace_score(row) -> dict:
    alert_status = row["alert_status"] if "alert_status" in row.keys() else None
    return {
        "id": row["id"], "runId": row["run_id"], "traceId": row["trace_id"],
        "cellId": row["cell_id"], "totalScore": row["total_score"],
        "resultScore": row["result_score"], "processScore": row["process_score"],
        "latencyScore": row["latency_score"], "costScore": row["cost_score"],
        "robustnessScore": row["robustness_score"], "isAlert": bool(row["is_alert"]),
        "isAbstain": bool(row["is_abstain"]), "alertStatus": alert_status,
        "structureVersion": row["structure_version_id"],
        "ontologyVersion": 1, "codeHash": row["code_hash"],
    }


def _serialize_alert_score(row: dict, decision: dict) -> dict:
    result = serialize_trace_score(row)
    result.update({
        "alertStatus": decision["status"],
        "priority": decision["priority"],
        "priorityRank": decision["rank"],
        "groupKey": decision["group_key"],
        "groupRank": decision["group_rank"],
        "groupSize": decision["group_size"],
        "cause": decision["cause"],
        "causeKind": decision["cause_kind"],
        "reasons": decision["reasons"],
    })
    return result


def serialize_evidence(row) -> dict:
    return {
        "id": row["id"], "traceScoreId": row["trace_score_id"], "dimension": row["dimension"],
        "spanId": row["span_id"], "contribution": row["contribution"],
        "explanation": row["explanation"], "payload": json.loads(row["payload_json"] or "null"),
    }


def serialize_calibration(row) -> dict:
    return {
        "runId": row["run_id"], "kind": row["kind"], "labelCount": row["label_count"],
        "ece": row["ece"], "metrics": json.loads(row["metrics_json"] or "{}"),
    }


app.include_router(frontend_router)
