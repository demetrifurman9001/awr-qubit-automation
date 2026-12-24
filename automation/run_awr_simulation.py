"""Run the AWR simulation/export slice of the automation pipeline.

This is stage two, after ``run_qlro_to_klayout.py`` has produced a cleaned GDS:

    cleaned GDS -> AWR EM project -> AWR output files -> windowed analysis

The AWR API is available through the ``pyawr`` package shipped with AWR, but it
needs either AWR's Python runtime or a normal Python with COM support
(``pywin32``). The default mode is therefore a dry-run that writes a concrete
operation plan without touching AWR. Use ``--execute`` only once the API bridge
has been validated on the local AWR installation.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_ROOT / "automation" / "configs" / "awr_simulation.example.json"
DEFAULT_AWR_ROOT = Path(r"C:\Program Files (x86)\AWR\AWRDE\19")


class AwrApiUnavailable(RuntimeError):
    """Raised when the local Python process cannot talk to the AWR API."""


def repo_path(path_value: str | Path, *, base: Path | None = None) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    return (base or REPO_ROOT) / path


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
        handle.write("\n")


def append_progress(path: Path, step: str, **data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    item = {"time": time.time(), "step": step, **data}
    with path.open("a", encoding="utf-8") as handle:
        json.dump(item, handle)
        handle.write("\n")


def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def ghz_sweep(start_ghz: float, stop_ghz: float, step_ghz: float) -> list[float]:
    values: list[float] = []
    index = 0
    while True:
        value = round(start_ghz + index * step_ghz, 12)
        if value > stop_ghz + 1e-12:
            break
        values.append(value)
        index += 1
    return values


def awr_string_literal(value: Any) -> str:
    text = str(value)
    return '"' + text.replace("\\", "/").replace('"', '""') + '"'


UNIT_TYPE_CODES = {
    "frequency": 1,
    "capacitance": 2,
    "inductance": 3,
    "resistance": 4,
    "conductance": 5,
    "length": 6,
    "angle": 9,
    "time": 10,
    "voltage": 11,
    "current": 12,
    "power_log": 13,
    "power": 14,
}


UNIT_MULTIPLIER_CODES = {
    "f": 0,
    "ff": 0,
    "p": 1,
    "pf": 1,
    "n": 2,
    "nf": 2,
    "u": 3,
    "uf": 3,
    "m": 4,
    "mf": 4,
    "c": 5,
    "none": 6,
    "base": 6,
    "": 6,
    "k": 7,
    "mega": 8,
    "meg": 8,
    "g": 9,
    "giga": 9,
    "t": 10,
    "tera": 10,
    "mil": 11,
    "inch": 12,
    "in": 12,
    "feet": 13,
    "ft": 13,
    "mile": 14,
    "degc": 15,
    "degk": 16,
    "degf": 17,
    "rad": 18,
    "deg": 19,
    "dbm": 20,
    "dbw": 21,
}


def awr_unit_snapshot(unit: Any) -> dict[str, Any]:
    return {
        "unit_string": str(unit.UnitString),
        "base_unit_string": str(unit.BaseUnitString),
        "description": str(unit.Description),
        "mult_type": int(unit.MultType),
        "mult_value": float(unit.MultValue),
    }


def unit_multiplier_code(unit_value: Any) -> int:
    if isinstance(unit_value, int):
        return int(unit_value)
    text = str(unit_value).strip()
    key = text.lower().replace(" ", "")
    if key in UNIT_MULTIPLIER_CODES:
        return UNIT_MULTIPLIER_CODES[key]
    raise ValueError(f"Unsupported AWR unit multiplier: {unit_value!r}")


def configure_project_units(project: Any, config: dict[str, Any]) -> dict[str, Any]:
    units_config = config.get("project_units")
    if units_config is None:
        if not config.get("manual_workflow_only", False):
            return {"enabled": False}
        units_config = {"capacitance": "fF"}
    units_config = dict(units_config)
    if not units_config.get("enabled", True):
        return {"enabled": False}

    applied: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for unit_name, unit_value in units_config.items():
        if unit_name in {"enabled", "require"} or unit_value is None:
            continue
        try:
            unit_type = UNIT_TYPE_CODES[str(unit_name).lower()]
        except KeyError:
            errors[str(unit_name)] = "unknown unit type"
            continue
        try:
            unit = project.Units(unit_type)
            before = awr_unit_snapshot(unit)
            mult_type = unit_multiplier_code(unit_value)
            unit.MultType = mult_type
            after = awr_unit_snapshot(unit)
            applied.append(
                {
                    "unit": str(unit_name),
                    "requested": unit_value,
                    "unit_type": unit_type,
                    "mult_type": mult_type,
                    "before": before,
                    "after": after,
                }
            )
        except Exception as exc:
            errors[str(unit_name)] = f"{type(exc).__name__}: {exc}"

    if errors and units_config.get("require", True):
        raise RuntimeError(f"Failed to configure AWR project units: {errors}")
    return {"enabled": True, "applied": applied, "errors": errors}


def configure_project_frequency_sweep(project: Any, config: dict[str, Any]) -> dict[str, Any]:
    sweep = config.get("frequency_sweep", {})
    if not sweep.get("enabled", True):
        return {"enabled": False}

    frequency_values = ghz_sweep(
        float(sweep.get("start_ghz", 2.0)),
        float(sweep.get("stop_ghz", 10.0)),
        float(sweep.get("step_ghz", 0.01)),
    )
    if not frequency_values:
        raise ValueError(f"Frequency sweep produced no points: {sweep}")

    project.Frequencies.Clear()
    for value in frequency_values:
        project.Frequencies.Add(value * 1e9)
    return {
        "enabled": True,
        "start_ghz": frequency_values[0],
        "stop_ghz": frequency_values[-1],
        "point_count": len(frequency_values),
        "awr_values_unit": "Hz",
    }


@dataclass(frozen=True)
class AwrRunPaths:
    run_dir: Path
    layout_gds: Path
    awr_outputs_dir: Path
    plan_json: Path
    api_probe_json: Path
    analysis_json: Path


def prepare_paths(config: dict[str, Any]) -> AwrRunPaths:
    run_id = config.get("run_id", "qlro_awr_smoke")
    outputs = config.get("outputs", {})
    run_root = repo_path(outputs.get("run_root", "automation_runs"))
    run_dir = run_root / run_id
    layout_gds = repo_path(
        config["layout"]["cleaned_gds"],
        base=run_dir,
    )
    awr_outputs_dir = repo_path(
        outputs.get("awr_outputs_dir", "awr_outputs"),
        base=run_dir,
    )
    awr_outputs_dir.mkdir(parents=True, exist_ok=True)
    return AwrRunPaths(
        run_dir=run_dir,
        layout_gds=layout_gds,
        awr_outputs_dir=awr_outputs_dir,
        plan_json=run_dir / "awr_step_plan.json",
        api_probe_json=run_dir / "awr_api_probe.json",
        analysis_json=run_dir / "awr_analysis_results.json",
    )


def load_config(config_path: Path, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    config = load_json(config_path)
    extends = config.pop("extends", None)
    if extends:
        base_config = load_config(repo_path(extends, base=config_path.parent))
        config = deep_merge(base_config, config)
    if overrides:
        config = deep_merge(config, overrides)
    return config


def nportf_measurement(file_config: dict[str, Any]) -> str:
    literal = file_config.get("measurement_string")
    if literal:
        return literal

    parameter_codes = {"S": 1, "Y": 2, "Z": 3}
    format_codes = {"RI": 1, "REAL": 1, "MA": 2, "MAG": 2, "MAGNITUDE": 2, "DB": 3}
    file_type_codes = {
        "auto": 0,
        "touchstone": 1,
        "touchstone_v1": 1,
        "mdif": 2,
        "gmdif": 3,
        "generic_mdif": 3,
        "matlab": 4,
        "touchstone_v2": 5,
    }

    parameter_type = parameter_codes[file_config.get("parameter_type", "Y").upper()]
    data_format = format_codes[file_config.get("format", "RI").upper()]
    sweep_precision = int(file_config.get("sweep_precision", file_config.get("precision", 10)))
    data_precision = int(file_config.get("data_precision", file_config.get("precision", 10)))
    reference_impedance = file_config.get("reference_impedance", 1)
    write_noise = 1 if file_config.get("write_noise_for_active_source", True) else 0
    if "file_type_code" in file_config:
        file_type = int(file_config["file_type_code"])
    else:
        file_type = file_type_codes[file_config.get("file_type", "touchstone").lower()]
    file_name = output_file_measurement_file_name(file_config)
    write_to_project_data = 1 if file_config.get("write_into_project_data_files", True) else 0

    return (
        f"NPORTF({parameter_type},{data_format},{sweep_precision},{data_precision},"
        f"{reference_impedance},{write_noise},{file_type},{awr_string_literal(file_name)},"
        f"{write_to_project_data})"
    )


def build_operation_plan(config: dict[str, Any], paths: AwrRunPaths) -> list[dict[str, Any]]:
    awr = config.get("awr", {})
    em = config.get("em_structure", {})
    template = config.get("template") or {}
    sweep = config.get("frequency_sweep", {})
    project_units = config.get("project_units") or (
        {"capacitance": "fF"} if config.get("manual_workflow_only", False) else {}
    )
    generated_resolution: dict[str, Any] = {}
    generated_resolution_error: str | None = None
    try:
        resolved_em, generated_resolution = resolve_generated_em_config(config, em)
    except Exception as exc:
        resolved_em = em
        generated_resolution_error = f"{type(exc).__name__}: {exc}"
    placement = resolved_em.get("placement", {})
    ports = resolved_em.get("ports", [])
    patch_groups = resolved_em.get("metal_patch_groups", [])
    em_option_config = merge_em_option_configs(
        template,
        resolved_em.get("simulation_options", {}),
        config.get("execute", {}),
    )
    patch_count = sum(
        len(group.get("patches") if group.get("patches") is not None else group.get("rectangles_um", []))
        for group in patch_groups
    )
    port_resolution = generated_resolution.get("ports", {})
    patch_resolution = generated_resolution.get("metal_patches", {})
    schematics = config.get("schematics", [])
    output_files = configured_output_file_configs(config)
    if config.get("manual_workflow_only", False):
        template_port_rebuild = {"enabled": False, "disabled_by": "manual_workflow_only"}
        template_metal_patch_rebuild = {"enabled": False, "disabled_by": "manual_workflow_only"}
    else:
        template_port_rebuild = summarize_template_port_rebuild_for_plan(config, template)
        template_metal_patch_rebuild = summarize_template_metal_patch_rebuild_for_plan(
            config, template
        )

    operations: list[dict[str, Any]] = [
        {
            "step": "open_or_create_project",
            "project_path": awr.get("project_path"),
            "new_project_name": awr.get("new_project_name", config.get("run_id")),
        },
        {
            "step": "set_project_units",
            "units": project_units,
            "note": "Manual workflow sets global capacitance units to fF.",
        },
        {
            "step": "configure_global_definitions",
            "enabled": bool(config.get("global_definitions", {}).get("enabled", False)),
            "document_name": config.get("global_definitions", {}).get(
                "document_name", "Global Definitions"
            ),
            "data_element_count": len(
                config.get("global_definitions", {}).get("data_elements", [])
            ),
        },
        {
            "step": "import_cell_library",
            "library_name": placement.get("cell_library_name", "cleaned_layout"),
            "cell_name": placement.get("cell_name", "TOP"),
            "file": str(paths.layout_gds),
            "type": "GDSII",
        },
        {
            "step": "create_or_update_em_structure",
            "name": em.get("name", "EM_Structure"),
            "simulator": em.get("simulator", "AXIEM_async"),
            "place_cell_at_um": {
                "x": placement.get("x_um", 0),
                "y": placement.get("y_um", 0),
                "rotation": placement.get("rotation_deg", 0),
                "flipped": placement.get("flipped", False),
            },
        },
        {
            "step": "configure_em_frequency_sweep",
            "start_ghz": sweep.get("start_ghz", 2.0),
            "stop_ghz": sweep.get("stop_ghz", 10.0),
            "step_ghz": sweep.get("step_ghz", 0.01),
            "points": len(
                ghz_sweep(
                    float(sweep.get("start_ghz", 2.0)),
                    float(sweep.get("stop_ghz", 10.0)),
                    float(sweep.get("step_ghz", 0.01)),
                )
            ),
        },
        {
            "step": "resolve_manual_patch_and_port_sources",
            "resolution_error": generated_resolution_error,
            "metal_patch_source": {
                key: value
                for key, value in patch_resolution.items()
                if key != "patches"
            },
            "port_source": {
                key: value
                for key, value in port_resolution.items()
                if key != "ports"
            },
        },
        {
            "step": "configure_enclosure_and_mesh",
            "enclosure": resolved_em.get("enclosure", {}),
            "mesh": {
                "mesh_before_simulation": config.get("execute", {}).get(
                    "mesh_before_simulation", True
                ),
                "require_mesh_before_simulation": config.get("execute", {}).get(
                    "require_mesh_before_simulation", True
                ),
                "em_mesh": em_option_config.get("em_mesh", {}),
                "em_property_overrides": em_option_config.get(
                    "em_property_overrides", {}
                ),
                "em_option_overrides": em_option_config.get(
                    "em_option_overrides", {}
                ),
            },
            "note": "Exact stackup/enclosure names should come from the AWR manual notebook/config.",
        },
        {
            "step": "draw_metal_patches",
            "resolved_count": patch_count,
            "groups": patch_groups,
            "template_rebuild": template_metal_patch_rebuild,
            "note": "Rectangles are drawn as PEC on EM layer 3 unless overridden.",
        },
        {
            "step": "create_edge_ports",
            "resolved_count": len(ports),
            "ports": ports,
            "defaults": resolved_em.get("port_defaults", {}),
            "template_rebuild": template_port_rebuild,
        },
        {
            "step": "simulate_em_structure",
            "run_mesh": bool(config.get("execute", {}).get("run_mesh", False)),
            "run_simulation": bool(
                config.get("execute", {}).get("run_simulation", False)
            ),
            "dataset_name": em.get("dataset_name", "EM_Sim_DS0"),
        },
        {
            "step": "create_schematics",
            "schematics": schematics,
        },
        {
            "step": "create_output_files",
            "output_dir": str(paths.awr_outputs_dir),
            "files": [
                {
                    **file_config,
                    "measurement": nportf_measurement(file_config),
                    "expected_path": str(
                        paths.awr_outputs_dir / output_file_disk_name(file_config)
                    ),
                }
                for file_config in output_files
            ],
        },
    ]

    if config.get("analysis", {}).get("enabled", True):
        operations.append(
            {
                "step": "run_windowed_analysis",
                "analysis_config": config["analysis"],
                "output_json": str(paths.analysis_json),
            }
        )
    return operations


def summarize_template_port_rebuild_for_plan(
    config: dict[str, Any], template_config: dict[str, Any]
) -> dict[str, Any]:
    options = template_port_rebuild_options(template_config)
    if not options.get("enabled", False):
        return {"enabled": False}
    try:
        resolved = configured_ports_for_template_em(
            config,
            template_config,
            options,
            str(template_config.get("target_em_structure", "EM_Structure")),
            [],
        )
        numbers = [int(port["number"]) for port in resolved["ports"]]
        return {
            "enabled": True,
            "source": resolved["source"],
            "before_filter_count": resolved["before_filter_count"],
            "resolved_count": len(numbers),
            "positive_numbers": sorted({number for number in numbers if number > 0}),
            "negative_record_count": sum(1 for number in numbers if number < 0),
            "filter": resolved["filter"],
        }
    except Exception as exc:
        return {"enabled": True, "error": f"{type(exc).__name__}: {exc}"}


def summarize_template_metal_patch_rebuild_for_plan(
    config: dict[str, Any], template_config: dict[str, Any]
) -> dict[str, Any]:
    options = dict(template_config.get("metal_patch_rebuild", {}))
    if not options.get("enabled", False):
        return {"enabled": False}
    try:
        resolved = configured_metal_patches_for_template_em(
            config,
            template_config,
            options,
            str(template_config.get("target_em_structure", "EM_Structure")),
        )
        return {
            "enabled": True,
            "source": resolved["source"],
            "resolved_count": resolved["count"],
            "map_path": resolved["map_path"],
        }
    except Exception as exc:
        return {"enabled": True, "error": f"{type(exc).__name__}: {exc}"}


def output_file_disk_name(file_config: dict[str, Any]) -> str:
    explicit_name = file_config.get("expected_export_name")
    if explicit_name:
        return str(explicit_name)

    file_name = file_config["file_name"]
    suffix = file_config.get("suffix")
    if suffix:
        return file_name if file_name.lower().endswith(suffix.lower()) else file_name + suffix
    file_name = file_config.get("expected_export_stem", file_name)
    parameter = file_config.get("parameter_type", "Y").lower()
    ports = int(file_config.get("port_count", 1))
    return f"{file_name}.{parameter}{ports}p"


def output_file_expected_data_file_names(file_config: dict[str, Any]) -> list[str]:
    explicit_names = file_config.get("expected_data_file_names")
    if explicit_names:
        return [str(name) for name in explicit_names]

    explicit_name = file_config.get("expected_data_file_name")
    if explicit_name:
        return [str(explicit_name)]

    names = [str(file_config["file_name"])]
    expected_stem = file_config.get("expected_export_stem")
    if expected_stem and str(expected_stem) not in names:
        names.append(str(expected_stem))
    return names


def output_file_measurement_file_name(file_config: dict[str, Any]) -> str:
    explicit_name = file_config.get("measurement_file_name")
    if explicit_name:
        return str(explicit_name)

    file_name = file_config["file_name"]
    if file_config.get("write_into_project_data_files", True):
        return str(file_name)

    suffix = file_config.get("suffix")
    if suffix:
        return file_name if file_name.lower().endswith(suffix.lower()) else file_name + suffix
    parameter = file_config.get("parameter_type", "Y").lower()
    ports = int(file_config.get("port_count", 1))
    expected_suffix = f".{parameter}{ports}p"
    return (
        file_name
        if file_name.lower().endswith(expected_suffix.lower())
        else file_name + expected_suffix
    )


def output_file_config_for_measurement(
    file_config: dict[str, Any], output_dir: Path
) -> dict[str, Any]:
    if (
        file_config.get("measurement_string")
        or file_config.get("measurement_file_name")
        or file_config.get("write_into_project_data_files", True)
    ):
        return file_config

    measurement_config = dict(file_config)
    measurement_config["measurement_file_name"] = str(
        (output_dir / output_file_disk_name(file_config)).resolve()
    )
    return measurement_config


def qlro_full_port_touchstone_output_configs(
    generator_config: dict[str, Any],
) -> list[dict[str, Any]]:
    """Return gold-compatible full-port Touchstone output definitions."""

    write_to_project_data = bool(
        generator_config.get("write_into_project_data_files", False)
    )
    source_names = dict(
        generator_config.get(
            "source_names",
            {
                "bbox": "BBOX",
                "transmon_cap": "LE_Transmon_Cap",
                "transmon_bus_coupling": "LE_Transmon_Bus_Coupling",
                "transmon_readout_coupling": "LE_Transmon_Readout_Coupling",
                "readout_resonators": "Readout_resonators",
            },
        )
    )

    def item(
        role: str,
        source_key: str,
        file_name: str,
        port_count: int,
    ) -> dict[str, Any]:
        return {
            "role": role,
            "source_doc": source_names[source_key],
            "file_name": file_name,
            "parameter_type": "Y",
            "format": "RI",
            "sweep_precision": 10,
            "data_precision": 10,
            "reference_impedance": 1,
            "port_count": port_count,
            "file_type_code": 1,
            "write_into_project_data_files": write_to_project_data,
            "_generator": "qlro_full_port_touchstone",
        }

    outputs = [
        item("bbox", "bbox", "Qubits_BBOX_Impedances", 10),
        item("transmon_cap", "transmon_cap", "LE_Transmon_Caps", 12),
        item(
            "transmon_bus_coupling",
            "transmon_bus_coupling",
            "LE_Transmon_Bus_Coupling",
            11,
        ),
        item(
            "transmon_readout_coupling",
            "transmon_readout_coupling",
            "LE_Transmon_Readout_Coupling",
            20,
        ),
        item("readout", "readout_resonators", "LE_RR_Cap", 12),
    ]
    for output in outputs:
        if output["role"] == "transmon_bus_coupling":
            output["expected_export_stem"] = "LE_Transmon_Bus_Coupling_1"
            output["expected_data_file_names"] = [
                "LE_Transmon_Bus_Coupling 1",
                "LE_Transmon_Bus_Coupling",
            ]
        elif output["role"] == "transmon_readout_coupling":
            output["expected_export_stem"] = "LE_Transmon_Readout_Coupling_1"
            output["expected_data_file_names"] = [
                "LE_Transmon_Readout_Coupling 1",
                "LE_Transmon_Readout_Coupling",
            ]
    allowed_roles = generator_config.get("roles")
    if allowed_roles:
        allowed = {str(role) for role in allowed_roles}
        outputs = [output for output in outputs if output["role"] in allowed]
    return outputs


def generated_output_file_configs(
    output_config: dict[str, Any],
) -> list[dict[str, Any]]:
    generator = str(
        output_config.get("generator") or output_config.get("template") or ""
    ).lower()
    if generator in {"qlro_full_port_touchstone", "qlro_full_port_touchstones"}:
        return qlro_full_port_touchstone_output_configs(output_config)
    raise ValueError(f"Unknown output-file generator: {generator!r}")


def configured_output_file_configs(config: dict[str, Any]) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = []
    for output_config in config.get("output_files", []):
        if not output_config.get("enabled", True):
            continue
        if output_config.get("generator") or output_config.get("template"):
            outputs.extend(generated_output_file_configs(output_config))
        else:
            outputs.append(output_config)
    for output_config in config.get("output_file_generators", []):
        if output_config.get("enabled", True):
            outputs.extend(generated_output_file_configs(output_config))
    return outputs


def output_file_config_summary(
    output: dict[str, Any], output_dir: Path
) -> dict[str, Any]:
    measurement_output = output_file_config_for_measurement(output, output_dir)
    return {
        **output,
        "measurement": nportf_measurement(measurement_output),
        "expected_path": str(output_dir / output_file_disk_name(output)),
    }


def configure_project_output_files(
    project: Any,
    output_files: list[dict[str, Any]],
    output_dir: Path,
    *,
    remove_existing: bool = True,
    require: bool = True,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "remove_existing_requested": remove_existing,
        "configured_output_files": [
            output_file_config_summary(output, output_dir) for output in output_files
        ],
        "added_output_files": [],
        "errors": [],
    }

    if remove_existing:
        try:
            project.OutputFiles.RemoveAll()
            summary["removed_existing_output_files"] = True
        except Exception as exc:
            error = f"RemoveAll: {type(exc).__name__}: {exc}"
            summary["remove_existing_output_files_error"] = error
            summary["errors"].append(error)

    for output in output_files:
        measurement_output = output_file_config_for_measurement(output, output_dir)
        measurement = nportf_measurement(measurement_output)
        item = {
            "role": output.get("role"),
            "source_doc": output.get("source_doc"),
            "measurement": measurement,
            "expected_path": str(output_dir / output_file_disk_name(output)),
        }
        try:
            added = project.OutputFiles.Add(output["source_doc"], measurement)
            item["add_ok"] = True
            try:
                item["added_name"] = str(added.Name)
            except Exception:
                pass
        except Exception as exc:
            item["add_ok"] = False
            item["add_error"] = f"{type(exc).__name__}: {exc}"
            summary["errors"].append(
                f"{output.get('source_doc')}: {item['add_error']}"
            )
        summary["added_output_files"].append(item)

    try:
        summary["output_file_count"] = int(project.OutputFiles.Count)
    except Exception as exc:
        summary["output_file_count_error"] = f"{type(exc).__name__}: {exc}"

    if require and summary["errors"]:
        raise RuntimeError(f"Could not configure AWR output files: {summary['errors']}")
    return summary


def should_build_configured_schematics_for_template(config: dict[str, Any]) -> bool:
    template_config = config.get("template") or {}
    if "build_configured_schematics" in template_config:
        return bool(template_config["build_configured_schematics"])
    for schematic_config in config.get("schematics", []):
        if schematic_config.get("enabled", True) and (
            schematic_config.get("generator") or schematic_config.get("template")
        ):
            return True
    for schematic_config in config.get("schematic_generators", []):
        if schematic_config.get("enabled", True):
            return True
    return False


def um_to_m(value: float | int) -> float:
    return float(value) * 1e-6


def m_to_um(value: float | int) -> float:
    return float(value) * 1e6


def import_pyawr(awr_config: dict[str, Any]):
    awr_root = repo_path(awr_config.get("root", str(DEFAULT_AWR_ROOT)))
    pyawr_path = repo_path(
        awr_config.get("pyawr_path", str(awr_root / "python" / "packages"))
    )
    if str(pyawr_path) not in sys.path:
        sys.path.insert(0, str(pyawr_path))

    try:
        return importlib.import_module("pyawr.mwoffice")
    except ModuleNotFoundError as exc:
        if exc.name in {"win32com", "awr_api", "awr_api_ext"}:
            raise AwrApiUnavailable(
                "Could not import AWR's Python API bridge. Run this with AWR's "
                "Python 3.12 environment, or install pywin32 into the Python you "
                "use from VS Code. The local AWR wrapper first tries awr_api/"
                "awr_api_ext and then falls back to win32com."
            ) from exc
        raise


def connect_to_awr_with_info(config: dict[str, Any]):
    mwoffice = import_pyawr(config.get("awr", {}))
    awr_config = config.get("awr", {})
    try:
        import win32com.client
        win32com_client = win32com.client
    except ModuleNotFoundError:
        win32com_client = None
    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com_client,
        awr_config,
        visible=bool(awr_config.get("visible", False)),
    )
    return office, connection_info


def connect_to_awr(config: dict[str, Any]):
    office, _connection_info = connect_to_awr_with_info(config)
    return office


def running_awr_process_ids() -> list[int]:
    try:
        completed = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq MWOffice.exe", "/FO", "CSV"],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception:
        return []

    pids: list[int] = []
    for line in completed.stdout.splitlines()[1:]:
        columns = [column.strip('"') for column in line.split('","')]
        if len(columns) >= 2 and columns[0].lower() == "mwoffice.exe":
            try:
                pids.append(int(columns[1]))
            except ValueError:
                pass
    return pids


def popen_awr_executable(exe_path: Path, *, visible: bool):
    kwargs: dict[str, Any] = {
        "cwd": str(exe_path.parent),
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if not visible and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen([str(exe_path)], **kwargs)


def launch_or_attach_awr_application(
    mwoffice: Any, win32com_client: Any | None, awr_config: dict[str, Any], *, visible: bool
) -> tuple[Any, dict[str, Any]]:
    strategy = awr_config.get("connection_strategy", "direct_pyawr")
    if strategy == "isolated_com":
        if win32com_client is None:
            raise AwrApiUnavailable(
                "AWR isolated_com connection_strategy needs pywin32/win32com."
            )
        existing_pids = running_awr_process_ids()
        office = launch_isolated_awr_application(
            mwoffice,
            win32com_client,
            awr_config,
            visible=visible,
        )
        after_pids = running_awr_process_ids()
        new_pids = [pid for pid in after_pids if pid not in existing_pids]
        return (
            office,
            {
                "strategy": strategy,
                "owns_process": bool(new_pids) or not bool(existing_pids),
                "existing_pids": existing_pids,
                "pids_after_launch": after_pids,
                "new_pids": new_pids,
            },
        )

    existing_pids = running_awr_process_ids()
    if existing_pids and not awr_config.get("allow_attach_existing", False):
        raise AwrApiUnavailable(
            "AWR is already running. Close the existing AWR window or set "
            "awr.allow_attach_existing=true before letting automation open/close "
            f"projects in that session. Existing MWOffice pids: {existing_pids}"
        )

    exe = awr_config.get("executable")
    exe_path = repo_path(exe) if exe else DEFAULT_AWR_ROOT / "MWOffice.exe"
    if not existing_pids and not awr_config.get("launch_if_needed", True):
        raise AwrApiUnavailable(
            "No AWR process is running and awr.launch_if_needed is false."
        )
    if not exe_path.exists():
        raise AwrApiUnavailable(f"AWR executable does not exist: {exe_path}")

    try:
        connection_notes: list[str] = []
        original_cwd = Path.cwd()
        try:
            os.chdir(exe_path.parent)
            office = mwoffice.CMWOffice()
        finally:
            os.chdir(original_cwd)
        try:
            office.Visible = visible
        except Exception:
            pass
        return (
            office,
            {
                "strategy": strategy,
                "owns_process": not bool(existing_pids),
                "launched_pid": None,
                "existing_pids": existing_pids,
                "notes": connection_notes,
            },
        )
    except Exception as exc:
        raise AwrApiUnavailable(
            f"Could not connect through pyawr.mwoffice.CMWOffice(): {exc!r}"
        ) from exc


def launch_isolated_awr_application(
    mwoffice: Any, win32com_client: Any, awr_config: dict[str, Any], *, visible: bool
):
    startup_wait_s = float(awr_config.get("startup_wait_s", 15))
    exe = awr_config.get("executable")
    exe_path = repo_path(exe) if exe else None
    primary_progid = awr_config.get("com_progid", "AWR.MWOffice.Server")
    progids = [primary_progid] + [
        item
        for item in awr_config.get("com_fallback_progids", [])
        if item != primary_progid
    ]
    first_exc: Exception | None = None
    original_cwd = Path.cwd()
    if exe_path is not None and exe_path.exists():
        os.chdir(exe_path.parent)
    try:
        for com_progid in progids:
            try:
                raw = win32com_client.DispatchEx(com_progid)
                office = mwoffice.CApplication(raw)
                office.Visible = visible
                return office
            except Exception as exc:
                if first_exc is None:
                    first_exc = exc
    finally:
        os.chdir(original_cwd)

    if not exe:
        raise AwrApiUnavailable(
            f"Could not create AWR COM application with ProgIDs {progids}: {first_exc}"
        )

    exe_path = repo_path(exe)
    if not exe_path.exists():
        raise AwrApiUnavailable(f"AWR executable does not exist: {exe_path}")

    process = popen_awr_executable(exe_path, visible=visible)
    time.sleep(startup_wait_s)
    try:
        for com_progid in progids:
            try:
                raw = win32com_client.DispatchEx(com_progid)
                office = mwoffice.CApplication(raw)
                office.Visible = visible
                return office
            except Exception as exc:
                if first_exc is None:
                    first_exc = exc
            try:
                raw = win32com_client.Dispatch(com_progid)
                office = mwoffice.CApplication(raw)
                office.Visible = visible
                return office
            except Exception as exc:
                if first_exc is None:
                    first_exc = exc
    except Exception:
        raise
    try:
        process.terminate()
    except Exception:
        pass
    raise AwrApiUnavailable(
        "Could not create or attach to an AWR COM application. "
        f"ProgIDs tried: {progids}. First error: {first_exc}"
    )


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def open_awr_project(office: Any, project_path: Path) -> None:
    errors: list[str] = []
    try:
        office.Open(str(project_path))
    except Exception as exc:
        errors.append(f"Open: {exc!r}")
        try:
            office.OpenEx(str(project_path), 0)
        except Exception as fallback_exc:
            errors.append(f"OpenEx: {fallback_exc!r}")

    if not bool(getattr(office, "ProjectOpen", False)):
        detail = "; ".join(errors) if errors else "no COM error was reported"
        raise RuntimeError(f"AWR refused to open project {project_path}: {detail}")


def save_awr_project(project: Any, project_path: Path) -> None:
    errors: list[str] = []
    try:
        project.Save2(True)
        return
    except Exception as exc:
        errors.append(f"Save2: {exc!r}")
        try:
            project.Save()
            return
        except Exception as save_exc:
            errors.append(f"Save: {save_exc!r}")
    try:
        project.SaveAs(str(project_path))
    except Exception as save_as_exc:
        errors.append(f"SaveAs: {save_as_exc!r}")
        raise RuntimeError(
            f"AWR could not save project {project_path}: " + "; ".join(errors)
        ) from save_as_exc


def close_awr_after_run(
    office: Any,
    connection_info: dict[str, Any],
    awr_config: dict[str, Any],
    *,
    close_project: bool = True,
) -> dict[str, Any]:
    summary: dict[str, Any] = {"requested": True}
    if close_project:
        try:
            if bool(getattr(office, "ProjectOpen", False)):
                office.Project.Saved = True
                office.Project.Close(False, "")
                summary["project_closed"] = True
            else:
                summary["project_closed"] = False
                summary["project_close_reason"] = "no project open"
        except Exception as exc:
            summary["project_close_error"] = f"{type(exc).__name__}: {exc}"
    if connection_info.get("owns_process", True) or awr_config.get(
        "quit_even_if_attached", False
    ):
        try:
            office.Quit()
            summary["office_quit"] = True
        except Exception as exc:
            summary["office_quit_error"] = f"{type(exc).__name__}: {exc}"
    else:
        summary["office_quit"] = False
        summary["reason"] = "connection did not own the AWR process"
    return summary


def probe_awr_api(config: dict[str, Any], paths: AwrRunPaths) -> dict[str, Any]:
    awr_config = config.get("awr", {})
    mwoffice = import_pyawr(awr_config)
    try:
        import win32com.client
    except ModuleNotFoundError as exc:
        raise AwrApiUnavailable(
            "AWR API probe needs pywin32/win32com so it can launch or attach "
            "to AWR from this Python process."
        ) from exc

    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com.client,
        awr_config,
        visible=bool(awr_config.get("visible", False)),
    )
    try:
        project = office.Project if office.ProjectOpen else None
        probe = {
            "version": getattr(office, "VersionString", None),
            "app_name": getattr(office, "AppName", None),
            "project_open": bool(getattr(office, "ProjectOpen", False)),
            "connection": connection_info,
            "office_members": public_members(office),
            "project_members": public_members(project) if project is not None else [],
        }
        write_json(paths.api_probe_json, probe)
        return probe
    finally:
        if connection_info.get("owns_process", False) or awr_config.get(
            "quit_after_run", False
        ):
            try:
                if office.ProjectOpen:
                    office.Project.Saved = True
                    office.Project.Close(False, "")
            except Exception:
                pass
            try:
                office.Quit()
            except Exception:
                pass


def inspect_template_project(config: dict[str, Any], paths: AwrRunPaths) -> dict[str, Any]:
    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    template_value = template_config.get("project_path") or awr_config.get("project_path")
    if not template_value:
        raise ValueError("template.project_path or awr.project_path is required.")

    template_path = repo_path(template_value, base=paths.run_dir)
    if not template_path.exists():
        raise FileNotFoundError(f"Template project does not exist: {template_path}")

    mwoffice = import_pyawr(awr_config)
    try:
        import win32com.client
    except ModuleNotFoundError as exc:
        raise AwrApiUnavailable(
            "Template inspection needs pywin32/win32com so it can launch an "
            "isolated AWR COM instance."
        ) from exc

    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com.client,
        awr_config,
        visible=bool(template_config.get("visible", False)),
    )
    try:
        open_awr_project(office, template_path)
        project = office.Project
        selected_em_names = template_config.get("selected_em_structures", [])
        if isinstance(selected_em_names, str):
            selected_em_names = [selected_em_names]

        summary = {
            "template": str(template_path),
            "opened": True,
            "version": office.VersionString,
            "project_name": project.Name,
            "project_file": project.FileName,
            "em_structure_names": [em.Name for em in project.EMStructures],
            "selected_em_structures": [],
            "schematics": inspect_schematics(project),
            "output_files": [
                {"name": output.Name, "enabled": bool(output.Enabled)}
                for output in project.OutputFiles
            ],
            "data_files": inspect_data_files(project),
            "graphs": [
                {"name": graph.Name, "measurement_count": graph.Measurements.Count}
                for graph in project.Graphs
            ],
        }

        for em_name in selected_em_names:
            if not project.EMStructures.Exists(em_name):
                summary["selected_em_structures"].append(
                    {"name": em_name, "error": "not found"}
                )
                continue
            summary["selected_em_structures"].append(
                inspect_em_structure(project.EMStructures(em_name))
            )

        out_value = template_config.get(
            "inspect_output_json", "awr_reference/template_inspection.json"
        )
        out_path = repo_path(out_value, base=paths.run_dir)
        write_json(out_path, summary)
        summary["inspect_output_json"] = str(out_path)
        return summary
    finally:
        if awr_config.get("quit_after_run", False) or template_config.get(
            "close_awr_after_template_swap", False
        ):
            try:
                office.Project.Saved = True
                office.Project.Close(False, "")
            except Exception:
                pass
            try:
                office.Quit()
            except Exception:
                pass


def export_template_data_files(config: dict[str, Any], paths: AwrRunPaths) -> dict[str, Any]:
    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    template_value = template_config.get("project_path") or awr_config.get("project_path")
    if not template_value:
        raise ValueError("template.project_path or awr.project_path is required.")

    template_path = repo_path(template_value, base=paths.run_dir)
    if not template_path.exists():
        raise FileNotFoundError(f"Template project does not exist: {template_path}")

    export_dir = repo_path(
        template_config.get("export_data_dir", "awr_outputs_from_template"),
        base=paths.run_dir,
    )
    export_dir.mkdir(parents=True, exist_ok=True)

    mwoffice = import_pyawr(awr_config)
    try:
        import win32com.client
    except ModuleNotFoundError as exc:
        raise AwrApiUnavailable(
            "Template data export needs pywin32/win32com so it can launch an "
            "isolated AWR COM instance."
        ) from exc

    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com.client,
        awr_config,
        visible=bool(template_config.get("visible", False)),
    )
    try:
        open_awr_project(office, template_path)
        project = office.Project
        summary = []
        for data_file in project.DataFiles:
            port_count = int(data_file.PortCount)
            base_name = safe_file_stem(data_file.Name)
            y_path = export_dir / f"{base_name}.y{port_count}p"
            item = {
                "name": data_file.Name,
                "port_count": port_count,
                "exported_touchstone": str(y_path),
            }
            try:
                item["export_ok"] = bool(data_file.Export(str(y_path)))
            except Exception as exc:
                item["export_error"] = f"{type(exc).__name__}: {exc}"

            if template_config.get("also_write_data_as_text", False):
                txt_path = export_dir / f"{base_name}.txt"
                txt_path.write_text(data_file.DataAsText, encoding="utf-8")
                item["exported_text"] = str(txt_path)
                item["data_as_text_chars"] = len(data_file.DataAsText)
            summary.append(item)

        out_path = export_dir / "export_summary.json"
        write_json(out_path, {"data_files": summary})
        return {"export_dir": str(export_dir), "summary_json": str(out_path), "data_files": summary}
    finally:
        if connection_info.get("owns_process", False) or awr_config.get(
            "quit_after_run", False
        ):
            try:
                office.Project.Saved = True
                office.Project.Close(False, "")
            except Exception:
                pass
            try:
                office.Quit()
            except Exception:
                pass


def configured_output_export_project_path(
    config: dict[str, Any], paths: AwrRunPaths, project_path: str | Path | None = None
) -> Path:
    if project_path is not None:
        return repo_path(project_path)

    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    if template_config:
        return template_run_project_path(config, paths)
    if awr_config.get("project_path"):
        return repo_path(awr_config["project_path"])
    if awr_config.get("save_as"):
        return repo_path(awr_config["save_as"], base=paths.run_dir)
    raise ValueError(
        "A saved AWR project is required. Pass --project-path or configure "
        "template.run_project_path / awr.project_path / awr.save_as."
    )


def export_configured_output_files_from_project(
    config: dict[str, Any],
    paths: AwrRunPaths,
    *,
    project_path: str | Path | None = None,
    simulate_output_files: bool = False,
) -> dict[str, Any]:
    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    execution = config.get("execute", {})
    run_project_path = configured_output_export_project_path(
        config, paths, project_path
    )
    if not run_project_path.exists():
        raise FileNotFoundError(f"AWR project does not exist: {run_project_path}")

    export_dir = repo_path(
        template_config.get("run_export_data_dir", paths.awr_outputs_dir),
        base=paths.run_dir,
    )
    if template_config.get(
        "clear_export_dir_before_export",
        False,
    ):
        clear_directory_files(export_dir)
    else:
        export_dir.mkdir(parents=True, exist_ok=True)

    mwoffice = import_pyawr(awr_config)
    try:
        import win32com.client
    except ModuleNotFoundError as exc:
        raise AwrApiUnavailable(
            "Configured output-file export needs pywin32/win32com."
        ) from exc

    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com.client,
        awr_config,
        visible=bool(template_config.get("visible", awr_config.get("visible", False))),
    )
    summary: dict[str, Any] = {
        "run_project": str(run_project_path),
        "export_dir": str(export_dir),
        "connection": connection_info,
        "simulate_output_files": simulate_output_files,
    }
    try:
        open_awr_project(office, run_project_path)
        project = office.Project

        resolved_output_files = configured_output_file_configs(config)
        if resolved_output_files:
            summary["output_file_setup"] = configure_project_output_files(
                project,
                resolved_output_files,
                export_dir,
                remove_existing=bool(
                    execution.get(
                        "remove_existing_output_files",
                        template_config.get("remove_existing_output_files", True),
                    )
                ),
            )
            summary["configured_output_files"] = summary["output_file_setup"][
                "configured_output_files"
            ]
        else:
            summary["output_file_setup"] = {
                "skipped": True,
                "reason": "no configured output_files",
            }
            summary["configured_output_files"] = []

        if simulate_output_files:
            summary["output_files_simulate_ok"] = bool(
                project.OutputFiles.SimulateMeasurements()
            )
            if not summary["output_files_simulate_ok"]:
                raise RuntimeError("AWR refused to start output-file simulation.")
            summary["output_wait"] = wait_for_project_simulation(
                project,
                office=office,
                timeout_s=float(
                    execution.get(
                        "output_timeout_s",
                        execution.get(
                            "simulation_timeout_s",
                            template_config.get("simulation_timeout_s", 7200),
                        ),
                    )
                ),
                poll_s=float(
                    execution.get(
                        "simulation_poll_s",
                        template_config.get("simulation_poll_s", 5),
                    )
                ),
                prefer_async_task_wait=bool(
                    execution.get(
                        "prefer_wait_for_async_task",
                        template_config.get("prefer_wait_for_async_task", True),
                    )
                ),
                monitor_worker_processes=bool(
                    execution.get("monitor_worker_processes", True)
                ),
                minimum_wait_s=float(
                    execution.get(
                        "simulation_minimum_wait_s",
                        template_config.get("simulation_minimum_wait_s", 10),
                    )
                ),
                worker_quiet_s=float(
                    execution.get(
                        "simulation_worker_quiet_s",
                        template_config.get("simulation_worker_quiet_s", 20),
                    )
                ),
            )
            if not summary["output_wait"].get("ended", False):
                raise TimeoutError(
                    "AWR output-file simulation did not finish before export. "
                    f"Wait summary: {summary['output_wait']}"
                )
        else:
            summary["output_wait"] = {
                "skipped": True,
                "reason": "reuse existing AWR DataFiles",
            }

        summary["export"] = export_project_data_files(
            project,
            export_dir,
            bool(
                execution.get(
                    "also_write_data_as_text",
                    template_config.get("also_write_data_as_text", False),
                )
            ),
            resolved_output_files or None,
        )
        save_awr_project(project, run_project_path)
        out_path = repo_path(
            execution.get(
                "configured_output_export_summary_json",
                "configured_output_file_export_summary.json",
            ),
            base=paths.run_dir,
        )
        write_json(out_path, json_safe(summary))
        summary["summary_json"] = str(out_path)
        return summary
    except Exception as exc:
        summary["fatal_error"] = f"{type(exc).__name__}: {exc}"
        out_path = repo_path(
            execution.get(
                "configured_output_export_summary_json",
                "configured_output_file_export_summary.json",
            ),
            base=paths.run_dir,
        )
        write_json(out_path, json_safe(summary))
        raise
    finally:
        if connection_info.get("owns_process", False) or awr_config.get(
            "quit_after_run", False
        ):
            try:
                office.Project.Saved = True
                office.Project.Close(False, "")
            except Exception:
                pass
            try:
                office.Quit()
            except Exception:
                pass


def template_run_project_path(config: dict[str, Any], paths: AwrRunPaths) -> Path:
    template_config = config.get("template") or {}
    run_project_value = template_config.get("run_project_path") or config.get("awr", {}).get(
        "save_as", "qlro_awr_auto.emp"
    )
    return repo_path(run_project_value, base=paths.run_dir)


def template_em_placement(
    config: dict[str, Any], template_config: dict[str, Any], em_name: str
) -> dict[str, Any]:
    placement = dict(config.get("em_structure", {}).get("placement", {}))
    per_em = template_config.get("em_structure_placements", {})
    if isinstance(per_em, dict) and isinstance(per_em.get(em_name), dict):
        placement.update(per_em[em_name])
    return placement


def project_temp_results_dir(run_project_path: Path) -> Path:
    return run_project_path.parent / "TEMP" / run_project_path.stem


def inspect_project_temp_files(
    run_project_path: Path,
    *,
    limit: int = 30,
    since_timestamp: float | None = None,
) -> dict[str, Any]:
    temp_dir = project_temp_results_dir(run_project_path)
    files: list[Path] = []
    if temp_dir.exists():
        files = sorted(
            [path for path in temp_dir.rglob("*") if path.is_file()],
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    recent_files = [
        path
        for path in files
        if since_timestamp is None or path.stat().st_mtime >= since_timestamp - 2
    ]
    return {
        "path": str(temp_dir),
        "exists": temp_dir.exists(),
        "file_count": len(files),
        "recent_file_count": len(recent_files),
        "files": [
            {
                "path": str(path),
                "size": path.stat().st_size,
                "modified": path.stat().st_mtime,
            }
            for path in files[:limit]
        ],
        "recent_files": [
            {
                "path": str(path),
                "size": path.stat().st_size,
                "modified": path.stat().st_mtime,
            }
            for path in recent_files[:limit]
        ],
    }


def project_data_sets_results_dir(run_project_path: Path) -> Path:
    return run_project_path.parent / "DATA_SETS" / run_project_path.stem


def inspect_project_data_set_files(
    run_project_path: Path,
    *,
    limit: int = 40,
    since_timestamp: float | None = None,
) -> dict[str, Any]:
    data_sets_dir = project_data_sets_results_dir(run_project_path)
    files: list[Path] = []
    if data_sets_dir.exists():
        files = sorted(
            [path for path in data_sets_dir.rglob("*") if path.is_file()],
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    recent_files = [
        path
        for path in files
        if since_timestamp is None or path.stat().st_mtime >= since_timestamp - 2
    ]
    suffix_counts = Counter(path.suffix.lower() or "<none>" for path in files)
    recent_suffix_counts = Counter(path.suffix.lower() or "<none>" for path in recent_files)
    return {
        "path": str(data_sets_dir),
        "exists": data_sets_dir.exists(),
        "file_count": len(files),
        "recent_file_count": len(recent_files),
        "suffix_counts": dict(sorted(suffix_counts.items())),
        "recent_suffix_counts": dict(sorted(recent_suffix_counts.items())),
        "files": [
            {
                "path": str(path),
                "name": path.name,
                "suffix": path.suffix.lower(),
                "size": path.stat().st_size,
                "modified": path.stat().st_mtime,
            }
            for path in files[:limit]
        ],
        "recent_files": [
            {
                "path": str(path),
                "name": path.name,
                "suffix": path.suffix.lower(),
                "size": path.stat().st_size,
                "modified": path.stat().st_mtime,
            }
            for path in recent_files[:limit]
        ],
    }


def inspect_project_simulation_artifacts(
    run_project_path: Path,
    *,
    since_timestamp: float | None = None,
) -> dict[str, Any]:
    return {
        "run_project": str(run_project_path),
        "temp_files": inspect_project_temp_files(
            run_project_path,
            since_timestamp=since_timestamp,
        ),
        "data_set_files": inspect_project_data_set_files(
            run_project_path,
            since_timestamp=since_timestamp,
        ),
    }


def validate_axiem_simulation_artifacts(
    artifacts: dict[str, Any],
    *,
    require_recent_dsf: bool = True,
) -> dict[str, Any]:
    data_set_files = artifacts.get("data_set_files", {})
    temp_files = artifacts.get("temp_files", {})
    recent_data_files = data_set_files.get("recent_files", [])
    recent_temp_files = temp_files.get("recent_files", [])
    recent_dsf_files = [
        item for item in recent_data_files if str(item.get("suffix", "")).lower() == ".dsf"
    ]
    recent_ipc_logs = [
        item for item in recent_data_files if str(item.get("name", "")).lower() == "axiem_ipclog.xml"
    ]
    recent_solver_inputs = [
        item
        for item in recent_temp_files
        if str(item.get("path", "")).lower().endswith((".emi", ".opt"))
    ]
    errors: list[str] = []
    if require_recent_dsf and not recent_dsf_files:
        errors.append("no fresh AXIEM .dsf data-set file was found")
    if not recent_solver_inputs:
        errors.append("no fresh AXIEM .emi/.opt solver input files were found")
    return {
        "ok": not errors,
        "errors": errors,
        "recent_dsf_files": recent_dsf_files,
        "recent_ipc_logs": recent_ipc_logs,
        "recent_solver_inputs": recent_solver_inputs,
    }


def validate_axiem_mesh_artifacts(artifacts: dict[str, Any]) -> dict[str, Any]:
    temp_files = artifacts.get("temp_files", {})
    recent_temp_files = temp_files.get("recent_files", [])
    recent_solver_inputs = [
        item
        for item in recent_temp_files
        if str(item.get("path", "")).lower().endswith((".emi", ".opt"))
    ]
    errors: list[str] = []
    if not recent_solver_inputs:
        errors.append("no fresh AXIEM .emi/.opt mesh/input files were found")
    return {
        "ok": not errors,
        "errors": errors,
        "recent_solver_inputs": recent_solver_inputs,
    }


def create_em_mesh(
    em: Any,
    *,
    run_project_path: Path | None = None,
    since_timestamp: float | None = None,
    require_artifacts: bool = False,
    method_names: list[str] | None = None,
) -> dict[str, Any]:
    methods = method_names or ["CreateMesh"]
    summary: dict[str, Any] = {
        "enabled": True,
        "methods": methods,
        "attempts": [],
        "state_before": em_simulation_state_summary(em),
    }
    try:
        summary["update_before_mesh"] = em.Update()
    except Exception as exc:
        summary["update_before_mesh_error"] = f"{type(exc).__name__}: {exc}"

    for method_name in methods:
        attempt: dict[str, Any] = {"method": method_name}
        try:
            method = getattr(em, method_name)
            attempt["result"] = method()
            attempt["ok"] = True
            summary["mesh_method"] = method_name
            summary["mesh_created"] = True
            summary["attempts"].append(attempt)
            break
        except Exception as exc:
            attempt["ok"] = False
            attempt["error"] = f"{type(exc).__name__}: {exc}"
            summary["attempts"].append(attempt)

    summary.setdefault("mesh_created", False)
    summary["state_after"] = em_simulation_state_summary(em)
    simulation_log = try_em_simulation_log(em)
    if simulation_log:
        summary["simulation_log_available"] = True

    if run_project_path is not None:
        artifacts = inspect_project_simulation_artifacts(
            run_project_path,
            since_timestamp=since_timestamp,
        )
        summary["artifacts"] = artifacts
        summary["artifact_validation"] = validate_axiem_mesh_artifacts(artifacts)

    errors: list[str] = []
    if not summary["mesh_created"]:
        errors.append("none of the configured mesh methods completed successfully")
    if (
        require_artifacts
        and not summary.get("artifact_validation", {}).get("ok", True)
    ):
        errors.extend(summary["artifact_validation"].get("errors", []))
    summary["ok"] = not errors
    summary["errors"] = errors
    return summary


def run_em_mesh_then_axiem_simulation(
    project: Any,
    office: Any,
    em: Any,
    em_config: dict[str, Any],
    execution: dict[str, Any],
    em_option_config: dict[str, Any],
    *,
    run_project_path: Path | None = None,
    paths: AwrRunPaths | None = None,
) -> dict[str, Any]:
    em_name = str(em_config.get("name", getattr(em, "Name", "EM_Structure")))
    dataset_name = em_config.get("dataset_name", "EM_Sim_DS0")
    run_simulation = bool(execution.get("run_simulation", False))
    run_mesh = bool(execution.get("run_mesh", run_simulation))
    summary: dict[str, Any] = {
        "run_mesh": run_mesh,
        "run_simulation": run_simulation,
        "em_structure": em_name,
        "dataset_name": dataset_name,
        "errors": [],
    }

    try:
        summary["em_activation"] = activate_em_structure(
            em,
            force_new_window=bool(
                execution.get("force_new_em_window_before_simulation", False)
            ),
        )
        summary["em_options"] = apply_em_option_overrides(em, em_option_config)
        if execution.get("require_em_option_overrides", False):
            override_errors = []
            for group_name in ("property_overrides", "option_overrides"):
                for item in summary["em_options"].get(group_name, []):
                    if not item.get("ok", False):
                        override_errors.append(
                            f"{group_name}.{item.get('name')}: {item.get('error')}"
                        )
            if override_errors:
                summary["errors"].extend(override_errors)
                summary["ok"] = False
                return summary

        if execution.get("force_resimulate", True):
            try:
                em.ForceResimulate()
                summary["force_resimulate"] = True
            except Exception as exc:
                summary["force_resimulate_error"] = f"{type(exc).__name__}: {exc}"
                if execution.get("require_force_resimulate", False):
                    summary["errors"].append(summary["force_resimulate_error"])
                    summary["ok"] = False
                    return summary

        if run_mesh and execution.get("mesh_before_simulation", True):
            mesh_started_at = time.time()
            mesh_method_names = execution.get("mesh_method_names")
            if mesh_method_names is None:
                mesh_method_names = ["CreateMesh"]
            elif isinstance(mesh_method_names, str):
                mesh_method_names = [mesh_method_names]
            summary["em_mesh"] = create_em_mesh(
                em,
                run_project_path=run_project_path,
                since_timestamp=mesh_started_at,
                require_artifacts=bool(execution.get("require_mesh_artifacts", False)),
                method_names=list(mesh_method_names),
            )
            if (
                execution.get("require_mesh_before_simulation", True)
                and not summary["em_mesh"].get("ok", False)
            ):
                summary["errors"].append(
                    "AXIEM mesh step failed before simulation: "
                    f"{summary['em_mesh'].get('errors', [])}"
                )
                summary["ok"] = False
                return summary
        else:
            summary["em_mesh"] = {"enabled": False}

        if not run_simulation:
            summary["ok"] = not summary["errors"]
            return summary

        simulation_started_at = time.time()
        summary["em_simulate_started"] = simulate_em_structure(em, dataset_name)
        summary["em_simulation_state_after_submit"] = em_simulation_state_summary(em)
        if not summary["em_simulate_started"]:
            summary["errors"].append(
                "AWR refused to submit the generated EM structure to AXIEM"
            )
            summary["ok"] = False
            return summary

        summary["simulation_wait"] = wait_for_project_simulation(
            project,
            office=office,
            em=em,
            timeout_s=float(execution.get("simulation_timeout_s", 7200)),
            poll_s=float(execution.get("simulation_poll_s", 5)),
            prefer_async_task_wait=bool(
                execution.get("prefer_wait_for_async_task", True)
            ),
            monitor_worker_processes=bool(
                execution.get("monitor_worker_processes", True)
            ),
            minimum_wait_s=float(execution.get("simulation_minimum_wait_s", 10)),
            worker_quiet_s=float(execution.get("simulation_worker_quiet_s", 20)),
            accept_clean_em_state=bool(
                execution.get("accept_clean_em_state_as_done", False)
            ),
        )
        summary["em_simulation_state"] = em_simulation_state_summary(em)
        if run_project_path is not None:
            summary["simulation_artifacts"] = inspect_project_simulation_artifacts(
                run_project_path,
                since_timestamp=simulation_started_at,
            )
            summary["simulation_artifact_validation"] = (
                validate_axiem_simulation_artifacts(
                    summary["simulation_artifacts"],
                    require_recent_dsf=bool(execution.get("require_recent_dsf", True)),
                )
            )
        simulation_log = try_em_simulation_log(em)
        if simulation_log and paths is not None:
            log_path = paths.run_dir / "generated_em_simulation.log"
            log_path.write_text(
                simulation_log,
                encoding="utf-8",
                errors="replace",
            )
            summary["simulation_log"] = str(log_path)
        elif simulation_log:
            summary["simulation_log_available"] = True

        if not summary["simulation_wait"].get("ended", False):
            summary["errors"].append(
                f"AWR/AXIEM simulation did not finish: {summary['simulation_wait']}"
            )
        if (
            execution.get("require_clean_after_simulation", True)
            and int(summary["em_simulation_state"].get("state", -1)) != 0
        ):
            summary["errors"].append(
                "Generated EM is still dirty after simulation: "
                f"{summary['em_simulation_state']}"
            )
        if (
            execution.get("require_simulation_artifacts", True)
            and not summary.get("simulation_artifact_validation", {}).get("ok", True)
        ):
            summary["errors"].append(
                "AXIEM returned, but fresh solver artifacts were not found: "
                f"{summary['simulation_artifact_validation']}"
            )
    except Exception as exc:
        summary["errors"].append(f"{type(exc).__name__}: {exc}")

    summary["ok"] = not summary["errors"]
    return summary


EM_OPTION_CONFIG_KEYS = {
    "em_mesh",
    "em_option_overrides",
    "em_property_overrides",
    "em_option_snapshot_names",
    "em_property_snapshot_names",
    "em_option_snapshot_all",
}


def merge_em_option_configs(*configs: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for config in configs:
        for key in EM_OPTION_CONFIG_KEYS:
            if key not in config:
                continue
            value = config[key]
            if isinstance(value, dict) and isinstance(merged.get(key), dict):
                merged[key] = deep_merge(merged[key], value)
            elif isinstance(value, list) and isinstance(merged.get(key), list):
                seen = {str(item) for item in merged[key]}
                merged[key].extend(item for item in value if str(item) not in seen)
            else:
                merged[key] = value
    return merged


def run_template_swap_on_open_project(
    office: Any,
    project: Any,
    config: dict[str, Any],
    paths: AwrRunPaths,
    *,
    connection_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Swap the fresh GDS into an already-open AWR template project.

    This is the AWR-workhorse part of ``run_template_swap``. Keeping it separate
    lets the same behavior run from an external COM bridge or from a project
    event script inside AWR's own Python runtime.
    """

    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    template_value = template_config.get("project_path") or awr_config.get("project_path")
    if not template_value:
        raise ValueError("template.project_path or awr.project_path is required.")

    template_path = repo_path(template_value, base=paths.run_dir)
    if not template_path.exists():
        raise FileNotFoundError(f"Template project does not exist: {template_path}")

    run_project_path = template_run_project_path(config, paths)
    template_hash = file_sha256(template_path)
    em_names = template_em_names(template_config)
    missing_em_names = [name for name in em_names if not project.EMStructures.Exists(name)]
    if missing_em_names:
        raise ValueError(
            "Template EM structure does not exist: " + ", ".join(missing_em_names)
        )

    library_name = template_config.get("replacement_library_name", "AUTO_CLEANED_LAYOUT")
    if project.CellLibraries.Exists(library_name):
        project.CellLibraries.Remove(library_name)
    project.CellLibraries.Import(library_name, str(paths.layout_gds), 0)
    project_units_summary = configure_project_units(project, config)
    global_definitions_summary = configure_manual_global_definitions(project, config)
    frequency_summary = configure_project_frequency_sweep(project, config)

    global_placement = config.get("em_structure", {}).get("placement", {})
    cell_name = template_config.get(
        "replacement_cell_name", global_placement.get("cell_name", "TOP")
    )
    swapped: dict[str, dict[str, Any]] = {}
    for em_name in em_names:
        placement = template_em_placement(config, template_config, em_name)
        em = project.EMStructures(em_name)
        before = summarize_template_em_objects(em)
        existing_port_snapshot = snapshot_em_ports_as_config(em)
        port_rebuild_options = template_port_rebuild_options(template_config)
        existing_ports_removed = False
        if port_rebuild_options.get("enabled", False) and port_rebuild_options.get(
            "remove_existing_ports", True
        ):
            em.Ports.RemoveAll()
            existing_ports_removed = True
        deleted = delete_template_layout_geometry(em, template_config)
        replacement_cell = em.DrawingObjects.AddCell(
            library_name,
            cell_name,
            um_to_m(placement.get("x_um", 0)),
            um_to_m(placement.get("y_um", 0)),
            float(placement.get("rotation_deg", 0)),
            bool(placement.get("flipped", False)),
        )
        flatten_summary = flatten_replacement_cell(replacement_cell, template_config)
        layer_remap_summary = remap_replacement_em_layers(
            project, em, template_config
        )
        metal_patch_summary = draw_metal_patches_if_requested(
            em, config, template_config, em_name
        )
        port_rebuild_summary = rebuild_template_ports_if_requested(
            em,
            config,
            template_config,
            em_name,
            existing_port_snapshot,
            existing_ports_removed,
        )
        port_layer_summary = repair_em_port_layers(em, template_config)
        em.Update()
        force_resimulate_ok = bool(em.ForceResimulate())
        swapped[em_name] = {
            "before": before,
            "deleted_old_layout_objects": deleted,
            "flatten_replacement_cell": flatten_summary,
            "replacement_em_layer_remap": layer_remap_summary,
            "metal_patch_rebuild": metal_patch_summary,
            "em_port_rebuild": port_rebuild_summary,
            "em_port_layer_repair": port_layer_summary,
            "replacement_placement_um": {
                "x": placement.get("x_um", 0),
                "y": placement.get("y_um", 0),
                "rotation": placement.get("rotation_deg", 0),
                "flipped": placement.get("flipped", False),
            },
            "force_resimulate_ok": force_resimulate_ok,
            "after": summarize_template_em_objects(em),
        }

    export_dir = repo_path(
        template_config.get("run_export_data_dir", paths.awr_outputs_dir),
        base=paths.run_dir,
    )
    schematic_summary: dict[str, Any] = {
        "skipped": True,
        "reason": "template build_configured_schematics is disabled",
    }
    if should_build_configured_schematics_for_template(config):
        schematic_summary = build_configured_schematics(project, config, em_names[0])
    resolved_output_files = configured_output_file_configs(config)
    output_file_setup: dict[str, Any] = {
        "configured_output_files": [],
        "skipped": not bool(resolved_output_files),
    }
    if resolved_output_files:
        output_file_setup = configure_project_output_files(
            project,
            resolved_output_files,
            export_dir,
            remove_existing=bool(
                template_config.get(
                    "remove_existing_output_files",
                    config.get("execute", {}).get("remove_existing_output_files", True),
                )
            ),
        )

    save_awr_project(project, run_project_path)

    simulation_summary: dict[str, Any] = {"run_simulation": False}
    run_simulation = bool(
        template_config.get(
            "simulate_after_swap",
            config.get("execute", {}).get("run_simulation", False),
        )
    )
    if run_simulation:
        print("[AWR] Starting template-swap simulation stage.", flush=True)
        dataset_name = config.get("em_structure", {}).get("dataset_name", "")
        if template_config.get("clear_export_dir_before_simulation", True):
            clear_directory_files(export_dir)
        simulation_summary = {
            "run_simulation": True,
            "dataset_name": dataset_name,
            "em_simulations": [],
            "direct_submit_failures": [],
        }
        if template_config.get("clear_temp_results_before_simulation", True):
            simulation_summary["temp_clear"] = clear_project_temp_results(
                run_project_path, paths.run_dir
            )
        if template_config.get("remove_stale_data_sets_before_simulation", True):
            simulation_summary["data_set_removal"] = remove_project_data_sets(project)
        for em_name in em_names:
            em = project.EMStructures(em_name)
            activation = activate_em_structure(
                em,
                force_new_window=bool(
                    template_config.get("force_new_em_window_before_simulation", False)
                ),
            )
            em_option_summary = apply_em_option_overrides(em, template_config)
            force_resimulate_ok = bool(em.ForceResimulate())
            state_before = em_simulation_state_summary(em)
            if template_config.get("skip_direct_em_simulation", False):
                simulate_ok = False
                direct_submit_skipped = True
                print(
                    f"[AWR] Skipping direct EMStructure.Simulate for {em_name}.",
                    flush=True,
                )
            else:
                direct_submit_skipped = False
                print(
                    f"[AWR] Submitting direct EMStructure.Simulate for {em_name}.",
                    flush=True,
                )
                simulate_ok = simulate_em_structure(em, dataset_name)
                print(
                    f"[AWR] Direct EMStructure.Simulate for {em_name} returned {simulate_ok}.",
                    flush=True,
                )
            em_result = {
                "em_structure": em_name,
                "force_resimulate_ok": force_resimulate_ok,
                "state_before": state_before,
                "activation": activation,
                "em_options": em_option_summary,
                "simulate_ok": simulate_ok,
                "direct_submit_skipped": direct_submit_skipped,
                "state_after_submit": em_simulation_state_summary(em),
            }
            if simulate_ok:
                em_result["wait"] = wait_for_project_simulation(
                    project,
                    office=office,
                    em=em,
                    timeout_s=float(template_config.get("simulation_timeout_s", 7200)),
                    poll_s=float(template_config.get("simulation_poll_s", 5)),
                    prefer_async_task_wait=bool(
                        template_config.get("prefer_wait_for_async_task", True)
                    ),
                    minimum_wait_s=float(
                        template_config.get("simulation_minimum_wait_s", 10)
                    ),
                    worker_quiet_s=float(
                        template_config.get("simulation_worker_quiet_s", 20)
                    ),
                    accept_clean_em_state=bool(
                        template_config.get("accept_clean_em_state_as_done", False)
                    ),
                )
                em_result["state_after_wait"] = em_simulation_state_summary(em)
            else:
                em_result["simulation_log"] = try_em_simulation_log(em)
            simulation_summary["em_simulations"].append(em_result)
            if not simulate_ok:
                if not direct_submit_skipped:
                    simulation_summary["direct_submit_failures"].append(em_result)
                if not (
                    direct_submit_skipped
                    or template_config.get("skip_direct_em_simulation", False)
                    or
                    template_config.get("fallback_to_output_file_simulation", False)
                    or template_config.get("allow_failed_em_simulation_export", False)
                ):
                    raise RuntimeError(
                        f"AWR refused to start EM simulation for {em_name}. "
                        f"State summary: {em_result}"
                    )
            elif not em_result["wait"].get("ended", False):
                raise TimeoutError(
                    f"AWR EM simulation for {em_name} did not finish before "
                    f"export. Wait summary: {em_result['wait']}"
                )
            elif em_result.get("state_after_wait", {}).get("dirty", False):
                if not template_config.get("allow_dirty_em_export", False):
                    raise RuntimeError(
                        f"AWR reported EM simulation complete for {em_name}, "
                        f"but the EM structure is still dirty. State summary: "
                        f"{em_result}"
                    )
        simulation_summary["temp_files_after_direct_em"] = inspect_project_temp_files(
            run_project_path
        )
        print("[AWR] Submitting output-file/project simulation.", flush=True)
        simulation_summary["output_files_simulate_ok"] = bool(
            project.OutputFiles.SimulateMeasurements()
        )
        print(
            "[AWR] Output-file/project simulation returned "
            f"{simulation_summary['output_files_simulate_ok']}.",
            flush=True,
        )
        if not simulation_summary["output_files_simulate_ok"]:
            raise RuntimeError(
                "AWR refused to start output-file/project simulation after "
                f"direct EM submit status: {simulation_summary['em_simulations']}"
            )
        simulation_summary["output_wait"] = wait_for_project_simulation(
            project,
            office=office,
            timeout_s=float(template_config.get("simulation_timeout_s", 7200)),
            poll_s=float(template_config.get("simulation_poll_s", 5)),
            prefer_async_task_wait=bool(
                template_config.get("prefer_wait_for_async_task", True)
            ),
            minimum_wait_s=float(
                template_config.get("simulation_minimum_wait_s", 10)
            ),
            worker_quiet_s=float(
                template_config.get("simulation_worker_quiet_s", 20)
            ),
        )
        print(
            f"[AWR] Output wait summary: {simulation_summary['output_wait']}",
            flush=True,
        )
        if not simulation_summary["output_wait"].get("ended", False):
            raise TimeoutError(
                "AWR output-file simulation did not finish before export. "
                f"Wait summary: {simulation_summary['output_wait']}"
            )
        simulation_summary["state_after_output_wait"] = {
            em_name: em_simulation_state_summary(project.EMStructures(em_name))
            for em_name in em_names
        }
        dirty_after_output_wait = {
            em_name: state
            for em_name, state in simulation_summary[
                "state_after_output_wait"
            ].items()
            if state.get("dirty", False)
        }
        simulation_summary["dirty_em_after_output_wait"] = dirty_after_output_wait
        if dirty_after_output_wait and not template_config.get(
            "allow_dirty_em_export", False
        ):
            raise RuntimeError(
                "AWR output-file simulation returned, but target EM structures "
                "are still dirty, so exporting now would reuse stale embedded "
                f"data. Dirty states: {dirty_after_output_wait}"
            )
        if template_config.get("export_after_simulation", True):
            print(f"[AWR] Exporting data files to {export_dir}.", flush=True)
            simulation_summary["export"] = export_project_data_files(
                project,
                export_dir,
                bool(template_config.get("also_write_data_as_text", False)),
                resolved_output_files or None,
            )

    save_awr_project(project, run_project_path)
    run_project_hash = file_sha256(run_project_path)
    if run_project_hash == template_hash:
        raise RuntimeError(
            "AWR template swap did not change the saved project file. "
            "The in-memory AWR project was edited, but the .emp on disk is "
            f"still byte-identical to the template: {run_project_path}"
        )

    before = aggregate_em_object_summaries(item["before"] for item in swapped.values())
    after = aggregate_em_object_summaries(item["after"] for item in swapped.values())
    deleted = aggregate_delete_summaries(
        item["deleted_old_layout_objects"] for item in swapped.values()
    )
    summary = {
        "template_project": str(template_path),
        "run_project": str(run_project_path),
        "layout_gds": str(paths.layout_gds),
        "em_structure": em_names[0] if len(em_names) == 1 else None,
        "em_structures": swapped,
        "replacement_library_name": library_name,
        "replacement_cell_name": cell_name,
        "connection": connection_info or {"strategy": "already_open_project"},
        "before": before,
        "deleted_old_layout_objects": deleted,
        "after": after,
        "project_units": project_units_summary,
        "global_definitions": global_definitions_summary,
        "frequency_sweep": frequency_summary,
        "schematics": schematic_summary,
        "output_file_setup": output_file_setup,
        "configured_output_files": output_file_setup.get("configured_output_files", []),
        "simulation": simulation_summary,
    }
    out_path = repo_path(
        template_config.get("run_summary_json", "awr_template_swap_summary.json"),
        base=paths.run_dir,
    )
    write_json(out_path, summary)
    summary["summary_json"] = str(out_path)
    return summary


