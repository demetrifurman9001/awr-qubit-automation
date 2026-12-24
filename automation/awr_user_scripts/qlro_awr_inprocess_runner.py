"""Run the QLRO AWR automation from inside AWR.

Copy or link this file into AWR's ScriptsUser folder, choose
Tools > Scripting > Update Scripts, then run:

    Scripts > Automation > Run QLRO AWR Automation

This is a fallback backend for machines where outside-Python COM creation is
unreliable. It runs inside AWR's own Python interpreter, so mwo.CMWOffice()
returns the live AWR session directly.
"""

from __future__ import annotations

import os
import shutil
import sys
import json
from pathlib import Path

import pyawr.mwoffice as mwo
from pyawr.mwoffice import mwScriptingRunModeType as rmt
from pyawr.mwoffice_util import add_attributes


REPO_ROOT_ENV = "PHOTONICMATTER_REPO_ROOT"
SIDECAR_SUFFIX = ".repo.json"


def repo_sidecar_path(script_path: Path | None = None) -> Path:
    path = script_path or Path(__file__)
    return path.with_name(f"{path.stem}{SIDECAR_SUFFIX}")


def resolve_repo_root() -> Path:
    env_value = os.environ.get(REPO_ROOT_ENV)
    if env_value:
        return Path(env_value).expanduser().resolve()

    sidecar = repo_sidecar_path()
    if sidecar.exists():
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        repo_root = data.get("repo_root")
        if repo_root:
            return Path(repo_root).expanduser().resolve()

    script_path = Path(__file__).resolve()
    for candidate in (script_path.parent, *script_path.parents):
        if (candidate / "automation" / "run_awr_simulation.py").exists():
            return candidate

    raise RuntimeError(
        "Could not find the PhotonicMatter repo root. Run "
        "python .\\automation\\install_awr_user_script.py from the repo, "
        f"or set {REPO_ROOT_ENV} before launching AWR."
    )


REPO_ROOT = resolve_repo_root()
CONFIG_PATH = REPO_ROOT / "automation" / "configs" / "awr_simulation.example.json"
REQUEST_PATH = REPO_ROOT / "automation_runs" / "awr_global_script_request.json"


def read_request() -> dict:
    if not REQUEST_PATH.exists():
        return {}
    return json.loads(REQUEST_PATH.read_text(encoding="utf-8"))


def write_status(path: Path, state: str, **extra) -> None:
    data = {"state": state}
    data.update(extra)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


@add_attributes(
    category="Automation",
    friendly="Run QLRO AWR Automation",
    version=1.0,
    run_mode=rmt.mwRMT_InProc,
)
def run_qlro_awr_automation_start() -> None:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    from automation import run_awr_simulation as auto

    request = read_request()
    config_path = Path(request.get("config_path", str(CONFIG_PATH)))
    overrides = request.get("overrides", {})
    status_path = Path(
        request.get(
            "status_path",
            str(REPO_ROOT / "automation_runs" / "awr_global_script_status.json"),
        )
    )
    write_status(status_path, "running", config_path=str(config_path))

    office = mwo.CMWOffice()
    config = auto.load_config(config_path, overrides)
    if request.get("simulate"):
        config.setdefault("template", {})["simulate_after_swap"] = True
        export_dir = config.get("template", {}).get(
            "run_export_data_dir",
            config.get("outputs", {}).get("awr_outputs_dir", "awr_outputs"),
        )
        config.setdefault("analysis", {})["base_dir"] = export_dir

    paths = auto.prepare_paths(config)
    if not paths.layout_gds.exists():
        raise FileNotFoundError(f"Cleaned GDS does not exist: {paths.layout_gds}")

    plan = auto.build_operation_plan(config, paths)
    auto.write_json(paths.plan_json, {"operations": plan})

    summary = run_template_swap_inside_awr(office, config, paths, auto)
    print(f"Wrote template-swap project: {summary['run_project']}")
    print(f"Wrote template-swap summary: {summary['summary_json']}")
    write_status(
        status_path,
        "template_swap_done",
        run_project=summary.get("run_project"),
        summary_json=summary.get("summary_json"),
    )

    should_analyze = bool(config.get("analysis", {}).get("enabled", False)) and bool(
        config.get("template", {}).get(
            "simulate_after_swap",
            config.get("execute", {}).get("run_simulation", False),
        )
    )
    if should_analyze:
        result = auto.run_windowed_analysis(config, paths)
        print(json.dumps(auto.json_safe(result), indent=2))
        write_status(
            status_path,
            "done",
            run_project=summary.get("run_project"),
            summary_json=summary.get("summary_json"),
            analysis=auto.json_safe(result),
        )
    elif config.get("analysis", {}).get("enabled", False):
        print("Skipped analysis because simulation/export was not requested.")
        write_status(
            status_path,
            "done",
            run_project=summary.get("run_project"),
            summary_json=summary.get("summary_json"),
            analysis_skipped=True,
        )


