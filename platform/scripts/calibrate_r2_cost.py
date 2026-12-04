"""Measure this host's real R2 cost coefficients (DESIGN.md 7.14/7.16).

The R2 training plan budgets training as

    full_cost * n + training_cost * n^2 <= r2AutoBudgetSeconds

Both coefficients are hardware-dependent (CPU for the stdlib kernel, CPU/GPU
for the embedding model). This script measures them on the current machine
using local benchmark traces — no Langfuse access required, so it works on
the intranet before the service is started:

1. Encoding: time ``encode_intents`` on several sample sizes with a fresh
   (cold) embedding cache per repetition; slope through origin = per-trace
   encoding cost.
2. Training: time the full training-mode ``run_production`` (intent encoder
   detached, bench embeddings reused) on several sample sizes; regress the
   remainder onto ``a*n + b*n^2``.
3. Report: fitted coefficients, the budget-derived trace cap, projected peak
   Python memory at that cap, and a suggested performance.yaml snippet.

The script never edits configuration. Review the report, then update
``platform/config/performance.yaml`` manually and record the calibration in
``platform/DEPLOYMENT.md``.

Example (deployment calibration, ~1h on a laptop):
    python platform/scripts/calibrate_r2_cost.py --output var/calibration.json

Quick smoke (seconds, machinery check only):
    python platform/scripts/calibrate_r2_cost.py --sizes 40 80 --reps 1 --encoder none
"""
import argparse
import json
import math
import os
import platform as host_platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from platform.app.algorithm import run_production
from platform.app.config import load_performance_config
from platform.app.encoder import encode_intents, trace_intent_texts
from platform.app.intent_encoder import EmbeddingCache, load_intent_encoder


def load_bench_traces(regime: str, max_traces: int | None = None) -> list[dict]:
    path = ROOT / "data" / "bench_v1" / regime / "traces.jsonl"
    if not path.exists():
        raise SystemExit(f"benchmark traces not found: {path}")
    traces = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                traces.append(json.loads(line))
            if max_traces is not None and len(traces) == max_traces:
                break
    if max_traces is not None and len(traces) < max_traces:
        raise SystemExit(
            f"benchmark has only {len(traces)} traces, requested {max_traces}"
        )
    return traces


def scale_traces(traces: list[dict], target: int) -> list[dict]:
    """Replicate bench traces in session-preserving blocks up to ``target``.

    Block 0 is the unmodified bench set; block k > 0 gets ids suffixed with
    ``-s{k}`` so every replicated 5-turn session keeps its structure. This
    mirrors the established ScaleTraceSource precedent (DEPLOYMENT.md 3.6:
    the 10k R2 timing point was measured on cloned traces).
    """
    scaled = list(traces)
    block = 1
    while len(scaled) < target:
        for trace in traces:
            if len(scaled) == target:
                break
            scaled.append(
                {
                    **trace,
                    "trace_id": f"{trace['trace_id']}-s{block}",
                    "session_id": f"{trace.get('session_id')}-s{block}",
                }
            )
        block += 1
    return scaled


def measure_encoding(
    encoder, traces: list[dict], sizes: list[int], reps: int
) -> list[dict]:
    """Time cold-cache encoding; returns per-size medians."""
    points = []
    texts_by_size = {n: trace_intent_texts(traces[:n]) for n in sizes}
    for n in sizes:
        samples = []
        for rep in range(reps):
            with tempfile.TemporaryDirectory(prefix="traj-cal-enc-") as tmp:
                # Fresh cache file per rep => every rep measures cold encoding.
                encoder.replace_cache(EmbeddingCache(Path(tmp) / "emb.db"))
                started = time.perf_counter()
                encode_intents(encoder, texts_by_size[n])
                elapsed = time.perf_counter() - started
            samples.append(elapsed)
            print(
                {"phase": "encode", "n": n, "rep": rep, "seconds": round(elapsed, 2)},
                flush=True,
            )
        points.append({"n": n, "seconds": statistics.median(samples), "reps": samples})
    return points


def measure_training(
    traces: list[dict],
    sizes: list[int],
    reps: int,
    intent_k_mode: str | None,
) -> list[dict]:
    """Time training-mode run_production; returns per-size medians + peak memory.

    Timing reps run WITHOUT tracemalloc (its allocation tracing inflates
    CPU-bound workloads several-fold and would corrupt the coefficients).
    One extra memory-only rep per size runs under tracemalloc; its duration
    is discarded and only the peak is reported.
    """
    points = []
    for n in sizes:
        samples = []
        for rep in range(reps):
            started = time.perf_counter()
            run_production(
                traces[:n],
                "calibration",
                run_mode="R2",
                intent_encoder=None,
                intent_k_mode=intent_k_mode,
            )
            elapsed = time.perf_counter() - started
            samples.append(elapsed)
            print(
                {"phase": "train", "n": n, "rep": rep, "seconds": round(elapsed, 2)},
                flush=True,
            )
        tracemalloc.start()
        run_production(
            traces[:n],
            "calibration",
            run_mode="R2",
            intent_encoder=None,
            intent_k_mode=intent_k_mode,
        )
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        print(
            {"phase": "train-memory", "n": n, "peakMb": round(peak / 1e6, 1)},
            flush=True,
        )
        points.append(
            {
                "n": n,
                "seconds": statistics.median(samples),
                "reps": samples,
                "peakMb": peak / 1e6,
            }
        )
    return points