def run_template_swap(config: dict[str, Any], paths: AwrRunPaths) -> dict[str, Any]:
    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    progress_path = paths.run_dir / "awr_project" / "template_swap_progress.jsonl"
    if template_config.get("write_progress_log", True) and progress_path.exists():
        progress_path.unlink()
    progress_enabled = bool(template_config.get("write_progress_log", True))
    if progress_enabled:
        append_progress(progress_path, "start_template_swap")
    template_value = template_config.get("project_path") or awr_config.get("project_path")
    if not template_value:
        raise ValueError("template.project_path or awr.project_path is required.")

    template_path = repo_path(template_value, base=paths.run_dir)
    if not template_path.exists():
        raise FileNotFoundError(f"Template project does not exist: {template_path}")

    run_project_path = template_run_project_path(config, paths)
    run_project_path.parent.mkdir(parents=True, exist_ok=True)
    if progress_enabled:
        append_progress(
            progress_path,
            "before_copy_template",
            template_path=str(template_path),
            run_project_path=str(run_project_path),
        )
    shutil.copy2(template_path, run_project_path)
    if progress_enabled:
        append_progress(progress_path, "after_copy_template")
    temp_clear_before_open: dict[str, Any] | None = None
    if template_config.get("clear_temp_results_before_simulation", True):
        if progress_enabled:
            append_progress(progress_path, "before_clear_temp_results")
        temp_clear_before_open = clear_project_temp_results(run_project_path, paths.run_dir)
        if progress_enabled:
            append_progress(progress_path, "after_clear_temp_results")

    if progress_enabled:
        append_progress(progress_path, "before_import_pyawr")
    mwoffice = import_pyawr(awr_config)
    if progress_enabled:
        append_progress(progress_path, "after_import_pyawr")
    win32com_client = None
    if awr_config.get("connection_strategy") == "isolated_com":
        try:
            import win32com.client
        except ModuleNotFoundError as exc:
            raise AwrApiUnavailable(
                "Template swap with isolated_com needs pywin32/win32com."
            ) from exc
        win32com_client = win32com.client

    if progress_enabled:
        append_progress(progress_path, "before_launch_or_attach_awr")
    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com_client,
        awr_config,
        visible=bool(template_config.get("visible", False)),
    )
    if progress_enabled:
        append_progress(progress_path, "after_launch_or_attach_awr", connection=connection_info)
    try:
        template_hash = file_sha256(template_path)
        if progress_enabled:
            append_progress(progress_path, "before_open_project")
        open_awr_project(office, run_project_path)
        if progress_enabled:
            append_progress(progress_path, "after_open_project")
        project = office.Project
        if progress_enabled:
            append_progress(progress_path, "before_configure_project_units")
        project_units_summary = configure_project_units(project, config)
        if progress_enabled:
            append_progress(
                progress_path,
                "after_configure_project_units",
                project_units=project_units_summary,
            )
            append_progress(progress_path, "before_configure_global_definitions")
        global_definitions_summary = configure_manual_global_definitions(project, config)
        if progress_enabled:
            append_progress(
                progress_path,
                "after_configure_global_definitions",
                global_definitions=global_definitions_summary,
            )
        em_names = template_em_names(template_config)
        if progress_enabled:
            append_progress(progress_path, "resolved_em_names", em_names=em_names)
        missing_em_names = [
            name for name in em_names if not project.EMStructures.Exists(name)
        ]
        if missing_em_names:
            raise ValueError(
                "Template EM structure does not exist: "
                + ", ".join(missing_em_names)
            )

        library_name = template_config.get(
            "replacement_library_name", "AUTO_CLEANED_LAYOUT"
        )
        if progress_enabled:
            append_progress(progress_path, "before_remove_replacement_library", library_name=library_name)
        if project.CellLibraries.Exists(library_name):
            project.CellLibraries.Remove(library_name)
        if progress_enabled:
            append_progress(progress_path, "before_import_replacement_library", layout_gds=str(paths.layout_gds))
        project.CellLibraries.Import(library_name, str(paths.layout_gds), 0)
        if progress_enabled:
            append_progress(progress_path, "after_import_replacement_library")
            append_progress(progress_path, "before_configure_frequency_sweep")
        frequency_summary = configure_project_frequency_sweep(project, config)
        if progress_enabled:
            append_progress(
                progress_path,
                "after_configure_frequency_sweep",
                frequency_sweep=frequency_summary,
            )

        global_placement = config.get("em_structure", {}).get("placement", {})
        cell_name = template_config.get(
            "replacement_cell_name", global_placement.get("cell_name", "TOP")
        )
        swapped: dict[str, dict[str, Any]] = {}
        for em_name in em_names:
            placement = template_em_placement(config, template_config, em_name)
            if progress_enabled:
                append_progress(progress_path, "before_em_swap", em_name=em_name, placement=placement)
            em = project.EMStructures(em_name)
            if progress_enabled:
                append_progress(progress_path, "before_summarize_objects", em_name=em_name)
            before = summarize_template_em_objects(em)
            if progress_enabled:
                append_progress(progress_path, "before_snapshot_existing_ports", em_name=em_name)
            existing_port_snapshot = snapshot_em_ports_as_config(em)
            if progress_enabled:
                append_progress(
                    progress_path,
                    "after_snapshot_existing_ports",
                    em_name=em_name,
                    port_count=len(existing_port_snapshot["ports"]),
                    errors=existing_port_snapshot["errors"],
                )
            port_rebuild_options = template_port_rebuild_options(template_config)
            existing_ports_removed = False
            if port_rebuild_options.get("enabled", False) and port_rebuild_options.get(
                "remove_existing_ports", True
            ):
                if progress_enabled:
                    append_progress(progress_path, "before_clear_existing_ports", em_name=em_name)
                em.Ports.RemoveAll()
                existing_ports_removed = True
                if progress_enabled:
                    append_progress(progress_path, "after_clear_existing_ports", em_name=em_name)
            if progress_enabled:
                append_progress(progress_path, "before_delete_template_layout", em_name=em_name)
            deleted = delete_template_layout_geometry(em, template_config)
            if progress_enabled:
                append_progress(progress_path, "after_delete_template_layout", em_name=em_name, deleted=deleted)
            if progress_enabled:
                append_progress(progress_path, "before_add_replacement_cell", em_name=em_name)
            replacement_cell = em.DrawingObjects.AddCell(
                library_name,
                cell_name,
                um_to_m(placement.get("x_um", 0)),
                um_to_m(placement.get("y_um", 0)),
                float(placement.get("rotation_deg", 0)),
                bool(placement.get("flipped", False)),
            )
            if progress_enabled:
                append_progress(progress_path, "after_add_replacement_cell", em_name=em_name)
            if progress_enabled:
                append_progress(progress_path, "before_flatten_replacement_cell", em_name=em_name)
            flatten_summary = flatten_replacement_cell(replacement_cell, template_config)
            if progress_enabled:
                append_progress(progress_path, "after_flatten_replacement_cell", em_name=em_name, flatten=flatten_summary)
            if progress_enabled:
                append_progress(progress_path, "before_layer_remap", em_name=em_name)
            layer_remap_summary = remap_replacement_em_layers(
                project, em, template_config
            )
            if progress_enabled:
                append_progress(progress_path, "after_layer_remap", em_name=em_name, layer_remap=layer_remap_summary)
            if progress_enabled:
                append_progress(progress_path, "before_metal_patch_rebuild", em_name=em_name)
            metal_patch_summary = draw_metal_patches_if_requested(
                em,
                config,
                template_config,
                em_name,
                progress_path if progress_enabled else None,
            )
            if progress_enabled:
                append_progress(progress_path, "after_metal_patch_rebuild", em_name=em_name, metal_patch_rebuild=metal_patch_summary)
            if progress_enabled:
                append_progress(progress_path, "before_port_rebuild", em_name=em_name)
            port_rebuild_summary = rebuild_template_ports_if_requested(
                em,
                config,
                template_config,
                em_name,
                existing_port_snapshot,
                existing_ports_removed,
                progress_path if progress_enabled else None,
            )
            if progress_enabled:
                append_progress(progress_path, "after_port_rebuild", em_name=em_name, port_rebuild=port_rebuild_summary)
            if progress_enabled:
                append_progress(progress_path, "before_port_layer_repair", em_name=em_name)
            port_layer_summary = repair_em_port_layers(em, template_config)
            if progress_enabled:
                append_progress(progress_path, "after_port_layer_repair", em_name=em_name, port_layer_repair=port_layer_summary)
            if progress_enabled:
                append_progress(progress_path, "before_em_update", em_name=em_name)
            em.Update()
            if progress_enabled:
                append_progress(progress_path, "after_em_update", em_name=em_name)
            if progress_enabled:
                append_progress(progress_path, "before_force_resimulate", em_name=em_name)
            force_resimulate_ok = bool(em.ForceResimulate())
            if progress_enabled:
                append_progress(progress_path, "after_force_resimulate", em_name=em_name, force_resimulate_ok=force_resimulate_ok)
            swapped[em_name] = {
                "before": before,
                "deleted_old_layout_objects": deleted,
                "flatten_replacement_cell": flatten_summary,
                "replacement_em_layer_remap": layer_remap_summary,
                "metal_patch_rebuild": metal_patch_summary,
                "em_port_rebuild": port_rebuild_summary,
                "em_port_layer_repair": port_layer_summary,
                "replacement_placement_um": {
                    "x": placement.get("x_um", 0),
                    "y": placement.get("y_um", 0),
                    "rotation": placement.get("rotation_deg", 0),
                    "flipped": placement.get("flipped", False),
                },
                "force_resimulate_ok": force_resimulate_ok,
                "after": summarize_template_em_objects(em),
            }

        export_dir = repo_path(
            template_config.get("run_export_data_dir", paths.awr_outputs_dir),
            base=paths.run_dir,
        )
        schematic_summary: dict[str, Any] = {
            "skipped": True,
            "reason": "template build_configured_schematics is disabled",
        }
        if should_build_configured_schematics_for_template(config):
            if progress_enabled:
                append_progress(progress_path, "before_build_configured_schematics")
            schematic_summary = build_configured_schematics(project, config, em_names[0])
            if progress_enabled:
                append_progress(
                    progress_path,
                    "after_build_configured_schematics",
                    schematics={
                        "built_count": len(schematic_summary.get("built", [])),
                        "errors": schematic_summary.get("errors", []),
                    },
                )
        resolved_output_files = configured_output_file_configs(config)
        output_file_setup: dict[str, Any] = {
            "configured_output_files": [],
            "skipped": not bool(resolved_output_files),
        }
        if resolved_output_files:
            if progress_enabled:
                append_progress(progress_path, "before_configure_output_files")
            output_file_setup = configure_project_output_files(
                project,
                resolved_output_files,
                export_dir,
                remove_existing=bool(
                    template_config.get(
                        "remove_existing_output_files",
                        config.get("execute", {}).get(
                            "remove_existing_output_files", True
                        ),
                    )
                ),
            )
            if progress_enabled:
                append_progress(
                    progress_path,
                    "after_configure_output_files",
                    output_file_count=output_file_setup.get("output_file_count"),
                    errors=output_file_setup.get("errors", []),
                )

        if progress_enabled:
            append_progress(progress_path, "before_save_after_swap")
        save_awr_project(project, run_project_path)
        if progress_enabled:
            append_progress(progress_path, "after_save_after_swap")

        simulation_summary: dict[str, Any] = {"run_simulation": False}
        run_simulation = bool(
            template_config.get(
                "simulate_after_swap",
                config.get("execute", {}).get("run_simulation", False),
            )
        )
        if run_simulation:
            print("[AWR] Starting template-swap simulation stage.", flush=True)
            dataset_name = config.get("em_structure", {}).get("dataset_name", "")
            if template_config.get("clear_export_dir_before_simulation", True):
                clear_directory_files(export_dir)
            simulation_summary = {
                "run_simulation": True,
                "dataset_name": dataset_name,
                "em_simulations": [],
                "direct_submit_failures": [],
            }
            if template_config.get("remove_stale_data_sets_before_simulation", True):
                simulation_summary["data_set_removal"] = remove_project_data_sets(project)
            for em_name in em_names:
                em = project.EMStructures(em_name)
                activation = activate_em_structure(
                    em,
                    force_new_window=bool(
                        template_config.get(
                            "force_new_em_window_before_simulation", False
                        )
                    ),
                )
                em_option_summary = apply_em_option_overrides(em, template_config)
                force_resimulate_ok = bool(em.ForceResimulate())
                state_before = em_simulation_state_summary(em)
                if template_config.get("skip_direct_em_simulation", False):
                    simulate_ok = False
                    direct_submit_skipped = True
                    print(
                        f"[AWR] Skipping direct EMStructure.Simulate for {em_name}.",
                        flush=True,
                    )
                else:
                    direct_submit_skipped = False
                    print(
                        f"[AWR] Submitting direct EMStructure.Simulate for {em_name}.",
                        flush=True,
                    )
                    simulate_ok = simulate_em_structure(em, dataset_name)
                    print(
                        f"[AWR] Direct EMStructure.Simulate for {em_name} returned {simulate_ok}.",
                        flush=True,
                    )
                em_result = {
                    "em_structure": em_name,
                    "force_resimulate_ok": force_resimulate_ok,
                    "state_before": state_before,
                    "activation": activation,
                    "em_options": em_option_summary,
                    "simulate_ok": simulate_ok,
                    "direct_submit_skipped": direct_submit_skipped,
                    "state_after_submit": em_simulation_state_summary(em),
                }
                if simulate_ok:
                    em_result["wait"] = wait_for_project_simulation(
                        project,
                        office=office,
                        em=em,
                        timeout_s=float(
                            template_config.get("simulation_timeout_s", 7200)
                        ),
                        poll_s=float(template_config.get("simulation_poll_s", 5)),
                        prefer_async_task_wait=bool(
                            template_config.get("prefer_wait_for_async_task", True)
                        ),
                        minimum_wait_s=float(
                            template_config.get("simulation_minimum_wait_s", 10)
                        ),
                        worker_quiet_s=float(
                            template_config.get("simulation_worker_quiet_s", 20)
                        ),
                        accept_clean_em_state=bool(
                            template_config.get("accept_clean_em_state_as_done", False)
                        ),
                    )
                    em_result["state_after_wait"] = em_simulation_state_summary(em)
                else:
                    em_result["simulation_log"] = try_em_simulation_log(em)
                simulation_summary["em_simulations"].append(em_result)
                if not simulate_ok:
                    if not direct_submit_skipped:
                        simulation_summary["direct_submit_failures"].append(em_result)
                    if not (
                        direct_submit_skipped
                        or template_config.get("skip_direct_em_simulation", False)
                        or
                        template_config.get("fallback_to_output_file_simulation", False)
                        or template_config.get(
                            "allow_failed_em_simulation_export", False
                        )
                    ):
                        raise RuntimeError(
                            f"AWR refused to start EM simulation for {em_name}. "
                            f"State summary: {em_result}"
                        )
                elif not em_result["wait"].get("ended", False):
                    simulation_summary["incomplete_em_simulation"] = True
                    if not template_config.get("allow_incomplete_em_simulation", False):
                        raise TimeoutError(
                            f"AWR EM simulation for {em_name} did not finish before "
                            f"export. Wait summary: {em_result['wait']}"
                        )
                elif em_result.get("state_after_wait", {}).get("dirty", False):
                    if not template_config.get("allow_dirty_em_export", False):
                        raise RuntimeError(
                            f"AWR reported EM simulation complete for {em_name}, "
                            f"but the EM structure is still dirty. State summary: "
                            f"{em_result}"
                        )
            simulation_summary["temp_files_after_direct_em"] = (
                inspect_project_temp_files(run_project_path)
            )
            skip_output_simulation = bool(
                simulation_summary.get("incomplete_em_simulation", False)
                and template_config.get("allow_incomplete_em_simulation", False)
            ) or bool(template_config.get("skip_output_file_simulation", False))
            if skip_output_simulation:
                simulation_summary["output_files_simulate_skipped"] = True
            else:
                print("[AWR] Submitting output-file/project simulation.", flush=True)
                simulation_summary["output_files_simulate_ok"] = bool(
                    project.OutputFiles.SimulateMeasurements()
                )
                print(
                    "[AWR] Output-file/project simulation returned "
                    f"{simulation_summary['output_files_simulate_ok']}.",
                    flush=True,
                )
            if skip_output_simulation:
                simulation_summary["output_wait"] = {"skipped": True}
            elif not simulation_summary["output_files_simulate_ok"]:
                raise RuntimeError(
                    "AWR refused to start output-file/project simulation after "
                    f"direct EM submit status: {simulation_summary['em_simulations']}"
                )
            elif "output_wait" not in simulation_summary:
                simulation_summary["output_wait"] = wait_for_project_simulation(
                    project,
                    office=office,
                    timeout_s=float(template_config.get("simulation_timeout_s", 7200)),
                    poll_s=float(template_config.get("simulation_poll_s", 5)),
                    prefer_async_task_wait=bool(
                        template_config.get("prefer_wait_for_async_task", True)
                    ),
                    minimum_wait_s=float(
                        template_config.get("simulation_minimum_wait_s", 10)
                    ),
                    worker_quiet_s=float(
                        template_config.get("simulation_worker_quiet_s", 20)
                    ),
                )
            print(
                f"[AWR] Output wait summary: {simulation_summary['output_wait']}",
                flush=True,
            )
            if (
                not simulation_summary["output_wait"].get("skipped", False)
                and not simulation_summary["output_wait"].get("ended", False)
            ):
                raise TimeoutError(
                    "AWR output-file simulation did not finish before export. "
                    f"Wait summary: {simulation_summary['output_wait']}"
                )
            simulation_summary["state_after_output_wait"] = {
                em_name: em_simulation_state_summary(project.EMStructures(em_name))
                for em_name in em_names
            }
            dirty_after_output_wait = {
                em_name: state
                for em_name, state in simulation_summary[
                    "state_after_output_wait"
                ].items()
                if state.get("dirty", False)
            }
            simulation_summary["dirty_em_after_output_wait"] = dirty_after_output_wait
            if dirty_after_output_wait and not template_config.get(
                "allow_dirty_em_export", False
            ):
                raise RuntimeError(
                    "AWR output-file simulation returned, but target EM structures "
                    "are still dirty, so exporting now would reuse stale embedded "
                    f"data. Dirty states: {dirty_after_output_wait}"
                )
            if template_config.get("export_after_simulation", True):
                print(f"[AWR] Exporting data files to {export_dir}.", flush=True)
                simulation_summary["export"] = export_project_data_files(
                    project,
                    export_dir,
                    bool(template_config.get("also_write_data_as_text", False)),
                    resolved_output_files or None,
                )

        save_awr_project(project, run_project_path)
        run_project_hash = file_sha256(run_project_path)
        if run_project_hash == template_hash:
            raise RuntimeError(
                "AWR template swap did not change the saved project file. "
                "The in-memory AWR project was edited, but the .emp on disk is "
                f"still byte-identical to the template: {run_project_path}"
            )
        before = aggregate_em_object_summaries(
            item["before"] for item in swapped.values()
        )
        after = aggregate_em_object_summaries(
            item["after"] for item in swapped.values()
        )
        deleted = aggregate_delete_summaries(
            item["deleted_old_layout_objects"] for item in swapped.values()
        )
        summary = {
            "template_project": str(template_path),
            "run_project": str(run_project_path),
            "layout_gds": str(paths.layout_gds),
            "em_structure": em_names[0] if len(em_names) == 1 else None,
            "em_structures": swapped,
            "replacement_library_name": library_name,
            "replacement_cell_name": cell_name,
            "connection": connection_info,
            "before": before,
            "deleted_old_layout_objects": deleted,
            "after": after,
            "temp_clear_before_open": temp_clear_before_open,
            "project_units": project_units_summary,
            "global_definitions": global_definitions_summary,
            "frequency_sweep": frequency_summary,
            "schematics": schematic_summary,
            "output_file_setup": output_file_setup,
            "configured_output_files": output_file_setup.get("configured_output_files", []),
            "simulation": simulation_summary,
        }
        out_path = repo_path(
            template_config.get("run_summary_json", "awr_template_swap_summary.json"),
            base=paths.run_dir,
        )
        write_json(out_path, summary)
        summary["summary_json"] = str(out_path)
        if template_config.get("hard_exit_after_template_swap", False) and not simulation_summary.get(
            "run_simulation", False
        ):
            if progress_enabled:
                append_progress(progress_path, "hard_exit_after_template_swap")
            os._exit(0)
        return summary
    finally:
        if connection_info.get("owns_process", False) or awr_config.get(
            "quit_after_run", False
        ):
            try:
                office.Project.Saved = True
                office.Project.Close(False, "")
            except Exception:
                pass
            try:
                office.Quit()
            except Exception:
                pass


