# `run_qlro_to_klayout.py` Line-By-Line Notes

This file explains `automation/run_qlro_to_klayout.py` from the bare bones up.

The script has one job right now:

```text
choose or generate a layout file
    -> run KLayout cleanup
    -> write a cleaned GDS for AWR
```

The important design idea is that **geometry generation is now separate from KLayout cleanup**. QLRO is only one possible geometry source.

---

## Lines 1-10: Module Docstring

```python
"""Run the first slice of the chip automation pipeline.
...
"""
```

This top string is a module docstring. Python stores it as `__doc__`.

It explains the file at a high level:

```text
geometry source -> DXF/GDS layout -> KLayout-cleaned GDS
```

This matters because the runner no longer assumes every chip is a QLRO bus resonator. It can use:

- QLRO bus resonator generator
- an existing DXF/GDS file
- a future custom Python factory function

---

## Line 12: Future Annotations

```python
from __future__ import annotations
```

This delays evaluation of type hints.

Without this, Python may try to resolve type names immediately when the file loads. With it, type hints are kept more like strings until needed.

Why useful here:

- lets us write modern type hints cleanly
- avoids some circular-reference problems
- makes annotations cheaper at import time

Example:

```python
def f(x: Path | None) -> dict[str, Any]:
```

This syntax is cleaner with modern Python behavior.

---

## Lines 14-23: Imports

### Line 14

```python
import argparse
```

`argparse` is Python's standard command-line parser.

It lets the script support commands like:

```powershell
python .\automation\run_qlro_to_klayout.py --config ... --include-airbridges
```

Instead of manually inspecting `sys.argv`, we define named arguments and argparse validates them.

### Line 15

```python
import importlib.util
```

`importlib.util` lets us import a Python file by path.

This is needed for future custom design factories:

```json
"module_path": "my_designs/my_chip.py"
```

We cannot simply do:

```python
import my_designs.my_chip
```

because the module may not be installed as a package. `importlib.util.spec_from_file_location(...)` lets us load it directly from the filesystem.

### Line 16

```python
import json
```

`json` reads and writes JSON parameter/config files.

Used for:

- loading automation config
- loading QLRO parameter JSON
- writing run-specific parameter JSON copies

JSON becomes normal Python dictionaries/lists.

### Line 17

```python
import shutil
```

`shutil` handles higher-level file operations.

Used here for:

- `shutil.copy2(...)`: copy an existing DXF/GDS into the run folder
- `shutil.which(...)`: find an executable like `klayout`

### Line 18

```python
import subprocess
```

`subprocess` runs another program from Python.

Here it runs KLayout in batch mode:

```python
subprocess.run([klayout_exe, "-b", "-r", macro_path], check=True)
```

`check=True` means Python raises an error if KLayout exits with a nonzero status.

### Line 19

```python
import sys
```

`sys` exposes Python runtime internals.

Used here for:

- modifying `sys.path` so local `maskLib` imports work
- registering dynamically loaded modules in `sys.modules`

### Line 20

```python
import tempfile
```

`tempfile` creates temporary folders/files safely.

Used to create a temporary KLayout macro script:

```python
with tempfile.TemporaryDirectory(...) as tmp:
```

The temp folder is deleted automatically afterward.

### Line 21

```python
import types
```

`types` contains Python runtime type helpers.

Used here for:

```python
types.ModuleType(...)
```

That creates an empty module object into which we execute QLRO code.

### Line 22

```python
from pathlib import Path
```

`Path` is the modern way to work with filesystem paths.

Instead of string concatenation like:

```python
"folder" + "\\" + "file.gds"
```

we use:

```python
Path("folder") / "file.gds"
```

It is cleaner and safer.

### Line 23

```python
from typing import Any
```

`Any` is a type hint meaning "this value may be any Python type."

Used because JSON dictionaries can contain strings, numbers, booleans, nested dicts, lists, etc.

---

## Lines 26-27: Constants

### Line 26

```python
REPO_ROOT = Path(__file__).resolve().parents[1]
```

`__file__` is the path to this script.

If this file is:

```text
PhotonicMatter/automation/run_qlro_to_klayout.py
```

then:

```python
Path(__file__).resolve()
```

