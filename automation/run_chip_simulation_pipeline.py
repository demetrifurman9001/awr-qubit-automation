"""Run the full chip automation pipeline.

This is the real top-level command:

    QLRO/custom geometry -> KLayout cleaned GDS -> AWR template swap
        -> optional AWR simulation/export -> optional windowed analysis

The AWR template is used only as reusable simulation scaffolding: ports,
manual EM-layer-3 metal patches, schematics, and output-file definitions. The
chip geometry comes from the fresh cleaned GDS produced by the layout stage.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LAYOUT_CONFIG = REPO_ROOT / "automation" / "configs" / "qlro_to_klayout.port_support.json"
DEFAULT_AWR_CONFIG = REPO_ROOT / "automation" / "configs" / "awr_simulation.port_support_full_ports_rebuild.json"


def repo_path(path_value: str | Path, *, base: Path | None = None) -> Path:
    path = Path(path_value)
    if path.is_absolute():
        return path
    return (base or REPO_ROOT) / path


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path) -> dict[str, Any]:
    config = load_json(path)
    extends = config.pop("extends", None)
    if extends:
        base = load_config(repo_path(extends, base=path.parent))
        config = deep_merge(base, config)
    return config


def run_checked(command: list[str]) -> None:
    print("Running:", " ".join(str(part) for part in command), flush=True)
    subprocess.run(command, cwd=REPO_ROOT, check=True)


def layout_run_dir(layout_config: dict[str, Any]) -> Path:
    outputs = layout_config.get("outputs", {})
    run_root = repo_path(outputs.get("run_root", "automation_runs"))
    return run_root / layout_config.get("run_id", "qlro_klayout_run")


def layout_output_dir(layout_config: dict[str, Any]) -> Path:
    outputs = layout_config.get("outputs", {})
    return layout_run_dir(layout_config) / outputs.get("layout_subdir", "layout")


def find_latest_cleaned_gds(layout_config: dict[str, Any]) -> Path:
    layout_dir = layout_output_dir(layout_config)
    candidates = sorted(
        layout_dir.glob("*_cleaned.gds"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError(f"No cleaned GDS found in {layout_dir}")
    return candidates[0]


def find_latest_port_map(layout_config: dict[str, Any]) -> Path | None:
    layout_dir = layout_output_dir(layout_config)
    candidates = []
    for name in ("awr_port_map.json", "awr_port_map_source.json"):
        path = layout_dir / name
        if path.exists():
            candidates.append(path)
    if not candidates:
        candidates = list(layout_dir.glob("*port_map*.json"))
    if not candidates:
        return None
    return sorted(candidates, key=lambda path: path.stat().st_mtime, reverse=True)[0]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layout-config", type=Path, default=DEFAULT_LAYOUT_CONFIG)
    parser.add_argument("--awr-config", type=Path, default=DEFAULT_AWR_CONFIG)
    parser.add_argument(
        "--include-airbridges",
        action="store_true",
        help="Keep airbridge layers in the KLayout output.",
    )
    parser.add_argument(
        "--klayout-exe",
        help="Optional path to klayout.exe if KLayout is not on PATH.",
    )
    parser.add_argument(
        "--simulate",
        action="store_true",
        help="Run AWR EM simulation/export/analysis after swapping the generated GDS.",
    )
    parser.add_argument(
        "--skip-layout",
        action="store_true",
        help="Reuse the newest cleaned GDS already present in the layout run folder.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    layout_config_path = repo_path(args.layout_config)
    awr_config_path = repo_path(args.awr_config)
    layout_config = load_config(layout_config_path)
    awr_config = load_config(awr_config_path)

    if not args.skip_layout:
        layout_command = [
            sys.executable,
            str(REPO_ROOT / "automation" / "run_qlro_to_klayout.py"),
            "--config",
            str(layout_config_path),
        ]
        if args.include_airbridges:
            layout_command.append("--include-airbridges")
        if args.klayout_exe:
            layout_command.extend(["--klayout-exe", args.klayout_exe])
        run_checked(layout_command)

    cleaned_gds = find_latest_cleaned_gds(layout_config)
    print("Fresh cleaned GDS for AWR:", cleaned_gds, flush=True)
    port_map_json = find_latest_port_map(layout_config)
    if port_map_json is not None:
        print("Fresh AWR port map:", port_map_json, flush=True)

    awr_command = [
        sys.executable,
        str(REPO_ROOT / "automation" / "run_awr_simulation.py"),
        "--config",
        str(awr_config_path),
        "--cleaned-gds",
        str(cleaned_gds),
    ]
    if port_map_json is not None:
        awr_command.extend(["--port-map-json", str(port_map_json)])
    if args.simulate:
        if awr_config.get("template") is None or awr_config.get("manual_workflow_only", False):
            awr_command.extend(
                [
                    "--execute",
                    "--run-simulation",
                    "--simulate-output-files",
                    "--export-data-files",
                    "--run-analysis",
                ]
            )
        else:
            awr_command.append("--full-template-run")
    else:
        if awr_config.get("template") is None or awr_config.get("manual_workflow_only", False):
            awr_command.append("--execute")
        else:
            awr_command.append("--template-swap")
    run_checked(awr_command)

    if args.simulate:
        print("Full pipeline finished: layout -> AWR simulation/export -> analysis.")
    else:
        print("Pipeline smoke finished: layout -> generated AWR project.")
        print("Add --simulate to run AXIEM, export output files, and analyze results.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