def run_template_swap_inside_awr(office, config, paths, auto):
    awr_config = config.get("awr", {})
    template_config = config.get("template", {})
    template_value = template_config.get("project_path") or awr_config.get("project_path")
    if not template_value:
        raise ValueError("template.project_path or awr.project_path is required.")

    template_path = auto.repo_path(template_value, base=paths.run_dir)
    if not template_path.exists():
        raise FileNotFoundError(f"Template project does not exist: {template_path}")

    run_project_path = auto.template_run_project_path(config, paths)
    run_project_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(template_path, run_project_path)
    if template_config.get("clear_temp_results_before_simulation", True):
        auto.clear_project_temp_results(run_project_path, paths.run_dir)

    auto.open_awr_project(office, run_project_path)
    project = office.Project
    return auto.run_template_swap_on_open_project(
        office,
        project,
        config,
        paths,
        connection_info={"strategy": "awr_global_script", "owns_process": True},
    )


def run_em_simulation_inside_awr(project, office, config, paths, auto):
    template_config = config.get("template", {})
    dataset_name = config.get("em_structure", {}).get("dataset_name", "")
    export_dir = auto.repo_path(
        template_config.get("run_export_data_dir", paths.awr_outputs_dir),
        base=paths.run_dir,
    )
    if template_config.get("clear_export_dir_before_simulation", True):
        auto.clear_directory_files(export_dir)

    simulation_summary = {
        "run_simulation": True,
        "dataset_name": dataset_name,
        "em_simulations": [],
    }
    run_project_path = auto.template_run_project_path(config, paths)
    if template_config.get("remove_stale_data_sets_before_simulation", True):
        simulation_summary["data_set_removal"] = auto.remove_project_data_sets(project)
    if auto.should_build_configured_schematics_for_template(config):
        simulation_summary["schematics"] = auto.build_configured_schematics(
            project,
            config,
            auto.first_template_em_name(template_config),
        )
    resolved_output_files = auto.configured_output_file_configs(config)
    if resolved_output_files:
        simulation_summary["output_file_setup"] = auto.configure_project_output_files(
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
    for em_name in auto.template_em_names(template_config):
        em = project.EMStructures(em_name)
        activation = auto.activate_em_structure(em, force_new_window=True)
        force_resimulate_ok = bool(em.ForceResimulate())
        state_before = auto.em_simulation_state_summary(em)
        simulate_ok = bool(em.Simulate(dataset_name))
        em_result = {
            "em_structure": em_name,
            "force_resimulate_ok": force_resimulate_ok,
            "state_before": state_before,
            "activation": activation,
            "simulate_ok": simulate_ok,
            "state_after_submit": auto.em_simulation_state_summary(em),
        }
        if simulate_ok:
            em_result["wait"] = auto.wait_for_project_simulation(
                project,
                office=office,
                timeout_s=float(template_config.get("simulation_timeout_s", 7200)),
                poll_s=float(template_config.get("simulation_poll_s", 5)),
                prefer_async_task_wait=bool(
                    template_config.get("prefer_wait_for_async_task", True)
                ),
            )
            em_result["state_after_wait"] = auto.em_simulation_state_summary(em)
        else:
            em_result["simulation_log"] = auto.try_em_simulation_log(em)
        simulation_summary["em_simulations"].append(em_result)

        if not simulate_ok:
            em_result["simulation_log"] = auto.try_em_simulation_log(em)
            raise RuntimeError(
                f"AWR refused to start EM simulation for {em_name}. "
                f"State summary: {em_result}"
            )
        if not em_result["wait"].get("ended", False):
            raise TimeoutError(
                f"AWR EM simulation for {em_name} did not finish. "
                f"Wait summary: {em_result['wait']}"
            )
        if em_result.get("state_after_wait", {}).get("dirty", False):
            raise RuntimeError(
                f"AWR reported EM simulation complete for {em_name}, "
                f"but the EM structure is still dirty. State summary: {em_result}"
            )

    simulation_summary["temp_files_after_direct_em"] = auto.inspect_project_temp_files(
        run_project_path
    )
    simulation_summary["output_files_simulate_ok"] = bool(
        project.OutputFiles.SimulateMeasurements()
    )
    simulation_summary["output_wait"] = auto.wait_for_project_simulation(
        project,
        office=office,
        timeout_s=float(template_config.get("simulation_timeout_s", 7200)),
        poll_s=float(template_config.get("simulation_poll_s", 5)),
        prefer_async_task_wait=bool(
            template_config.get("prefer_wait_for_async_task", True)
        ),
    )
    if template_config.get("export_after_simulation", True):
        simulation_summary["export"] = auto.export_project_data_files(
            project,
            export_dir,
            bool(template_config.get("also_write_data_as_text", False)),
            resolved_output_files or None,
        )
    return simulation_summary


if __name__ == "__main__":
    run_qlro_awr_automation_start()
