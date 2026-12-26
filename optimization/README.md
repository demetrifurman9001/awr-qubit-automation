# Qubit geometry optimization lab

Open [geometry_lab.ipynb](geometry_lab.ipynb) in VS Code or Jupyter. Select a Python kernel with NumPy and Matplotlib. Press **Shift + Enter** to run one cell at a time. In section 1, run the examples and change just the marked numbers in **TRY IT** cells. The first **YOUR CODE** cell is in section 2. Run each **CHECK** cell unchanged after writing the function above it.

From the repository root, a fresh environment can use

```powershell
python -m pip install numpy matplotlib jupyterlab
python -m jupyter lab optimization/geometry_lab.ipynb
```

## What to build

Implement a scaled residual, scalar loss, finite-difference Jacobian, gradient and both optimizers. Each solver takes a residual function and a normalized starting geometry. The supplied checks use small problems where you can verify a step on paper. [lab.py](lab.py) provides a synthetic response, a call counter, geometry conversion and AWR file handling. The example coefficients, targets, search limits and tolerances are for practice only.

Record the final geometry in µm and fill in the table after section 7. A solver can reduce total loss while making one metric worse. Use the largest absolute scaled error to check whether all four targets are within tolerance.

| Method | Steps | Model calls | Final loss | Largest absolute scaled error | Stop reason |
|---|---:|---:|---:|---:|---|
| Gradient descent | | | | | |
| Gauss–Newton | | | | | |

## Optional single-candidate workflow

Use the environment from the [chip simulation pipeline](../automation/README.md) for these commands. Run them from the repository root. Check that the Python environment has the geometry and analysis dependencies and can use your installed KLayout and AWR tools. A notebook kernel with only NumPy and Matplotlib is sufficient for sections 1–8.

Prepare one baseline. To try a different geometry later, replace the zero vector with your three normalized coordinates. Use a fresh directory for every candidate.

```powershell
$trial = python -c "from optimization.lab import prepare_candidate; print(prepare_candidate([0, 0, 0]))"
if ($LASTEXITCODE -ne 0) { throw 'Could not prepare candidate' }
python automation/run_qlro_to_klayout.py --config "$trial/layout.json"
if ($LASTEXITCODE -ne 0) { throw 'Layout failed' }
python automation/run_awr_simulation.py --config "$trial/awr.json"
if ($LASTEXITCODE -ne 0) { throw 'Plan failed' }
```

Inspect `qlro_parameters.json`, the cleaned GDS, `layout/awr_port_map.json` and `awr_step_plan.json` inside `$trial`. Verify the map resolves and all paths refer to this candidate. The default rebuild configuration uses a 5–8 GHz sweep. This exercise overrides it to 1–8 GHz because the qubit and coupling extraction use 1–4 GHz. The 10 MHz grid is a starting point. Test the sensitivity to grid spacing and mesh resolution.

The next command **starts AWR and requests a full EM solve**. Use it once the layout and port mapping are verified. It reuses the layout prepared above. A failed or stale simulation cannot supply an objective value.

```powershell
python automation/run_chip_simulation_pipeline.py --layout-config "$trial/layout.json" --awr-config "$trial/awr.json" --skip-layout --simulate
if ($LASTEXITCODE -ne 0) { throw 'Simulation or analysis failed' }
python -c "from optimization.lab import METRICS, read_analysis; import sys; print(dict(zip(METRICS, read_analysis(sys.argv[1]))))" "$trial/awr_analysis_results.json"
```

The reader follows [the windowed analysis](../qrab%28SQUID%29/Analysis/AWR_analysis_windowed.py) and [the base analysis](../qrab%28SQUID%29/Analysis/AWR_analysis.py). Keep the signed `chi` field in the project's kHz convention, which includes a factor of two. Check the definition against your desired shift. The κ/(2π) estimate in MHz uses `readout_mode_ReY` in siemens and `Cr` in farads. Confirm which losses and terminations the model includes before interpreting it as a physical linewidth.

**Final exercise** · Once you trust the extraction, write a callable that performs those steps for a single x and returns four values in the same order as `practice(x)`. Log the input coordinates and candidate directory. Pass that callable to `CountCalls` with an explicit budget. Replace the example targets with your specifications. Start by repeating the baseline to estimate noise. If a perturbed response is comparable to that noise, revisit the step size or simulation resolution before starting either solver.
