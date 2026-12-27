"""Run the first slice of the chip automation pipeline.

Implemented stage:

    geometry source -> DXF/GDS layout -> KLayout-cleaned GDS

The default geometry source is the QLRO bus resonator generator, but KLayout
cleanup also accepts an existing layout file or a custom Python factory
function. This keeps the AWR-facing cleanup path independent of the chip class.
"""

from __future__ import annotations
import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
#gives the absolute filepath for a given file i.e if __file__=PhotonicMatter/automation/run_qlro_to_klayout.py, path(__file__).resolve returns the path indicator and parents[1] will go two directory levels up i.e PhotonicMatter
TEST_DATA_MARKER = "#### Test data for the class"


def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
#recursively merges dictionaries 
    """Return a recursive copy of base updated with overrides."""
    merged = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def repo_path(path_value: str | Path, *, base: Path | None = None) -> Path:
#turns a path into an absolute path
    path = Path(path_value)
    if path.is_absolute():
        return path
    return (base or REPO_ROOT) / path


def load_json(path: Path) -> dict[str, Any]:
#reads a json file and returns a python dictionary
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, data: dict[str, Any]) -> None:
#Writes JSON back on to disk after making a directory if not existant 
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")


def materialize_parameter_json(
    source_json: Path | None,
    overrides: dict[str, Any],
    run_dir: Path,
    output_name: str,
) -> Path | None:
    """Copy a parameter JSON into the run folder after applying overrides."""
#Takes in a design parameter JSON and creates/returns a run specific copy so source config is not mutated after runs
    if source_json is None:
        return None #Supports future geometry factotires that may not use JSON

    params = load_json(source_json)
    if overrides:
        params = deep_merge(params, overrides)
    run_json = run_dir / output_name
    write_json(run_json, params)
    return run_json


def load_module_from_path(module_path: Path, module_name: str) -> types.ModuleType:
    """Load a normal Python module from an arbitrary file path."""
