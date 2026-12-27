"""Adjust the first readout route using the QLRO generator's length estimates."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

from automation.run_qlro_to_klayout import (
    generate_qlro_dxf, materialize_qlro_json, resolve_klayout_executable,
)
from . import geometry
from .solvers import gauss_newton


def read_lengths(folder):
    lengths = json.loads((folder / "layout/readout_lengths_um.json").read_bytes())
    result = np.array([lengths[str(i)] for i in range(1, 11)], dtype=float)
    if not np.isfinite(result).all() or np.any(result <= 0):
        raise ValueError("Invalid readout lengths")
    return result


def coordinates(z):
    # Only change Q1 readout radius and coupling width. Hold the capacitor fixed.
    return np.array([0., z[0], z[1]])


def generate(z, root):
    folder = geometry.prepare_candidate(coordinates(z), run_root=root)
    config = json.loads((folder / "layout.json").read_bytes())["geometry"]["qlro"]
    layout = folder / "layout"
    layout.mkdir()
    generate_qlro_dxf(config, layout, materialize_qlro_json(config, folder))
    return folder


def fit():
    with TemporaryDirectory() as root:
        # Each finite difference rebuilds the complete layout.
        cache = {}

        def predict(z):
            key = tuple(z)
            if key not in cache:
                cache[key] = read_lengths(generate(z, root))
            return cache[key]

        start = np.zeros(2)
        goal = predict(start).copy()
        goal[0] -= 10.
        path, reason = gauss_newton(lambda z: predict(z) - goal, start, h=.01, max_iter=5)
        dimensions = geometry.geometry_um(coordinates(path[-1]))
        # Rebuild after rounding so the reported result matches the saved design.
        rounded = (np.round(dimensions, 2) - geometry.BASE_UM) / geometry.SCALE_UM
        return rounded[1:], len(cache), reason


def verify(folder):
    """Run KLayout on the DXF and resolve the AWR plan without starting a solve."""
    for script, config in [("run_qlro_to_klayout.py", "layout.json"),
                           ("run_awr_simulation.py", "awr.json")]:
        subprocess.run([sys.executable, str(geometry.ROOT / "automation" / script),
                        "--config", str(folder / config)], cwd=geometry.ROOT, check=True)
    plan = json.loads((folder / "awr_step_plan.json").read_bytes())
    steps = {op["step"]: op for op in plan["operations"]}
    if steps["resolve_manual_patch_and_port_sources"]["resolution_error"]:
        raise RuntimeError("Failed to resolve edge ports")
    port_map = json.loads((folder / "layout/awr_port_map.json").read_bytes())
    if port_map["warnings"] or not Path(port_map["cleaned_gds"]).is_file():
        raise RuntimeError("Check the generated port map and GDS")
    for step, field in [("draw_metal_patches", "metal_patches"), ("create_edge_ports", "ports")]:
        if steps[step]["resolved_count"] != len(port_map[field]) or not port_map[field]:
            raise RuntimeError(f"Resolution failed for {field}")
    return port_map


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="Run KLayout and the AWR planner")
    args = parser.parse_args()
    z, calls, reason = fit()
    baseline = generate([0., 0.], geometry.ROOT / "automation_runs")
    fitted = generate(z, geometry.ROOT / "automation_runs")
    result = {"model": "QLRO route length estimates in micrometers", "stop": reason,
              "fit_layouts": calls, "target_change_um": [-10.] + [0.] * 9,
              "baseline_radius_width_um": geometry.BASE_UM[1:].tolist(),
              "fitted_radius_width_um": geometry.geometry_um(coordinates(z))[1:].round(2).tolist()}
    if args.verify:
        before, after = verify(baseline), verify(fitted)
        if before["ports"] != after["ports"] or before["metal_patches"] != after["metal_patches"]:
            raise RuntimeError("Port or support patch definitions changed")
        diff = fitted / "gds_diff.json"
        env = dict(os.environ, QLRO_BEFORE=before["cleaned_gds"],
                   QLRO_AFTER=after["cleaned_gds"], QLRO_DIFF=str(diff))
        subprocess.run([resolve_klayout_executable("klayout"), "-b", "-r",
                        str(Path(__file__).with_name("compare_gds.py"))], env=env, check=True)
        result["changed_gds_layers"] = json.loads(diff.read_bytes())
        if not result["changed_gds_layers"]:
            raise RuntimeError("The two cleaned layouts are identical")
        result["klayout_and_awr_plan"] = {"identical_edge_entries": len(before["ports"]),
                                         "identical_support_patches": len(before["metal_patches"])}
    initial, final = read_lengths(baseline), read_lengths(fitted)
    result.update(baseline_um=initial.round(6).tolist(), fitted_um=final.round(6).tolist(),
                  change_um=(final - initial).round(6).tolist())
    report = fitted / "route_study.json"
    report.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(report.read_text(), report)
    if np.max(np.abs(final - initial - result["target_change_um"])) > .1:
        raise RuntimeError("Rounded layout misses the 0.1 µm routing tolerance")


if __name__ == "__main__":
    main()
