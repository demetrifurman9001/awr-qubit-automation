"""Compare both solvers offline or run one against the existing AWR pipeline."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

from . import geometry
from .solvers import gauss_newton, gradient_descent, loss, residual

SOLVERS = {"gradient-descent": gradient_descent, "gauss-newton": gauss_newton}


def simulate(x, *, run_root=None):
    """Run the complete layout, simulation, export and analysis chain once."""
    directory = geometry.prepare_candidate(x, run_root=run_root)
    print(f"AWR candidate {directory}", flush=True)
    subprocess.run([
        sys.executable, str(geometry.ROOT / "automation" / "run_chip_simulation_pipeline.py"),
        "--layout-config", str(directory / "layout.json"),
        "--awr-config", str(directory / "awr.json"), "--simulate",
    ], cwd=geometry.ROOT, check=True)
    # Only consume files from this newly created directory.
    summary = json.loads((directory / "generated_awr_execution_summary.json").read_bytes())
    if (summary.get("failure") or not summary.get("simulation", {}).get("ok")
            or not summary.get("output_wait", {}).get("ended")):
        raise RuntimeError(f"Incomplete AWR simulation or output export in {directory}")
    return geometry.read_analysis(directory / "awr_analysis_results.json")


def optimize(method, model, goal, scales, *, budget, h, max_iter, start=geometry.START,
             alpha=.02, damping=0.):
    """Keep the measured responses so reporting costs no extra simulations."""
    if budget < 1:
        raise ValueError("At least one evaluation is required.")
    counted = geometry.CountCalls(model, budget)
    samples = {}

    def evaluate(x):
        values = counted(x)
        samples[tuple(x)] = np.asarray(values, float).copy()
        return values

    def fun(x):
        return residual(x, evaluate, goal, scales)

    options = {"alpha": alpha} if method == "gradient-descent" else {"damping": damping}
    path, reason = SOLVERS[method](fun, start, h=h, max_iter=max_iter, **options)
    history = []
    for x in path:
        values = samples[tuple(x)]
        r = (values - goal) / scales
        history.append(dict(x=x.tolist(), geometry_um=geometry.geometry_um(x).tolist(),
                            metrics=values.tolist(), residual=r.tolist(), loss=loss(r)))
    return dict(method=method, stop=reason, evaluations=counted.calls,
                within_tolerance=bool(np.max(np.abs(history[-1]["residual"])) <= 1),
                history=history)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--method", choices=["both", *SOLVERS], default="both")
    parser.add_argument("--awr", action="store_true", help="Launch real simulations for each evaluation")
    parser.add_argument("--target", type=float, nargs=4, metavar=geometry.METRICS)
    parser.add_argument("--tolerance", type=float, nargs=4, metavar=geometry.METRICS)
    parser.add_argument("--start", type=float, nargs=3, default=geometry.START, help="Normalized a b c")
    parser.add_argument("--budget", type=int, help="Maximum model calls per solver")
    parser.add_argument("--h", type=float, help="Normalized finite-difference step")
    parser.add_argument("--max-iter", type=int, default=80)
    parser.add_argument("--alpha", type=float, default=.02, help="Initial gradient step")
    parser.add_argument("--damping", type=float, default=0., help="Gauss–Newton regularization")
    parser.add_argument("--output", type=Path, help="Write a JSON report with accepted iterates")
    args = parser.parse_args(argv)
    if args.awr and (args.method == "both" or None in (args.target, args.tolerance, args.budget, args.h)):
        parser.error("AWR requires one method, --target, --tolerance, --budget and --h")
    if args.budget is not None and args.budget < 1:
        parser.error("--budget must be positive")
    h = args.h if args.h is not None else 1e-4
    if not 0 < h <= 1:
        parser.error("--h must be in (0, 1]")
    goal = np.array(args.target if args.target is not None else geometry.TARGET)
    scales = np.array(args.tolerance if args.tolerance is not None else geometry.TOL)
    methods = list(SOLVERS) if args.method == "both" else [args.method]
    backend = "AWR" if args.awr else "synthetic"
    report = dict(backend=backend, metrics=geometry.METRICS, target=goal.tolist(),
                  tolerance=scales.tolist(), h=h, runs=[])
    print(backend, " | ".join(geometry.METRICS))
    for name in methods:
        run = optimize(name, simulate if args.awr else geometry.synthetic, goal, scales,
                       budget=args.budget or 1000, h=h, max_iter=args.max_iter,
                       start=args.start, alpha=args.alpha, damping=args.damping)
        report["runs"].append(run)
        last = run["history"][-1]
        print(f"{name} | {len(run['history'])-1} steps | {run['evaluations']} calls | "
              f"loss {last['loss']:.4g} | {run['stop']} | within tolerance {run['within_tolerance']}")
        print("  Geometry (µm)", np.round(last["geometry_um"], 6))
        print("  Metrics", np.round(last["metrics"], 7))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