is the absolute path to the file.

`.parents[1]` moves two levels up:

```text
run_qlro_to_klayout.py -> automation -> PhotonicMatter
```

So `REPO_ROOT` becomes:

```text
<path-to-your-clone>\PhotonicMatter
```

### Line 27

```python
TEST_DATA_MARKER = "#### Test data for the class"
```

The QLRO files have executable test code at the bottom.

If we imported them normally, they would immediately generate chips as a side effect.

This marker tells the loader:

```text
execute only the code above this comment
```

That gives us access to the class definition without running the bottom script block.

---

## Lines 30-38: `deep_merge`

```python
def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
```

Defines a function that recursively merges dictionaries.

Why needed:

You may want to override only one nested JSON value:

```json
{
  "bus_resonator": {
    "capacitor_gap": 30
  }
}
```

without rewriting the whole JSON.

### Line 31

```python
"""Return a recursive copy of base updated with overrides."""
```

Short function docstring.

### Line 32

```python
merged = dict(base)
```

Makes a shallow copy of the base dictionary so the original is not mutated.

### Line 33

```python
for key, value in overrides.items():
```

Loops over every override entry.

### Lines 34-35

```python
if isinstance(value, dict) and isinstance(merged.get(key), dict):
    merged[key] = deep_merge(merged[key], value)
```

If both base and override values are dictionaries, merge them recursively.

Example:

```python
base["bus_resonator"] = {"gap": 20, "width": 100}
override["bus_resonator"] = {"gap": 25}
```

Result:

```python
{"gap": 25, "width": 100}
```

### Lines 36-37

```python
else:
    merged[key] = value
```

If it is not a nested dict, replace the value directly.

### Line 38

```python
return merged
```

Returns the merged copy.

---

## Lines 41-45: `repo_path`

```python
def repo_path(path_value: str | Path, *, base: Path | None = None) -> Path:
```

This normalizes paths from the config file.

Config paths are usually relative:

```json
"parameter_json": "qrab(SQUID)/QLRO_bus_resonator.json"
```

The script turns that into an absolute path.

### Line 42

```python
path = Path(path_value)
```

Converts a string into a `Path` object.

### Lines 43-44

```python
if path.is_absolute():
    return path
```

If the user already gave an absolute path, use it as-is.

### Line 45

```python
return (base or REPO_ROOT) / path
```

If relative, join it onto either:

- custom `base`, if supplied
- otherwise repo root

---

## Lines 48-50: `load_json`

```python
def load_json(path: Path) -> dict[str, Any]:
```

Reads a JSON file.

### Line 49

```python
with path.open("r", encoding="utf-8") as handle:
```

Opens the file for reading using UTF-8.

`with` ensures the file closes automatically.

### Line 50

```python
return json.load(handle)
```

Parses JSON text into Python objects.

---

## Lines 53-57: `write_json`

Writes JSON back to disk.

### Line 54

```python
path.parent.mkdir(parents=True, exist_ok=True)
```

Ensures the folder exists before writing.

`parents=True` creates missing parent folders.

`exist_ok=True` means "do not error if it already exists."

### Lines 55-57

```python
with path.open("w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2)
    handle.write("\n")
```

Writes pretty JSON with 2-space indentation and a trailing newline.

---

## Lines 60-74: `materialize_parameter_json`

This function takes a design parameter JSON and creates a run-specific copy.

That matters because optimization runs should not mutate your source config.

### Lines 61-65

The inputs are:

- `source_json`: original parameter file
- `overrides`: run-specific changes
- `run_dir`: where this run stores artifacts
- `output_name`: name of copied JSON

### Lines 67-68

If no source JSON is supplied, return `None`.

This supports future geometry factories that might not use JSON.

### Line 69

Loads the source JSON.

### Lines 70-71

Applies overrides if any exist.

### Line 72

Builds output path inside the run folder.

### Line 73

Writes the run-specific JSON.

### Line 74

Returns the path to that run-specific JSON.

---

## Lines 77-85: `load_module_from_path`

This is for future arbitrary chip generators.

If you create:

```text
my_designs/my_chip.py
```

with:

```python
def make_dxf_geometry(...):
```

this function can load it by path.

### Line 79

