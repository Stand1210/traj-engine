import os
from pathlib import Path

import yaml

from kernel import cluster as _cluster


ROOT = Path(__file__).resolve().parents[2]
CONFIG_ROOT = ROOT / "platform" / "config"
VAR_ROOT = ROOT / "platform" / "var"


def load_env_file(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_profile(profile_name: str, base_url_override: str | None = None) -> dict:
    load_env_file()
    path = CONFIG_ROOT / "profiles" / f"{profile_name}.yaml"
    if not path.exists():
        raise ValueError(f"unknown profile: {profile_name}")
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["baseUrl"] = base_url_override or os.environ.get("LANGFUSE_BASE_URL", profile["baseUrl"])
    return profile


def load_endpoints() -> dict:
    path = CONFIG_ROOT / "endpoints.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_alert_config() -> dict:
    path = CONFIG_ROOT / "alerts.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_calibration_config() -> dict:
    path = CONFIG_ROOT / "calibration.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_scheduler_config(path: Path = CONFIG_ROOT / "scheduler.yaml") -> dict:
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    interval = int(config.get("intervalSeconds", 60))
    lease = int(config.get("leaseSeconds", 120))
    watchdog = config.get("watchdog", {})
    queued_timeout = int(watchdog.get("queuedTimeoutSeconds", 900))
    running_timeout = int(watchdog.get("runningTimeoutSeconds", 86400))
    if interval <= 0 or lease <= 0 or queued_timeout <= 0 or running_timeout <= 0:
        raise ValueError("scheduler interval, lease, and watchdog timeouts must be positive")
    return {
        "intervalSeconds": interval,
        "leaseSeconds": lease,
        "watchdog": {
            "queuedTimeoutSeconds": queued_timeout,
            "runningTimeoutSeconds": running_timeout,
        },
    }


def load_performance_config(path: Path = CONFIG_ROOT / "performance.yaml") -> dict:
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    limit = int(config.get("r2TrainingLimit", 0))
    auto_budget = float(config.get("r2AutoBudgetSeconds", 7200))
    full_cost = float(config.get("r2FullCostPerTraceSeconds", 0.18))
    training_cost = float(config.get("r2TrainingQuadraticCostSeconds", 0.00001))
    training_fixed = float(config.get("r2TrainingFixedSeconds", 500.0))
    batch_size = int(config.get("persistBatchSize", 500))
    score_batch_size = int(config.get("scoreBatchSize", 1000))
    max_traces = int(config.get("projectDefaultMaxTracesPerRun", 2000000))
    intent_k_mode = str(config.get("intentKMode", _cluster.INTENT_K_MODE))
    if limit < 0 or limit == 1:
        raise ValueError("R2 training limit must be 0 for auto mode or at least 2 for manual mode")
    if auto_budget <= 0 or full_cost < 0 or training_cost <= 0:
        raise ValueError("R2 auto budget and cost model must be positive")
    if training_fixed < 0:
        raise ValueError("R2 training fixed overhead must be non-negative")
    if batch_size < 1:
        raise ValueError("persist batch size must be positive")
    if score_batch_size < 1:
        raise ValueError("score batch size must be positive")
    if max_traces < 1:
        raise ValueError("project quota default must be positive")
    if intent_k_mode not in _cluster.INTENT_K_MODES:
        raise ValueError(
            "intentKMode must be one of: " + ", ".join(_cluster.INTENT_K_MODES)
        )
    return {
        "r2TrainingLimit": limit,
        "r2AutoBudgetSeconds": auto_budget,
        "r2FullCostPerTraceSeconds": full_cost,
        "r2TrainingQuadraticCostSeconds": training_cost,
        "r2TrainingFixedSeconds": training_fixed,
        "persistBatchSize": batch_size,
        "scoreBatchSize": score_batch_size,
        "projectDefaultMaxTracesPerRun": max_traces,
        "intentKMode": intent_k_mode,
    }


def resolve_profile_from_args(profile_name: str | None = None) -> dict:
    profile_name = profile_name or os.environ.get("TRAJ_PROFILE", "cloud-v4")
    if profile_name not in {"cloud-v4", "selfhosted-v4"}:
        raise ValueError("first release supports only cloud-v4 and selfhosted-v4")
    return load_profile(profile_name)