def slope_through_origin(xs: list[float], ys: list[float]) -> float:
    denominator = sum(x * x for x in xs)
    if denominator <= 0:
        return 0.0
    return sum(x * y for x, y in zip(xs, ys)) / denominator


def fit_linear_quadratic(points: list[dict]) -> tuple[float, float]:
    """Least-squares fit of seconds = a*n + b*n^2 (no intercept)."""
    s_nn = s_nn2 = s_n2n2 = s_nt = s_n2t = 0.0
    for point in points:
        n, t = float(point["n"]), float(point["seconds"])
        s_nn += n * n
        s_nn2 += n * n * n
        s_n2n2 += n ** 4
        s_nt += n * t
        s_n2t += n * n * t
    determinant = s_nn * s_n2n2 - s_nn2 * s_nn2
    if abs(determinant) < 1e-12:
        # Degenerate (single distinct n): fall back to pure-quadratic fit.
        return 0.0, slope_through_origin(
            [float(p["n"]) ** 2 for p in points],
            [float(p["seconds"]) for p in points],
        )
    a = (s_nt * s_n2n2 - s_n2t * s_nn2) / determinant
    b = (s_nn * s_n2t - s_nn2 * s_nt) / determinant
    return a, b


def fit_fixed_linear_quadratic(points: list[dict]) -> tuple[float, float, float]:
    """Least-squares fit of seconds = fixed + a*n + b*n^2 (3x3 normal equations)."""
    s1 = float(len(points))
    s_n = s_n2 = s_n3 = s_n4 = s_t = s_nt = s_n2t = 0.0
    for point in points:
        n, t = float(point["n"]), float(point["seconds"])
        s_n += n
        s_n2 += n * n
        s_n3 += n ** 3
        s_n4 += n ** 4
        s_t += t
        s_nt += n * t
        s_n2t += n * n * t
    # Gaussian elimination on the 3x3 system.
    matrix = [
        [s1, s_n, s_n2, s_t],
        [s_n, s_n2, s_n3, s_nt],
        [s_n2, s_n3, s_n4, s_n2t],
    ]
    for col in range(3):
        pivot = max(range(col, 3), key=lambda row: abs(matrix[row][col]))
        if abs(matrix[pivot][col]) < 1e-12:
            # Degenerate (fewer than 3 distinct n): fall back to 2-term fit.
            a, b = fit_linear_quadratic(points)
            return 0.0, a, b
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        for row in range(col + 1, 3):
            factor = matrix[row][col] / matrix[col][col]
            for k in range(col, 4):
                matrix[row][k] -= factor * matrix[col][k]
    solution = [0.0, 0.0, 0.0]
    for col in range(2, -1, -1):
        residual = matrix[col][3] - sum(
            matrix[col][k] * solution[k] for k in range(col + 1, 3)
        )
        solution[col] = residual / matrix[col][col]
    return solution[0], solution[1], solution[2]