```python
spec = importlib.util.spec_from_file_location(module_name, module_path)
```

Creates an import specification from a file path.

### Lines 80-81

If the spec failed, raise a readable error.

### Line 82

```python
module = importlib.util.module_from_spec(spec)
```

Creates an empty module object.

### Line 83

```python
sys.modules[module_name] = module
```

Registers it in Python's module cache.

### Line 84

```python
spec.loader.exec_module(module)
```

Actually executes the file into that module object.

### Line 85

Returns the loaded module.

---

## Lines 88-95: `prepare_run`

Creates the folder structure for one automation run.

### Line 89

Reads `run_id` from config.

Default:

```text
qlro_klayout_run
```

### Line 90

Gets the `outputs` block from config.

### Line 91

Computes run root, usually:

```text
automation_runs
```

### Line 92

Combines run root and run ID:

```text
automation_runs/qlro_klayout_smoke
```

### Line 93

Creates layout folder:

```text
automation_runs/qlro_klayout_smoke/layout
```

### Line 94

Actually creates the folder.

### Line 95

Returns both paths in a small dictionary.

---

## Lines 98-105: `get_geometry_config`

This is a compatibility bridge.

New configs use:

```json
"geometry": {...}
```

Older configs had:

```json
"qlro": {...}
```

### Lines 100-101

If new geometry block exists, use it.

### Lines 102-105

Otherwise fabricate a geometry config that means:

```text
use QLRO bus resonator source
```

---

## Lines 108-117: `materialize_qlro_json`

QLRO-specific wrapper around `materialize_parameter_json`.

### Lines 109-111

Finds the original QLRO JSON.

Default:

```text
qrab(SQUID)/QLRO_bus_resonator.json
```

### Lines 112-117

Copies it into the run folder as:

```text
qlro_parameters.json
```

after applying any QLRO overrides.

---

## Lines 120-146: `load_qlro_module`

Loads a QLRO file safely.

This is special because QLRO files are not pure importable modules: they contain executable test code at the bottom.

### Line 121

Builds path to local `maskLib/src`.

### Lines 122-125

Adds `maskLib/src` and the QLRO folder to `sys.path`.

This makes imports like:

```python
import maskLib.MaskLib as m
```

work.

### Line 127

Reads QLRO Python file as text.

### Lines 128-132

If the marker is missing, refuse to proceed. This prevents accidental execution of the whole file.

### Line 133

Keeps only the source code above:

```python
#### Test data for the class
```

### Line 135

Creates an empty runtime module.

### Line 136

Sets its `__file__` for code that needs to know where it lives.

### Lines 137-138

Compiles and executes the trimmed QLRO code.

This defines classes and imports, but does not run the bottom test generation block.

### Lines 139-145

If `dxfwrite` is missing, gives a friendly install message.

### Line 146

Returns the loaded module.

---

## Lines 149-191: `generate_qlro_dxf`

This is the QLRO geometry adapter.

It turns:

```text
QLRO config + QLRO JSON
```

into:

```text
DXF file path
```

### Lines 152-154

Finds the QLRO source Python file.

Default fallback is original QLRO file, but the config currently points to `QLRO_bus_resonator_fixed.py`.

### Line 155

Loads the QLRO module safely.

### Lines 157-160

Reads configurable names:

- wafer name
- chip ID
- drawing layer
- class name

### Line 161

Gets the chip class object from the loaded module.

This means config can choose another class name later.

### Line 163

Builds output path prefix for `maskLib`.

### Lines 164-175

Creates a `maskLib.Wafer`.

This is the canvas/file container that QLRO uses to save DXF.

Important fields:

- wafer name determines file name
- output prefix determines folder
- chip dimensions are in microns
- `multiLayer=1` means layer names are preserved

### Line 176

Sets up DXF layers on the wafer.

### Line 177

Initializes the wafer object.

### Line 178

Adds dicing border geometry.

### Lines 180-185

Instantiates the chip class.

This is the moment where the QLRO chip geometry gets built.

### Line 186

Saves the chip into the wafer/DXF output.

### Line 188

Computes expected DXF file path.

### Lines 189-190

Checks that the DXF was actually created.

### Line 191

Returns the DXF path.

---