#allows for future modules to be supported that are NOT the QLRO bus reonator generator
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load Python module from {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module #imports the module and returns it so that it can be used in the current script
'''the module is later accessed in the make_dxf_geometry function using
    #module = load_module_from_path(factory_py)
    #factory = getattr(module, function_name)
    #layout_path = factory(...) 
as the getattr call will find the function name within the module for chip generation while factory(...) will call it'''

def prepare_run(config_path: Path, config: dict[str, Any]) -> dict[str, Path]:
#creates a run directory and a layout subdirectory for the current run, returning their paths
    run_id = config.get("run_id", "qlro_klayout_run")
    outputs = config.get("outputs", {})
    run_root = repo_path(outputs.get("run_root", "automation_runs"))
    run_dir = run_root / run_id
    layout_dir = run_dir / outputs.get("layout_subdir", "layout")
    layout_dir.mkdir(parents=True, exist_ok=True)
    return {"run_dir": run_dir, "layout_dir": layout_dir}


def get_geometry_config(config: dict[str, Any]) -> dict[str, Any]:
#returns the geometry source configs for new modules if they dont rely on QLRO
    if "geometry" in config:
        return config["geometry"]
    return {
        "source": "qlro_bus_resonator",
        "qlro": config.get("qlro", {}),
    }


def materialize_qlro_json(qlro_config: dict[str, Any], run_dir: Path) -> Path:
#Finds the original QLRO JSON and relies on materialize_parameter_json to create/return a run specific copy
    source_json = repo_path(
        qlro_config.get("parameter_json", "qrab(SQUID)/QLRO_bus_resonator.json")
    )
    return materialize_parameter_json(
        source_json,
        qlro_config.get("parameter_overrides", {}),
        run_dir,
        "qlro_parameters.json",
    )


def load_qlro_module(source_py: Path) -> types.ModuleType:
#Loads a QLRO file safely
    masklib_src = REPO_ROOT / "maskLib" / "src"
    for extra in (masklib_src, source_py.parent):
        extra_str = str(extra)
        if extra_str not in sys.path:
            sys.path.insert(0, extra_str)

    source = source_py.read_text(encoding="utf-8")
    if TEST_DATA_MARKER not in source: #prevents execution of the file if the marker is missing as the files has execuatable test code at the bottom
        raise RuntimeError(
            f"Could not find test-data marker in {source_py}; refusing to import "
            "the full file because it may generate output as a side effect."
        )
    source = source.split(TEST_DATA_MARKER, 1)[0] #keeps only the source code above ###Test data for the class

    module = types.ModuleType("qlro_bus_resonator_runtime") 
    module.__file__ = str(source_py)
    try: #compiles and executes the trimmed QLRO code
        exec(compile(source, str(source_py), "exec"), module.__dict__)
    except ModuleNotFoundError as exc:
        if exc.name == "dxfwrite":
            raise RuntimeError(
                "The QLRO generator needs the Python package 'dxfwrite'. "
                "Install it with: python -m pip install -r .\\automation\\requirements.txt"
            ) from exc
        raise
    return module


def generate_qlro_dxf(
    qlro_config: dict[str, Any], layout_dir: Path, qlro_json: Path
) -> Path:
#runs the QLRO generator and builds a dxf file path using the specific qlro config and run specific json
    source_py = repo_path(
        qlro_config.get("source_py", "qrab(SQUID)/QLRO_bus_resonator.py")
    )
    module = load_qlro_module(source_py)

    wafer_name = qlro_config.get("wafer_name", "qrab_SQUID_auto")
    chip_id = qlro_config.get("chip_id", "Draft")
    layer = qlro_config.get("layer", "BUSMAIN")
    class_name = qlro_config.get("class_name", "QLRO_bus_resonator")
    chip_class = getattr(module, class_name)

    output_prefix = str(layout_dir) + "\\"
    wafer = module.m.Wafer(
        wafer_name,
        output_prefix,
        qlro_config.get("chip_width_um", 5000),
        qlro_config.get("chip_height_um", 5000),
        padding=qlro_config.get("padding_um", 2500),
        waferDiameter=module.m.waferDiameters["2in"],
        sawWidth=qlro_config.get("saw_width_um", 200),
        frame=1,
        solid=0,
        multiLayer=1,
    )
    wafer.SetupLayers(qlro_config.get("layers", [["BASEMETAL", 4], ["BUSMAIN", 3]]))
    wafer.init()
    wafer.DicingBorder()

    chip = chip_class(
        wafer=wafer,
        chipID=chip_id,
        layer=layer,
        jsonLoc=str(qlro_json),
    )
    chip.save(wafer, drawCopyDXF=True, dicingBorder=False, center=True)

    # Keep the generator's routing estimates separate from simulated observables.
    lengths = getattr(chip, "readout_resonators", None)
    if isinstance(lengths, dict) and lengths and all(isinstance(v, (int, float)) for v in lengths.values()):
        write_json(layout_dir / "readout_lengths_um.json", lengths)

    dxf_path = layout_dir / f"{wafer_name}_CHIP_{chip_id}.dxf"
    if not dxf_path.exists():
        raise FileNotFoundError(f"Expected DXF was not created: {dxf_path}")
    awr_port_map = getattr(chip, "awr_port_map", None)
    if awr_port_map:
        port_map_path = layout_dir / "awr_port_map_source.json"
        awr_port_map["source_dxf"] = str(dxf_path)
        write_json(port_map_path, awr_port_map)
        print("Generated MaskLib AWR port map:", port_map_path)
    return dxf_path


def use_existing_layout(existing_config: dict[str, Any], layout_dir: Path) -> Path:
    #Return a DXF/GDS path supplied by the user, optionally copied into the run
    input_value = existing_config.get("input_layout")
    if input_value is None:
        raise ValueError("geometry.existing_layout.input_layout is required.")

    input_layout = repo_path(input_value)
    if not input_layout.exists():
        raise FileNotFoundError(f"Input layout does not exist: {input_layout}")

    if not existing_config.get("copy_to_run_dir", True):
        return input_layout

    copied_layout = layout_dir / input_layout.name
    if input_layout.resolve() != copied_layout.resolve():
        shutil.copy2(input_layout, copied_layout)
    return copied_layout


def call_geometry_factory(
    factory_config: dict[str, Any], run_dir: Path, layout_dir: Path, run_id: str
) -> Path:
#Future proof dxf builder that will call a user-supplied function that creates a layout file and returns its path
    module_path_value = factory_config.get("module_path") 
    if module_path_value is None:
        raise ValueError("geometry.factory.module_path is required.")

    module_path = repo_path(module_path_value)
    function_name = factory_config.get("function_name", "make_dxf_geometry")#finds the function name in the given confid for making chip geometry
    module = load_module_from_path(module_path, f"geometry_factory_{run_id}")
    factory = getattr(module, function_name) #aliases the function in the module itself

    source_json_value = factory_config.get("parameter_json")
    source_json = repo_path(source_json_value) if source_json_value is not None else None
    parameter_json = materialize_parameter_json(
        source_json,
        factory_config.get("parameter_overrides", {}),
        run_dir,
        factory_config.get("run_parameter_json", "geometry_parameters.json"),
    )

    result = factory(
        parameter_json=str(parameter_json) if parameter_json is not None else None,
        output_dir=str(layout_dir),
        run_id=run_id,
        config=factory_config,
        **factory_config.get("kwargs", {}),
    )
    #this block interprets the return value of the factory function, which can be a path or a dict containing a path
    if isinstance(result, dict):
        result = result.get("layout_path") or result.get("dxf_path") or result.get("gds_path")
    if result is None:
        raise RuntimeError(
            f"{module_path}:{function_name} must return a layout path or a dict containing layout_path."
        )

    layout_path = Path(result)
    if not layout_path.is_absolute():
        layout_candidate = layout_dir / layout_path
        layout_path = layout_candidate if layout_candidate.exists() else repo_path(layout_path)
    if not layout_path.exists():
        raise FileNotFoundError(f"Geometry factory returned a missing layout: {layout_path}")
    return layout_path


def make_dxf_geometry(
    config: dict[str, Any], run_dir: Path, layout_dir: Path
) -> Path:
#takes the run id and layout id from their directories and returns a path to the dxf/gds file that Klayout will read based on the config
    """Create or select the layout file that KLayout will clean.

    Despite the historical name, the returned layout may be a DXF or a GDS.
    KLayout is the next stage, so the only contract is "return a readable layout
    file path."
    """
    geometry = get_geometry_config(config)
    source = geometry.get("source", "qlro_bus_resonator").lower()
    run_id = config.get("run_id", "qlro_klayout_run")

    if source in {"qlro", "qlro_bus_resonator"}: #if the source is in qlro, make the qlro dxf
        qlro_config = geometry.get("qlro", config.get("qlro", {}))
        qlro_json = materialize_qlro_json(qlro_config, run_dir)
        print("Using QLRO parameter JSON:", qlro_json)
        return generate_qlro_dxf(qlro_config, layout_dir, qlro_json)

    if source in {"existing", "existing_layout", "layout_file"}: #if the source is an existing layout return/copy that file
        existing_config = geometry.get("existing_layout", geometry)
        return use_existing_layout(existing_config, layout_dir)

    if source in {"factory", "factory_function", "python_factory", "python_class"}: #if the source is a python chip generating factory, call that custom factory
        factory_config = geometry.get("factory", geometry.get("python_factory", geometry))
        return call_geometry_factory(factory_config, run_dir, layout_dir, run_id)

    raise ValueError(
        "geometry.source must be one of: qlro_bus_resonator, existing_layout, python_factory"
    ) #raise an error for unknown or eroneous source types


def build_klayout_macro(
    input_layout: Path,
    output_gds: Path,
    klayout_config: dict[str, Any],
    port_map_json: Path | None,
    macro_path: Path,
) -> None:
#Writes a temporary Python script that Klayout runs as Klayout has its own runtime enviornment with 'pya' which normal python proceesses may not have
    policy = klayout_config.get("layer_policy", {"mode": "none", "layers": []})
    mode = policy.get("mode", "none").lower()
    layers = policy.get("layers", [])
    if mode not in {"none", "keep", "remove"}:
        raise ValueError("klayout.layer_policy.mode must be one of: none, keep, remove")

    final_policy = klayout_config.get("final_layer_policy", {"mode": "none", "layers": []})
    final_mode = final_policy.get("mode", "none").lower()
    if final_mode not in {"none", "keep", "remove"}:
        raise ValueError(
            "klayout.final_layer_policy.mode must be one of: none, keep, remove"
        )
    airbridge_config = klayout_config.get("airbridges", {}) #reads airbridge congif for klayout
    port_map_config = klayout_config.get("port_map", {})

    macro = f'''import json
import pya

input_layout = r{str(input_layout)!r}
output_gds = r{str(output_gds)!r}
port_map_output_json = {str(port_map_json or "")!r}
policy_mode = {mode!r}
policy_layers = {layers!r}
boolean_operations = {klayout_config.get("boolean_operations", [])!r}
polygon_breaks = {klayout_config.get("polygon_breaks", [])!r}
final_policy_mode = {final_mode!r}
final_policy_layers = {final_policy.get("layers", [])!r}
airbridge_include_in_awr = {bool(airbridge_config.get("include_in_awr", False))!r}
airbridge_layers = {airbridge_config.get("layers", [{"name": "TETHER"}, {"name": "BRIDGE"}])!r}
flatten = {bool(klayout_config.get("flatten", True))!r}
delete_empty_layers = {bool(klayout_config.get("delete_empty_layers", True))!r}
port_map_config = {port_map_config!r}

ly = pya.Layout() 
ly.read(input_layout) 

if flatten and ly.top_cell() is not None:
    ly.flatten(ly.top_cell(), -1, True)

top = ly.top_cell()
if top is None:
    raise RuntimeError("Layout has no top cell after reading " + input_layout)

def selector_matches(info, selector):
    if "name" in selector:
        return info.name == str(selector["name"])
    if "layer" in selector:
        return info.layer == int(selector["layer"]) and info.datatype == int(selector.get("datatype", 0))
    raise RuntimeError("Layer selector must contain 'name' or 'layer': " + str(selector))


def find_existing_layer(selector):
    for layer_index in list(ly.layer_indexes()):
        if selector_matches(ly.get_info(layer_index), selector):
            return layer_index
    return None


def find_or_create_layer(selector):
    existing = find_existing_layer(selector)
    if existing is not None:
        return existing
    if "name" in selector:
        return ly.layer(pya.LayerInfo(str(selector["name"])))
    return ly.layer(int(selector["layer"]), int(selector.get("datatype", 0)))


def bbox_to_um(box):
    return {{
        "x_min": box.left * ly.dbu,
        "y_min": box.bottom * ly.dbu,
        "x_max": box.right * ly.dbu,
        "y_max": box.top * ly.dbu,
        "x_center": (box.left + box.right) * ly.dbu / 2,
        "y_center": (box.bottom + box.top) * ly.dbu / 2,
    }}


def segment_from_bbox(bbox, edge):
    edge_name = str(edge or "bottom").lower()
    if edge_name == "bottom":
        return {{"x1": bbox["x_min"], "y1": bbox["y_min"], "x2": bbox["x_max"], "y2": bbox["y_min"]}}
    if edge_name == "top":
        return {{"x1": bbox["x_min"], "y1": bbox["y_max"], "x2": bbox["x_max"], "y2": bbox["y_max"]}}
    if edge_name == "left":
        return {{"x1": bbox["x_min"], "y1": bbox["y_min"], "x2": bbox["x_min"], "y2": bbox["y_max"]}}
    if edge_name == "right":
        return {{"x1": bbox["x_max"], "y1": bbox["y_min"], "x2": bbox["x_max"], "y2": bbox["y_max"]}}
    if edge_name == "center_horizontal":
        return {{"x1": bbox["x_min"], "y1": bbox["y_center"], "x2": bbox["x_max"], "y2": bbox["y_center"]}}
    if edge_name == "center_vertical":
        return {{"x1": bbox["x_center"], "y1": bbox["y_min"], "x2": bbox["x_center"], "y2": bbox["y_max"]}}
    raise RuntimeError("Unsupported port marker edge: " + str(edge))


def rectangle_from_bbox(bbox, config):
    width = float(config.get("width_um", bbox["x_max"] - bbox["x_min"]))
    height = float(config.get("height_um", bbox["y_max"] - bbox["y_min"]))
    anchor = str(config.get("anchor", "center")).lower()
    if anchor == "center":
        x = bbox["x_center"] - width / 2
        y = bbox["y_center"] - height / 2
    elif anchor == "lower_left":
        x = bbox["x_min"]
        y = bbox["y_min"]
    elif anchor == "upper_left":
        x = bbox["x_min"]
        y = bbox["y_max"] - height
    elif anchor == "lower_right":
        x = bbox["x_max"] - width
        y = bbox["y_min"]
    elif anchor == "upper_right":
        x = bbox["x_max"] - width
        y = bbox["y_max"] - height
    else:
        raise RuntimeError("Unsupported patch anchor: " + str(anchor))
    return {{
        "x_um": x + float(config.get("dx_um", 0)),
        "y_um": y + float(config.get("dy_um", 0)),
        "width_um": width,
        "height_um": height,
    }}


def rectangle_edge_segment(rectangle, edge):
    edge_name = str(edge or "bottom").lower()
    x_min = float(rectangle["x_um"])
    y_min = float(rectangle["y_um"])
    x_max = x_min + float(rectangle["width_um"])
    y_max = y_min + float(rectangle["height_um"])
    x_center = (x_min + x_max) / 2
    y_center = (y_min + y_max) / 2
    if edge_name == "bottom":
        return {{"x1": x_min, "y1": y_min, "x2": x_max, "y2": y_min}}
    if edge_name == "top":
        return {{"x1": x_min, "y1": y_max, "x2": x_max, "y2": y_max}}
    if edge_name == "left":
        return {{"x1": x_min, "y1": y_min, "x2": x_min, "y2": y_max}}
    if edge_name == "right":
        return {{"x1": x_max, "y1": y_min, "x2": x_max, "y2": y_max}}
    if edge_name == "center_horizontal":
        return {{"x1": x_min, "y1": y_center, "x2": x_max, "y2": y_center}}
    if edge_name == "center_vertical":
        return {{"x1": x_center, "y1": y_min, "x2": x_center, "y2": y_max}}
    raise RuntimeError("Unsupported port patch edge: " + str(edge))


def template_value(template, index, bbox):
    text = str(template or "")
    text = text.replace("$index", str(index))
    text = text.replace(chr(123) + "index" + chr(125), str(index))
    text = text.replace("$x_center", str(round(float(bbox["x_center"]), 6)))
    text = text.replace("$y_center", str(round(float(bbox["y_center"]), 6)))
    return text


def apply_metal_patch_defaults(item):
    item.setdefault("drawing_layer", port_map_config.get("default_drawing_layer", "EM_LAYER_3"))
    item.setdefault("em_layer", int(port_map_config.get("default_layer", 3)))
    item.setdefault("material", "PEC")
    return item


def apply_port_defaults(item):
    defaults = dict(port_map_config.get("port_defaults", {{}}))
    if "impedance_real_ohm" in item and "impedance_ohm" not in item:
        item["impedance_ohm"] = item["impedance_real_ohm"]
    if "ref_plane_distance_um" in item and "reference_plane_um" not in item:
        item["reference_plane_um"] = item["ref_plane_distance_um"]
    item.setdefault("type", defaults.get("type", "edge"))
    item.setdefault("port_type", defaults.get("port_type", "None"))
    item.setdefault("layer", int(item.get("em_layer", defaults.get("layer", port_map_config.get("default_layer", 3)))))
    item.setdefault("excitation_port", defaults.get("excitation_port", True))
    item.setdefault("relative_power_dbm", defaults.get("relative_power_dbm", 0))
    item.setdefault("phase_deg", defaults.get("phase_deg", 0))
    item.setdefault("impedance_ohm", defaults.get("impedance_ohm", defaults.get("impedance_real_ohm", 50)))
    item.setdefault("impedance_imag_ohm", defaults.get("impedance_imag_ohm", defaults.get("impedance_imaginary_ohm", 0)))
    item.setdefault("deembed", defaults.get("deembed", True))
    item.setdefault("reference_plane_um", defaults.get("reference_plane_um", defaults.get("ref_plane_distance_um", 0)))
    return item


def find_patch_reference(port_map, port_config):
    if "patch_index" in port_config:
        index = int(port_config["patch_index"])
        if index < 0:
            index = len(port_map["metal_patches"]) + index
        if index < 0 or index >= len(port_map["metal_patches"]):
            raise RuntimeError("ports_from_patches patch_index out of range: " + str(port_config))
        return port_map["metal_patches"][index]
    if "patch_name" in port_config:
        target = str(port_config["patch_name"])
        for patch in port_map["metal_patches"]:
            if str(patch.get("name", "")) == target:
                return patch
        raise RuntimeError("ports_from_patches patch_name not found: " + target)
    if "patch_role" in port_config:
        target = str(port_config["patch_role"])
        matches = [patch for patch in port_map["metal_patches"] if str(patch.get("role", "")) == target]
        match_index = int(port_config.get("patch_role_index", 0))
        if match_index < 0:
            match_index = len(matches) + match_index
        if match_index < 0 or match_index >= len(matches):
            raise RuntimeError("ports_from_patches patch_role not found/index out of range: " + str(port_config))
        return matches[match_index]
    raise RuntimeError("ports_from_patches needs patch_index, patch_name, or patch_role: " + str(port_config))


def sorted_marker_boxes(layer_index, sort_order):
    boxes = []
    for shape in top.shapes(layer_index).each():
        box = shape.bbox()
        if not box.empty():
            boxes.append(bbox_to_um(box))
    order = str(sort_order or "x_then_y").lower()
    if order == "y_then_x":
        boxes.sort(key=lambda box: (box["y_center"], box["x_center"]))
    elif order == "x_desc_then_y":
        boxes.sort(key=lambda box: (-box["x_center"], box["y_center"]))
    elif order == "y_desc_then_x":
        boxes.sort(key=lambda box: (-box["y_center"], box["x_center"]))
    else:
        boxes.sort(key=lambda box: (box["x_center"], box["y_center"]))
    return boxes


def build_port_map():
    if not port_map_output_json or not port_map_config.get("enabled", False):
        return

    port_map = {{
        "schema": "photonicmatter.awr_port_map.v1",
        "units": "um",
        "source_layout": input_layout,
        "cleaned_gds": output_gds,
        "coordinate_frame": port_map_config.get("coordinate_frame", "cell"),
        "ports": [],
        "metal_patches": [],
        "warnings": [],
    }}

    for patch in port_map_config.get("metal_patches", []):
        item = dict(patch)
        if "rectangle_um" not in item:
            if all(key in item for key in ("x_um", "y_um", "width_um", "height_um")):
                item["rectangle_um"] = {{
                    "x_um": item.pop("x_um"),
                    "y_um": item.pop("y_um"),
                    "width_um": item.pop("width_um"),
                    "height_um": item.pop("height_um"),
                }}
            else:
                raise RuntimeError("Explicit metal patch is missing rectangle_um: " + str(patch))
        port_map["metal_patches"].append(apply_metal_patch_defaults(item))

    for marker in port_map_config.get("marker_metal_patches", []):
        marker_layer = marker.get("marker_layer") or marker.get("layer_selector")
        if marker_layer is None:
            raise RuntimeError("Marker metal patch is missing marker_layer: " + str(marker))
        marker_idx = find_existing_layer(marker_layer)
        if marker_idx is None:
            if marker.get("optional", False):
                port_map["warnings"].append("Optional metal patch marker layer missing: " + str(marker_layer))
                continue
            raise RuntimeError("Metal patch marker layer not found: " + str(marker_layer))
        boxes = sorted_marker_boxes(marker_idx, marker.get("sort_order", port_map_config.get("marker_sort_order", "x_then_y")))
        if not boxes:
            if marker.get("optional", False):
                port_map["warnings"].append("Optional metal patch marker layer is empty: " + str(marker_layer))
                continue
            raise RuntimeError("Metal patch marker layer is empty: " + str(marker_layer))
        if marker.get("all_shapes", False):
            selected = list(enumerate(boxes))
        else:
            shape_index = int(marker.get("shape_index", 0))
            if shape_index >= len(boxes):
                raise RuntimeError("Metal patch marker shape_index out of range: " + str(marker))
            selected = [(shape_index, boxes[shape_index])]
        for shape_index, bbox in selected:
            role = marker.get("role", "")
            name = marker.get("name", "")
            if marker.get("role_template"):
                role = template_value(marker["role_template"], shape_index, bbox)
            if marker.get("name_template"):
                name = template_value(marker["name_template"], shape_index, bbox)
            item = {{
                "role": role,
                "name": name,
                "drawing_layer": marker.get("drawing_layer", port_map_config.get("default_drawing_layer", "EM_LAYER_3")),
                "em_layer": int(marker.get("em_layer", marker.get("layer", port_map_config.get("default_layer", 3)))),
                "material": marker.get("material", "PEC"),
                "rectangle_um": rectangle_from_bbox(bbox, marker),
                "marker_bbox_um": bbox,
                "marker_layer": marker_layer,
                "shape_index": shape_index,
            }}
            port_map["metal_patches"].append(apply_metal_patch_defaults(item))

    for port in port_map_config.get("ports", []):
        item = dict(port)
        if "edge_um" in item and "edge_segment_um" not in item:
            edge = item["edge_um"]
            item["edge_segment_um"] = {{
                "x1": edge[0][0],
                "y1": edge[0][1],
                "x2": edge[1][0],
                "y2": edge[1][1],
            }}
        if "edge_segment_um" not in item:
            raise RuntimeError("Explicit port is missing edge_segment_um: " + str(port))
        port_map["ports"].append(apply_port_defaults(item))

    for marker in port_map_config.get("marker_ports", []):
        marker_layer = marker.get("marker_layer") or marker.get("layer_selector")
        if marker_layer is None:
            raise RuntimeError("Marker port is missing marker_layer: " + str(marker))
        marker_idx = find_existing_layer(marker_layer)
        if marker_idx is None:
            if marker.get("optional", False):
                port_map["warnings"].append("Optional marker layer missing: " + str(marker_layer))
                continue
            raise RuntimeError("Port marker layer not found: " + str(marker_layer))

        boxes = sorted_marker_boxes(marker_idx, marker.get("sort_order", port_map_config.get("marker_sort_order", "x_then_y")))
        shape_index = int(marker.get("shape_index", 0))
        if not boxes:
            if marker.get("optional", False):
                port_map["warnings"].append("Optional marker layer is empty: " + str(marker_layer))
                continue
            raise RuntimeError("Port marker layer is empty: " + str(marker_layer))
        if shape_index >= len(boxes):
            raise RuntimeError("Port marker shape_index out of range: " + str(marker))
        bbox = boxes[shape_index]
        item = {{
            "number": int(marker["number"]),
            "type": "edge",
            "role": marker.get("role", ""),
            "layer": int(marker.get("em_layer", marker.get("layer", port_map_config.get("default_layer", 3)))),
            "edge_segment_um": segment_from_bbox(bbox, marker.get("edge", "bottom")),
            "marker_bbox_um": bbox,
            "marker_layer": marker_layer,
        }}
        port_map["ports"].append(apply_port_defaults(item))

    for port in port_map_config.get("ports_from_patches", []):
        patch = find_patch_reference(port_map, port)
        rectangle = patch.get("rectangle_um")
        if rectangle is None:
            raise RuntimeError("Referenced patch is missing rectangle_um: " + str(patch))
        item = dict(port)
        item["edge_segment_um"] = rectangle_edge_segment(rectangle, item.get("edge", "bottom"))
        item.setdefault("role", patch.get("role", ""))
        item.setdefault("patch_name", patch.get("name", ""))
        item.setdefault("layer", int(item.get("em_layer", patch.get("em_layer", port_map_config.get("default_layer", 3)))))
        item.setdefault("drawing_layer", patch.get("drawing_layer", port_map_config.get("default_drawing_layer", "EM_LAYER_3")))
        item.setdefault("material", patch.get("material", "PEC"))
        item["source_patch_rectangle_um"] = rectangle
        port_map["ports"].append(apply_port_defaults(item))

    if port_map_config.get("require_ports", False) and not port_map["ports"]:
        raise RuntimeError("Port map requested but no ports were written.")

    with open(port_map_output_json, "w", encoding="utf-8") as handle:
        json.dump(port_map, handle, indent=2)
        handle.write("\\n")
    print("Wrote port map:", port_map_output_json)


def apply_layer_policy(policy_name, mode, selectors):
    if mode == "none":
        return
    for layer_index in list(ly.layer_indexes()):
        info = ly.get_info(layer_index)
        matched = any(selector_matches(info, selector) for selector in selectors)
        should_delete = (mode == "keep" and not matched) or (mode == "remove" and matched)
        if should_delete:
            print("Deleting layer from " + policy_name + ":", info.to_s())
            ly.delete_layer(layer_index)


def apply_polygon_breaks():
    for break_config in polygon_breaks:
        if not break_config.get("enabled", True):
            continue
        selector = break_config.get("layer") or break_config.get("layer_selector")
        if selector is None:
            raise RuntimeError("polygon_breaks entry is missing layer/layer_selector: " + str(break_config))
        layer_index = find_existing_layer(selector)
        if layer_index is None:
            if break_config.get("optional", False):
                print("Optional polygon break layer missing:", selector)
                continue
            raise RuntimeError("Polygon break layer not found: " + str(selector))
        region = pya.Region(top.shapes(layer_index))
        if break_config.get("merge_before", True):
            region = region.merged()
        max_vertex_count = int(break_config.get("max_vertex_count", 200))
        max_area_ratio = float(break_config.get("max_area_ratio", 10))
        broken = region.break_polygons(max_vertex_count, max_area_ratio)
        if broken is None:
            broken = region
        if break_config.get("replace_layer", True):
            top.clear(layer_index)
        ly.insert(top.cell_index(), layer_index, broken)
        print(
            "Broke polygons on layer",
            ly.get_info(layer_index).to_s(),
            "max_vertex_count",
            max_vertex_count,
            "max_area_ratio",
            max_area_ratio,
        )


build_port_map()

apply_layer_policy("layer_policy", policy_mode, policy_layers)
if not airbridge_include_in_awr:
    apply_layer_policy("airbridge_policy", "remove", airbridge_layers)

for operation in boolean_operations:
    op = operation.get("operation", "").lower()
    if op not in ("xor", "subtract"):
        raise RuntimeError("Unsupported boolean operation: " + str(operation))

    target_idx = find_existing_layer(operation["target_layer"])
    tool_idx = find_existing_layer(operation["tool_layer"])
    if target_idx is None:
        raise RuntimeError("Boolean target layer not found: " + str(operation["target_layer"]))
    if tool_idx is None:
        raise RuntimeError("Boolean tool layer not found: " + str(operation["tool_layer"]))

    output_idx = find_or_create_layer(operation.get("output_layer", operation["target_layer"]))
    target_region = pya.Region(top.shapes(target_idx)).merged()
    tool_region = pya.Region(top.shapes(tool_idx)).merged()

    if op == "xor":
        result_region = target_region ^ tool_region
    else:
        result_region = target_region - tool_region
    result_region = result_region.merged()

    if operation.get("replace_output_layer", True):
        top.clear(output_idx)
    ly.insert(top.cell_index(), output_idx, result_region)
    print("Boolean", op, "target", ly.get_info(target_idx).to_s(), "tool", ly.get_info(tool_idx).to_s(), "output", ly.get_info(output_idx).to_s())

    if operation.get("delete_tool_layer", False) and tool_idx != output_idx:
        print("Deleting boolean tool layer:", ly.get_info(tool_idx).to_s())
        ly.delete_layer(tool_idx)


apply_polygon_breaks()

apply_layer_policy("final_layer_policy", final_policy_mode, final_policy_layers)

if delete_empty_layers:
    for layer_index in list(ly.layer_indexes()):
        is_empty = True
        for cell in ly.each_cell():
            if not cell.shapes(layer_index).is_empty():
                is_empty = False
                break
        if is_empty:
            info = ly.get_info(layer_index)
            print("Deleting empty layer:", info.to_s())
            ly.delete_layer(layer_index)

ly.write(output_gds)
print("Wrote:", output_gds)
'''
    # macro path analysis below:
    # "macro" is a KLayout Python macro that bakes values from the automation
    # config as Python literals. It defines the input file, output GDS, layer
    # policies, boolean operations, airbridge settings, and flatten/delete-empty
    # settings. It creates a KLayout Layout, reads the DXF/GDS input, flattens
    # hierarchy when configured, matches layers by either {"name": "BUSMAIN"} or
    # {"layer": 3, "datatype": 0}, applies layer deletion policies, performs the
    # FRAME = FRAME - BUSMAIN boolean subtract, removes empty layers, then writes
    # the final GDS for AWR import.
    macro_path.write_text(macro, encoding="utf-8") #writes the macro text to disk


def klayout_port_map_path(output_gds: Path, klayout_config: dict[str, Any]) -> Path | None:
    port_map_config = klayout_config.get("port_map", {})
    if not port_map_config.get("enabled", False):
        return None
    output_value = port_map_config.get("output_json", "awr_port_map.json")
    output_path = Path(output_value)
    if output_path.is_absolute():
        return output_path
    return output_gds.parent / output_path


def publish_masklib_port_map(output_gds: Path, klayout_config: dict[str, Any]) -> Path | None:
    source_path = output_gds.parent / "awr_port_map_source.json"
    if not source_path.exists():
        return None
    target_path = klayout_port_map_path(output_gds, klayout_config)
    if target_path is None:
        target_path = output_gds.parent / "awr_port_map.json"
    if source_path.resolve() == target_path.resolve():
        return source_path
    port_map = load_json(source_path)
    port_map["cleaned_gds"] = str(output_gds)
    write_json(target_path, port_map)
    print("Published MaskLib AWR port map:", target_path)
    return target_path


def run_klayout(
    input_layout: Path,
    output_gds: Path,
    klayout_config: dict[str, Any],
    klayout_exe: str | None,
) -> Path: #runs Klayout on the layout file 
    executable = klayout_exe or klayout_config.get("executable", "klayout")
    resolved = resolve_klayout_executable(executable)

    macro_path = output_gds.parent / "clean_and_export.py"
    stdout_log = output_gds.parent / "clean_and_export.stdout.log"
    stderr_log = output_gds.parent / "clean_and_export.stderr.log"
    port_map_json = klayout_port_map_path(output_gds, klayout_config)
    build_klayout_macro(input_layout, output_gds, klayout_config, port_map_json, macro_path)
    command = [resolved, "-b", "-r", str(macro_path)]
    if output_gds.exists():
        output_gds.unlink()
    if port_map_json is not None and port_map_json.exists():
        port_map_json.unlink()

    for attempt in range(1, 3):
        print("Running KLayout:", " ".join(command))
        completed = subprocess.run(command, capture_output=True, text=True)
        stdout_log.write_text(completed.stdout or "", encoding="utf-8")
        stderr_log.write_text(completed.stderr or "", encoding="utf-8")
        if completed.returncode == 0:
            break
        if attempt == 1:
            print("KLayout failed once; retrying after a short pause.")
            time.sleep(1.0)
            continue
        raise RuntimeError(
            "KLayout failed while cleaning the layout. "
            f"Macro: {macro_path}; stdout: {stdout_log}; stderr: {stderr_log}; "
            f"exit code: {completed.returncode}"
        )

    if not output_gds.exists(): #verifies that the output GDS exists
        raise FileNotFoundError(f"KLayout did not create expected GDS: {output_gds}")
    port_map_json = klayout_port_map_path(output_gds, klayout_config)
    if port_map_json is not None:
        if not port_map_json.exists():
            raise FileNotFoundError(f"KLayout did not create expected port map: {port_map_json}")
        print("Generated AWR port map:", port_map_json)
    publish_masklib_port_map(output_gds, klayout_config)
    return output_gds #returns the cleaned GDS path


def resolve_klayout_executable(executable: str) -> str:
    resolved = shutil.which(executable)
    if resolved:
        return resolved

    executable_path = Path(executable)
    if executable_path.exists():
        return str(executable_path)

    if executable.lower() in {"klayout", "klayout.exe"}:
        candidates = [
            Path.home() / "AppData" / "Roaming" / "KLayout" / "klayout_app.exe",
            Path.home() / "AppData" / "Roaming" / "KLayout" / "klayout.exe",
            Path(r"C:\Program Files\KLayout\klayout_app.exe"),
            Path(r"C:\Program Files\KLayout\klayout.exe"),
            Path(r"C:\Program Files (x86)\KLayout\klayout_app.exe"),
            Path(r"C:\Program Files (x86)\KLayout\klayout.exe"),
        ]
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)

    return executable


