import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from optimization import lab, run
from optimization.solvers import gauss_newton_step, gradient, jacobian, loss, residual


class SolverTests(unittest.TestCase):
    def test_derivative_at_bounds(self):
        A = np.array([[1., 2., 3.], [-1., 1., 5.]])
        for x in [np.array([-1., 0., 1.]), np.array([.99999, -.99999, .5])]:
            J = jacobian(lambda z: A @ lab.coordinates(z), x)
            np.testing.assert_allclose(J, A, atol=1e-8)

    def test_directional_gradient(self):
        x = np.array([.2, .1, -.3])
        v = np.array([-.3, .2, 1.])
        fun = lambda z: residual(z, lab.practice, lab.TARGET, lab.TOL)
        h = 1e-5
        difference = (loss(fun(x+h*v)) - loss(fun(x-h*v))) / (2*h)
        self.assertAlmostEqual(gradient(jacobian(fun, x), fun(x)) @ v, difference, places=6)

    def test_dependent_columns_and_damping(self):
        J = np.array([[1., 1.], [2., 2.]])
        r = np.array([1., 2.])
        step = gauss_newton_step(J, r)
        np.testing.assert_allclose(J @ step, -r)
        self.assertLess(np.linalg.norm(gauss_newton_step(J, r, damping=.5)), np.linalg.norm(step))

    def test_known_geometry_and_monotone_loss(self):
        for name in run.SOLVERS:
            with self.subTest(name=name):
                result = run.optimize(name, lab.practice, lab.TARGET, lab.TOL,
                                      h=1e-4, max_iter=80, budget=1000)
                history = result["history"]
                self.assertTrue(result["within_tolerance"])
                self.assertTrue(np.all(np.diff([pt["loss"] for pt in history]) < 0))
                np.testing.assert_allclose(history[-1]["x"], [.5, -.4, .25], atol=1e-6)

    def test_infeasible_goal(self):
        for solve in run.SOLVERS.values():
            path, reason = solve(lambda x: lab.coordinates(x) - 2., lab.START)
            np.testing.assert_allclose(path[-1], np.ones(3))
            self.assertEqual(reason, "projected gradient small")

    def test_budget_returns_last_accepted_point(self):
        for name in run.SOLVERS:
            counted = lab.CountCalls()
            result = run.optimize(name, counted, lab.TARGET, lab.TOL, h=.01, max_iter=20, budget=8)
            self.assertEqual(result["stop"], "evaluation budget")
            self.assertEqual(result["evaluations"], counted.calls)
            self.assertEqual(counted.calls, 8)
            self.assertEqual(len(result["history"]), 2)

    def test_invalid_input_before_model_call(self):
        counted = lab.CountCalls()
        with self.assertRaises(ValueError):
            residual(lab.START, counted, lab.TARGET, np.zeros(4))
        self.assertEqual(counted.calls, 0)
        with self.assertRaises(ValueError):
            residual(lab.START, lambda x: np.full(4, np.nan), lab.TARGET, lab.TOL)

    def test_awr_bridge(self):
        with tempfile.TemporaryDirectory() as root, patch("optimization.run.subprocess.run") as launch:
            def fake_pipeline(command, **kwargs):
                self.assertTrue(kwargs["check"])
                self.assertIn("--simulate", command)
                folder = Path(command[command.index("--awr-config") + 1]).parent
                self.assertEqual(Path(command[command.index("--layout-config") + 1]).parent, folder)
                summary = {"simulation": {"ok": True}, "output_wait": {"ended": True}}
                (folder / "generated_awr_execution_summary.json").write_text(json.dumps(summary))
                data = dict(resonator_role="readout", qubit_frequency=3.8, readout_frequency=7.,
                            chi=-550., Cr=1e-12, readout_mode_ReY=2*np.pi*1e-6)
                (folder / "awr_analysis_results.json").write_text(json.dumps(data))
            launch.side_effect = fake_pipeline
            np.testing.assert_allclose(run.simulate(lab.START, run_root=root), [3.8, 7., -550., 1.])
            launch.side_effect = None
            with self.assertRaises(FileNotFoundError):
                run.simulate(lab.START, run_root=root)
            launch.side_effect = RuntimeError("simulation failed")
            with self.assertRaisesRegex(RuntimeError, "simulation failed"):
                run.simulate(lab.START, run_root=root)