## Lines 194-210: `use_existing_layout`

This lets the pipeline accept an arbitrary layout file.

### Line 196

Reads `input_layout` from config.

### Lines 197-198

Requires that input path.

### Lines 200-202

Resolves path and checks it exists.

### Lines 204-205

If `copy_to_run_dir` is false, use the original file directly.

### Lines 207-209

Otherwise copy the file into this run's layout folder.

### Line 210

Returns the copied path.

---

## Lines 213-256: `call_geometry_factory`

This is the future custom design hook.

Your future chip generator can define:

```python
def make_dxf_geometry(parameter_json, output_dir, run_id, config, **kwargs):
    ...
    return "chip.dxf"
```

### Lines 217-219

Reads and requires `module_path`.

### Lines 221-224

Loads the module and gets the factory function.

### Lines 226-233

Optionally copies/materializes a parameter JSON for that custom design.

### Lines 235-241

Calls the factory function.

The function receives:

- `parameter_json`
- `output_dir`
- `run_id`
- full factory config
- extra `kwargs`

### Lines 243-244

If factory returns a dict, accept common keys:

- `layout_path`
- `dxf_path`
- `gds_path`

### Lines 245-248

Require that the factory returned something usable.

### Lines 250-253

Resolve the returned layout path.

Relative paths are first interpreted relative to the layout output folder.

### Lines 254-255

Verify the returned file exists.

### Line 256

Return that layout path.

---

## Lines 259-288: `make_dxf_geometry`

This is the main geometry dispatcher.

Despite the old name, it can return DXF or GDS.

### Lines 268-270

Gets geometry config, source type, and run ID.

### Lines 272-276

If source is QLRO, materialize QLRO JSON and generate QLRO DXF.

### Lines 278-280

If source is existing layout, return/copy that file.

### Lines 282-284

If source is Python factory, call the custom factory.

### Lines 286-288

Fail clearly for unknown source types.

---

## Lines 291-424: `build_klayout_macro`

This function writes a temporary Python script that KLayout runs.

Why generate a script?

KLayout has its own Python runtime with `pya`. Our normal Python process does not necessarily have `pya`.

So we write:

```text
temporary clean_and_export.py
```

and run:

```text
klayout_app.exe -b -r clean_and_export.py
```

### Lines 297-301

Reads and validates the first layer policy.

Allowed modes:

- `none`
- `keep`
- `remove`

### Lines 303-308

Reads and validates the final layer policy.

### Line 309

Reads airbridge config.

### Lines 311-423

This huge f-string is the actual KLayout Python macro.

Values from our automation config are baked into this macro as Python literals.

### Lines 313-323 inside macro

Defines:

- input file
- output GDS
- layer policies
- boolean operations
- airbridge settings
- flatten/delete-empty settings

### Lines 325-326 inside macro

Creates a KLayout `Layout` and reads the input DXF/GDS.

### Lines 328-329 inside macro

Flattens hierarchy if configured.

Flattening means nested cells/blocks get turned into geometry in the top cell.

### Lines 331-336 inside macro

Defines how a layer selector matches a KLayout layer.

Selector can be:

```json
{"name": "BUSMAIN"}
```

or:

```json
{"layer": 3, "datatype": 0}
```

### Lines 339-343 inside macro

Find an existing layer index matching a selector.

KLayout uses internal layer indices, not just layer names.

### Lines 346-352 inside macro

Find or create a layer.

Used for boolean output layers.

### Lines 355-364 inside macro

Apply a keep/remove policy to all layers.

This deletes helper layers like junction/undercut/wirebond pads.

### Lines 367-369 inside macro

Apply initial cleanup and optionally remove airbridge layers.

Default is remove `TETHER` and `BRIDGE`.

### Lines 371-373 inside macro

Get top cell and ensure it exists.

### Lines 375-405 inside macro

Run boolean operations.

For your current workflow:

```text
FRAME = FRAME - BUSMAIN
```

Line 394 is the actual subtract:

```python
result_region = target_region - tool_region
```

### Line 399 inside macro

Inserts boolean result back into output layer.

### Lines 402-404 inside macro

Deletes the tool layer if configured.

In our config, deletes old `BUSMAIN`.

### Line 407 inside macro

