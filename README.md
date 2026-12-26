# Qubit geometry optimization with KLayout and Cadence AWR

This project searches for a superconducting qubit layout that meets four targets. It adjusts a capacitor length, a readout bend radius and an inductive coupling width, then compares predicted qubit frequency, readout frequency, signed dispersive shift and linewidth against their tolerances.

[Run guide](optimization/README.md) · [Executed notebook](optimization/geometry_lab.ipynb) · [NumPy solvers](optimization/solvers.py) · [AWR integration](optimization/run.py)

## Compare the optimizers

```powershell
python -m pip install -r optimization/requirements.txt
python -m optimization.run
python -m unittest discover -s optimization
```

The default command uses a deterministic synthetic model and requires no AWR license. The two methods share a weighted nonlinear least-squares objective, normalized geometry bounds, finite-difference Jacobians and backtracking.

| Synthetic benchmark | Accepted steps | Model evaluations | All four targets within tolerance |
|---|---:|---:|---|
| Projected gradient descent | 52 | 371 | Yes |
| Gauss–Newton | 4 | 35 | Yes |

![Synthetic loss versus accepted steps for projected gradient descent and Gauss–Newton](optimization/convergence.png)

Both methods recovered the planted geometry of **465, 52.75 and 256.25 µm** from a start of 460, 53.15 and 255 µm. Counts include derivative probes and rejected trial points. These results describe the example polynomial only. They provide no estimate of AXIEM runtime or real-device performance.

## Simulation workflow

With the AWR backend enabled, every model evaluation creates an isolated run directory. The runner generates geometry, launches the existing chip simulation pipeline and reads the windowed analysis after the subprocess succeeds. The [optimization guide](optimization/README.md) covers the required settings, unit conventions and verification steps. Layout generation and AWR planning have been exercised locally. The full optimization loop with live EM solves remains unverified.

The original [automation documentation](automation/README.md) is included below.

```text
design parameters JSON
    -> geometry source
    -> KLayout cleanup / layer filtering / GDS export
    -> AWR project generation and EM simulation
    -> AWR output files
    -> AWR_analysis_windowed.py
    -> notebook-style bus/readout analysis
    -> optimization loop
```

The first implemented slice is:

```text
geometry source -> DXF/GDS -> KLayout-cleaned GDS
```

The second slice now has a guarded runner:

```text
KLayout-cleaned GDS -> AWR operation plan / API probe -> output files -> analysis
```

The top-level pipeline command ties those together:

```text
fresh geometry from run_qlro_to_klayout.py -> cleaned GDS + awr_port_map.json
    -> generated AWR EM project with JSON ports -> optional simulation/export/analysis
```

## Why This Exists

`qrab(SQUID)/QLRO_bus_resonator.py` already draws the chip using `maskLib`, but it writes a DXF and has runnable test code at the bottom. This automation wrapper avoids editing that original file. The QLRO generator is now one geometry source adapter; the same KLayout cleanup path can also accept an existing DXF/GDS or a custom Python factory function.

## Files

- `run_chip_simulation_pipeline.py`
  Top-level command that runs the layout stage and then sends that exact
  generated cleaned GDS into the AWR stage.

- `run_qlro_to_klayout.py`
  Main command-line runner for the QLRO -> KLayout step.

- `configs/qlro_to_klayout.example.json`
  Example automation config.

- `run_awr_simulation.py`
  Stage-two runner for the AWR simulation/export path. It writes a dry-run plan
  by default and can probe the local AWR API bridge.

- `configs/awr_simulation.example.json`
  Example AWR automation config.

- `awr_user_scripts/qlro_awr_inprocess_runner.py`
  AWR in-process fallback script. Use this when outside-Python COM startup is
  unreliable. It runs from AWR's own Scripts menu and reuses the same config.

## Basic Usage

From the repo root:

```powershell
python -m pip install -r .\automation\requirements.txt
python .\automation\run_qlro_to_klayout.py --config .\automation\configs\qlro_to_klayout.example.json --only-generate-dxf
```

That produces a DXF in:

```text
automation_runs/<run_id>/layout/
```

To run the integrated pipeline up through AWR project creation:

```powershell
python .\automation\run_chip_simulation_pipeline.py
```

