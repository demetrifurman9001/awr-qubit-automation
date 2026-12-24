# KLayout To AWR Coordinate Map

This is the contract for making AWR ports and AWR-only metal patches depend on
layout geometry instead of hand-placed template coordinates.

## Goal

KLayout should be the source of truth for coordinates. AWR should only consume a
JSON map that says where to draw:

- AWR-only PEC metal rectangles on EM layer 3.
- Edge ports and their negative reference ports.

This keeps the full automation usable for future chip classes, not only the
current QLRO bus resonator.

## Current Status

The generated QLRO layout is centered correctly. The `FRAME` layer bbox is:

```json
{"x_min": -2500, "y_min": -2500, "x_max": 2500, "y_max": 2500}
```

The current generated `MARKERS` layer is empty, so the automation cannot yet
derive all port and metal patch positions from marker geometry by itself. The
coordinate-map plumbing is in place, but the layout generator still needs to
provide marker shapes or an explicit sidecar map.

## Preferred Future Geometry Contract

Every geometry generator should return or create a layout in one of these ways:

1. Emit marker rectangles/cells in the DXF/GDS.
2. Emit a sidecar AWR coordinate map JSON.

Marker rectangles are preferred because KLayout can verify them against the
actual exported layout.

## Port Map Schema

The KLayout step writes a JSON file shaped like this:

```json
{
  "schema": "photonicmatter.awr_port_map.v1",
  "units": "um",
  "coordinate_frame": "cell",
  "ports": [
    {
      "number": 1,
      "role": "leftmost qubit",
      "type": "edge",
      "layer": 3,
      "excitation_port": true,
      "relative_power_dbm": 0,
      "phase_deg": 0,
      "impedance_ohm": 50,
      "impedance_imag_ohm": 0,
      "deembed": true,
      "reference_plane_um": 0,
      "edge_segment_um": {"x1": 0, "y1": 0, "x2": 10, "y2": 0}
    }
  ],
  "metal_patches": [
    {
      "role": "leftmost qubit landing metal",
      "drawing_layer": "3_0",
      "em_layer": 3,
      "material": "PEC",
      "rectangle_um": {"x_um": -10, "y_um": -20, "width_um": 5, "height_um": 6}
    }
  ]
}
```

`coordinate_frame: "cell"` means these are KLayout layout coordinates. During
AWR template replacement, the automation adds the EM structure placement offset
before drawing ports or patches in AWR.

## Enabling The KLayout Map

In `automation/configs/qlro_to_klayout.example.json`, enable:

```json
"port_map": {
  "enabled": true,
  "output_json": "awr_port_map.json",
  "coordinate_frame": "cell"
}
```

For explicit smoke-test coordinates, use `metal_patches` and `ports`.

For real automation, use `marker_metal_patches` and `marker_ports` so KLayout
derives rectangles from marker-layer bounding boxes.

You can also derive a port directly from a generated patch:

```json
"ports_from_patches": [
  {
    "number": 1,
    "patch_name": "qubit_1_signal_patch",
    "edge": "bottom"
  },
  {
    "number": -1,
    "patch_name": "qubit_1_ground_patch",
    "edge": "top"
  }
]
```

This is the preferred pattern for the AWR-only landing metals: detect or define
the patch rectangle first, then attach the positive or negative edge port to a
specific patch edge.

## Enabling AWR Consumption

In `automation/configs/awr_simulation.example.json`, switch:

```json
"port_rebuild": {
  "enabled": true,
  "source": "klayout_port_map",
  "port_map_json": "layout/awr_port_map.json"
}
```

and:

```json
"metal_patch_source": {
  "enabled": true,
  "source": "klayout_port_map",
  "port_map_json": "layout/awr_port_map.json",
  "default_drawing_layer": "3_0"
}
```

The generated AWR stage also configures the active AWR layer mapping so drawing
layer `3_0` maps to `EM Layer=3` with material `Perfect Conductor`. This is the
API equivalent of setting the rectangle Properties dialog to EM layer 3.

## Single-Qubit Scope

For the current single-leftmost-qubit workflow, the active positive ports are:

```json
[1, 2, 3, 4, 5]
```

with negative reference ports included automatically:

- `1`: leftmost qubit.
- `2`: readout resonator for qubit 1.
- `3`: feedline left.
- `4`: feedline right.
- `5`: bus resonator.

For a full-chip run, the preferred AWR behavior is to consume every port in the
KLayout map instead of listing all port numbers by hand:

```json
"port_source": {
  "filter_to_simulation_scope": false
}
```

That only works once the KLayout map contains all candidate positive and
negative ports.

## AXIEM Port Flag Note

AWR edge ports created through the API initially came in with the `Auto` port
flag. AXIEM rejected that with:

```text
Finite-gap ports are ineligible for Auto setting.
```

The automation now treats the manual workflow's port `Type=None` setting as
`port.Flags = 0`. Keep `port_type: "None"` in the KLayout/AWR port defaults
unless a future manual workflow intentionally needs another AWR EM port flag.

## Debugging

Use the KLayout inspector to dump layer bboxes:

```powershell
python automation/inspect_klayout_layout.py `
  automation_runs/qlro_klayout_smoke/layout/qrab_SQUID_auto_CHIP_Draft.dxf `
  automation_runs/qlro_klayout_smoke/layout/raw_layout_inspection.json
```

The KLayout cleanup macro is now kept at:

```text
automation_runs/qlro_klayout_smoke/layout/clean_and_export.py
```

and its logs are:

```text
automation_runs/qlro_klayout_smoke/layout/clean_and_export.stdout.log
automation_runs/qlro_klayout_smoke/layout/clean_and_export.stderr.log
```