def run_template_direct_em_simulation(
    config: dict[str, Any], paths: AwrRunPaths
) -> dict[str, Any]:
    awr_config = config.get("awr", {})
    template_config = config.get("template") or {}
    template_value = template_config.get("project_path") or awr_config.get("project_path")
    if not template_value:
        raise ValueError("template.project_path or awr.project_path is required.")

    template_path = repo_path(template_value, base=paths.run_dir)
    if not template_path.exists():
        raise FileNotFoundError(f"Template project does not exist: {template_path}")

    run_project_path = template_run_project_path(config, paths)
    run_project_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template_path, run_project_path)

    temp_clear_before_open: dict[str, Any] | None = None
    if template_config.get("clear_temp_results_before_simulation", True):
        temp_clear_before_open = clear_project_temp_results(run_project_path, paths.run_dir)

    mwoffice = import_pyawr(awr_config)
    try:
        import win32com.client
    except ModuleNotFoundError as exc:
        raise AwrApiUnavailable(
            "Template direct EM simulation needs pywin32/win32com."
        ) from exc

    office, connection_info = launch_or_attach_awr_application(
        mwoffice,
        win32com.client,
        awr_config,
        visible=bool(template_config.get("visible", False)),
    )
    try:
        open_awr_project(office, run_project_path)
        project = office.Project
        em_names = template_em_names(template_config)
        missing_em_names = [
            name for name in em_names if not project.EMStructures.Exists(name)
        ]
        if missing_em_names:
            raise ValueError(
                "Template EM structure does not exist: "
                + ", ".join(missing_em_names)
            )

        frequency_summary = configure_project_frequency_sweep(project, config)
        dataset_name = config.get("em_structure", {}).get("dataset_name", "")
        simulation_summary = {
            "run_simulation": True,
            "dataset_name": dataset_name,
            "em_simulations": [],
            "direct_submit_failures": [],
        }
        if template_config.get("remove_stale_data_sets_before_simulation", True):
            simulation_summary["data_set_removal"] = remove_project_data_sets(project)

        for em_name in em_names:
            em = project.EMStructures(em_name)
            activation = activate_em_structure(
                em,
                force_new_window=bool(
                    template_config.get("force_new_em_window_before_simulation", False)
                ),
            )
            em_option_summary = apply_em_option_overrides(em, template_config)
            force_resimulate_ok = bool(em.ForceResimulate())
            state_before = em_simulation_state_summary(em)
            print(
                f"[AWR] Submitting direct template EMStructure.Simulate for {em_name}.",
                flush=True,
            )
            simulate_ok = simulate_em_structure(em, dataset_name)
            print(
                "[AWR] Direct template EMStructure.Simulate for "
                f"{em_name} returned {simulate_ok}.",
                flush=True,
            )
            em_result = {
                "em_structure": em_name,
                "force_resimulate_ok": force_resimulate_ok,
                "state_before": state_before,
                "activation": activation,
                "em_options": em_option_summary,
                "simulate_ok": simulate_ok,
                "state_after_submit": em_simulation_state_summary(em),
            }
            if simulate_ok:
                em_result["wait"] = wait_for_project_simulation(
                    project,
                    office=office,
                    em=em,
                    timeout_s=float(template_config.get("simulation_timeout_s", 7200)),
                    poll_s=float(template_config.get("simulation_poll_s", 5)),
                    prefer_async_task_wait=bool(
                        template_config.get("prefer_wait_for_async_task", True)
                    ),
                    minimum_wait_s=float(
                        template_config.get("simulation_minimum_wait_s", 10)
                    ),
                    worker_quiet_s=float(
                        template_config.get("simulation_worker_quiet_s", 20)
                    ),
                    accept_clean_em_state=bool(
                        template_config.get("accept_clean_em_state_as_done", False)
                    ),
                )
                em_result["state_after_wait"] = em_simulation_state_summary(em)
            else:
                em_result["simulation_log"] = try_em_simulation_log(em)
                simulation_summary["direct_submit_failures"].append(em_result)

            simulation_summary["em_simulations"].append(em_result)
            if not simulate_ok:
                raise RuntimeError(
                    f"AWR refused to start EM simulation for {em_name}. "
                    f"State summary: {em_result}"
                )
            if not em_result["wait"].get("ended", False):
                raise TimeoutError(
                    f"AWR EM simulation for {em_name} did not finish. "
                    f"Wait summary: {em_result['wait']}"
                )

        save_awr_project(project, run_project_path)
        summary = {
            "template_project": str(template_path),
            "run_project": str(run_project_path),
            "em_structures": em_names,
            "connection": connection_info,
            "temp_clear_before_open": temp_clear_before_open,
            "frequency_sweep": frequency_summary,
            "simulation": simulation_summary,
        }
        out_path = repo_path(
            template_config.get(
                "direct_sim_summary_json",
                "awr_project/template_direct_simulation_summary.json",
            ),
            base=paths.run_dir,
        )
        write_json(out_path, summary)
        summary["summary_json"] = str(out_path)
        return summary
    finally:
        if connection_info.get("owns_process", False) or awr_config.get(
            "quit_after_run", False
        ):
            try:
                office.Project.Saved = True
                office.Project.Close(False, "")
            except Exception:
                pass
            try:
                office.Quit()
            except Exception:
                pass


