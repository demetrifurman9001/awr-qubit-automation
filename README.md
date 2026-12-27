# Automating a 10-qubit layout in KLayout and Cadence AWR

Changing one readout resonator can move the next four. In this layout the generator places five resonators from each end of the feedline. Each start position depends on the widths and bend radii of the preceding routes. That makes a small edit to resonator 1 a useful test of the whole layout pipeline.

## Shortening one route

The goal was to shorten readout 1 by 10 µm while keeping the other nine lengths fixed. [The search](optimization/route_study.py) uses Gauss–Newton to vary two dimensions and rebuilds the chip for each trial. Its ten residuals come from the [layout generator’s route lengths](qrab%28SQUID%29/QLRO_bus_resonator_port_support.py), in µm.

| Readout 1 | Original | Fitted |
|---|---:|---:|
| Bend radius | 53.15 µm | 52.83 µm |
| Inductive coupling width | 255.00 µm | 255.32 µm |
| Estimated route length | 4,079.375 µm | 4,069.303 µm |

The two parameter changes cancel in the spacing calculation. The width increased by 0.32 µm and the radius decreased by the same amount. After rounding both inputs to 0.01 µm, the first route was **10.072 µm shorter**. The generator reported no length change for routes 2–10.

KLayout compared the two cleaned GDS files by taking the polygon difference in both directions. Only layer 5/0 changed. The AWR plans retained all 59 edge-port entries and 59 support patches. [Full result](optimization/route_result.json)

This checks the layout. Determining how the change affects readout frequency or linewidth requires an EM solve for each design.

## Reproduce the layout comparison

From the repository root on Windows with Python 3.12+ and KLayout installed, run

```powershell
python -m pip install -r automation/requirements.txt -r optimization/requirements.txt
python -m optimization.route_study --verify
```

Omit `--verify` to run only the geometry search. The verification step writes both layouts and plans under `automation_runs/` without opening AWR.

## AWR workflow

[The pipeline](automation/run_chip_simulation_pipeline.py) generates a DXF with maskLib, cleans it in KLayout, then passes the GDS and a port map from the same run to AWR. The port map carries edge coordinates and support rectangles so the AWR project can be rebuilt when a dimension changes.

An earlier AXIEM run covered 301 frequency points from 5 to 8 GHz. The run log recorded all 59 expected port entries, six extraction schematics and a completed EM solve. The export step failed to match the five expected data files. That run produced no usable before-and-after frequency comparison.

[Automation setup and troubleshooting](automation/README.md) · [Manual AWR workflow](automation/docs/awr_manual_workflow.ipynb) · [Coordinate mapping](automation/docs/klayout_awr_coordinate_map.md)

## Numerical methods

[The NumPy solvers](optimization/solvers.py) also support a four-target search over qubit frequency, readout frequency, dispersive shift and linewidth. To compare the two algorithms without an AWR license, run `python -m optimization.run`. It uses a synthetic response with a known solution. [Benchmark and AWR settings](optimization/README.md)

Run the [tests](tests/) with `python -m unittest discover -s tests`.