Applies any final layer policy.

### Lines 409-419 inside macro

Deletes empty layers.

### Lines 421-422 inside macro

Writes final GDS.

### Line 424

Writes the macro text to disk.

---

## Lines 427-445: `run_klayout`

Runs KLayout on the layout file.

### Line 433

Chooses executable from CLI or config.

### Line 434

Uses `shutil.which` to resolve executable if it is on PATH.

### Lines 436-442

Creates temp folder, writes macro, runs KLayout.

### Lines 443-444

Verifies output GDS exists.

### Line 445

Returns cleaned GDS path.

---

## Lines 448-479: `parse_args`

Defines command-line interface.

### Lines 449-451

Creates argument parser and description.

### Line 452

Requires `--config`.

### Lines 453-457

`--only-generate-dxf` stops before KLayout cleanup.

Name is historical; it now means "only produce/select geometry."

### Lines 458-463

`--geometry-source` overrides config.

Choices:

- `qlro_bus_resonator`
- `existing_layout`
- `python_factory`

### Lines 464-468

`--input-layout` lets you use an existing DXF/GDS without editing JSON.

### Lines 469-473

`--klayout-exe` lets you point to KLayout if not on PATH.

### Lines 474-478

`--include-airbridges` keeps `TETHER` and `BRIDGE`.

### Line 479

Returns parsed args.

---

## Lines 482-509: `main`

This is the actual script flow.

### Line 483

Parse command-line args.

### Line 484

Resolve config path.

### Line 485

Load config JSON.

### Lines 486-487

If CLI specified geometry source, override config.

### Lines 488-491

If CLI specified input layout, force existing-layout mode.

### Line 493

Prepare run folders.

### Lines 494-495

Extract run/layout paths.

### Line 497

Generate or select geometry.

This is the new abstraction boundary.

### Line 498

Print chosen layout path.

### Line 500

Read KLayout config.

### Lines 501-502

Apply airbridge CLI override.

### Lines 503-504

If only geometry was requested, stop here.

### Line 506

Build output GDS path.

### Line 507

Run KLayout cleanup.

### Line 508

Print cleaned GDS path.

### Line 509

Return success code.

---

## Lines 512-513: Script Entry Point

```python
if __name__ == "__main__":
    raise SystemExit(main())
```

This means:

- if imported as a module, do not run automatically
- if executed as a script, run `main()`

`SystemExit(main())` makes the process exit with the return code from `main`.

---

# Config Explanation

File:

```text
automation/configs/qlro_to_klayout.example.json
```

## Lines 1-2

Open JSON object and set:

```json
"run_id": "qlro_klayout_smoke"
```

This decides output folder:

```text
automation_runs/qlro_klayout_smoke
```

## Lines 3-25: Geometry Source

This says current design source is QLRO.

Line 4:

```json
"source": "qlro_bus_resonator"
```

Lines 5-24 are QLRO settings.

Line 6 points to the Python file.

Line 7 picks the class name.

Line 8 picks the parameter JSON.

Lines 9-15 define chip/wafer settings.

Lines 16-22 define maskLib layers.

Line 23 is where future optimization overrides can go.

## Lines 26-29: Outputs

Run artifacts go under:

```text
automation_runs/<run_id>/layout
```

## Lines 30-67: KLayout Cleanup

Line 31 enables KLayout.

Line 32 says executable is `klayout` unless CLI provides a path.

Line 33 flattens hierarchy.

Line 34 deletes empty layers.

Lines 35-41 define airbridge policy.

Lines 42-50 delete helper fabrication layers.

Lines 51-60 do:

```text
FRAME = FRAME - BUSMAIN
```

Lines 61-66 delete remaining old BUSMAIN.

---

# How Future Designs Plug In

Create:

```python
def make_dxf_geometry(parameter_json, output_dir, run_id, config, **kwargs):
    ...
    return "my_chip.dxf"
```

Then config:

```json
"geometry": {
  "source": "python_factory",
  "factory": {
    "module_path": "my_designs/my_chip.py",
    "function_name": "make_dxf_geometry",
    "parameter_json": "my_designs/my_chip.json"
  }
}
```

The KLayout cleanup does not care where the layout came from.