This command first runs `run_qlro_to_klayout.py`, finds the freshly generated
`*_cleaned.gds` and `awr_port_map.json`, and then gives both to
`run_awr_simulation.py`.

To run the full automated simulation/export/analysis path:

```powershell
python .\automation\run_chip_simulation_pipeline.py --simulate
```

The default AWR route creates a project from scratch, builds one EM structure,
imports the generated cleaned GDS, and adds EM ports from `awr_port_map.json`.
The older gold-template swap workflow is still available when a config includes
a `template` section and the command is run with `--template-swap`.

## Geometry Sources

The runner supports three geometry modes.

Default QLRO bus resonator:

```json
"geometry": {
  "source": "qlro_bus_resonator",
  "qlro": {
    "source_py": "qrab(SQUID)/QLRO_bus_resonator_fixed.py",
    "class_name": "QLRO_bus_resonator",
    "parameter_json": "qrab(SQUID)/QLRO_bus_resonator.json"
  }
}
```

Existing layout file:

```powershell
python .\automation\run_qlro_to_klayout.py --config .\automation\configs\qlro_to_klayout.example.json --input-layout .\path\to\chip.dxf
```

Custom Python factory:

```json
"geometry": {
  "source": "python_factory",
  "factory": {
    "module_path": "my_designs/my_new_chip.py",
    "function_name": "make_dxf_geometry",
    "parameter_json": "my_designs/my_new_chip.json",
    "parameter_overrides": {},
    "kwargs": {}
  }
}
```

The custom factory function should accept these keyword arguments and return the layout path:

```python
def make_dxf_geometry(parameter_json, output_dir, run_id, config, **kwargs):
    # create DXF or GDS however this design wants
    return r"...\generated_layout.dxf"
```

## AWR Port Map Contract

The layout stage is responsible for producing:

```text
automation_runs/<run_id>/layout/<chip>_cleaned.gds
automation_runs/<run_id>/layout/awr_port_map.json
```

`awr_port_map.json` is the source of truth for EM port placement. Each future
chip adapter should emit numbered port records with an `edge_segment_um` or
`edge_um` field. AWR then applies the shared stackup, CPW/global definitions,
layer mapping, mesh, frequency, and solver settings from
`configs/awr_simulation.example.json`.

Minimal port record:

```json
{
  "number": 1,
  "role": "qubit_1",
  "type": "edge",
  "layer": 3,
  "edge_segment_um": {"x1": 0, "y1": 0, "x2": 10, "y2": 0}
}
```

Negative numbers are allowed for reference/ground ports; by convention `-n`
is the reference associated with positive port `n`. Use stable port numbers
and roles so schematics, output files, and analysis configs can be reused.

If KLayout is available from the terminal as `klayout`, run the full first slice:

```powershell
python .\automation\run_qlro_to_klayout.py --config .\automation\configs\qlro_to_klayout.example.json
```

If KLayout is installed but not on PATH, pass the executable:

```powershell
python .\automation\run_qlro_to_klayout.py --config .\automation\configs\qlro_to_klayout.example.json --klayout-exe "C:\Path\To\klayout.exe"
```

By default, the KLayout cleanup removes airbridge layers because simulating them in AWR can dramatically increase runtime. To keep them for a more specific EM run:

```powershell
python .\automation\run_qlro_to_klayout.py --config .\automation\configs\qlro_to_klayout.example.json --include-airbridges
```

The QLRO generator currently depends on `dxfwrite`, because `maskLib` writes the first layout artifact as DXF before the KLayout/GDS cleanup step.

## Layer Cleanup

Layer cleanup is controlled by the config:

```json
"klayout": {
  "enabled": true,
  "flatten": true,
  "airbridges": {
    "include_in_awr": false,
    "layers": [
      {"name": "TETHER"},
      {"name": "BRIDGE"}
    ]
  },
  "layer_policy": {
    "mode": "remove",
    "layers": [
      {"name": "JUNCTION_SQUID"},
      {"name": "UNDERCUT_SQUID"},
      {"name": "WIRE_BOND_PAD"}
    ]
  }
}
```

For AWR EM, this is usually where we remove fabrication/helper layers and keep only the geometry relevant to simulation.