def solve_budget(a: float, b: float, budget: float, fixed: float = 0.0) -> int:
    """Largest n with fixed + a*n + b*n^2 <= budget (engine semantics)."""
    effective_budget = budget - fixed
    if effective_budget <= 0:
        return 2
    if b <= 0:
        return max(2, int(effective_budget / max(a, 1e-9)))
    discriminant = a * a + 4.0 * b * effective_budget
    return max(2, int((-a + math.sqrt(discriminant)) / (2.0 * b)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--regime", default="R1")
    parser.add_argument("--sizes", type=int, nargs="+", default=[200, 500, 1000, 2000])
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--encoder", default="bge-m3",
                        help="registry name, or 'none' to skip encoding measurement")
    parser.add_argument("--encode-sizes", type=int, nargs="+", default=None,
                        help="default: sizes <= 1000 (encoding is linear)")
    parser.add_argument("--encode-reps", type=int, default=2)
    parser.add_argument("--encode-per-trace", type=float, default=None,
                        help="reuse a previously measured encoding slope "
                        "(seconds/trace) instead of re-measuring")
    parser.add_argument("--scale", action="store_true",
                        help="replicate bench traces in session-preserving "
                        "blocks when --sizes exceed the bench trace count")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--budgets", type=float, nargs="+", default=None,
                        help="budgets to solve; default: configured r2AutoBudgetSeconds")
    parser.add_argument("--output", default=None, help="write JSON report here")
    args = parser.parse_args()
    if args.reps < 1 or args.encode_reps < 1 or any(n < 2 for n in args.sizes):
        raise SystemExit("--reps/--encode-reps must be >= 1 and every --sizes entry >= 2")

    performance = load_performance_config()
    budgets = args.budgets or [float(performance["r2AutoBudgetSeconds"])]
    encode_sizes = args.encode_sizes or [n for n in args.sizes if n <= 1000]
    traces = load_bench_traces(args.regime)
    scaled = False
    if max(args.sizes) > len(traces):
        if not args.scale:
            raise SystemExit(
                f"benchmark has only {len(traces)} traces but --sizes reaches "
                f"{max(args.sizes)}; pass --scale to replicate traces in "
                "session-preserving blocks"
            )
        traces = scale_traces(traces, max(args.sizes))
        scaled = True

    warnings = []
    encode_points = []
    if args.encode_per_trace is not None:
        if args.encode_per_trace <= 0:
            raise SystemExit("--encode-per-trace must be positive")
        encode_per_trace = args.encode_per_trace
    elif args.encoder != "none":
        encoder = load_intent_encoder(
            args.encoder, batch_size=args.batch_size, eager=True
        )
        encode_points = measure_encoding(encoder, traces, encode_sizes, args.encode_reps)
        encode_per_trace = slope_through_origin(
            [float(p["n"]) for p in encode_points],
            [float(p["seconds"]) for p in encode_points],
        )
    else:
        encode_per_trace = 0.0

    train_points = measure_training(
        traces, args.sizes, args.reps, str(performance["intentKMode"])
    )
    fixed, a_train, b = fit_fixed_linear_quadratic(train_points)
    if fixed < 0:
        warnings.append(
            f"fixed overhead fitted negative ({fixed:.3g}); clamped to 0"
        )
        fixed = 0.0
    if a_train < 0:
        warnings.append(
            f"training linear term fitted negative ({a_train:.3g}); clamped to 0 — "
            "treat the other terms as covering all training cost"
        )
        a_train = 0.0
    if b <= 0:
        warnings.append(
            f"quadratic term fitted non-positive ({b:.3g}); consider keeping a "
            "small positive guard (e.g. 1e-5) so the budget still bounds "
            "unmeasured larger windows"
        )
        b = 0.0
    a_total = encode_per_trace + a_train

    memory_per_trace = slope_through_origin(
        [float(p["n"]) for p in train_points],
        [float(p["peakMb"]) for p in train_points],
    )

    budget_table = []
    for budget in budgets:
        limit = solve_budget(a_total, b, budget, fixed)
        budget_table.append(
            {
                "budgetSeconds": budget,
                "maxTraces": limit,
                "projectedPeakMb": round(memory_per_trace * limit, 1),
            }
        )

    report = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "host": {
            "platform": host_platform.platform(),
            "processor": host_platform.processor(),
            "cpuCount": os.cpu_count(),
            "python": host_platform.python_version(),
        },
        "regime": args.regime,
        "encoder": args.encoder,
        "scaled": scaled,
        "sizes": args.sizes,
        "reps": args.reps,
        "encodePoints": encode_points,
        "encodeSlopeSource": (
            "override" if args.encode_per_trace is not None
            else "measured" if encode_points
            else "skipped"
        ),
        "trainPoints": train_points,
        "currentConfig": {
            "r2FullCostPerTraceSeconds": performance["r2FullCostPerTraceSeconds"],
            "r2TrainingQuadraticCostSeconds": performance["r2TrainingQuadraticCostSeconds"],
            "r2TrainingFixedSeconds": performance.get("r2TrainingFixedSeconds", 0.0),
            "r2AutoBudgetSeconds": performance["r2AutoBudgetSeconds"],
        },
        "fitted": {
            "encodePerTraceSeconds": encode_per_trace,
            "trainFixedSeconds": fixed,
            "trainLinearPerTraceSeconds": a_train,
            "r2FullCostPerTraceSeconds": a_total,
            "r2TrainingQuadraticCostSeconds": b,
            "r2TrainingFixedSeconds": fixed,
        },
        "budgets": budget_table,
        "warnings": warnings,
        "notes": [
            "peakMb covers Python allocations (tracemalloc); native model memory "
            "is loaded once and excluded",
            "coefficients are not written anywhere; update "
            "platform/config/performance.yaml manually and record the "
            "calibration in platform/DEPLOYMENT.md",
        ],
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"report written: {output}")
    print(
        "suggested performance.yaml values (review before applying; keeping a "
        "small positive quadratic guard is recommended):\n"
        f"  r2TrainingFixedSeconds: {fixed:.6g}\n"
        f"  r2FullCostPerTraceSeconds: {a_total:.6g}\n"
        f"  r2TrainingQuadraticCostSeconds: {b:.6g}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