def first_template_em_name(template_config: dict[str, Any]) -> str:
    selected = template_config.get("selected_em_structures", [])
    if isinstance(selected, str):
        return selected
    if selected:
        return selected[0]
    return "QLRO_Prot7"


def template_em_names(template_config: dict[str, Any]) -> list[str]:
    targets = template_config.get("target_em_structures")
    if targets is None:
        targets = template_config.get("target_em_structure")
    if targets is None:
        targets = template_config.get("selected_em_structures", [])
    if isinstance(targets, str):
        targets = [targets]
    names = [str(name) for name in targets if str(name)]
    return names or [first_template_em_name(template_config)]


def aggregate_em_object_summaries(summaries: Any) -> dict[str, Any]:
    totals = {
        "total": 0,
        "port_elements": 0,
        "enclosures": 0,
        "em_layer_0_layout": 0,
        "em_layer_3_patches": 0,
        "cell_instances": 0,
        "other": 0,
        "samples": [],
        "by_category_layer": {},
    }
    for summary in summaries:
        for key in (
            "total",
            "port_elements",
            "enclosures",
            "em_layer_0_layout",
            "em_layer_3_patches",
            "cell_instances",
            "other",
        ):
            totals[key] += int(summary.get(key, 0))
        if len(totals["samples"]) < 20:
            remaining = 20 - len(totals["samples"])
            totals["samples"].extend(summary.get("samples", [])[:remaining])
        for category, layer_counts in summary.get("by_category_layer", {}).items():
            target = totals["by_category_layer"].setdefault(category, {})
            for layer_name, count in layer_counts.items():
                target[layer_name] = int(target.get(layer_name, 0)) + int(count)
    return totals


def aggregate_delete_summaries(summaries: Any) -> dict[str, Any]:
    total = {"target_count": 0, "deleted_count": 0, "errors": []}
    for summary in summaries:
        total["target_count"] += int(summary.get("target_count", 0))
        total["deleted_count"] += int(summary.get("deleted_count", 0))
        total["errors"].extend(summary.get("errors", []))
    return total


def summarize_template_em_objects(em: Any) -> dict[str, Any]:
    counts = {
        "total": em.DrawingObjects.Count,
        "port_elements": 0,
        "enclosures": 0,
        "em_layer_0_layout": 0,
        "em_layer_3_patches": 0,
        "cell_instances": 0,
        "other": 0,
    }
    samples: list[dict[str, Any]] = []
    by_category_layer: dict[str, dict[str, int]] = {}
    for index, drawing_object in enumerate(em.DrawingObjects, start=1):
        info = drawing_object_info(drawing_object)
        category = template_object_category(info)
        counts[category] = counts.get(category, 0) + 1
        layer_name = drawing_layer_name_from_info(info)
        if layer_name:
            layer_counts = by_category_layer.setdefault(category, {})
            layer_counts[layer_name] = int(layer_counts.get(layer_name, 0)) + 1
        if len(samples) < 20:
            samples.append({"index": index, "category": category, "info": info})
    return {**counts, "samples": samples, "by_category_layer": by_category_layer}


def drawing_layer_name_from_info(info: str) -> str | None:
    if "[" not in info or "]" not in info:
        return None
    start = info.find("[") + 1
    end = info.find("]", start)
    if end <= start:
        return None
    layer_name = info[start:end].strip()
    return layer_name or None


def delete_template_layout_geometry(
    em: Any, template_config: dict[str, Any]
) -> dict[str, Any]:
    delete_substrings = template_config.get("delete_old_layout_substrings", ["EM Layer=0"])
    delete_categories = set(
        template_config.get(
            "delete_old_layout_categories",
            ["em_layer_0_layout", "cell_instances", "other"],
        )
    )
    keep_substrings = template_config.get(
        "keep_old_layout_substrings", ["Element: PORT.", "EM Layer=3"]
    )
    keep_all_substring_groups = template_config.get(
        "keep_old_layout_all_substrings", []
    )
    keep_categories = set(
        template_config.get(
            "keep_old_layout_categories", ["port_elements", "em_layer_3_patches"]
        )
    )
    targets = []
    for drawing_object in em.DrawingObjects:
        info = drawing_object_info(drawing_object)
        category = template_object_category(info)
        if category in keep_categories:
            continue
        if any(keep in info for keep in keep_substrings):
            continue
        if any(
            all(str(keep) in info for keep in keep_group)
            for keep_group in keep_all_substring_groups
        ):
            continue
        if category in delete_categories or any(delete in info for delete in delete_substrings):
            targets.append(drawing_object)

    errors = []
    deleted = 0
    for drawing_object in targets:
        try:
            if drawing_object.Delete():
                deleted += 1
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
    return {"target_count": len(targets), "deleted_count": deleted, "errors": errors}


def flatten_replacement_cell(
    drawing_object: Any, template_config: dict[str, Any]
) -> dict[str, Any]:
    if not template_config.get("flatten_replacement_cell", True):
        return {"enabled": False}
    flatten_level = int(template_config.get("replacement_flatten_level", 65000))
    merge_pos_neg_layers = bool(
        template_config.get("replacement_flatten_merge_pos_neg_layers", False)
    )
    summary: dict[str, Any] = {
        "enabled": True,
        "flatten_level": flatten_level,
        "merge_pos_neg_layers": merge_pos_neg_layers,
    }
    try:
        shapes = drawing_object.Flatten(flatten_level, merge_pos_neg_layers)
        summary["ok"] = True
        summary["shape_count"] = int(shapes.Count)
    except Exception as exc:
        summary["ok"] = False
        summary["error"] = f"{type(exc).__name__}: {exc}"
        if template_config.get("require_replacement_cell_flatten", True):
            raise
    return summary


def remap_replacement_em_layers(
    project: Any, em: Any, template_config: dict[str, Any]
) -> dict[str, Any]:
    if (
        "remap_replacement_em_layers" not in template_config
        and "replacement_em_layer_remaps" not in template_config
    ):
        return {"enabled": False, "reason": "no explicit replacement layer remaps"}
    if not template_config.get("remap_replacement_em_layers", True):
        return {"enabled": False}

    remaps = template_config.get("replacement_em_layer_remaps", [])
    mapping_names = template_config.get("replacement_em_layer_mapping_names", ["Default"])
    require_found = bool(template_config.get("require_replacement_em_layer_remap", True))
    process_name = str(em.ProcessDefinition)
    layer_setup = project.ProcessDefinitions(process_name).LayerSetup
    target_mapping_names = {
        str(name) for name in mapping_names if str(name)
    }

    changed: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    errors: list[str] = []
    for remap in remaps:
        drawing_layer = str(remap["drawing_layer"])
        found = False
        for em_mapping in layer_setup.EMLayerMappings:
            mapping_name = str(em_mapping.Name)
            if target_mapping_names and mapping_name not in target_mapping_names:
                continue
            for entry in em_mapping.Entries:
                if str(entry.DrawingLayer) != drawing_layer:
                    continue
                found = True
                before = {
                    "mapping": mapping_name,
                    "drawing_layer": drawing_layer,
                    "em_layer": int(entry.EMLayer),
                    "material": str(entry.Material),
                    "is_via": bool(entry.IsVia),
                }
                try:
                    if "em_layer" in remap:
                        entry.EMLayer = int(remap["em_layer"])
                    if "material" in remap and remap["material"] is not None:
                        entry.Material = str(remap["material"])
                    if "is_via" in remap:
                        entry.IsVia = bool(remap["is_via"])
                    after = {
                        "mapping": mapping_name,
                        "drawing_layer": drawing_layer,
                        "em_layer": int(entry.EMLayer),
                        "material": str(entry.Material),
                        "is_via": bool(entry.IsVia),
                    }
                    changed.append({"before": before, "after": after})
                except Exception as exc:
                    errors.append(
                        f"{drawing_layer} in {mapping_name}: {type(exc).__name__}: {exc}"
                    )
        if not found:
            missing.append({"drawing_layer": drawing_layer})

    summary = {
        "enabled": True,
        "process_definition": process_name,
        "requested": remaps,
        "mapping_names": mapping_names,
        "changed_count": len(changed),
        "changed": changed,
        "missing": missing,
        "errors": errors,
    }
    if errors:
        raise RuntimeError(f"Failed to remap replacement EM layers: {summary}")
    if require_found and missing:
        raise RuntimeError(f"Replacement EM layer remap targets were missing: {summary}")
    return summary


def repair_em_port_layers(em: Any, template_config: dict[str, Any]) -> dict[str, Any]:
    if not template_config.get("repair_em_port_layers", True):
        return {"enabled": False}

    target_layer = int(template_config.get("em_port_layer", 3))
    repair_all = bool(template_config.get("repair_all_em_port_layers", False))
    require_success = bool(template_config.get("require_em_port_layer_repair", True))
    repairs: list[dict[str, Any]] = []
    errors: list[str] = []
    invalid_after: list[dict[str, Any]] = []

    for port in em.Ports:
        try:
            before_layer = int(port.Layer)
        except Exception:
            before_layer = 0
        if repair_all or before_layer <= 0:
            item = {
                "port": int(port.Number),
                "before_layer": before_layer,
                "target_layer": target_layer,
            }
            try:
                port.Layer = target_layer
                item["ok"] = True
                item["after_layer"] = int(port.Layer)
            except Exception as exc:
                item["ok"] = False
                item["error"] = f"{type(exc).__name__}: {exc}"
                errors.append(f"port {port.Number}: {type(exc).__name__}: {exc}")
            repairs.append(item)

    for port in em.Ports:
        try:
            layer = int(port.Layer)
        except Exception:
            layer = 0
        if layer <= 0:
            invalid_after.append({"port": int(port.Number), "layer": layer})

    summary = {
        "enabled": True,
        "target_layer": target_layer,
        "repair_all": repair_all,
        "repair_count": len(repairs),
        "repairs": repairs,
        "invalid_after": invalid_after,
        "errors": errors,
    }
    if require_success and (errors or invalid_after):
        raise RuntimeError(f"Failed to repair EM port layers: {summary}")
    return summary


def template_port_rebuild_options(template_config: dict[str, Any]) -> dict[str, Any]:
    options = dict(template_config.get("port_rebuild", {}))
    legacy_keys = {
        "rebuild_ports": "enabled",
        "rebuild_port_source": "source",
        "filter_rebuilt_ports_to_simulation_scope": "filter_to_simulation_scope",
        "remove_existing_ports_before_rebuild": "remove_existing_ports",
        "require_rebuilt_ports": "require_ports",
        "em_port_layer": "target_layer",
    }
    for old_key, new_key in legacy_keys.items():
        if old_key in template_config and new_key not in options:
            options[new_key] = template_config[old_key]
    return options


def port_type_code(value: Any) -> int:
    if isinstance(value, int):
        return value
    name = str(value or "edge").lower()
    if "edge" in name or name in {"1", "edge_port", "mwspt_edgeport"}:
        return 1
    if "internal" in name or name in {"2", "internal_port", "mwspt_internalport"}:
        return 2
    raise ValueError(f"Unsupported EM port type: {value!r}")


def port_flags_code(value: Any) -> int:
    if isinstance(value, int):
        return value
    name = str(value or "none").lower().replace("-", "_").replace(" ", "_")
    if name in {"none", "mwemp_none", "default", "0"}:
        return 0
    flags = {
        "edge_to_ground": 1,
        "extend_upward": 2,
        "extend_as_metal": 4,
        "extend_up_down": 8,
        "lumped_predefined": 16,
        "auto": 32,
        "wave": 64,
        "wave_custom_extent": 128,
        "lumped_differential": 256,
        "common_ground": 512,
        "common_gnd_port": 512,
    }
    if name in flags:
        return flags[name]
    raise ValueError(f"Unsupported EM port flag/type setting: {value!r}")


def edge_segment_from_port_config(port_config: dict[str, Any]) -> dict[str, float]:
    segment = port_config.get("edge_segment_um")
    if isinstance(segment, dict):
        return {
            "x1": float(segment["x1"]),
            "y1": float(segment["y1"]),
            "x2": float(segment["x2"]),
            "y2": float(segment["y2"]),
        }
    if isinstance(segment, list) and len(segment) == 2:
        return {
            "x1": float(segment[0][0]),
            "y1": float(segment[0][1]),
            "x2": float(segment[1][0]),
            "y2": float(segment[1][1]),
        }
    edge = port_config.get("edge_um")
    if isinstance(edge, list) and len(edge) == 2:
        return {
            "x1": float(edge[0][0]),
            "y1": float(edge[0][1]),
            "x2": float(edge[1][0]),
            "y2": float(edge[1][1]),
        }
    raise ValueError(
        "Port config needs edge_segment_um={x1,y1,x2,y2} or edge_um=[[x1,y1],[x2,y2]]. "
        f"Bad port config: {port_config}"
    )


def snapshot_em_ports_as_config(em: Any) -> dict[str, Any]:
    ports: list[dict[str, Any]] = []
    errors: list[str] = []
    for port in em.Ports:
        try:
            vertices = list(port.Vertices)
            if len(vertices) < 2:
                raise ValueError(f"expected at least 2 vertices, found {len(vertices)}")
            item: dict[str, Any] = {
                "number": int(port.Number),
                "type": "edge",
                "layer": int(port.Layer),
                "deembed": bool(port.Deembed),
                "reference_plane_um": m_to_um(port.ReferencePlaneDist),
                "edge_segment_um": {
                    "x1": m_to_um(vertices[0].x),
                    "y1": m_to_um(vertices[0].y),
                    "x2": m_to_um(vertices[1].x),
                    "y2": m_to_um(vertices[1].y),
                },
            }
            try:
                item["impedance_ohm"] = float(port.Termination.Impedance.Real)
                item["impedance_imag_ohm"] = float(
                    port.Termination.Impedance.Imaginary
                )
                item["excitation_port"] = bool(port.Termination.ExcitationPort)
                item["relative_power_dbm"] = float(
                    port.Termination.ExcitationSignalSize
                )
                item["phase_deg"] = float(port.Termination.ExcitationAngle)
            except Exception as exc:
                item["termination_snapshot_error"] = f"{type(exc).__name__}: {exc}"
            ports.append(item)
        except Exception as exc:
            errors.append(
                f"port {getattr(port, 'Number', '<unknown>')}: {type(exc).__name__}: {exc}"
            )
    return {"ports": ports, "errors": errors}


def translated_port_config(port_config: dict[str, Any], dx_um: float, dy_um: float) -> dict[str, Any]:
    item = dict(port_config)
    segment = edge_segment_from_port_config(item)
    item["edge_segment_um"] = {
        "x1": segment["x1"] + dx_um,
        "y1": segment["y1"] + dy_um,
        "x2": segment["x2"] + dx_um,
        "y2": segment["y2"] + dy_um,
    }
    return item


def rectangle_from_patch_config(patch_config: dict[str, Any]) -> dict[str, float]:
    rectangle = patch_config.get("rectangle_um")
    if isinstance(rectangle, dict):
        return {
            "x_um": float(rectangle["x_um"]),
            "y_um": float(rectangle["y_um"]),
            "width_um": float(rectangle["width_um"]),
            "height_um": float(rectangle["height_um"]),
        }
    if all(key in patch_config for key in ("x_um", "y_um", "width_um", "height_um")):
        return {
            "x_um": float(patch_config["x_um"]),
            "y_um": float(patch_config["y_um"]),
            "width_um": float(patch_config["width_um"]),
            "height_um": float(patch_config["height_um"]),
        }
    raise ValueError(f"Metal patch config needs rectangle_um or x/y/width/height: {patch_config}")


