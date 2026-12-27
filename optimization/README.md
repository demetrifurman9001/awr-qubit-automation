# Geometry and solver runs

Run commands from the project root. Use Python 3.12+ on Windows for the QLRO generator. The synthetic example only needs NumPy.

## Route length fit

```powershell
python -m optimization.route_study --verify
```

The search holds the capacitor length at 460 µm. It varies readout 1’s radius within 52.15–54.15 µm and its inductive coupling width within 250–260 µm. The ten targets are the starting lengths with 10 µm subtracted from the first. This is a routing test case. The generator estimates lengths from its straight sections and bends.

The [reference result](route_result.json) used ten distinct layouts during fitting. The code then rebuilt the original and rounded designs, checked all ten route lengths against a 0.1 µm tolerance, and compared the resulting port maps. The [KLayout macro](compare_gds.py) computes the symmetric difference of each layer to identify where geometry changed. The resulting area describes changed polygons, not net metal removed.

## Synthetic benchmark

```powershell
python -m optimization.run --output automation_runs/comparison.json
python -m optimization.run --method gauss-newton --damping 0.1
python -m optimization.run --method gradient-descent --alpha 0.01
python -m unittest discover -s tests -v
```

Both methods recover the same three dimensions from the [polynomial model](geometry.py). The comparison includes finite-difference evaluations and rejected trials.

| Solver | Accepted steps | Model evaluations |
|---|---:|---:|
| Projected gradient descent | 52 | 371 |
| Gauss–Newton | 4 | 35 |

![Loss versus accepted steps on the synthetic example](convergence.png)

## How the search works

The QLRO parameter file supplies three starting lengths for device 1. A normalized point $x$ in $[-1,1]^3$ maps to physical dimensions through a shift and a scale.

| Geometry field | Start (µm) | Scale (µm) |
|---|---:|---:|
| Qubit capacitor length | 460 | 10 |
| Readout radius | 53.15 | 1 |
| Inductive coupling width | 255 | 5 |

Each model evaluation returns four measurements in the order shown below. These targets and tolerances define the **synthetic** benchmark.

| Output | Target | Tolerance |
|---|---:|---:|
| Qubit frequency (GHz) | 3.77575 | 0.010 |
| Readout frequency (GHz) | 7.03492 | 0.020 |
| Project chi (kHz) | −603.875 | 25 |
| Estimated κ/(2π) (MHz) | 2.727375 | 0.1 |

The objective is $L=\tfrac12\sum_i r_i^2$ with $r_i=(F_i(x)-t_i)/s_i$. An error of one tolerance has equal weight in all four components. A design passes when every absolute residual is at most one. Stopping and passing are reported separately.

[solvers.py](solvers.py) estimates the Jacobian by central differences with one-sided probes at the bounds. Projected gradient descent steps along $-J^T r$. Gauss–Newton solves a linear least-squares problem on free coordinates using `numpy.linalg.lstsq`. Optional damping adds a quadratic step penalty. Both methods apply a backtracking line search to the projected step. If a Gauss–Newton step fails, the solver tries a gradient step.

The offline defaults use a normalized difference step of 0.0001, zero damping, initial gradient step 0.02, projected gradient tolerance 1e-7, up to 80 iterations and 1,000 model calls per method. The JSON report includes the accepted normalized points, dimensions, measurements, residuals and loss. The [tests](../tests/test_solvers.py) cover the planted solution, boundary and rank-deficient cases, an infeasible target, failed simulations and the evaluation budget.

## Running with real simulations

Use the Python interpreter configured for the [AWR pipeline](../automation/README.md). For real runs, verify KLayout, AWR, AXIEM, the Python COM bridge, geometry dependencies and the windowed analysis environment. First run the single-candidate checks below.

The following command shows the interface with **illustrative numbers**. It starts real simulations. Replace the targets, tolerances and difference step with validated values before using it. The budget caps full pipeline invocations, including perturbations and rejected points. An interior baseline, one central Jacobian and one trial step can already consume eight calls.

```powershell
python -m optimization.run --awr --method gauss-newton --budget 8 --h 0.1 --target 3.8 7.0 -550 2.6 --tolerance 0.01 0.02 25 0.1 --output automation_runs/first-search.json
```

Choose `--method gradient-descent` for the same interface. Use `--start 0 0 0` to begin at the file geometry. The box is an example search region. It does not enforce fabrication rules. Inspect neighboring structures and track the same resonance across runs. A missing or failed simulation aborts the search. Every evaluated point has a unique `automation_runs/opt_*` folder with its candidate configuration.

## Optional single-candidate workflow

Use the environment from the [chip simulation pipeline](../automation/README.md) for these commands. Run them from the repository root. Check that the Python environment has the geometry and analysis dependencies and can use your installed KLayout and AWR tools.

Prepare one baseline. To try a different geometry later, replace the zero vector with your three normalized coordinates. Use a fresh directory for every candidate.

```powershell
$trial = python -c "from optimization.geometry import prepare_candidate; print(prepare_candidate([0, 0, 0]))"
if ($LASTEXITCODE -ne 0) { throw 'Could not prepare candidate' }
python automation/run_qlro_to_klayout.py --config "$trial/layout.json"
if ($LASTEXITCODE -ne 0) { throw 'Layout failed' }
python automation/run_awr_simulation.py --config "$trial/awr.json"
if ($LASTEXITCODE -ne 0) { throw 'Plan failed' }
```

Inspect `qlro_parameters.json`, the cleaned GDS, `layout/awr_port_map.json` and `awr_step_plan.json` inside `$trial`. Verify the map resolves and all paths refer to this candidate. The default rebuild configuration uses a 5–8 GHz sweep. The optimizer overrides it to 1–8 GHz because the qubit and coupling extraction use 1–4 GHz. The 10 MHz grid is a starting point. Test the sensitivity to grid spacing and mesh resolution.

The next command **starts AWR and requests a full EM solve**. Use it once the layout and port mapping are verified. It reuses the layout prepared above. A failed or stale simulation cannot supply an objective value.

```powershell
python automation/run_chip_simulation_pipeline.py --layout-config "$trial/layout.json" --awr-config "$trial/awr.json" --skip-layout --simulate
if ($LASTEXITCODE -ne 0) { throw 'Simulation or analysis failed' }
python -c "from optimization.geometry import METRICS, read_analysis; import sys; print(dict(zip(METRICS, read_analysis(sys.argv[1]))))" "$trial/awr_analysis_results.json"
```

The reader follows [the windowed analysis](../qrab%28SQUID%29/Analysis/AWR_analysis_windowed.py) and [the base analysis](../qrab%28SQUID%29/Analysis/AWR_analysis.py). Keep the signed `chi` field in the project's kHz convention, which includes a factor of two. Check the definition against your desired shift. The κ/(2π) estimate in MHz uses `readout_mode_ReY` in siemens and `Cr` in farads. Confirm which losses and terminations the model includes before interpreting it as a physical linewidth.

Repeat the baseline to estimate noise before testing small geometry changes. Compare the response to the noise floor, refine the sweep and mesh, and validate the chosen mode and linewidth before committing to a larger simulation budget.
