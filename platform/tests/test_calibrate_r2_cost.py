import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from platform.scripts.calibrate_r2_cost import (
    fit_fixed_linear_quadratic,
    fit_linear_quadratic,
    main,
    slope_through_origin,
    solve_budget,
)


class CalibrateR2CostMathTest(unittest.TestCase):
    def test_slope_through_origin(self):
        self.assertAlmostEqual(2.0, slope_through_origin([1, 2, 4], [2, 4, 8]))
        self.assertEqual(0.0, slope_through_origin([], []))

    def test_fit_recovers_known_coefficients(self):
        points = [
            {"n": n, "seconds": 0.5 * n + 0.001 * n * n}
            for n in (100, 300, 700, 1500)
        ]
        a, b = fit_linear_quadratic(points)
        self.assertAlmostEqual(0.5, a, places=6)
        self.assertAlmostEqual(0.001, b, places=9)

    def test_fit_three_term_recovers_known_coefficients(self):
        points = [
            {"n": n, "seconds": 400.0 + 0.2 * n + 0.0001 * n * n}
            for n in (200, 500, 1000, 2000, 4000, 8000)
        ]
        fixed, a, b = fit_fixed_linear_quadratic(points)
        self.assertAlmostEqual(400.0, fixed, places=4)
        self.assertAlmostEqual(0.2, a, places=6)
        self.assertAlmostEqual(0.0001, b, places=9)

    def test_fit_single_size_falls_back_to_quadratic(self):
        a, b = fit_linear_quadratic([{"n": 100, "seconds": 10.0}])
        self.assertEqual(0.0, a)
        self.assertAlmostEqual(0.001, b, places=9)
        fixed, a3, b3 = fit_fixed_linear_quadratic([{"n": 100, "seconds": 10.0}])
        self.assertEqual(0.0, fixed)
        self.assertEqual(a, a3)
        self.assertEqual(b, b3)

    def test_solve_budget_matches_engine_plan_semantics(self):
        # Two-term backward compatibility: bge-m3 calibration (1.2/0.006)
        # caps the 2h budget at exactly 1000.
        self.assertEqual(1000, solve_budget(1.2, 0.006, 7200.0))
        self.assertEqual(2, solve_budget(1.2, 0.006, 0.0))
        linear_only = solve_budget(0.5, 0.0, 100.0)
        self.assertEqual(200, linear_only)
        # Three-term model (DESIGN.md 7.16): laptop calibration
        # fixed=500 + 0.18n + 1e-5 n^2 caps 2h at exactly 18404.
        self.assertEqual(18404, solve_budget(0.18, 0.00001, 7200.0, 500.0))
        # Budget at or below the fixed overhead falls back to the minimum.
        self.assertEqual(2, solve_budget(0.18, 0.00001, 500.0, 500.0))
        self.assertEqual(2, solve_budget(0.18, 0.00001, 100.0, 500.0))


class CalibrateR2CostSmokeTest(unittest.TestCase):
    def test_smoke_run_without_encoder_produces_report(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            argv = [
                "calibrate_r2_cost.py",
                "--sizes", "40", "80",
                "--reps", "1",
                "--encoder", "none",
                "--budgets", "600", "3600",
                "--output", str(output),
            ]
            with patch.object(sys, "argv", argv):
                self.assertEqual(0, main())

            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual("none", report["encoder"])
            self.assertEqual([40, 80], report["sizes"])
            self.assertEqual(2, len(report["trainPoints"]))
            for point in report["trainPoints"]:
                self.assertGreater(point["seconds"], 0)
                self.assertGreater(point["peakMb"], 0)
            fitted = report["fitted"]
            self.assertGreaterEqual(fitted["r2FullCostPerTraceSeconds"], 0.0)
            self.assertGreaterEqual(fitted["r2TrainingQuadraticCostSeconds"], 0.0)
            self.assertGreaterEqual(fitted["r2TrainingFixedSeconds"], 0.0)
            self.assertEqual([600.0, 3600.0], [b["budgetSeconds"] for b in report["budgets"]])
            for entry in report["budgets"]:
                self.assertGreaterEqual(entry["maxTraces"], 2)
            self.assertIn("r2AutoBudgetSeconds", report["currentConfig"])
            # Tiny two-point fits on a loaded machine can produce a negative
            # term, which the script clamps with a warning; both outcomes are
            # valid for a smoke run, so only assert the warnings shape.
            self.assertIsInstance(report["warnings"], list)
            for warning in report["warnings"]:
                self.assertIsInstance(warning, str)


if __name__ == "__main__":
    unittest.main()