def translated_metal_patch_config(
    patch_config: dict[str, Any], dx_um: float, dy_um: float
) -> dict[str, Any]:
    item = dict(patch_config)
    rectangle = rectangle_from_patch_config(item)
    item["rectangle_um"] = {
        "x_um": rectangle["x_um"] + dx_um,
        "y_um": rectangle["y_um"] + dy_um,
        "width_um": rectangle["width_um"],
        "height_um": rectangle["height_um"],
    }
    return item


def load_klayout_port_map(config: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    port_map_value = (
        options.get("port_map_json")
        or config.get("layout", {}).get("port_map_json")
        or "layout/awr_port_map.json"
    )
    run_id = config.get("run_id", "qlro_awr_smoke")
    run_root = repo_path(config.get("outputs", {}).get("run_root", "automation_runs"))
    port_map_path = repo_path(port_map_value, base=run_root / run_id)
    if not port_map_path.exists():
        raise FileNotFoundError(f"KLayout AWR port map does not exist: {port_map_path}")
    port_map = load_json(port_map_path)
    port_map["_path"] = str(port_map_path)
    if "ports" not in port_map:
        raise ValueError(f"KLayout AWR port map is missing 'ports': {port_map_path}")
    return port_map


def normalize_coordinate_frame(value: Any) -> str:
    name = str(value or "cell").lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "centered_cell": "cell",
        "centered_gds": "gds",
        "centered_gds_cell": "cell",
        "gds_cell": "gds",
        "klayout_cell": "cell",
        "layout_cell": "cell",
    }
    return aliases.get(name, name)


def filter_items_by_roles(items: list[dict[str, Any]], roles: list[str] | None) -> list[dict[str, Any]]:
    if not roles:
        return items
    role_set = {str(role) for role in roles}
    return [item for item in items if str(item.get("role", "")) in role_set]


def generated_source_options(
    config: dict[str, Any],
    em_config: dict[str, Any],
    key: str,
    *,
    default_enabled: bool,
    default_source: str = "klayout_port_map",
) -> dict[str, Any]:
    options = dict(em_config.get(key, {}))
    options.setdefault("enabled", default_enabled)
    options.setdefault("source", default_source)
    options.setdefault(
        "port_map_json",
        config.get("layout", {}).get("port_map_json", "layout/awr_port_map.json"),
    )
    options.setdefault("port_map_coordinate_frame", "cell")
    options.setdefault("filter_to_simulation_scope", True)
    return options


def generated_em_placement_offset_um(em_config: dict[str, Any]) -> tuple[float, float]:
    placement = em_config.get("placement", {})
    return float(placement.get("x_um", 0)), float(placement.get("y_um", 0))


def configured_metal_patches_for_generated_em(
    config: dict[str, Any],
    em_config: dict[str, Any],
    options: dict[str, Any],
) -> dict[str, Any]:
    source = str(options.get("source", "klayout_port_map")).lower()
    if source in {"none", "disabled"}:
        return {
            "enabled": False,
            "source": source,
            "map_path": None,
            "coordinate_frame": "",
            "patches": [],
            "count": 0,
        }
    if source in {"config", "configured", "manual"}:
        patches = options.get("patches", [])
        coordinate_frame = normalize_coordinate_frame(options.get("coordinate_frame", "em"))
        map_path = None
    elif source in {"klayout_port_map", "port_map", "klayout"}:
        port_map = load_klayout_port_map(config, options)
        patches = port_map.get("metal_patches", [])
        coordinate_frame = normalize_coordinate_frame(
            options.get(
                "port_map_coordinate_frame",
                port_map.get("coordinate_frame", "cell"),
            )
        )
        map_path = port_map.get("_path")
    else:
        raise ValueError(f"Unsupported generated EM metal patch source: {source!r}")

    patch_list = [dict(patch_config) for patch_config in patches]
    patch_list = filter_items_by_roles(patch_list, options.get("roles"))
    if coordinate_frame in {"cell", "layout", "gds"}:
        dx_um, dy_um = generated_em_placement_offset_um(em_config)
        patch_list = [
            translated_metal_patch_config(patch_config, dx_um, dy_um)
            for patch_config in patch_list
        ]
    elif coordinate_frame in {"awr", "em", "absolute"}:
        patch_list = [dict(patch_config) for patch_config in patch_list]
    else:
        raise ValueError(f"Unsupported metal patch coordinate frame: {coordinate_frame!r}")

    return {
        "enabled": True,
        "source": source,
        "map_path": map_path,
        "coordinate_frame": coordinate_frame,
        "patches": patch_list,
        "count": len(patch_list),
    }


def configured_ports_for_generated_em(
    config: dict[str, Any],
    em_config: dict[str, Any],
    options: dict[str, Any],
) -> dict[str, Any]:
    source = str(options.get("source", "klayout_port_map")).lower()
    if source in {"config", "configured", "manual"}:
        ports = options.get("ports", em_config.get("ports", []))
        coordinate_frame = normalize_coordinate_frame(options.get("coordinate_frame", "em"))
        map_path = None
    elif source in {"klayout_port_map", "port_map", "klayout"}:
        port_map = load_klayout_port_map(config, options)
        ports = port_map["ports"]
        coordinate_frame = normalize_coordinate_frame(
            options.get(
                "port_map_coordinate_frame",
                port_map.get("coordinate_frame", "cell"),
            )
        )
        map_path = port_map.get("_path")
    else:
        raise ValueError(f"Unsupported generated EM port source: {source!r}")

    port_list = [dict(port_config) for port_config in ports]
    if coordinate_frame in {"cell", "layout", "gds"}:
        dx_um, dy_um = generated_em_placement_offset_um(em_config)
        port_list = [
            translated_port_config(port_config, dx_um, dy_um)
            for port_config in port_list
        ]
    elif coordinate_frame in {"awr", "em", "absolute"}:
        port_list = [dict(port_config) for port_config in port_list]
    else:
        raise ValueError(f"Unsupported KLayout port map coordinate frame: {coordinate_frame!r}")

    filter_summary = filter_port_configs_to_scope(
        port_list,
        config.get("simulation_scope", {}),
        options,
    )
    return {
        "source": source,
        "map_path": map_path,
        "coordinate_frame": coordinate_frame,
        "before_filter_count": len(port_list),
        "filter": {
            key: value for key, value in filter_summary.items() if key != "ports"
        },
        "ports": filter_summary["ports"],
    }