## Next Pipeline Pieces

1. Add an AWR API runner that imports the cleaned GDS.
2. Auto-create EM ports and schematic output files.
3. Run AWR simulation.
4. Export Touchstone Y-parameter files into `demetri_awr_outputs` or a run-specific output folder.
5. Call `AWR_analysis_windowed.py`.
6. Collect results into a CSV/JSON database.
7. Add optimizer drivers:
   - least squares
   - gradient-free search
   - statistical learning / surrogate model
   - eventually gradient-based optimization if the design variables are smooth enough

## AWR Step Dry Run

From the repo root:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.example.json
```

That writes:

```text
automation_runs/<run_id>/awr_step_plan.json
```

To test whether the current Python process can connect to AWR:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.example.json --probe-api
```

If this fails with a COM/Python bridge error, run with AWR's Python 3.12
environment or install `pywin32` into the Python used by VS Code.

To inspect a known-good AWR template project without modifying it:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.example.json --inspect-template
```

The template path and selected EM structure names live under the config's
`template` section.

To export embedded data files from that template:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.example.json --export-template-data
```

To clone the known-good template project and swap in the cleaned GDS without
modifying the original `.emp`:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.example.json --template-swap
```

That writes a new AWR project and a before/after geometry summary:

```text
automation_runs/<run_id>/awr_project/qlro_awr_auto.emp
automation_runs/<run_id>/awr_project/template_swap_summary.json
```

The swap step now verifies that the saved run project is not byte-identical to
the template. If that check fails, the `.emp` on disk did not actually receive
the generated geometry and the run must not be used for analysis.

To run the EM simulation after the swap, add:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.example.json --template-swap --simulate-template
```

The simulation command may take a long time for the full-port template. The
swap-only command is the quick check that the template geometry replacement is
working before spending time on AXIEM. The default AWR config is intentionally
strict: if `EMStructure.Simulate()` refuses to submit, or if the EM structures
remain dirty after the solve, the pipeline stops instead of exporting stale
embedded template data.

To export the configured Touchstone files from an already-simulated saved
project without rerunning AXIEM:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.port_support_full_ports_rebuild.json --project-path .\automation_runs\qlro_port_support_full_ports_rebuild\awr_project\qlro_port_support_full_ports_rebuild_ff_manual.emp --export-configured-output-files
```

That output step writes the configured QLRO full-port files:

```text
BBOX                         -> Qubits_BBOX_Impedances.y10p
LE_Transmon_Cap              -> LE_Transmon_Caps.y12p
LE_Transmon_Bus_Coupling     -> LE_Transmon_Bus_Coupling_1.y11p
LE_Transmon_Readout_Coupling -> LE_Transmon_Readout_Coupling_1.y20p
Readout_resonators           -> LE_RR_Cap.y12p
```

Add `--simulate-output-files` to the export command only when you want AWR to
refresh the output measurements from the existing EM results before exporting.

For generated/manual EM projects without a template, `--execute` builds the AWR
project and `--run-simulation` forces the AXIEM submission even when the config
normally leaves `execute.run_simulation` disabled:

```powershell
python .\automation\run_awr_simulation.py --config .\automation\configs\awr_simulation.port_support_full_ports_rebuild.json --execute --run-simulation
```

The generated execution summary records the submit state, wait state, AWR dirty
state, and fresh AXIEM artifacts under:

```text
automation_runs/<run_id>/generated_awr_execution_summary.json
automation_runs/<run_id>/awr_project/TEMP/<project_name>/
automation_runs/<run_id>/awr_project/DATA_SETS/<project_name>/
```

If external Python cannot create an AWR COM server, use the in-process fallback:

1. Install the script:

   ```powershell
   python .\automation\install_awr_user_script.py
   ```

2. In AWR, choose `Tools > Scripting > Update Scripts`.
3. Run `Scripts > Automation > Run QLRO AWR Automation`.

This uses AWR's own Python interpreter, opens the configured template, swaps in
the generated cleaned GDS, optionally runs AXIEM, exports output files, and runs
the same windowed analysis. A simulation result should only be trusted when the
AXIEM scheduler log shows the relevant jobs ending with exit code `0`.
