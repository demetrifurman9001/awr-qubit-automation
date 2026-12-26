"""Geometry mapping, synthetic model and QLRO configuration files."""
import json
from pathlib import Path
from uuid import uuid4

import numpy as np

from .solvers import BudgetExceeded

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / "automation" / "configs"
PARAMETERS = ROOT / "qrab(SQUID)" / "QLRO_bus_resonator.json"
FIELDS = (
    ("qubits", "capacitor_lengths"),
    ("readout_resonators", "radii"),
    ("readout_resonators", "inductive_coupling_widths"),
)
METRICS = ("fq_GHz", "fr_GHz", "chi_project_kHz", "kappa_over_2pi_MHz")


def _read(path):
    return Path(path).read_text(encoding="utf-8-sig")


def _load(path):
    return json.loads(_read(path))


_config = _load(PARAMETERS)
BASE_UM = np.array([_config[group][field]["1"] for group, field in FIELDS])
SCALE_UM = np.array([10., 1., 5.])
START = np.zeros(3)
# Synthetic, reachable targets for the exercise only.
TARGET = np.array([3.77575, 7.03492, -603.875, 2.727375])
TOL = np.array([0.010, 0.020, 25., 0.1])


def coordinates(x):
    """Check the exercise box. It does not certify a fabricable geometry."""
    x = np.asarray(x, dtype=float)
    if x.shape != (3,) or not np.isfinite(x).all() or np.any(np.abs(x) > 1):
        raise ValueError("Expected three finite normalized coordinates in [-1, 1].")
    return x


def geometry_um(x):
    return BASE_UM + SCALE_UM * coordinates(x)


def practice(x):
    """Invented smooth response surface. The coefficients are not fitted to AWR."""
    a, b, c = coordinates(x)
    return np.array([
        3.8 - .045*a + .005*b + .002*a*c,
        7.0 + .012*a - .080*b - .020*c + .012*b**2,
        -550 - 45*a + 30*b - 65*c - 25*a*c,
        2.6 + .05*a + .13*b + .58*c + .15*c**2,
    ])


class CountCalls:
    """Count every model call, including perturbed and rejected points."""
    def __init__(self, model=practice, budget=1000):
        self.model = model
        self.budget = budget
        self.calls = 0

    def __call__(self, x):
        if self.calls >= self.budget:
            raise BudgetExceeded("Evaluation budget exhausted.")
        self.calls += 1
        return self.model(x)


def read_analysis(path):
    """Read the project's windowed qubit/readout output for one port pair."""
    result = _load(path)
    if result.get("resonator_role") != "readout":
        raise ValueError("Expected a readout analysis.")
    fq, fr, chi, cr, conductance = [
        float(result[k]) for k in ("qubit_frequency", "readout_frequency", "chi",
                                   "Cr", "readout_mode_ReY")
    ]
    if not np.isfinite([fq, fr, chi, cr, conductance]).all():
        raise ValueError("Non-finite analysis result.")
    if min(fq, fr, cr, conductance) <= 0:
        raise ValueError("Check mode and ports. Frequencies, Cr and ReY must be positive.")
    # Same lumped-mode convention as find_Lumped_Element_Resonator_Kappa.
    linewidth_mhz = conductance / (2 * np.pi * cr) / 1e6
    if not np.isfinite(linewidth_mhz):
        raise ValueError("Invalid linewidth.")
    return np.array([fq, fr, chi, linewidth_mhz])


def prepare_candidate(x, *, run_root=None):
    """Write isolated inputs for one candidate. Does not start KLayout or AWR."""
    values = geometry_um(x)
    overrides = {}
    for (group, field), value in zip(FIELDS, values):
        overrides.setdefault(group, {})[field] = {"1": float(value)}

    parent = ROOT / "automation_runs" if run_root is None else Path(run_root).resolve()
    run_id = "opt_" + uuid4().hex[:12]
    folder = parent / run_id
    folder.mkdir(parents=True, exist_ok=False)
    layout = _load(CONFIGS / "qlro_to_klayout.port_support.json")
    layout["run_id"] = run_id
    layout["outputs"]["run_root"] = str(parent)
    layout["geometry"]["qlro"]["parameter_overrides"] = overrides

    # The inherited config hard-codes an old port map in three places.
    port_map = str(folder / "layout" / "awr_port_map.json")
    awr = {
        "extends": str(CONFIGS / "awr_simulation.port_support_full_ports_rebuild.json"),
        "run_id": run_id,
        "outputs": {"run_root": str(parent)},
        "layout": {
            "cleaned_gds": "layout/qrab_SQUID_auto_CHIP_Draft_cleaned.gds",
            "port_map_json": port_map,
        },
        "em_structure": {
            "metal_patch_source": {"port_map_json": port_map},
            "port_source": {"port_map_json": port_map},
        },
        # The base 5–8 GHz sweep misses the 1–4 GHz qubit analysis window.
        "frequency_sweep": {"start_ghz": 1.0, "stop_ghz": 8.0, "step_ghz": 0.01},
    }
    for name, config in [("layout.json", layout), ("awr.json", awr)]:
        (folder / name).write_text(json.dumps(config, indent=2), encoding="utf-8")
    return folder