def parse_args() -> argparse.Namespace: #defines command-line interface. necessary for having config options in the automation process.
    parser = argparse.ArgumentParser(
        description="Generate/select a layout and optionally clean/export it through KLayout."
    )
    parser.add_argument("--config", required=True, help="Path to automation JSON config.") #adds a config requriement to support mode selection in the automation
    parser.add_argument(
        "--only-generate-dxf",
        action="store_true",
        help="Stop after geometry generation/selection, before KLayout cleanup.",
    )
    parser.add_argument(
        "--geometry-source",
        choices=["qlro_bus_resonator", "existing_layout", "python_factory"],
        default=None,
        help="Override geometry.source from the config.",
    )
    parser.add_argument(
        "--input-layout",
        default=None,
        help="Use an existing DXF/GDS layout file as the geometry source.",
    )
    parser.add_argument(
        "--klayout-exe",
        default=None,
        help="Optional path to klayout.exe if KLayout is not on PATH.",
    )
    parser.add_argument(
        "--include-airbridges",
        action="store_true",
        help="Keep TETHER/BRIDGE layers in the KLayout output for airbridge-specific AWR simulations.",
    )
    return parser.parse_args()


def main() -> int: #initalizes all args and sets up the klayout step based on the user configs
    args = parse_args() 
    config_path = repo_path(args.config)
    config = load_json(config_path)
    if args.geometry_source is not None:
        config.setdefault("geometry", {})["source"] = args.geometry_source
    if args.input_layout is not None:
        geometry = config.setdefault("geometry", {})
        geometry["source"] = "existing_layout"
        geometry.setdefault("existing_layout", {})["input_layout"] = args.input_layout

    paths = prepare_run(config_path, config)
    run_dir = paths["run_dir"]
    layout_dir = paths["layout_dir"]

    layout_path = make_dxf_geometry(config, run_dir, layout_dir)
    print("Geometry layout:", layout_path)

    klayout_config = config.get("klayout", {})
    if args.include_airbridges: #implements airbridges
        klayout_config.setdefault("airbridges", {})["include_in_awr"] = True 
    if args.only_generate_dxf or not klayout_config.get("enabled", True):
        return 0

    output_gds = layout_dir / f"{layout_path.stem}_cleaned.gds"
    gds_path = run_klayout(layout_path, output_gds, klayout_config, args.klayout_exe)#runs the klayout simulaton step
    print("Generated cleaned GDS:", gds_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