def resolve_generated_em_config(
    config: dict[str, Any], em_config: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    resolved = dict(em_config)
    summary: dict[str, Any] = {}

    patch_options = generated_source_options(
        config,
        em_config,
        "metal_patch_source",
        default_enabled=True,
    )
    patch_summary = {"enabled": False}
    metal_patch_groups = [dict(group) for group in em_config.get("metal_patch_groups", [])]
    if patch_options.get("enabled", True):
        patch_summary = configured_metal_patches_for_generated_em(
            config, em_config, patch_options
        )
        if patch_options.get("require_patches", False) and patch_summary["count"] == 0:
            raise RuntimeError(f"KLayout metal patch source produced zero patches: {patch_summary}")
        if patch_summary["patches"]:
            metal_patch_groups.append(
                {
                    "name": "klayout_port_map_patches",
                    "drawing_layer": patch_options.get("default_drawing_layer", "1_0"),
                    "use_process_layers": bool(patch_options.get("use_process_layers", False)),
                    "layer_mapping": patch_options.get("layer_mapping", ""),
                    "patches": patch_summary["patches"],
                }
            )
    resolved["metal_patch_groups"] = metal_patch_groups
    summary["metal_patches"] = patch_summary

    port_options = generated_source_options(
        config,
        em_config,
        "port_source",
        default_enabled=True,
    )
    port_summary = configured_ports_for_generated_em(config, em_config, port_options)
    port_defaults = dict(em_config.get("port_defaults", {}))
    port_defaults.update(port_options.get("port_defaults", {}))
    port_defaults.setdefault("type", "edge")
    port_defaults.setdefault("layer", int(port_options.get("target_layer", 3)))
    port_defaults.setdefault("deembed", True)
    port_defaults.setdefault("reference_plane_um", 0)
    port_defaults.setdefault("impedance_ohm", 50)
    port_defaults.setdefault("impedance_imag_ohm", 0)
    port_defaults.setdefault("excitation_real", 1)
    port_defaults.setdefault("excitation_imag", 0)
    port_defaults.setdefault("excitation_port", True)
    port_defaults.setdefault("relative_power_dbm", 0)
    port_defaults.setdefault("phase_deg", 0)
    resolved["port_defaults"] = port_defaults
    resolved["ports"] = port_summary["ports"]
    summary["ports"] = {
        key: value for key, value in port_summary.items() if key != "ports"
    }
    summary["ports"]["resolved_count"] = len(resolved["ports"])
    if port_options.get("require_ports", True) and not resolved["ports"]:
        raise RuntimeError(f"KLayout port source produced zero ports: {summary['ports']}")
    return resolved, summary


def configured_metal_patches_for_template_em(
    config: dict[str, Any],
    template_config: dict[str, Any],
    options: dict[str, Any],
    em_name: str,
) -> dict[str, Any]:
    source = str(options.get("source", "klayout_port_map")).lower()
    if source in {"config", "configured", "manual"}:
        per_em = options.get("per_em_patches", {})
        patches = per_em.get(em_name)
        if patches is None:
            patches = options.get("patches", [])
        coordinate_frame = normalize_coordinate_frame(options.get("coordinate_frame", "cell"))
        map_path = None
    elif source in {"klayout_port_map", "port_map", "klayout"}:
        placement_map = load_klayout_port_map(config, options)
        patches = placement_map.get("metal_patches", [])
        coordinate_frame = normalize_coordinate_frame(
            options.get("port_map_coordinate_frame", placement_map.get("coordinate_frame", "cell"))
        )
        map_path = placement_map.get("_path")
    else:
        raise ValueError(f"Unsupported metal patch rebuild source: {source!r}")

    patch_list = [dict(patch_config) for patch_config in patches]
    patch_list = filter_items_by_roles(patch_list, options.get("roles"))
    if coordinate_frame in {"cell", "layout", "gds"}:
        placement = template_em_placement(config, template_config, em_name)
        dx_um = float(placement.get("x_um", 0))
        dy_um = float(placement.get("y_um", 0))
        patch_list = [
            translated_metal_patch_config(patch_config, dx_um, dy_um)
            for patch_config in patch_list
        ]
    elif coordinate_frame in {"awr", "em", "absolute"}:
        patch_list = [dict(patch_config) for patch_config in patch_list]
    else:
        raise ValueError(f"Unsupported metal patch coordinate frame: {coordinate_frame!r}")

    return {
        "source": source,
        "map_path": map_path,
        "coordinate_frame": coordinate_frame,
        "patches": patch_list,
        "count": len(patch_list),
    }


def draw_metal_patches_if_requested(
    em: Any,
    config: dict[str, Any],
    template_config: dict[str, Any],
    em_name: str,
    progress_path: Path | None = None,
) -> dict[str, Any]:
    options = dict(template_config.get("metal_patch_rebuild", {}))
    if not options.get("enabled", False):
        return {"enabled": False}

    resolved = configured_metal_patches_for_template_em(
        config, template_config, options, em_name
    )
    defaults = {
        "drawing_layer": options.get("default_drawing_layer", "1_0"),
        "use_process_layers": bool(options.get("use_process_layers", False)),
        "layer_mapping": options.get("layer_mapping", ""),
    }
    added: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, patch in enumerate(resolved["patches"], start=1):
        try:
            rectangle = rectangle_from_patch_config(patch)
            drawing_layer = patch.get("drawing_layer", defaults["drawing_layer"])
            if progress_path:
                append_progress(
                    progress_path,
                    "before_add_metal_patch",
                    em_name=em_name,
                    index=index,
                    role=patch.get("role", ""),
                    rectangle=rectangle,
                    drawing_layer=drawing_layer,
                )
            drawing_object = em.DrawingObjects.AddRectangle(
                um_to_m(rectangle["x_um"]),
                um_to_m(rectangle["y_um"]),
                um_to_m(rectangle["width_um"]),
                um_to_m(rectangle["height_um"]),
                drawing_layer,
                bool(patch.get("use_process_layers", defaults["use_process_layers"])),
                patch.get("layer_mapping", defaults["layer_mapping"]),
            )
            item = {
                "index": index,
                "role": patch.get("role", ""),
                "drawing_layer": drawing_layer,
                "rectangle_um": rectangle,
                "info": drawing_object_info(drawing_object),
            }
            added.append(item)
            if progress_path:
                append_progress(
                    progress_path,
                    "after_add_metal_patch",
                    em_name=em_name,
                    patch=item,
                )
        except Exception as exc:
            errors.append(f"patch {index}: {type(exc).__name__}: {exc}")
    summary = {
        "enabled": True,
        "source": resolved["source"],
        "map_path": resolved["map_path"],
        "requested_count": resolved["count"],
        "added_count": len(added),
        "added": added,
        "errors": errors,
    }
    if errors:
        raise RuntimeError(f"Failed to draw metal patches: {summary}")
    if options.get("require_patches", False) and not added:
        raise RuntimeError(f"Metal patch rebuild produced no patches: {summary}")
    return summary


def filter_port_configs_to_scope(
    port_configs: list[dict[str, Any]],
    simulation_scope: dict[str, Any],
    options: dict[str, Any],
) -> dict[str, Any]:
    if not options.get("filter_to_simulation_scope", True):
        return {
            "enabled": False,
            "ports": port_configs,
            "kept_numbers": [int(port["number"]) for port in port_configs],
            "dropped_numbers": [],
        }

    positive_ports = {
        int(number) for number in simulation_scope.get("active_positive_ports", [])
    }
    explicit_ports = {int(number) for number in simulation_scope.get("active_ports", [])}
    include_negative = bool(
        simulation_scope.get("include_negative_reference_ports", True)
    )
    if not positive_ports and not explicit_ports:
        return {
            "enabled": True,
            "reason": "no active ports configured",
            "ports": port_configs,
            "kept_numbers": [int(port["number"]) for port in port_configs],
            "dropped_numbers": [],
        }

    kept: list[dict[str, Any]] = []
    dropped_numbers: list[int] = []
    for port_config in port_configs:
        number = int(port_config["number"])
        keep = number in explicit_ports
        keep = keep or (number > 0 and number in positive_ports)
        keep = keep or (
            number < 0 and include_negative and abs(number) in positive_ports
        )
        if keep:
            kept.append(port_config)
        else:
            dropped_numbers.append(number)

    return {
        "enabled": True,
        "active_positive_ports": sorted(positive_ports),
        "active_ports": sorted(explicit_ports),
        "include_negative_reference_ports": include_negative,
        "ports": kept,
        "kept_numbers": [int(port["number"]) for port in kept],
        "dropped_numbers": dropped_numbers,
    }


def configured_ports_for_template_em(
    config: dict[str, Any],
    template_config: dict[str, Any],
    options: dict[str, Any],
    em_name: str,
    existing_ports: list[dict[str, Any]],
) -> dict[str, Any]:
    source = str(options.get("source", "klayout_port_map")).lower()
    if source in {"existing", "existing_template", "template"}:
        ports = existing_ports
    elif source in {"config", "configured", "manual"}:
        per_em = options.get("per_em_ports", {})
        ports = per_em.get(em_name)
        if ports is None:
            ports = options.get("ports")
        if ports is None:
            ports = config.get("em_structure", {}).get("ports", [])
    elif source in {"klayout_port_map", "port_map", "klayout"}:
        port_map = load_klayout_port_map(config, options)
        ports = port_map["ports"]
        coordinate_frame = normalize_coordinate_frame(
            options.get("port_map_coordinate_frame", port_map.get("coordinate_frame", "cell"))
        )
        if coordinate_frame in {"cell", "layout", "gds"}:
            placement = template_em_placement(config, template_config, em_name)
            dx_um = float(placement.get("x_um", 0))
            dy_um = float(placement.get("y_um", 0))
            ports = [translated_port_config(port_config, dx_um, dy_um) for port_config in ports]
        elif coordinate_frame in {"awr", "em", "absolute"}:
            ports = [dict(port_config) for port_config in ports]
        else:
            raise ValueError(f"Unsupported KLayout port map coordinate frame: {coordinate_frame!r}")
    else:
        raise ValueError(f"Unsupported port rebuild source: {source!r}")

    port_list = [dict(port_config) for port_config in ports]
    filter_summary = filter_port_configs_to_scope(
        port_list,
        config.get("simulation_scope", {}),
        options,
    )
    return {
        "source": source,
        "before_filter_count": len(port_list),
        "filter": {
            key: value for key, value in filter_summary.items() if key != "ports"
        },
        "ports": filter_summary["ports"],
    }


def rebuild_template_ports_if_requested(
    em: Any,
    config: dict[str, Any],
    template_config: dict[str, Any],
    em_name: str,
    existing_port_snapshot: dict[str, Any] | None = None,
    existing_ports_removed: bool = False,
    progress_path: Path | None = None,
) -> dict[str, Any]:
    options = template_port_rebuild_options(template_config)
    if not options.get("enabled", False):
        return {"enabled": False}

    snapshot = existing_port_snapshot or snapshot_em_ports_as_config(em)
    resolved = configured_ports_for_template_em(
        config,
        template_config,
        options,
        em_name,
        snapshot["ports"],
    )
    target_layer = int(options.get("target_layer", template_config.get("em_port_layer", 3)))
    port_defaults = dict(config.get("em_structure", {}).get("port_defaults", {}))
    port_defaults.update(options.get("port_defaults", {}))
    port_defaults.setdefault("layer", target_layer)
    port_defaults.setdefault("type", "edge")
    rebuilt_ports = [dict(port_config) for port_config in resolved["ports"]]
    if not options.get("preserve_existing_layers", False):
        for port_config in rebuilt_ports:
            port_config["layer"] = target_layer
    if options.get("require_ports", True) and not rebuilt_ports:
        raise RuntimeError(
            "Port rebuild source produced zero ports before modifying EM ports: "
            f"source={resolved['source']}, before_filter_count={resolved['before_filter_count']}, "
            f"filter={resolved['filter']}"
        )

    remove_existing = bool(options.get("remove_existing_ports", True)) and not existing_ports_removed
    if remove_existing:
        em.Ports.RemoveAll()

    added = add_configured_ports(
        em,
        {
            "port_defaults": port_defaults,
            "ports": rebuilt_ports,
            "_progress_path": str(progress_path) if progress_path else "",
            "_progress_em_name": em_name,
        },
    )
    em.Update()

    summary = {
        "enabled": True,
        "source": resolved["source"],
        "target_layer": target_layer,
        "remove_existing_ports": remove_existing,
        "existing_ports_removed_before_rebuild": existing_ports_removed,
        "existing_port_count": len(snapshot["ports"]),
        "existing_snapshot_errors": snapshot["errors"],
        "before_filter_count": resolved["before_filter_count"],
        "filter": resolved["filter"],
        "add": added,
        "final_port_count": em.Ports.Count,
    }
    if options.get("require_ports", True) and em.Ports.Count == 0:
        raise RuntimeError(f"Port rebuild produced zero EM ports: {summary}")
    if options.get("require_no_snapshot_errors", False) and snapshot["errors"]:
        raise RuntimeError(f"Port rebuild snapshot had errors: {summary}")
    return summary


def drawing_object_info(drawing_object: Any) -> str:
    try:
        return str(drawing_object.InfoText)
    except Exception:
        return ""


def template_object_category(info: str) -> str:
    if info.startswith("Element: PORT."):
        return "port_elements"
    if info.startswith("Element: ENCLOSURE.") or "Cell: ENCLOSURE" in info:
        return "enclosures"
    if "EM Layer=0" in info:
        return "em_layer_0_layout"
    if "EM Layer=3" in info:
        return "em_layer_3_patches"
    if "Cell" in info or "cell" in info:
        return "cell_instances"
    return "other"


def export_project_data_files(
    project: Any,
    export_dir: Path,
    also_write_data_as_text: bool = False,
    expected_output_files: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    export_dir.mkdir(parents=True, exist_ok=True)
    summary = []

    data_files = list(project.DataFiles)
    exported_ids: set[int] = set()

    if expected_output_files:
        export_queue: list[dict[str, Any]] = []
        for output in expected_output_files:
            export_queue.append(
                {
                    "role": output.get("role"),
                    "source_doc": output.get("source_doc"),
                    "data_file_names": output_file_expected_data_file_names(output),
                    "port_count": int(output.get("port_count", 1)),
                    "export_name": output_file_disk_name(output),
                }
            )
    else:
        export_queue = []
        for data_file in data_files:
            port_count = int(data_file.PortCount)
            base_name = safe_file_stem(data_file.Name)
            export_queue.append(
                {
                    "data_file_names": [str(data_file.Name)],
                    "port_count": port_count,
                    "export_name": f"{base_name}.y{port_count}p",
                }
            )

    for spec in export_queue:
        expected_names = {str(name) for name in spec["data_file_names"]}
        expected_safe_names = {safe_file_stem(name) for name in expected_names}
        port_count = int(spec["port_count"])
        data_file = None
        for candidate in data_files:
            if id(candidate) in exported_ids:
                continue
            try:
                candidate_port_count = int(candidate.PortCount)
                candidate_name = str(candidate.Name)
            except Exception:
                continue
            if candidate_port_count != port_count:
                continue
            if candidate_name in expected_names or safe_file_stem(candidate_name) in expected_safe_names:
                data_file = candidate
                break

        y_path = export_dir / str(spec["export_name"])
        item = {
            "role": spec.get("role"),
            "source_doc": spec.get("source_doc"),
            "expected_data_file_names": sorted(expected_names),
            "port_count": port_count,
            "exported_touchstone": str(y_path),
        }
        if y_path.exists() and y_path.stat().st_size > 0:
            item["export_ok"] = True
            item["export_source"] = "disk_file"
            item["file_size"] = y_path.stat().st_size
            summary.append(item)
            continue

        if data_file is None:
            item["export_ok"] = False
            item["export_error"] = "matching AWR DataFile was not found"
            summary.append(item)
            continue

        exported_ids.add(id(data_file))
        item["name"] = data_file.Name
        try:
            item["export_ok"] = bool(data_file.Export(str(y_path)))
        except Exception as exc:
            item["export_error"] = f"{type(exc).__name__}: {exc}"

        if also_write_data_as_text:
            txt_path = export_dir / f"{Path(str(spec['export_name'])).stem}.txt"
            txt_path.write_text(data_file.DataAsText, encoding="utf-8")
            item["exported_text"] = str(txt_path)
            item["data_as_text_chars"] = len(data_file.DataAsText)
        summary.append(item)

    out_path = export_dir / "export_summary.json"
    unexported = []
    if expected_output_files:
        for data_file in data_files:
            if id(data_file) in exported_ids:
                continue
            try:
                unexported.append(
                    {
                        "name": data_file.Name,
                        "port_count": int(data_file.PortCount),
                    }
                )
            except Exception as exc:
                unexported.append({"error": f"{type(exc).__name__}: {exc}"})
    write_json(out_path, {"data_files": summary, "unexported_data_files": unexported})
    return {
        "export_dir": str(export_dir),
        "summary_json": str(out_path),
        "data_files": summary,
        "unexported_data_files": unexported,
    }


def inspect_project_data_sets(project: Any) -> list[dict[str, Any]]:
    folders: list[dict[str, Any]] = []
    try:
        data_set_folders = project.DataSetFolders
    except Exception as exc:
        return [{"error": f"{type(exc).__name__}: {exc}"}]

    for folder in data_set_folders:
        folder_item: dict[str, Any] = {"name": folder.Name, "data_sets": []}
        try:
            data_sets = folder.DataSets
            folder_item["count"] = int(data_sets.Count)
            for data_set in data_sets:
                folder_item["data_sets"].append(
                    {
                        "name": data_set.Name,
                        "document_name": data_set.DocumentName,
                        "file_name": data_set.FileName,
                        "current": bool(data_set.Current),
                        "simulator_name": data_set.SimulatorName,
                    }
                )
        except Exception as exc:
            folder_item["error"] = f"{type(exc).__name__}: {exc}"
        folders.append(folder_item)
    return folders


def remove_project_data_sets(project: Any) -> dict[str, Any]:
    before = inspect_project_data_sets(project)
    removed: list[dict[str, Any]] = []
    errors: list[str] = []
    try:
        data_set_folders = project.DataSetFolders
        for folder in data_set_folders:
            try:
                count_before = int(folder.DataSets.Count)
                ok = bool(folder.DataSets.RemoveAll())
                removed.append(
                    {
                        "folder": folder.Name,
                        "count_before": count_before,
                        "remove_all_ok": ok,
                    }
                )
            except Exception as exc:
                errors.append(f"{folder.Name}: {type(exc).__name__}: {exc}")
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    return {
        "before": before,
        "removed": removed,
        "errors": errors,
        "after": inspect_project_data_sets(project),
    }


def clear_project_temp_results(run_project_path: Path, run_dir: Path) -> dict[str, Any]:
    temp_path = run_project_path.parent / "TEMP" / run_project_path.stem
    resolved_temp = temp_path.resolve()
    resolved_run_dir = run_dir.resolve()
    summary: dict[str, Any] = {
        "path": str(resolved_temp),
        "existed": resolved_temp.exists(),
        "removed": False,
    }
    if not resolved_temp.exists():
        return summary
    try:
        resolved_temp.relative_to(resolved_run_dir)
    except ValueError as exc:
        raise RuntimeError(
            f"Refusing to clear AWR TEMP path outside this run directory: {resolved_temp}"
        ) from exc
    if not resolved_temp.is_dir():
        raise RuntimeError(f"Refusing to clear non-directory AWR TEMP path: {resolved_temp}")
    shutil.rmtree(resolved_temp)
    summary["removed"] = True
    return summary


def clear_directory_files(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    for child in path.iterdir():
        if child.is_file():
            child.unlink()


def decode_simulation_state_flags(state: int) -> list[str]:
    flags: list[tuple[int, str]] = [
        (1, "structure_dirty"),
        (2, "frequency_dirty"),
        (8, "parameter_dirty"),
        (16, "needs_update"),
    ]
    if state == 0:
        return ["clean"]
    return [name for bit, name in flags if state & bit] or [f"unknown:{state}"]


def em_simulation_state_summary(em: Any) -> dict[str, Any]:
    try:
        state = int(em.SimulationState)
    except Exception as exc:
        return {"state_error": f"{type(exc).__name__}: {exc}"}

    summary: dict[str, Any] = {
        "state": state,
        "state_flags": decode_simulation_state_flags(state),
    }
    try:
        summary["dirty"] = bool(em.SimulationDirty)
    except Exception as exc:
        summary["dirty_error"] = f"{type(exc).__name__}: {exc}"
    return summary


def awr_option_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [awr_option_value(item) for item in value]
    try:
        return [awr_option_value(item) for item in list(value)]
    except Exception:
        return str(value)


def awr_option_snapshot(option: Any) -> dict[str, Any]:
    item: dict[str, Any] = {}
    for attr in ("Name", "DataType", "DefaultValue", "Description", "Value"):
        try:
            item[attr[0].lower() + attr[1:]] = awr_option_value(getattr(option, attr))
        except Exception as exc:
            item[attr[0].lower() + attr[1:] + "_error"] = (
                f"{type(exc).__name__}: {exc}"
            )
    return item


def snapshot_awr_options(options: Any, names: list[str] | None = None) -> dict[str, Any]:
    if names:
        snapshots: dict[str, Any] = {}
        for name in names:
            try:
                snapshots[name] = awr_option_snapshot(options(name))
            except Exception as exc:
                snapshots[name] = {"error": f"{type(exc).__name__}: {exc}"}
        return snapshots

    try:
        count = int(options.Count)
    except Exception as exc:
        return {"count_error": f"{type(exc).__name__}: {exc}"}

    snapshots = {"count": count, "items": []}
    for index in range(1, count + 1):
        try:
            item = awr_option_snapshot(options(index))
            item["index"] = index
            snapshots["items"].append(item)
        except Exception as exc:
            snapshots["items"].append(
                {"index": index, "error": f"{type(exc).__name__}: {exc}"}
            )
    return snapshots


def apply_em_option_overrides(em: Any, template_config: dict[str, Any]) -> dict[str, Any]:
    mesh_config = template_config.get("em_mesh", {})
    option_overrides = dict(template_config.get("em_option_overrides", {}))
    property_overrides = dict(template_config.get("em_property_overrides", {}))
    if mesh_config:
        if "use_project_options" in mesh_config:
            property_overrides.setdefault(
                "UseProjectOptions", bool(mesh_config["use_project_options"])
            )
        if "edge_meshing" in mesh_config:
            value = bool(mesh_config["edge_meshing"])
            option_overrides.setdefault("eAX_meshEdgeMeshing", value)
        if "decimation" in mesh_config:
            option_overrides.setdefault("eAX_meshDecimation", mesh_config["decimation"])
        if "decimation_options" in mesh_config:
            option_overrides.setdefault(
                "eAX_MESH_DECIMATION_OPTIONS", mesh_config["decimation_options"]
            )
        if "max_aspect_ratio" in mesh_config:
            option_overrides.setdefault(
                "eAX_meshMaxAspectRatio", mesh_config["max_aspect_ratio"]
            )
        for axis in ("x", "y"):
            for bound in ("min", "max"):
                key = f"{axis}_{bound}_cells_per_subsection"
                if key in mesh_config:
                    prop = (
                        "Mesh"
                        + axis.upper()
                        + bound.title()
                        + "CellsPerSubsection"
                    )
                    property_overrides.setdefault(prop, mesh_config[key])

    watched_option_names = sorted(
        {
            "eAX_meshEdgeMeshing",
            "eAX_MESH_DECIMATION_OPTIONS",
            "eAX_meshDecimation",
            *option_overrides.keys(),
            *template_config.get("em_option_snapshot_names", []),
        }
    )
    watched_property_names = sorted(
        {
            "UseProjectOptions",
            "MeshDensityLevel",
            "MeshDecimation",
            "MeshEdgeMeshing",
            "MeshMaxAspectRatio",
            "MeshXMinCellsPerSubsection",
            "MeshXMaxCellsPerSubsection",
            "MeshYMinCellsPerSubsection",
            "MeshYMaxCellsPerSubsection",
            *property_overrides.keys(),
            *template_config.get("em_property_snapshot_names", []),
        }
    )
    summary: dict[str, Any] = {
        "option_overrides": [],
        "property_overrides": [],
        "options_before": snapshot_awr_options(em.Options, watched_option_names),
        "properties_before": {},
    }
    if template_config.get("em_option_snapshot_all", False):
        summary["all_options_before"] = snapshot_awr_options(em.Options)

    for name in watched_property_names:
        try:
            summary["properties_before"][name] = awr_option_value(getattr(em, name))
        except Exception as exc:
            summary["properties_before"][name] = {
                "error": f"{type(exc).__name__}: {exc}"
            }

    for name, value in property_overrides.items():
        item: dict[str, Any] = {"name": name, "requested": value}
        try:
            item["before"] = awr_option_value(getattr(em, name))
            setattr(em, name, value)
            item["after"] = awr_option_value(getattr(em, name))
            item["ok"] = True
        except Exception as exc:
            item["ok"] = False
            item["error"] = f"{type(exc).__name__}: {exc}"
        summary["property_overrides"].append(item)

    for name, value in option_overrides.items():
        item = {"name": name, "requested": value}
        try:
            option = em.Options(name)
            item["before"] = awr_option_snapshot(option)
            option.Value = value
            item["after"] = awr_option_snapshot(option)
            item["matches_requested"] = item["after"].get("value") == value
            item["ok"] = True
        except Exception as exc:
            item["ok"] = False
            item["error"] = f"{type(exc).__name__}: {exc}"
        summary["option_overrides"].append(item)

    summary["options_after"] = snapshot_awr_options(em.Options, watched_option_names)
    if template_config.get("em_option_snapshot_all", False):
        summary["all_options_after"] = snapshot_awr_options(em.Options)
    summary["properties_after"] = {}
    for name in watched_property_names:
        try:
            summary["properties_after"][name] = awr_option_value(getattr(em, name))
        except Exception as exc:
            summary["properties_after"][name] = {
                "error": f"{type(exc).__name__}: {exc}"
            }
    return summary


def try_em_simulation_log(em: Any) -> str | None:
    try:
        return str(em.SimulationLog)
    except Exception:
        return None


def simulate_em_structure(em: Any, dataset_name: Any = None) -> bool:
    if dataset_name is None or str(dataset_name).strip() == "":
        return bool(em.Simulate())
    return bool(em.Simulate(str(dataset_name)))


def running_process_image_names(image_names: list[str]) -> list[str]:
    if sys.platform != "win32":
        return []
    running: list[str] = []
    for image_name in image_names:
        try:
            result = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {image_name}"],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            continue
        if image_name.lower() in result.stdout.lower():
            running.append(image_name)
    return running


def running_awr_simulation_workers() -> list[str]:
    return running_process_image_names(
        [
            "AXIEM.exe",
            "DenseMtxSolver.exe",
            "EMSightServer.exe",
        ]
    )


def activate_em_structure(em: Any, *, force_new_window: bool = False) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    try:
        summary["window_count_before"] = int(em.Windows.Count)
    except Exception as exc:
        summary["window_count_before_error"] = f"{type(exc).__name__}: {exc}"

    try:
        needs_window = int(em.Windows.Count) == 0
    except Exception:
        needs_window = True

    if force_new_window:
        needs_window = True
        summary["force_new_window"] = True

    if needs_window:
        window_type_errors: dict[str, str] = {}
        for window_type, label in (
            (None, "default_em_structure"),
            (3, "em_structure"),
            (17, "em_layout_structure"),
            (4, "em_structure_3d"),
            (18, "em_layout_structure_3d"),
            (19, "em_layout_structure_schematic"),
        ):
            try:
                if window_type is None:
                    em.NewWindow()
                else:
                    em.NewWindow(window_type)
                summary["new_window"] = label
                break
            except Exception as fallback_exc:
                window_type_errors[str(window_type)] = (
                    f"{type(fallback_exc).__name__}: {fallback_exc}"
                )
        if "new_window" not in summary:
            summary["new_window_type_errors"] = window_type_errors

    try:
        em.Activate()
        summary["activated"] = True
    except Exception as exc:
        summary["activated"] = False
        summary["activate_error"] = f"{type(exc).__name__}: {exc}"

    try:
        summary["window_count_after"] = int(em.Windows.Count)
    except Exception as exc:
        summary["window_count_after_error"] = f"{type(exc).__name__}: {exc}"
    return summary


def wait_for_project_simulation(
    project: Any,
    *,
    office: Any | None = None,
    em: Any | None = None,
    timeout_s: float = 7200,
    poll_s: float = 5,
    prefer_async_task_wait: bool = True,
    monitor_worker_processes: bool = True,
    minimum_wait_s: float = 10,
    worker_quiet_s: float = 20,
    accept_clean_em_state: bool = False,
) -> dict[str, Any]:
    end_state = 3
    start = time.monotonic()
    state_history: list[int | str] = []
    worker_history: list[list[str]] = []
    wait_method = "poll_analyze_state"
    no_worker_since: float | None = None
    clean_em_history: list[dict[str, Any]] = []

    try:
        import pythoncom
    except ModuleNotFoundError:
        pythoncom = None

    while True:
        async_wait_result: bool | None = None
        async_wait_payload: Any | None = None
        if office is not None and prefer_async_task_wait:
            wait_method = "WaitForAsyncTaskEx"
            try:
                async_wait_payload = office.WaitForAsyncTaskEx(
                    max(1, int(poll_s * 1000))
                )
                if isinstance(async_wait_payload, (tuple, list)):
                    async_wait_result = bool(async_wait_payload[0])
                else:
                    async_wait_result = bool(async_wait_payload)
            except Exception as exc:
                state_history.append(f"WaitForAsyncTaskEx error: {type(exc).__name__}: {exc}")
                wait_method = "poll_analyze_state_after_async_wait_error"
                async_wait_result = None
        else:
            time.sleep(poll_s)

        try:
            state = int(project.Simulator.AnalyzeState)
        except Exception as exc:
            return {
                "waited": False,
                "error": f"{type(exc).__name__}: {exc}",
                "elapsed_s": time.monotonic() - start,
                "method": wait_method,
            }

        if not state_history or state_history[-1] != state:
            state_history.append(state)
        workers = running_awr_simulation_workers() if monitor_worker_processes else []
        if not worker_history or worker_history[-1] != workers:
            worker_history.append(workers)
        now = time.monotonic()
        clean_em_state: dict[str, Any] | None = None
        if em is not None and accept_clean_em_state:
            clean_em_state = em_simulation_state_summary(em)
            if not clean_em_history or clean_em_history[-1] != clean_em_state:
                clean_em_history.append(clean_em_state)
        if workers:
            no_worker_since = None
        elif no_worker_since is None:
            no_worker_since = now

        elapsed_s = now - start
        worker_quiet_elapsed_s = (
            None if no_worker_since is None else now - no_worker_since
        )
        worker_quiet_enough = (
            not monitor_worker_processes
            or (
                worker_quiet_elapsed_s is not None
                and worker_quiet_elapsed_s >= worker_quiet_s
            )
        )
        min_wait_elapsed = elapsed_s >= minimum_wait_s
        awr_done = state == end_state or bool(async_wait_result)
        clean_em_done = bool(
            clean_em_state
            and int(clean_em_state.get("state", -1)) == 0
            and not bool(clean_em_state.get("dirty", True))
        )
        if clean_em_done and min_wait_elapsed:
            return {
                "waited": True,
                "ended": True,
                "elapsed_s": elapsed_s,
                "state_history": state_history,
                "worker_history": worker_history,
                "method": wait_method,
                "completion_reason": "em_state_clean",
                "async_wait_result": async_wait_result,
                "async_wait_payload": async_wait_payload,
                "final_state": state,
                "final_workers": workers,
                "clean_em_history": clean_em_history,
                "final_clean_em_state": clean_em_state,
                "minimum_wait_s": minimum_wait_s,
                "worker_quiet_s": worker_quiet_s,
                "worker_quiet_elapsed_s": worker_quiet_elapsed_s,
            }
        if awr_done and worker_quiet_enough and min_wait_elapsed:
            return {
                "waited": True,
                "ended": True,
                "elapsed_s": elapsed_s,
                "state_history": state_history,
                "worker_history": worker_history,
                "method": wait_method,
                "async_wait_result": async_wait_result,
                "async_wait_payload": async_wait_payload,
                "final_state": state,
                "final_workers": workers,
                "clean_em_history": clean_em_history,
                "final_clean_em_state": clean_em_state,
                "minimum_wait_s": minimum_wait_s,
                "worker_quiet_s": worker_quiet_s,
                "worker_quiet_elapsed_s": worker_quiet_elapsed_s,
            }
        if time.monotonic() - start > timeout_s:
            return {
                "waited": True,
                "ended": False,
                "elapsed_s": time.monotonic() - start,
                "state_history": state_history,
                "worker_history": worker_history,
                "timeout_s": timeout_s,
                "method": wait_method,
                "async_wait_result": async_wait_result,
                "async_wait_payload": async_wait_payload,
                "final_state": state,
                "final_workers": workers,
                "clean_em_history": clean_em_history,
                "final_clean_em_state": clean_em_state,
                "minimum_wait_s": minimum_wait_s,
                "worker_quiet_s": worker_quiet_s,
                "worker_quiet_elapsed_s": worker_quiet_elapsed_s,
            }
        if pythoncom is not None:
            pythoncom.PumpWaitingMessages()


def safe_file_stem(value: str) -> str:
    safe_chars = []
    for char in value:
        if char.isalnum() or char in "._-":
            safe_chars.append(char)
        elif char.isspace():
            safe_chars.append("_")
    stem = "".join(safe_chars).strip("._-")
    return stem or "data_file"


def inspect_schematics(project: Any) -> list[dict[str, Any]]:
    schematics = []
    for schematic in project.Schematics:
        schematics.append(
            {
                "name": schematic.Name,
                "element_count": schematic.Elements.Count,
                "port_count": schematic.Ports.Count,
                "elements": [
                    {
                        "name": element.Name,
                        "part_number": element.PartNumber,
                        "cell_name": element.CellName,
                        "enabled": bool(element.Enabled),
                    }
                    for element in schematic.Elements
                ],
            }
        )
    return schematics


def inspect_data_files(project: Any) -> list[dict[str, Any]]:
    data_files = []
    for data_file in project.DataFiles:
        data_files.append(
            {
                "name": data_file.Name,
                "file_path": data_file.FilePath,
                "port_count": data_file.PortCount,
                "embedded": bool(data_file.Embedded),
            }
        )
    return data_files


def inspect_em_structure(em: Any) -> dict[str, Any]:
    item = {
        "name": em.Name,
        "enabled": bool(em.Enabled),
        "simulator": str(em.Simulator),
        "drawing_object_count": em.DrawingObjects.Count,
        "port_count": em.Ports.Count,
        "ports": [],
    }
    for port in em.Ports:
        port_item = {
            "number": port.Number,
            "type": str(port.Type),
            "deembed": bool(port.Deembed),
            "reference_plane_um": port.ReferencePlaneDist * 1e6,
            "layer": port.Layer,
            "flags": port.Flags,
            "impedance_real": port.Termination.Impedance.Real,
            "impedance_imaginary": port.Termination.Impedance.Imaginary,
            "excitation_port": bool(port.Termination.ExcitationPort),
            "excitation_signal_size": port.Termination.ExcitationSignalSize,
            "excitation_angle": port.Termination.ExcitationAngle,
            "vertices": [
                {"x_um": vertex.x * 1e6, "y_um": vertex.y * 1e6}
                for vertex in port.Vertices
            ],
        }
        vertices = port_item["vertices"]
        if vertices:
            xs = [vertex["x_um"] for vertex in vertices]
            ys = [vertex["y_um"] for vertex in vertices]
            port_item["extent_um"] = {
                "x_min": min(xs),
                "x_max": max(xs),
                "y_min": min(ys),
                "y_max": max(ys),
                "x_center": (min(xs) + max(xs)) / 2,
                "y_center": (min(ys) + max(ys)) / 2,
            }
        item["ports"].append(port_item)
    return item


def collection_item_by_name(collection: Any, name: str) -> Any | None:
    try:
        if collection.Exists(name):
            return collection.Item(name)
    except Exception:
        pass
    for item in collection:
        try:
            if str(item.Name) == str(name):
                return item
        except Exception:
            continue
    return None


def configure_process_em_layer_mappings(
    project: Any, process_name: str, options: dict[str, Any]
) -> dict[str, Any]:
    entries = list(options.get("entries", []))
    if not options.get("enabled", bool(entries)):
        return {"enabled": False}

    process = project.ProcessDefinitions(process_name)
    layer_setup = process.LayerSetup
    drawing_layers = layer_setup.DrawingLayers
    mapping_name = options.get("mapping_name", "Default")
    mapping = collection_item_by_name(layer_setup.EMLayerMappings, mapping_name)
    if mapping is None:
        mapping = layer_setup.EMLayerMappings.Add(mapping_name)
        layer_setup.EMLayerMappings.SetActive(mapping_name)

    applied: list[dict[str, Any]] = []
    errors: list[str] = []
    for entry_config in entries:
        drawing_layer_name = str(entry_config["drawing_layer"])
        try:
            if not drawing_layers.Exists(drawing_layer_name):
                drawing_layers.Add2(drawing_layer_name)
            entry = None
            for existing_entry in mapping.Entries:
                if str(existing_entry.DrawingLayer) == drawing_layer_name:
                    entry = existing_entry
                    break
            if entry is None:
                raise RuntimeError(
                    "AWR layer mapping entry does not exist and this pyawr wrapper "
                    f"does not expose Entries.Add: {drawing_layer_name!r}"
                )
            entry.EMLayer = int(entry_config["em_layer"])
            if "material" in entry_config:
                entry.Material = str(entry_config["material"])
            if "is_via" in entry_config:
                entry.IsVia = bool(entry_config["is_via"])
            applied.append(
                {
                    "drawing_layer": drawing_layer_name,
                    "em_layer": int(entry.EMLayer),
                    "material": str(entry.Material),
                    "is_via": bool(entry.IsVia),
                }
            )
        except Exception as exc:
            errors.append(f"{drawing_layer_name}: {type(exc).__name__}: {exc}")
    try:
        process.NotifyUpdateDefinitionChanged()
    except Exception as exc:
        errors.append(f"NotifyUpdateDefinitionChanged: {type(exc).__name__}: {exc}")
    if errors and options.get("require", True):
        raise RuntimeError(f"Failed to configure AWR EM layer mappings: {errors}")
    return {
        "enabled": True,
        "process_definition": process_name,
        "mapping_name": mapping_name,
        "applied": applied,
        "errors": errors,
    }


def configure_em_layer_mappings(
    project: Any, em: Any, em_config: dict[str, Any]
) -> dict[str, Any]:
    options = dict(em_config.get("layer_mapping_setup", {}))
    process_name = str(em.ProcessDefinition)
    return configure_process_em_layer_mappings(project, process_name, options)


def set_data_element_parameters(
    element: Any, parameters: dict[str, Any], *, require: bool = True
) -> dict[str, Any]:
    applied: dict[str, Any] = {}
    missing: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, value in parameters.items():
        try:
            parameter = element.Parameters(str(name))
        except Exception:
            missing[str(name)] = value
            continue
        try:
            parameter.ValueAsString = str(value)
            applied[str(name)] = str(parameter.ValueAsString)
        except Exception as exc:
            errors[str(name)] = f"{type(exc).__name__}: {exc}"
    if require and (missing or errors):
        raise RuntimeError(
            "Failed to set AWR Global Definition element parameters: "
            f"missing={missing}, errors={errors}"
        )
    return {"applied": applied, "missing": missing, "errors": errors}


def add_or_replace_global_data_element(
    global_document: Any, element_config: dict[str, Any]
) -> dict[str, Any]:
    data_elements = global_document.DataElements
    element_type = str(element_config["element"])
    expected_name = element_config.get("expected_name")
    replace_existing = bool(element_config.get("replace_existing", True))
    if expected_name and replace_existing:
        try:
            if data_elements.Exists(expected_name):
                data_elements.Remove(expected_name)
        except Exception:
            pass

    element = data_elements.Add(
        element_type,
        int(element_config.get("x", 0)),
        int(element_config.get("y", 0)),
        int(element_config.get("rotation", 0)),
        bool(element_config.get("flipped", False)),
        str(element_config.get("symbol", "")),
    )
    parameter_summary = set_data_element_parameters(
        element,
        dict(element_config.get("parameters", {})),
        require=bool(element_config.get("require_parameters", True)),
    )
    return {
        "element": element_type,
        "name": str(element.Name),
        "expected_name": expected_name,
        "parameters": parameter_summary,
    }


def configure_manual_global_definitions(
    project: Any, config: dict[str, Any]
) -> dict[str, Any]:
    global_config = dict(config.get("global_definitions", {}))
    if not global_config.get("enabled", False):
        return {"enabled": False}

    document_name = str(global_config.get("document_name", "Global Definitions"))
    if project.GlobalDefinitionDocuments.Exists(document_name):
        global_document = project.GlobalDefinitionDocuments(document_name)
        document_created = False
    else:
        global_document = project.GlobalDefinitionDocuments.Add(document_name)
        document_created = True

    elements: list[dict[str, Any]] = []
    for element_config in global_config.get("data_elements", []):
        elements.append(add_or_replace_global_data_element(global_document, element_config))
    try:
        global_document.Equations.Update()
    except Exception:
        pass
    return {
        "enabled": True,
        "document_name": document_name,
        "document_created": document_created,
        "elements": elements,
    }


def create_em_structure_from_config(
    project: Any, em_name: str, em_config: dict[str, Any]
) -> tuple[Any, dict[str, Any]]:
    if project.EMStructures.Exists(em_name):
        project.EMStructures.Remove(em_name)

    init_config = dict(em_config.get("initialization", {}))
    simulator = int(init_config.get("simulator_code", em_config.get("simulator_code", 0)))
    if init_config.get("enabled", False):
        init_record = project.EMStructures.CreateInitRecord()
        init_record.ProcessDefinitionName = str(
            init_config.get("process_definition", "default.lpf")
        )
        init_record.EMMappingName = str(init_config.get("em_mapping", "Default"))
        init_record.GlobalDocumentName = str(
            init_config.get("global_document", "Global Definitions")
        )
        init_record.StackupName = str(init_config.get("stackup_name", "STACKUP.SUB1"))
        init_record.Type = int(init_config.get("type_code", 0))
        em = project.EMStructures.AddInit(em_name, simulator, init_record)
        return em, {
            "method": "AddInit",
            "name": em_name,
            "simulator_code": simulator,
            "process_definition": init_record.ProcessDefinitionName,
            "em_mapping": init_record.EMMappingName,
            "global_document": init_record.GlobalDocumentName,
            "stackup_name": init_record.StackupName,
            "type_code": int(init_record.Type),
        }

    em = project.EMStructures.AddEx(em_name, simulator)
    return em, {"method": "AddEx", "name": em_name, "simulator_code": simulator}


def configure_em_enclosure(em: Any, em_config: dict[str, Any]) -> dict[str, Any]:
    enclosure_config = dict(em_config.get("enclosure", {}))
    if not enclosure_config:
        return {"enabled": False}

    summary: dict[str, Any] = {
        "enabled": True,
        "requested": enclosure_config,
        "before": {},
        "after": {},
        "applied": {},
        "warnings": [],
        "errors": [],
    }
    try:
        enclosure = em.Enclosure
    except Exception as exc:
        summary["errors"].append(f"Enclosure: {type(exc).__name__}: {exc}")
        return summary

    def snapshot() -> dict[str, Any]:
        values: dict[str, Any] = {}
        for attr in (
            "Height",
            "XDimension",
            "YDimension",
            "XDivisions",
            "YDivisions",
            "XCellSize",
            "YCellSize",
        ):
            try:
                value = getattr(enclosure, attr)
                if attr in {"Height", "XDimension", "YDimension", "XCellSize", "YCellSize"}:
                    value = m_to_um(value)
                values[attr] = value
            except Exception as exc:
                values[attr] = f"{type(exc).__name__}: {exc}"
        return values

    def as_number(value: Any) -> float | None:
        return float(value) if isinstance(value, (int, float)) else None

    def close_to_target(actual: Any, target: float) -> bool:
        actual_number = as_number(actual)
        if actual_number is None:
            return False
        tolerance_um = float(
            enclosure_config.get(
                "grid_tolerance_um",
                max(1e-6, abs(target) * 0.02),
            )
        )
        return abs(actual_number - target) <= tolerance_um

    summary["before"] = snapshot()
    summary["grid"] = {}
    for config_key, cell_attr, divisions_attr, dimension_attr in (
        ("x_grid_um", "XCellSize", "XDivisions", "XDimension"),
        ("y_grid_um", "YCellSize", "YDivisions", "YDimension"),
    ):
        if config_key not in enclosure_config:
            continue
        target_grid_um = float(enclosure_config[config_key])
        axis_summary: dict[str, Any] = {
            "target_grid_um": target_grid_um,
            "cell_attr": cell_attr,
            "divisions_attr": divisions_attr,
            "attempts": [],
        }
        summary["grid"][config_key] = axis_summary
        if target_grid_um <= 0:
            summary["errors"].append(f"{config_key}: must be positive")
            continue

        try:
            setattr(enclosure, cell_attr, um_to_m(target_grid_um))
            summary["applied"][cell_attr] = target_grid_um
            cell_snapshot = snapshot()
            axis_summary["attempts"].append(
                {
                    "method": "cell_size",
                    "requested_grid_um": target_grid_um,
                    "actual_grid_um": cell_snapshot.get(cell_attr),
                    "ok": close_to_target(cell_snapshot.get(cell_attr), target_grid_um),
                }
            )
        except Exception as exc:
            summary["warnings"].append(f"{cell_attr}: {type(exc).__name__}: {exc}")

        if axis_summary["attempts"] and axis_summary["attempts"][-1].get("ok"):
            axis_summary["actual_grid_um"] = axis_summary["attempts"][-1].get(
                "actual_grid_um"
            )
            continue

        dimension_um = as_number(summary["before"].get(dimension_attr))
        if dimension_um is None:
            summary["errors"].append(
                f"{dimension_attr}: cannot compute divisions from "
                f"{summary['before'].get(dimension_attr)!r}"
            )
            continue

        divisions = max(1, int(round(dimension_um / target_grid_um)))
        max_attempts = int(enclosure_config.get("grid_division_retry_count", 3))
        for _index in range(max_attempts):
            try:
                setattr(enclosure, divisions_attr, divisions)
                attempt_snapshot = snapshot()
                actual_grid_um = attempt_snapshot.get(cell_attr)
                attempt = {
                    "method": "divisions",
                    "requested_divisions": divisions,
                    "actual_grid_um": actual_grid_um,
                    "ok": close_to_target(actual_grid_um, target_grid_um),
                }
                axis_summary["attempts"].append(attempt)
                summary["applied"][divisions_attr] = divisions
                if attempt["ok"]:
                    axis_summary["actual_grid_um"] = actual_grid_um
                    break
                actual_number = as_number(actual_grid_um)
                if actual_number is None or actual_number <= 0:
                    break
                corrected_divisions = max(
                    1,
                    int(round(divisions * actual_number / target_grid_um)),
                )
                if corrected_divisions == divisions:
                    break
                divisions = corrected_divisions
            except Exception as div_exc:
                summary["errors"].append(
                    f"{divisions_attr}: {type(div_exc).__name__}: {div_exc}"
                )
                break

    summary["after"] = snapshot()
    for config_key, cell_attr, _divisions_attr, _dimension_attr in (
        ("x_grid_um", "XCellSize", "XDivisions", "XDimension"),
        ("y_grid_um", "YCellSize", "YDivisions", "YDimension"),
    ):
        if config_key not in enclosure_config:
            continue
        target_grid_um = float(enclosure_config[config_key])
        actual_grid_um = summary["after"].get(cell_attr)
        summary["grid"][config_key]["actual_grid_um"] = actual_grid_um
        summary["grid"][config_key]["matches_target"] = close_to_target(
            actual_grid_um,
            target_grid_um,
        )
        if not summary["grid"][config_key]["matches_target"]:
            summary["errors"].append(
                f"{cell_attr}: requested {target_grid_um} um, "
                f"AWR reports {actual_grid_um!r} um"
            )
    if summary["errors"] and enclosure_config.get("require", False):
        raise RuntimeError(f"Failed to configure AWR EM enclosure: {summary}")
    return summary


def public_members(obj: Any) -> list[str]:
    if obj is None:
        return []
    names: set[str] = set()
    try:
        names.update(name for name in dir(type(obj)) if not name.startswith("_"))
    except Exception:
        pass
    try:
        for cls in type(obj).mro():
            names.update(name for name in cls.__dict__ if not name.startswith("_"))
    except Exception:
        pass
    return sorted(names)


def execute_validated_subset(config: dict[str, Any], paths: AwrRunPaths) -> None:
    awr = config.get("awr", {})
    execution = config.get("execute", {})
    progress_enabled = bool(execution.get("write_progress", True))
    progress_path = paths.run_dir / "generated_awr_progress.jsonl"
    if progress_enabled:
        append_progress(progress_path, "start_execute_validated_subset")
        append_progress(progress_path, "before_connect_to_awr")
    office, connection_info = connect_to_awr_with_info(config)
    if progress_enabled:
        append_progress(
            progress_path,
            "after_connect_to_awr",
            connection=connection_info,
        )
    template_config = config.get("template") or {}
    em_config = config.get("em_structure", {})
    em_config, resolution_summary = resolve_generated_em_config(config, em_config)
    placement = em_config.get("placement", {})
    execution_summary: dict[str, Any] = {
        "connection": connection_info,
        "resolved_inputs": resolution_summary,
    }
    run_project_path: Path | None = None

    project_template_value = awr.get("project_template_path") or awr.get(
        "base_project_path"
    )
    project_path = awr.get("project_path")
    if project_template_value:
        if config.get("manual_workflow_only", False):
            raise RuntimeError(
                "manual_workflow_only configs must create the AWR project from "
                "scratch; remove awr.project_template_path/base_project_path."
            )
        template_path = repo_path(project_template_value, base=paths.run_dir)
        if not template_path.exists():
            raise FileNotFoundError(f"AWR project template does not exist: {template_path}")
        save_value = awr.get("save_as", f"{config.get('run_id', 'awr_manual')}.emp")
        run_project_path = repo_path(save_value, base=paths.run_dir)
        run_project_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(template_path, run_project_path)
        execution_summary["project_template_copied"] = {
            "template": str(template_path),
            "run_project": str(run_project_path),
        }
        if awr.get("clear_temp_results_before_open", True):
            execution_summary["temp_clear_before_open"] = clear_project_temp_results(
                run_project_path, paths.run_dir
            )
        open_awr_project(office, run_project_path)
        execution_summary["project_opened"] = str(run_project_path)
    elif project_path:
        run_project_path = repo_path(project_path)
        office.Open(str(run_project_path))
        execution_summary["project_opened"] = str(run_project_path)
    elif awr.get("new_project_name"):
        if progress_enabled:
            append_progress(
                progress_path,
                "before_new_project",
                name=awr["new_project_name"],
            )
        try:
            office.New(awr["new_project_name"])
        except Exception as exc:
            if progress_enabled:
                append_progress(
                    progress_path,
                    "new_project_error",
                    error=f"{type(exc).__name__}: {exc}",
                )
                append_progress(
                    progress_path,
                    "after_close_on_new_project_error",
                    close=close_awr_after_run(office, connection_info, awr),
                )
            raise
        execution_summary["project_created"] = awr["new_project_name"]
        if awr.get("save_as"):
            run_project_path = repo_path(awr["save_as"], base=paths.run_dir)
            run_project_path.parent.mkdir(parents=True, exist_ok=True)
            if progress_enabled:
                append_progress(
                    progress_path,
                    "before_initial_save",
                    project_path=str(run_project_path),
                )
            office.Project.SaveAs(str(run_project_path))
            execution_summary["project_initial_save"] = str(run_project_path)
            if progress_enabled:
                append_progress(
                    progress_path,
                    "after_initial_save",
                    project_path=str(run_project_path),
                )

    project = office.Project
    if progress_enabled:
        append_progress(progress_path, "before_project_units")
    execution_summary["project_units"] = configure_project_units(project, config)
    if progress_enabled:
        append_progress(progress_path, "after_project_units")
        append_progress(progress_path, "before_global_definitions")
    execution_summary["global_definitions"] = configure_manual_global_definitions(
        project, config
    )
    if progress_enabled:
        append_progress(progress_path, "after_global_definitions")
    init_config = dict(em_config.get("initialization", {}))
    if init_config.get("enabled", False):
        pre_mapping_options = dict(em_config.get("layer_mapping_setup", {}))
        if progress_enabled:
            append_progress(progress_path, "before_pre_em_layer_mapping")
        execution_summary["pre_em_layer_mapping"] = configure_process_em_layer_mappings(
            project,
            str(init_config.get("process_definition", "default.lpf")),
            pre_mapping_options,
        )
        if progress_enabled:
            append_progress(progress_path, "after_pre_em_layer_mapping")
    if progress_enabled:
        append_progress(progress_path, "before_frequency_sweep")
    execution_summary["frequency_sweep"] = configure_project_frequency_sweep(
        project, config
    )
    if progress_enabled:
        append_progress(progress_path, "after_frequency_sweep")

    library_name = placement.get("cell_library_name", "cleaned_layout")
    if project.CellLibraries.Exists(library_name):
        project.CellLibraries.Remove(library_name)
    if progress_enabled:
        append_progress(progress_path, "before_import_cell_library", library_name=library_name)
    project.CellLibraries.Import(library_name, str(paths.layout_gds), 0)
    if progress_enabled:
        append_progress(progress_path, "after_import_cell_library")
    execution_summary["imported_layout"] = {
        "library_name": library_name,
        "file": str(paths.layout_gds),
    }

    em_name = em_config.get("name", "EM_Structure")
    if progress_enabled:
        append_progress(progress_path, "before_create_em_structure", em_name=em_name)
    try:
        em, em_creation_summary = create_em_structure_from_config(project, em_name, em_config)
    except Exception as exc:
        execution_summary["failure"] = "create_em_structure_failed"
        execution_summary["create_em_structure_error"] = f"{type(exc).__name__}: {exc}"
        execution_summary["awr_close_after_failure"] = close_awr_after_run(
            office,
            connection_info,
            awr,
        )
        write_json(
            paths.run_dir / "generated_awr_execution_summary.json",
            json_safe(execution_summary),
        )
        if progress_enabled:
            append_progress(
                progress_path,
                "create_em_structure_error",
                error=execution_summary["create_em_structure_error"],
            )
            append_progress(
                progress_path,
                "after_close_on_create_em_structure_error",
                close=execution_summary["awr_close_after_failure"],
            )
        raise
    if progress_enabled:
        append_progress(progress_path, "after_create_em_structure", em_creation=em_creation_summary)
    execution_summary["em_structure_created"] = em_creation_summary
    if progress_enabled:
        append_progress(progress_path, "before_add_imported_cell")
    replacement_cell = em.DrawingObjects.AddCell(
        library_name,
        placement.get("cell_name", "TOP"),
        um_to_m(placement.get("x_um", 0)),
        um_to_m(placement.get("y_um", 0)),
        float(placement.get("rotation_deg", 0)),
        bool(placement.get("flipped", False)),
    )
    execution_summary["imported_cell"] = {
        "library_name": library_name,
        "cell_name": placement.get("cell_name", "TOP"),
        "placement_um": {
            "x": placement.get("x_um", 0),
            "y": placement.get("y_um", 0),
            "rotation": placement.get("rotation_deg", 0),
            "flipped": placement.get("flipped", False),
        },
        "info": drawing_object_info(replacement_cell),
    }
    import_options = dict(template_config)
    import_options.update(em_config.get("imported_cell", {}))
    if progress_enabled:
        append_progress(progress_path, "before_flatten_imported_cell")
    execution_summary["imported_cell_flatten"] = flatten_replacement_cell(
        replacement_cell,
        import_options,
    )
    if progress_enabled:
        append_progress(progress_path, "after_flatten_imported_cell")
        append_progress(progress_path, "before_configure_enclosure")
    execution_summary["enclosure"] = configure_em_enclosure(em, em_config)
    if progress_enabled:
        append_progress(progress_path, "after_configure_enclosure", enclosure=execution_summary["enclosure"])

    if progress_enabled:
        append_progress(progress_path, "before_configure_em_layer_mappings")
    layer_mapping_summary = configure_em_layer_mappings(project, em, em_config)
    if progress_enabled:
        append_progress(progress_path, "after_configure_em_layer_mappings", layer_mapping=layer_mapping_summary)
    execution_summary["layer_mapping"] = layer_mapping_summary
    if progress_enabled:
        append_progress(progress_path, "before_remap_replacement_em_layers")
    execution_summary["replacement_em_layer_remap"] = remap_replacement_em_layers(
        project,
        em,
        import_options,
    )
    if progress_enabled:
        append_progress(progress_path, "after_remap_replacement_em_layers")
        append_progress(progress_path, "before_draw_metal_patches")
    metal_summary = draw_configured_metal_patches(em, em_config)
    if progress_enabled:
        append_progress(progress_path, "after_draw_metal_patches", added_count=metal_summary.get("added_count"))
        append_progress(progress_path, "before_add_ports")
    port_add_summary = add_configured_ports(em, em_config)
    if progress_enabled:
        append_progress(progress_path, "after_add_ports", added_count=port_add_summary.get("added_count"))
    try:
        if progress_enabled:
            append_progress(progress_path, "before_em_update")
        em.Update()
        if progress_enabled:
            append_progress(progress_path, "after_em_update")
    except Exception as exc:
        execution_summary["em_update_warning"] = f"{type(exc).__name__}: {exc}"
    execution_summary["em_objects_after_build"] = summarize_template_em_objects(em)
    if (
        execution.get("require_no_cell_instances", True)
        and execution_summary["em_objects_after_build"].get("cell_instances", 0)
    ):
        execution_summary["failure"] = "imported_cell_instance_not_flattened"
        write_json(
            paths.run_dir / "generated_awr_execution_summary.json",
            json_safe(execution_summary),
        )
        raise RuntimeError(
            "Generated EM still contains an imported cell instance after build; "
            f"the GDS was not flattened into editable EM geometry: "
            f"{execution_summary['em_objects_after_build']}"
        )
    if (
        execution.get("require_no_em_layer_0_geometry", True)
        and execution_summary["em_objects_after_build"].get("em_layer_0_layout", 0)
    ):
        execution_summary["failure"] = "em_layer_0_geometry_after_remap"
        write_json(
            paths.run_dir / "generated_awr_execution_summary.json",
            json_safe(execution_summary),
        )
        raise RuntimeError(
            "Generated EM still contains EM Layer=0 geometry after layer remap; "
            f"the imported chip is not on the simulation metal layer: "
            f"{execution_summary['em_objects_after_build']}"
        )
    port_validation_summary = validate_em_ports(
        em,
        em_config.get("ports", []),
        require_excitation=bool(execution.get("require_excitation_ports", True)),
    )
    execution_summary["metal_patches"] = metal_summary
    execution_summary["ports_added"] = port_add_summary
    execution_summary["ports_validated"] = port_validation_summary

    if execution.get("run_simulation", False) or execution.get("run_mesh", False):
        em_option_config = merge_em_option_configs(
            template_config,
            em_config.get("simulation_options", {}),
            execution,
        )
        if progress_enabled:
            append_progress(progress_path, "before_mesh_then_axiem_simulation")
        simulation_summary = run_em_mesh_then_axiem_simulation(
            project,
            office,
            em,
            em_config,
            execution,
            em_option_config,
            run_project_path=run_project_path,
            paths=paths,
        )
        if progress_enabled:
            append_progress(
                progress_path,
                "after_mesh_then_axiem_simulation",
                ok=simulation_summary.get("ok"),
                errors=simulation_summary.get("errors", []),
            )
        execution_summary["simulation"] = simulation_summary
        for key in (
            "em_activation",
            "em_options",
            "force_resimulate",
            "force_resimulate_error",
            "em_mesh",
            "em_simulate_started",
            "em_simulation_state_after_submit",
            "simulation_wait",
            "em_simulation_state",
            "simulation_artifacts",
            "simulation_artifact_validation",
            "simulation_log",
        ):
            if key in simulation_summary:
                execution_summary[key] = simulation_summary[key]
        if not simulation_summary.get("ok", False):
            if not simulation_summary.get("em_simulate_started", True):
                simulation_log = try_em_simulation_log(em)
                if simulation_log:
                    log_path = paths.run_dir / "generated_em_simulation_submit_failed.log"
                    log_path.write_text(
                        simulation_log,
                        encoding="utf-8",
                        errors="replace",
                    )
                    execution_summary["simulation_log"] = str(log_path)
                    simulation_summary["simulation_log"] = str(log_path)
            write_json(
                paths.run_dir / "generated_awr_execution_summary.json",
                json_safe(execution_summary),
            )
            execution_summary["awr_close_after_failure"] = close_awr_after_run(
                office,
                connection_info,
                awr,
            )
            write_json(
                paths.run_dir / "generated_awr_execution_summary.json",
                json_safe(execution_summary),
            )
            if progress_enabled:
                append_progress(
                    progress_path,
                    "after_close_on_simulation_error",
                    close=execution_summary["awr_close_after_failure"],
                )
            raise RuntimeError(
                "AWR generated-EM mesh/simulation failed: "
                f"{simulation_summary.get('errors', [])}"
            )

    schematic_summary = build_configured_schematics(project, config, em_name)
    execution_summary["schematics"] = schematic_summary

    resolved_output_files = configured_output_file_configs(config)
    output_file_setup = configure_project_output_files(
        project,
        resolved_output_files,
        paths.awr_outputs_dir,
        remove_existing=bool(execution.get("remove_existing_output_files", True)),
    )
    execution_summary["output_file_setup"] = output_file_setup
    execution_summary["configured_output_files"] = output_file_setup[
        "configured_output_files"
    ]
    if "removed_existing_output_files" in output_file_setup:
        execution_summary["removed_existing_output_files"] = output_file_setup[
            "removed_existing_output_files"
        ]
    if "remove_existing_output_files_error" in output_file_setup:
        execution_summary["remove_existing_output_files_error"] = output_file_setup[
            "remove_existing_output_files_error"
        ]
    execution_summary["output_file_count"] = output_file_setup.get("output_file_count")
    if execution.get("simulate_output_files", True):
        execution_summary["output_measurements_started"] = bool(
            project.OutputFiles.SimulateMeasurements()
        )
        execution_summary["output_wait"] = wait_for_project_simulation(
            project,
            office=office,
            timeout_s=float(execution.get("output_timeout_s", execution.get("simulation_timeout_s", 7200))),
            poll_s=float(execution.get("simulation_poll_s", 5)),
            prefer_async_task_wait=bool(execution.get("prefer_wait_for_async_task", True)),
            monitor_worker_processes=bool(execution.get("monitor_worker_processes", True)),
            minimum_wait_s=float(execution.get("simulation_minimum_wait_s", 10)),
            worker_quiet_s=float(execution.get("simulation_worker_quiet_s", 20)),
        )
        if not execution_summary["output_wait"].get("ended", False):
            raise RuntimeError(f"AWR output file simulation did not finish: {execution_summary['output_wait']}")
    if execution.get("export_data_files", True):
        execution_summary["data_file_export"] = export_project_data_files(
            project,
            paths.awr_outputs_dir,
            bool(execution.get("also_write_data_as_text", False)),
            resolved_output_files,
        )

    save_path = awr.get("save_as")
    if save_path:
        if progress_enabled:
            append_progress(progress_path, "before_final_save", save_as=save_path)
        project.SaveAs(str(repo_path(save_path, base=paths.run_dir)))
        execution_summary["saved_project"] = str(repo_path(save_path, base=paths.run_dir))
        if progress_enabled:
            append_progress(progress_path, "after_final_save", saved_project=execution_summary["saved_project"])

    if awr.get("quit_after_run", False):
        close_summary: dict[str, Any] = {"requested": True}
        try:
            project.Saved = True
            project.Close(False, "")
            close_summary["project_closed"] = True
        except Exception as exc:
            close_summary["project_close_error"] = f"{type(exc).__name__}: {exc}"
        if connection_info.get("owns_process", True) or awr.get(
            "quit_even_if_attached", False
        ):
            try:
                office.Quit()
                close_summary["office_quit"] = True
            except Exception as exc:
                close_summary["office_quit_error"] = f"{type(exc).__name__}: {exc}"
        else:
            close_summary["office_quit"] = False
            close_summary["reason"] = "connection did not own the AWR process"
        execution_summary["awr_close"] = close_summary

    write_json(paths.run_dir / "generated_awr_execution_summary.json", json_safe(execution_summary))
    if progress_enabled:
        append_progress(progress_path, "wrote_generated_awr_execution_summary")


def draw_configured_metal_patches(em: Any, em_config: dict[str, Any]) -> dict[str, Any]:
    added: list[dict[str, Any]] = []
    errors: list[str] = []
    for group in em_config.get("metal_patch_groups", []):
        layer_name = group.get("drawing_layer", "EM_LAYER_3")
        patch_configs = group.get("patches")
        if patch_configs is None:
            patch_configs = [
                {"rectangle_um": rect}
                for rect in group.get("rectangles_um", [])
            ]
        for index, patch in enumerate(patch_configs, start=1):
            try:
                rect = rectangle_from_patch_config(patch)
                drawing_layer = patch.get("drawing_layer", layer_name)
                drawing_object = em.DrawingObjects.AddRectangle(
                    um_to_m(rect["x_um"]),
                    um_to_m(rect["y_um"]),
                    um_to_m(rect["width_um"]),
                    um_to_m(rect["height_um"]),
                    drawing_layer,
                    bool(patch.get("use_process_layers", group.get("use_process_layers", False))),
                    patch.get("layer_mapping", group.get("layer_mapping", "")),
                )
                added.append(
                    {
                        "group": group.get("name", ""),
                        "index": index,
                        "role": patch.get("role", ""),
                        "name": patch.get("name", ""),
                        "drawing_layer": drawing_layer,
                        "em_layer": patch.get("em_layer", group.get("em_layer")),
                        "material": patch.get("material", group.get("material", "PEC")),
                        "rectangle_um": rect,
                        "info": drawing_object_info(drawing_object),
                    }
                )
            except Exception as exc:
                errors.append(
                    f"group {group.get('name', '<unnamed>')} patch {index}: "
                    f"{type(exc).__name__}: {exc}"
                )
    summary = {
        "requested_count": sum(
            len(
                group.get("patches")
                if group.get("patches") is not None
                else group.get("rectangles_um", [])
            )
            for group in em_config.get("metal_patch_groups", [])
        ),
        "added_count": len(added),
        "added": added,
        "errors": errors,
    }
    if errors:
        raise RuntimeError(f"Failed to draw configured EM metal patches: {summary}")
    return summary


def add_configured_ports(em: Any, em_config: dict[str, Any]) -> dict[str, Any]:
    defaults = em_config.get("port_defaults", {})
    progress_value = em_config.get("_progress_path")
    progress_path = Path(progress_value) if progress_value else None
    progress_em_name = em_config.get("_progress_em_name", "")
    port_configs = list(em_config.get("ports", []))
    if em_config.get("sort_ports_for_awr_numbering", True):
        indexed_ports = list(enumerate(port_configs))
        indexed_ports.sort(
            key=lambda item: (
                0 if int(item[1]["number"]) > 0 else 1,
                abs(int(item[1]["number"])),
                item[0],
            )
        )
        port_configs = [port_config for _index, port_config in indexed_ports]
    added: list[dict[str, Any]] = []
    errors: list[str] = []
    for port_config in port_configs:
        try:
            segment = edge_segment_from_port_config(port_config)
            if progress_path:
                append_progress(
                    progress_path,
                    "before_add_configured_port",
                    em_name=progress_em_name,
                    port_number=int(port_config["number"]),
                    segment=segment,
                )
            port = em.Ports.Add(
                port_type_code(port_config.get("type", defaults.get("type", "edge"))),
                um_to_m(segment["x1"]),
                um_to_m(segment["y1"]),
                um_to_m(segment["x2"]),
                um_to_m(segment["y2"]),
            )
            if progress_path:
                append_progress(
                    progress_path,
                    "after_create_configured_port",
                    em_name=progress_em_name,
                    port_number=int(port_config["number"]),
                )
            port.Number = int(port_config["number"])
            port.Layer = int(port_config.get("layer", defaults.get("layer", 3)))
            port.Flags = port_flags_code(
                port_config.get(
                    "port_type",
                    port_config.get("flags", defaults.get("port_type", defaults.get("flags", "none"))),
                )
            )
            port.Deembed = bool(
                port_config.get("deembed", defaults.get("deembed", True))
            )
            port.ReferencePlaneDist = um_to_m(
                port_config.get(
                    "reference_plane_um", defaults.get("reference_plane_um", 0)
                )
            )
            port.Impedance.Real = float(
                port_config.get("impedance_ohm", defaults.get("impedance_ohm", 50))
            )
            port.Impedance.Imaginary = float(
                port_config.get(
                    "impedance_imag_ohm", defaults.get("impedance_imag_ohm", 0)
                )
            )
            port.Excitation.Real = float(
                port_config.get("excitation_real", defaults.get("excitation_real", 1))
            )
            port.Excitation.Imaginary = float(
                port_config.get("excitation_imag", defaults.get("excitation_imag", 0))
            )
            port.Termination.ExcitationPort = bool(
                port_config.get("excitation_port", defaults.get("excitation_port", True))
            )
            port.Termination.ExcitationSignalSize = float(
                port_config.get(
                    "relative_power_dbm", defaults.get("relative_power_dbm", 0)
                )
            )
            port.Termination.ExcitationAngle = float(
                port_config.get("phase_deg", defaults.get("phase_deg", 0))
            )
            port.Termination.Impedance.Real = float(
                port_config.get("impedance_ohm", defaults.get("impedance_ohm", 50))
            )
            port.Termination.Impedance.Imaginary = float(
                port_config.get(
                    "impedance_imag_ohm", defaults.get("impedance_imag_ohm", 0)
                )
            )
            excitation_port = bool(port.Termination.ExcitationPort)
            added.append(
                {
                    "number": int(port.Number),
                    "layer": int(port.Layer),
                    "flags": int(port.Flags),
                    "edge_segment_um": segment,
                    "deembed": bool(port.Deembed),
                    "reference_plane_um": m_to_um(port.ReferencePlaneDist),
                    "excitation_port": excitation_port,
                    "relative_power_dbm": float(port.Termination.ExcitationSignalSize),
                    "phase_deg": float(port.Termination.ExcitationAngle),
                    "impedance_ohm": float(port.Termination.Impedance.Real),
                    "impedance_imag_ohm": float(port.Termination.Impedance.Imaginary),
                }
            )
            if progress_path:
                append_progress(
                    progress_path,
                    "after_configure_configured_port",
                    em_name=progress_em_name,
                    port_number=int(port.Number),
                    layer=int(port.Layer),
                    excitation_port=excitation_port,
                )
        except Exception as exc:
            errors.append(
                f"port {port_config.get('number', '<unknown>')}: "
                f"{type(exc).__name__}: {exc}"
            )
            if progress_path:
                append_progress(
                    progress_path,
                    "error_add_configured_port",
                    em_name=progress_em_name,
                    port_number=port_config.get("number", "<unknown>"),
                    error=f"{type(exc).__name__}: {exc}",
                )
    summary = {
        "requested_count": len(port_configs),
        "sorted_for_awr_numbering": bool(
            em_config.get("sort_ports_for_awr_numbering", True)
        ),
        "added_count": len(added),
        "added": added,
        "errors": errors,
    }
    if errors:
        raise RuntimeError(f"Failed to add configured EM ports: {summary}")
    return summary


def validate_em_ports(
    em: Any,
    expected_ports: list[dict[str, Any]],
    *,
    require_excitation: bool = True,
) -> dict[str, Any]:
    snapshot = inspect_em_structure(em)
    actual_numbers = [int(port["number"]) for port in snapshot["ports"]]
    expected_numbers = [int(port["number"]) for port in expected_ports]
    actual_counts = Counter(actual_numbers)
    expected_counts = Counter(expected_numbers)
    missing_numbers = sorted(
        number
        for number, expected_count in expected_counts.items()
        if actual_counts[number] < expected_count
    )
    unexpected_numbers = sorted(set(actual_numbers) - set(expected_numbers))
    duplicate_numbers = sorted(
        number
        for number, actual_count in actual_counts.items()
        if number > 0 and actual_count > expected_counts.get(number, 1)
    )
    non_excitation_numbers = sorted(
        int(port["number"])
        for port in snapshot["ports"]
        if require_excitation and not bool(port.get("excitation_port", False))
    )
    summary = {
        "expected_numbers": expected_numbers,
        "actual_numbers": actual_numbers,
        "missing_numbers": missing_numbers,
        "unexpected_numbers": unexpected_numbers,
        "duplicate_numbers": duplicate_numbers,
        "non_excitation_numbers": non_excitation_numbers,
        "port_count": len(actual_numbers),
    }
    if not actual_numbers:
        raise RuntimeError(f"Generated EM structure has zero AWR ports: {summary}")
    if missing_numbers or duplicate_numbers or non_excitation_numbers:
        raise RuntimeError(f"Generated EM port validation failed: {summary}")
    return summary


def set_element_parameters(element: Any, parameters: dict[str, Any]) -> dict[str, Any]:
    applied: list[dict[str, Any]] = []
    errors: list[str] = []
    for name, value in parameters.items():
        try:
            parameter = element.Parameters.Item(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    parameter.ValueAsDouble = float(value)
                except Exception:
                    parameter.ValueAsString = str(value)
            else:
                parameter.ValueAsString = str(value)
            applied.append({"name": name, "value": value})
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    if errors:
        raise RuntimeError(
            f"Could not set parameters on element {getattr(element, 'Name', '<unknown>')}: {errors}"
        )
    return {"applied": applied}


def schematic_by_name(project: Any, name: str) -> Any | None:
    try:
        if project.Schematics.Exists(name):
            return project.Schematics.Item(name)
    except Exception:
        pass
    for schematic in project.Schematics:
        if schematic.Name == name:
            return schematic
    return None


def add_schematic_element(schematic: Any, element_config: dict[str, Any]) -> dict[str, Any]:
    kind = str(element_config.get("kind", "element")).lower()
    x = int(element_config.get("x", element_config.get("x_grid", 0)))
    y = int(element_config.get("y", element_config.get("y_grid", 0)))
    rotation = int(element_config.get("rotation", element_config.get("rotation_deg", 0)))
    flipped = bool(element_config.get("flipped", False))
    symbol = str(
        element_config.get(
            "symbol", "[Default]" if kind in {"subcircuit", "subckt"} else ""
        )
    )
    if kind in {"subcircuit", "subckt"}:
        subcircuit_name = element_config.get("subcircuit") or element_config.get("name")
        if not subcircuit_name:
            raise ValueError(f"Schematic subcircuit element is missing subcircuit/name: {element_config}")
        element = schematic.Elements.AddSubcircuit(
            str(subcircuit_name),
            x,
            y,
            rotation,
            flipped,
            symbol,
            int(element_config.get("ground_type", element_config.get("gnd_type", 0))),
        )
    elif kind in {"named_connector", "connector"}:
        connector_name = element_config.get("connector") or element_config.get("name")
        if not connector_name:
            raise ValueError(f"Named connector is missing connector/name: {element_config}")
        element = schematic.NamedConnectors.Add(str(connector_name), x, y, rotation, flipped, symbol)
    else:
        element_name = element_config.get("element") or element_config.get("name")
        if not element_name:
            raise ValueError(f"Schematic element is missing element/name: {element_config}")
        element = schematic.Elements.Add(str(element_name), x, y, rotation, flipped, symbol)

    if "part_number" in element_config:
        element.PartNumber = str(element_config["part_number"])
    parameter_summary = set_element_parameters(
        element, dict(element_config.get("parameters", {}))
    )
    return {
        "kind": kind,
        "requested_name": element_config.get("name", element_config.get("element")),
        "element_name": element.Name,
        "part_number": element.PartNumber,
        "parameters": parameter_summary,
    }


def schematic_port_element(
    port_number: int, x: int, y: int, rotation: int, *, impedance: int | float = 50
) -> dict[str, Any]:
    return {
        "kind": "element",
        "element": "PORT",
        "x": x,
        "y": y,
        "rotation": rotation,
        "parameters": {"P": port_number, "Z": impedance},
    }


def schematic_resistor_element(
    x: int, y: int, rotation: int, *, resistance: int | float = 50
) -> dict[str, Any]:
    return {
        "kind": "element",
        "element": "RES",
        "x": x,
        "y": y,
        "rotation": rotation,
        "parameters": {"R": resistance},
    }


def schematic_ground_element(x: int, y: int, rotation: int) -> dict[str, Any]:
    return {
        "kind": "element",
        "element": "GND",
        "x": x,
        "y": y,
        "rotation": rotation,
    }


def schematic_subcircuit_element(
    em_name: str, x: int, y: int, *, rotation: int = 0
) -> dict[str, Any]:
    return {
        "kind": "subcircuit",
        "name": em_name,
        "subcircuit": em_name,
        "symbol": "[Default]",
        "x": x,
        "y": y,
        "rotation": rotation,
    }


def schematic_wire(x1: int, y1: int, x2: int, y2: int) -> dict[str, int]:
    return {"x1": x1, "y1": y1, "x2": x2, "y2": y2}


def qlro_port_role_summary_for_schematics(
    config: dict[str, Any], generator_config: dict[str, Any]
) -> dict[str, Any]:
    port_source = dict(config.get("em_structure", {}).get("port_source", {}))
    if generator_config.get("port_map_json"):
        port_source["port_map_json"] = generator_config["port_map_json"]
    if not port_source.get("port_map_json") and config.get("layout", {}).get(
        "port_map_json"
    ):
        port_source["port_map_json"] = config["layout"]["port_map_json"]
    port_map = load_klayout_port_map(config, port_source)
    ports = [dict(port) for port in port_map.get("ports", [])]
    positive_ports = [
        port for port in ports if int(port.get("number", 0)) > 0
    ]
    role_counts = Counter(str(port.get("role", "")) for port in positive_ports)
    family_counts = Counter(str(port.get("family", "")) for port in positive_ports)
    required_role_counts = dict(
        generator_config.get(
            "required_role_counts",
            {
                "qubit_jj_positive": 10,
                "readout_center": 10,
                "bus_top_center": 1,
                "feedline_center": 2,
            },
        )
    )
    errors = []
    for role, required_count in required_role_counts.items():
        actual_count = int(role_counts.get(str(role), 0))
        if actual_count < int(required_count):
            errors.append(
                f"role {role!r} needs at least {required_count} positive ports, "
                f"but the port JSON has {actual_count}"
            )
    return {
        "map_path": port_map.get("_path"),
        "positive_port_count": len(positive_ports),
        "positive_port_numbers": sorted(
            {int(port.get("number")) for port in positive_ports}
        ),
        "role_counts": dict(role_counts),
        "family_counts": dict(family_counts),
        "required_role_counts": required_role_counts,
        "errors": errors,
    }


def qlro_full_port_extraction_schematic_configs(
    config: dict[str, Any], em_name: str, generator_config: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return the full-port QLRO extraction schematics.

    These are rebuilt from API elements and wires, not copied from a template
    EMP. The only subcircuit name used is the active generated EM structure.
    """

    impedance = generator_config.get("port_impedance", 50)
    resistance = generator_config.get("termination_resistance", 50)
    replace_existing = bool(generator_config.get("replace_existing", True))
    port_role_summary = qlro_port_role_summary_for_schematics(
        config, generator_config
    )
    if port_role_summary["errors"] and generator_config.get("require_port_roles", True):
        raise RuntimeError(
            "QLRO full-port schematic generator cannot run for this port JSON: "
            f"{port_role_summary}"
        )

    def port(port_number: int, x: int, y: int, rotation: int) -> dict[str, Any]:
        return schematic_port_element(
            port_number, x, y, rotation, impedance=impedance
        )

    def res(x: int, y: int, rotation: int) -> dict[str, Any]:
        return schematic_resistor_element(
            x, y, rotation, resistance=resistance
        )

    def gnd(x: int, y: int, rotation: int) -> dict[str, Any]:
        return schematic_ground_element(x, y, rotation)

    def subckt(x: int, y: int) -> dict[str, Any]:
        return schematic_subcircuit_element(em_name, x, y)

    templates: list[dict[str, Any]] = [
        {
            "name": "BBOX",
            "replace_existing": replace_existing,
            "require_explicit_topology": True,
            "topology": {
                "elements": [
                    gnd(500, -2700, 180),
                    gnd(200, -2700, 180),
                    res(200, -1700, 90),
                    res(500, -2700, -90),
                    subckt(-600, -1300),
                    port(1, -700, -1300, 0),
                    port(2, -1000, -1000, 0),
                    port(3, -1300, -700, 0),
                    port(4, -1700, -400, 0),
                    port(5, -2000, -100, 0),
                    port(6, -2400, 200, 0),
                    port(7, -100, 800, 90),
                    port(8, 200, 1200, 90),
                    port(9, 500, 1600, 90),
                    port(10, 800, 2000, 90),
                ],
                "wires": [
                    schematic_wire(-700, -1300, -600, -1300),
                    schematic_wire(-1000, -1000, -600, -1000),
                    schematic_wire(-1300, -700, -600, -700),
                    schematic_wire(-1700, -400, -600, -400),
                    schematic_wire(-2000, -100, -600, -100),
                    schematic_wire(-2400, 200, -600, 200),
                    schematic_wire(-100, 800, -100, 600),
                    schematic_wire(200, 1200, 200, 600),
                    schematic_wire(500, 1600, 500, 600),
                    schematic_wire(800, 2000, 800, 600),
                ],
            },
        },
        {
            "name": "LE_Bus_Cap",
            "replace_existing": replace_existing,
            "require_explicit_topology": True,
            "topology": {
                "elements": [
                    gnd(-700, 1300, 0),
                    gnd(-400, 1300, 0),
                    gnd(-100, 1300, 0),
                    gnd(-1000, 1300, 0),
                    gnd(-400, -2000, 180),
                    gnd(-700, -2000, 180),
                    gnd(-1500, -600, -90),
                    gnd(-1500, 900, -90),
                    gnd(-1500, -300, -90),
                    gnd(-1500, 0, -90),
                    gnd(-1500, 300, -90),
                    gnd(-1500, 600, -90),
                    res(-700, -1000, 90),
                    res(-400, -1000, 90),
                    subckt(-1500, -600),
                    port(1, -100, -1500, -90),
                ],
                "wires": [schematic_wire(-100, -1500, -100, -1000)],
            },
        },
        {
            "name": "LE_Transmon_Bus_Coupling",
            "replace_existing": replace_existing,
            "require_explicit_topology": True,
            "topology": {
                "elements": [
                    gnd(600, -2700, 180),
                    gnd(300, -2700, 180),
                    res(300, -1700, 90),
                    res(600, -2700, -90),
                    subckt(-500, -1300),
                    port(1, -600, -1300, 0),
                    port(2, -900, -1000, 0),
                    port(3, -1200, -700, 0),
                    port(4, -1600, -400, 0),
                    port(5, -1900, -100, 0),
                    port(6, -2300, 200, 0),
                    port(7, 0, 800, 90),
                    port(8, 300, 1200, 90),
                    port(9, 600, 1600, 90),
                    port(10, 900, 2000, 90),
                    port(11, 900, -2000, -90),
                ],
                "wires": [
                    schematic_wire(900, 600, 900, 2000),
                    schematic_wire(900, -2000, 900, -1700),
                    schematic_wire(-1600, -400, -500, -400),
                    schematic_wire(-1900, -100, -500, -100),
                    schematic_wire(-900, -1000, -500, -1000),
                    schematic_wire(600, 600, 600, 1600),
                    schematic_wire(-1200, -700, -500, -700),
                    schematic_wire(-600, -1300, -500, -1300),
                    schematic_wire(-2300, 200, -500, 200),
                    schematic_wire(300, 600, 300, 1200),
                    schematic_wire(0, 600, 0, 800),
                ],
            },
        },
        {
            "name": "LE_Transmon_Cap",
            "replace_existing": replace_existing,
            "require_explicit_topology": True,
            "topology": {
                "elements": [
                    res(0, -1600, 90),
                    res(300, -2600, -90),
                    subckt(-800, -1200),
                    port(1, -900, -1200, 0),
                    port(2, -1200, -900, 0),
                    port(3, -1500, -600, 0),
                    port(4, -1900, -300, 0),
                    port(5, -2200, 0, 0),
                    port(6, -2600, 300, 0),
                    port(7, -300, 900, 90),
                    port(8, 0, 1300, 90),
                    port(9, 300, 1700, 90),
                    port(10, 600, 2100, 90),
                    port(11, 300, -2600, -90),
                    port(12, 0, -2600, -90),
                ],
                "wires": [
                    schematic_wire(-1200, -900, -800, -900),
                    schematic_wire(-2200, 0, -800, 0),
                    schematic_wire(-1500, -600, -800, -600),
                    schematic_wire(-300, 700, -300, 900),
                    schematic_wire(-1900, -300, -800, -300),
                    schematic_wire(-900, -1200, -800, -1200),
                    schematic_wire(0, 700, 0, 1300),
                    schematic_wire(300, 700, 300, 1700),
                    schematic_wire(-2600, 300, -800, 300),
                    schematic_wire(600, 700, 600, 2100),
                ],
            },
        },
        {
            "name": "LE_Transmon_Readout_Coupling",
            "replace_existing": replace_existing,
            "require_explicit_topology": True,
            "topology": {
                "elements": [
                    gnd(300, -2500, 180),
                    gnd(0, -2500, 180),
                    res(300, -1500, 90),
                    res(0, -1500, 90),
                    subckt(-800, -1100),
                    port(1, -1100, -1100, 0),
                    port(2, -1600, -800, 0),
                    port(3, -2000, -500, 0),
                    port(4, -2500, -200, 0),
                    port(5, -2900, 100, 0),
                    port(6, -3300, 400, 0),
                    port(7, -300, 800, 90),
                    port(8, 0, 1200, 90),
                    port(9, 300, 1600, 90),
                    port(10, 600, 1900, 90),
                    port(11, 900, 2200, 90),
                    port(12, 1200, 2500, 90),
                    port(13, 1700, 400, 180),
                    port(14, 2100, 100, 180),
                    port(15, 2500, -200, 180),
                    port(16, 2900, -500, 180),
                    port(17, 3300, -800, 180),
                    port(18, 3800, -1100, 180),
                    port(19, 1200, -1500, -90),
                    port(20, 900, -1800, -90),
                ],
                "wires": [
                    schematic_wire(900, -1800, 900, -1500),
                    schematic_wire(300, 800, 300, 1600),
                    schematic_wire(-2500, -200, -800, -200),
                    schematic_wire(600, 800, 600, 1900),
                    schematic_wire(-2000, -500, -800, -500),
                    schematic_wire(0, 800, 0, 1200),
                    schematic_wire(900, 800, 900, 2200),
                    schematic_wire(-2900, 100, -800, 100),
                    schematic_wire(1700, -200, 2500, -200),
                    schematic_wire(-3300, 400, -800, 400),
                    schematic_wire(1700, -1100, 3800, -1100),
                    schematic_wire(1700, -500, 2900, -500),
                    schematic_wire(1700, 100, 2100, 100),
                    schematic_wire(-1100, -1100, -800, -1100),
                    schematic_wire(1200, 800, 1200, 2500),
                    schematic_wire(-1600, -800, -800, -800),
                    schematic_wire(1700, -800, 3300, -800),
                ],
            },
        },
        {
            "name": "Readout_resonators",
            "replace_existing": replace_existing,
            "require_explicit_topology": True,
            "topology": {
                "elements": [
                    gnd(-3300, -400, -90),
                    gnd(-1400, 2500, 0),
                    gnd(-1100, 2200, 0),
                    gnd(-1700, 2500, 0),
                    gnd(-3300, 500, -90),
                    gnd(-3300, 800, -90),
                    gnd(-2000, 2500, 0),
                    gnd(-3300, 1100, -90),
                    gnd(-3300, 200, -90),
                    gnd(-3300, -100, -90),
                    res(-1700, -800, 90),
                    res(-1400, -1800, -90),
                    subckt(-2500, -400),
                    port(1, -800, 2600, 90),
                    port(2, -100, 2500, 90),
                    port(3, 200, 1100, 180),
                    port(4, 700, 800, 180),
                    port(5, 1200, 500, 180),
                    port(6, 1700, 200, 180),
                    port(7, 2200, -100, 180),
                    port(8, 2700, -400, 180),
                    port(9, -500, -800, -90),
                    port(10, -800, -1500, -90),
                    port(11, -1400, -1800, -90),
                    port(12, -1700, -2300, -90),
                ],
                "wires": [
                    schematic_wire(-1700, -2300, -1700, -1800),
                    schematic_wire(-800, -1500, -800, -800),
                    schematic_wire(0, 1100, 200, 1100),
                    schematic_wire(0, 800, 700, 800),
                    schematic_wire(0, 500, 1200, 500),
                    schematic_wire(0, 200, 1700, 200),
                    schematic_wire(0, -100, 2200, -100),
                    schematic_wire(0, -400, 2700, -400),
                    schematic_wire(-2500, -400, -3300, -400),
                    schematic_wire(-2500, -100, -3300, -100),
                    schematic_wire(-2500, 200, -3300, 200),
                    schematic_wire(-2500, 500, -3300, 500),
                    schematic_wire(-2500, 800, -3300, 800),
                    schematic_wire(-2500, 1100, -3300, 1100),
                    schematic_wire(-2000, 2500, -2000, 1500),
                    schematic_wire(-1700, 1500, -1700, 2500),
                    schematic_wire(-1400, 1500, -1400, 2500),
                    schematic_wire(-1100, 1500, -1100, 2200),
                    schematic_wire(-800, 1500, -800, 2600),
                    schematic_wire(-500, 1500, -500, 2500),
                    schematic_wire(-500, 2500, -100, 2500),
                ],
            },
        },
    ]

    allowed_names = generator_config.get("schematics")
    if allowed_names:
        allowed = {str(name) for name in allowed_names}
        templates = [item for item in templates if item["name"] in allowed]
    for template in templates:
        template["_generator"] = {
            "name": "qlro_full_port_extraction",
            "em_structure": em_name,
            "port_role_summary": port_role_summary,
        }
    return templates


def generated_schematic_configs(
    config: dict[str, Any], em_name: str, schematic_config: dict[str, Any]
) -> list[dict[str, Any]]:
    generator = str(
        schematic_config.get("generator")
        or schematic_config.get("template")
        or ""
    ).lower()
    if generator in {"qlro_full_port_extraction", "qlro_manual_full_ports"}:
        return qlro_full_port_extraction_schematic_configs(
            config, em_name, schematic_config
        )
    raise ValueError(f"Unknown schematic generator: {generator!r}")


def build_configured_schematics(project: Any, config: dict[str, Any], em_name: str) -> dict[str, Any]:
    output_sources = {
        str(item["source_doc"]) for item in configured_output_file_configs(config)
    }
    built: list[dict[str, Any]] = []
    errors: list[str] = []
    schematic_configs: list[dict[str, Any]] = []
    for schematic_config in config.get("schematics", []):
        if schematic_config.get("generator") or schematic_config.get("template"):
            schematic_configs.extend(
                generated_schematic_configs(config, em_name, schematic_config)
            )
        else:
            schematic_configs.append(schematic_config)
    for schematic_config in config.get("schematic_generators", []):
        if schematic_config.get("enabled", True):
            schematic_configs.extend(
                generated_schematic_configs(config, em_name, schematic_config)
            )

    for schematic_config in schematic_configs:
        if not schematic_config.get("enabled", True):
            continue
        name = str(schematic_config["name"])
        replace_existing = bool(schematic_config.get("replace_existing", True))
        try:
            if schematic_by_name(project, name) is not None and replace_existing:
                project.Schematics.Remove(name)
            schematic = schematic_by_name(project, name)
            if schematic is None:
                schematic = project.Schematics.Add(name)
            topology = schematic_config.get("topology", {})
            elements = list(topology.get("elements", []))
            if not elements and schematic_config.get("auto_add_em_subcircuit", True):
                elements.append(
                    {
                        "kind": "subcircuit",
                        "name": em_name,
                        "subcircuit": schematic_config.get("source", em_name),
                        "x": 0,
                        "y": 0,
                    }
                )
            element_summaries = [
                add_schematic_element(schematic, element_config)
                for element_config in elements
            ]
            wire_summaries = []
            for wire in topology.get("wires", []):
                schematic.Wires.Add(
                    int(wire["x1"]),
                    int(wire["y1"]),
                    int(wire["x2"]),
                    int(wire["y2"]),
                )
                wire_summaries.append(dict(wire))
            try:
                schematic.SetupConnectivity()
                schematic.UpdateConnectivity()
            except Exception as exc:
                wire_summaries.append(
                    {"connectivity_warning": f"{type(exc).__name__}: {exc}"}
                )
            has_topology = bool(topology.get("elements") or topology.get("wires"))
            built.append(
                {
                    "name": name,
                    "element_count": int(schematic.Elements.Count),
                    "port_count": int(schematic.Ports.Count),
                    "auto_added_em_subcircuit": bool(
                        not topology.get("elements")
                        and schematic_config.get("auto_add_em_subcircuit", True)
                    ),
                    "has_explicit_topology": has_topology,
                    "elements": element_summaries,
                    "wires": wire_summaries,
                    "generator": schematic_config.get("_generator"),
                }
            )
            if (
                name in output_sources
                and not has_topology
                and schematic_config.get("require_explicit_topology", False)
            ):
                raise RuntimeError(
                    f"Schematic {name!r} is an output-file source but has no explicit topology."
                )
        except Exception as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    summary = {"built": built, "errors": errors}
    if errors:
        raise RuntimeError(f"Failed to build configured schematics: {summary}")
    return summary


def run_windowed_analysis(config: dict[str, Any], paths: AwrRunPaths) -> dict[str, Any] | None:
    analysis = config.get("analysis", {})
    if not analysis.get("enabled", True):
        return None

    analysis_dir = REPO_ROOT / "qrab(SQUID)" / "Analysis"
    if str(analysis_dir) not in sys.path:
        sys.path.insert(0, str(analysis_dir))

    from AWR_analysis_windowed import AWR_analysis

    files = analysis.get("files", {})
    required = ["q_file", "r_file", "qr_file"]
    missing = [key for key in required if not files.get(key)]
    if missing:
        raise ValueError(f"analysis.files is missing: {', '.join(missing)}")

    analysis_base_dir = repo_path(
        analysis.get("base_dir", paths.awr_outputs_dir),
        base=paths.run_dir,
    )
    resolved_files = {
        key: str(repo_path(value, base=analysis_base_dir))
        for key, value in files.items()
    }
    for key in required:
        if not Path(resolved_files[key]).exists():
            raise FileNotFoundError(f"Analysis input does not exist: {resolved_files[key]}")

    result = AWR_analysis.analyze_simple_qubit_readout(
        q_file=resolved_files["q_file"],
        r_file=resolved_files["r_file"],
        qr_file=resolved_files["qr_file"],
        Ej=analysis.get("Ej_GHz", analysis.get("Ej")),
        qubit_port=analysis.get("qubit_port", 1),
        resonator_port=analysis.get("resonator_port", 1),
        coupling_ports=tuple(analysis.get("coupling_ports", [1, 2])),
        qubit_range=analysis.get("qubit_range", "qubit"),
        coupling_range=analysis.get("coupling_range", "qubit"),
        resonator_range=analysis.get("resonator_range"),
        readout_range=analysis.get("readout_range", "readout"),
        resonator_role=analysis.get("resonator_role", "readout"),
    )
    write_json(paths.analysis_json, json_safe(result))
    return result


def run_windowed_analysis_with_fallback(
    config: dict[str, Any], paths: AwrRunPaths
) -> dict[str, Any] | None:
    try:
        return run_windowed_analysis(config, paths)
    except ModuleNotFoundError as exc:
        analysis = config.get("analysis", {})
        python_executable = analysis.get("python_executable", "python")
        resolved_python = shutil.which(python_executable) or python_executable
        current_python = str(Path(sys.executable).resolve())
        try:
            same_python = str(Path(resolved_python).resolve()) == current_python
        except OSError:
            same_python = False
        if same_python:
            raise

        effective_config = paths.run_dir / "awr_effective_analysis_config.json"
        write_json(effective_config, json_safe(config))
        command = [
            resolved_python,
            str(Path(__file__).resolve()),
            "--config",
            str(effective_config),
            "--run-analysis",
        ]
        completed = subprocess.run(
            command,
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=float(analysis.get("subprocess_timeout_s", 600)),
        )
        if completed.returncode != 0:
            summary = {
                "analysis_subprocess_failed": True,
                "missing_dependency": exc.name,
                "python_executable": resolved_python,
                "returncode": completed.returncode,
                "stdout": completed.stdout,
                "stderr": completed.stderr,
            }
            write_json(paths.analysis_json, summary)
            raise RuntimeError(
                "Windowed analysis failed in the fallback Python process. "
                f"See {paths.analysis_json}."
            )
        if paths.analysis_json.exists():
            return load_json(paths.analysis_json)
        summary = {
            "analysis_subprocess_completed": True,
            "missing_dependency": exc.name,
            "python_executable": resolved_python,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
        }
        write_json(paths.analysis_json, summary)
        return summary


def json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if hasattr(value, "item"):
        return value.item()
    return value


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--execute", action="store_true", help="Run the validated AWR subset.")
    parser.add_argument("--probe-api", action="store_true", help="Connect to AWR and dump API members.")
    parser.add_argument("--inspect-template", action="store_true", help="Inspect a gold AWR template project.")
    parser.add_argument("--export-template-data", action="store_true", help="Export embedded data files from a gold AWR template.")
    parser.add_argument(
        "--export-configured-output-files",
        action="store_true",
        help=(
            "Open a saved AWR project, configure output_files from the config, "
            "and export matching Touchstone DataFiles without EM resimulation. "
            "Pair with --simulate-output-files to refresh output measurements first."
        ),
    )
    parser.add_argument("--template-swap", action="store_true", help="Clone the template project and swap in the cleaned GDS.")
    parser.add_argument("--simulate-template", action="store_true", help="Run EM simulation after --template-swap.")
    parser.add_argument("--simulate-template-direct", action="store_true", help="Copy the template project and run direct EM simulation without swapping geometry.")
    parser.add_argument("--full-template-run", action="store_true", help="Swap geometry, run EM simulation, export data, and run analysis.")
    parser.add_argument("--run-simulation", action="store_true", help="Force execute.run_simulation=true for the generated-EM --execute path.")
    parser.add_argument("--simulate-output-files", action="store_true", help="Force execute.simulate_output_files=true.")
    parser.add_argument("--export-data-files", action="store_true", help="Force execute.export_data_files=true.")
    parser.add_argument("--run-analysis", action="store_true", help="Run AWR_analysis_windowed on exported files.")
    parser.add_argument("--project-path", help="Open an existing AWR project instead of creating one.")
    parser.add_argument("--cleaned-gds", help="Override layout.cleaned_gds.")
    parser.add_argument("--port-map-json", help="Override layout.port_map_json.")
    parser.add_argument("--connection-strategy", help="Override awr.connection_strategy.")
    parser.add_argument(
        "--allow-attach-existing",
        action="store_true",
        help="Allow automation to attach to an already-running AWR session.",
    )
    parser.add_argument("--awr-visible", action="store_true", help="Show AWR while API automation runs.")
    parser.add_argument("--startup-wait-s", type=float, help="Override awr.startup_wait_s.")
    parser.add_argument("--simulation-timeout-s", type=float, help="Override generated/template AXIEM simulation timeout.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    overrides: dict[str, Any] = {}
    if args.project_path:
        overrides.setdefault("awr", {})["project_path"] = args.project_path
    if args.cleaned_gds:
        overrides.setdefault("layout", {})["cleaned_gds"] = str(repo_path(args.cleaned_gds))
    if args.port_map_json:
        overrides.setdefault("layout", {})["port_map_json"] = str(repo_path(args.port_map_json))
    if args.connection_strategy:
        overrides.setdefault("awr", {})["connection_strategy"] = args.connection_strategy
    if args.allow_attach_existing:
        overrides.setdefault("awr", {})["allow_attach_existing"] = True
    if args.awr_visible:
        overrides.setdefault("awr", {})["visible"] = True
        overrides.setdefault("template", {})["visible"] = True
    if args.startup_wait_s is not None:
        overrides.setdefault("awr", {})["startup_wait_s"] = args.startup_wait_s
    if args.run_simulation:
        overrides.setdefault("execute", {})["run_simulation"] = True
    if args.simulate_output_files:
        overrides.setdefault("execute", {})["simulate_output_files"] = True
    if args.export_data_files:
        overrides.setdefault("execute", {})["export_data_files"] = True
    if args.simulation_timeout_s is not None:
        overrides.setdefault("execute", {})["simulation_timeout_s"] = args.simulation_timeout_s
        overrides.setdefault("template", {})["simulation_timeout_s"] = args.simulation_timeout_s
    if args.simulate_template or args.full_template_run:
        overrides.setdefault("template", {})["simulate_after_swap"] = True

    config = load_config(args.config, overrides)
    if args.full_template_run or args.export_configured_output_files:
        template_config = config.get("template") or {}
        export_dir = template_config.get(
            "run_export_data_dir",
            config.get("outputs", {}).get("awr_outputs_dir", "awr_outputs"),
        )
        config.setdefault("analysis", {})["base_dir"] = export_dir
    if config.get("manual_workflow_only", False) and (
        args.template_swap or args.full_template_run or args.simulate_template_direct
    ):
        print(
            "This config is marked manual_workflow_only; use --execute for the "
            "manual import/new-EM workflow instead of the template-swap path."
        )
        return 2
    paths = prepare_paths(config)
    needs_cleaned_gds = bool(args.execute or args.template_swap or args.full_template_run)
    if needs_cleaned_gds and not paths.layout_gds.exists():
        raise FileNotFoundError(f"Cleaned GDS does not exist: {paths.layout_gds}")

    plan = build_operation_plan(config, paths)
    write_json(paths.plan_json, {"operations": plan})
    print(f"Wrote AWR operation plan: {paths.plan_json}")

    performed_awr_action = False

    if args.probe_api:
        try:
            probe = probe_awr_api(config, paths)
        except AwrApiUnavailable as exc:
            print(f"AWR API probe failed: {exc}")
            return 2
        performed_awr_action = True
        print(f"Wrote AWR API probe: {paths.api_probe_json}")
        print(f"AWR version: {probe.get('version')}")

    if args.inspect_template:
        try:
            template_summary = inspect_template_project(config, paths)
        except AwrApiUnavailable as exc:
            print(f"AWR template inspection failed: {exc}")
            return 2
        performed_awr_action = True
        print(f"Wrote template inspection: {template_summary['inspect_output_json']}")
        print(f"Template project: {template_summary['project_name']}")
        print(f"EM structures: {len(template_summary['em_structure_names'])}")

    if args.export_template_data:
        try:
            export_summary = export_template_data_files(config, paths)
        except AwrApiUnavailable as exc:
            print(f"AWR template data export failed: {exc}")
            return 2
        performed_awr_action = True
        print(f"Exported template data files: {export_summary['export_dir']}")
        print(f"Wrote export summary: {export_summary['summary_json']}")

    if args.export_configured_output_files:
        try:
            export_summary = export_configured_output_files_from_project(
                config,
                paths,
                project_path=args.project_path,
                simulate_output_files=bool(args.simulate_output_files),
            )
        except AwrApiUnavailable as exc:
            print(f"AWR configured output-file export failed: {exc}")
            return 2
        performed_awr_action = True
        print(f"Exported configured output files: {export_summary['export_dir']}")
        print(f"Wrote export summary: {export_summary['summary_json']}")

    if args.simulate_template_direct:
        try:
            direct_summary = run_template_direct_em_simulation(config, paths)
        except AwrApiUnavailable as exc:
            print(f"AWR direct template simulation failed: {exc}")
            return 2
        performed_awr_action = True
        print(f"Wrote direct-template simulation project: {direct_summary['run_project']}")
        print(f"Wrote direct-template simulation summary: {direct_summary['summary_json']}")

    if args.template_swap or args.full_template_run:
        try:
            swap_summary = run_template_swap(config, paths)
        except AwrApiUnavailable as exc:
            print(f"AWR template swap failed: {exc}")
            return 2
        performed_awr_action = True
        print(f"Wrote template-swap project: {swap_summary['run_project']}")
        print(f"Wrote template-swap summary: {swap_summary['summary_json']}")
        print(
            "Template swap counts: "
            f"{swap_summary['before']['total']} -> {swap_summary['after']['total']} "
            f"drawing objects; deleted "
            f"{swap_summary['deleted_old_layout_objects']['deleted_count']} old layout objects."
        )
        if (
            args.template_swap
            and not args.full_template_run
            and config.get("template", {}).get("hard_exit_after_template_swap", True)
        ):
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(0)

    if args.execute:
        try:
            execute_validated_subset(config, paths)
        except AwrApiUnavailable as exc:
            print(f"AWR execution failed: {exc}")
            return 2
        performed_awr_action = True
        print("Executed the currently validated AWR API subset.")
    elif not performed_awr_action:
        print("Dry run only. Pass --execute after validating the AWR API bridge.")

    if args.run_analysis or args.full_template_run:
        result = run_windowed_analysis_with_fallback(config, paths)
        print(json.dumps(json_safe(result), indent=2))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
