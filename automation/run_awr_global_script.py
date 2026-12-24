"""Launch the AWR automation through AWR's in-process ScriptsUser backend."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from automation import run_awr_simulation as auto


DEFAULT_CONFIG = REPO_ROOT / "automation" / "configs" / "awr_simulation.example.json"
DEFAULT_SOURCE = (
    REPO_ROOT / "automation" / "awr_user_scripts" / "qlro_awr_inprocess_runner.py"
)
DEFAULT_SCRIPTS_USER = (
    Path(os.environ.get("LOCALAPPDATA", ""))
    / "AWR"
    / "Design Environment"
    / "19.0"
    / "scripts"
)
DEFAULT_REQUEST = REPO_ROOT / "automation_runs" / "awr_global_script_request.json"
DEFAULT_SUMMARY = REPO_ROOT / "automation_runs" / "awr_global_script_launch_summary.json"
SIDECAR_SUFFIX = ".repo.json"


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(auto.json_safe(data), indent=2) + "\n", encoding="utf-8")


def repo_sidecar_path(script_path: Path) -> Path:
    return script_path.with_name(f"{script_path.stem}{SIDECAR_SUFFIX}")


def install_user_script(source: Path, scripts_user: Path) -> Path:
    if not source.exists():
        raise FileNotFoundError(f"AWR user script source does not exist: {source}")
    scripts_user.mkdir(parents=True, exist_ok=True)
    destination = scripts_user / source.name
    shutil.copy2(source, destination)
    write_json(repo_sidecar_path(destination), {"repo_root": str(REPO_ROOT)})
    return destination


def script_collection_summary(scripts: Any) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for module in scripts:
        routines = []
        try:
            routines = [
                {
                    "name": str(routine.Name),
                    "needs_arguments": bool(routine.NeedsArguments),
                    "argument_count": int(routine.ArgumentCount),
                }
                for routine in module.Routines
            ]
        except Exception as exc:
            routines = [{"error": f"{type(exc).__name__}: {exc}"}]
        summary.append(
            {
                "name": str(module.Name),
                "path": str(getattr(module, "Path", "")),
                "routines": routines,
            }
        )
    return summary


def choose_module(scripts: Any, names: list[str]) -> Any:
    for name in names:
        if name and scripts.Exists(name):
            return scripts(name)
    available = script_collection_summary(scripts)
    raise RuntimeError(
        "Could not find AWR global script module. Tried "
        f"{names}. Available modules were written to the launch summary. "
        f"First few: {available[:10]}"
    )


def choose_routine(module: Any, names: list[str]) -> Any:
    for name in names:
        if name and module.Routines.Exists(name):
            return module.Routines(name)
    available = [
        str(routine.Name)
        for routine in module.Routines
    ]
    raise RuntimeError(
        "Could not find AWR global script routine. Tried "
        f"{names}. Available routines: {available}"
    )


def wait_for_scripting_available(office: Any, timeout_s: float, poll_s: float = 1.0) -> dict[str, Any]:
    start = time.monotonic()
    history: list[dict[str, Any]] = []
    while True:
        item: dict[str, Any] = {"elapsed_s": time.monotonic() - start}
        try:
            item["scripting_available"] = bool(office.ScriptingAvailable)
        except Exception as exc:
            item["error"] = f"{type(exc).__name__}: {exc}"
        history.append(item)
        if item.get("scripting_available"):
            return {"available": True, "history": history}
        if time.monotonic() - start > timeout_s:
            return {"available": False, "history": history}
        time.sleep(poll_s)


def update_scripts_with_retries(
    office: Any, attempts: int = 5, delay_s: float = 3.0
) -> dict[str, Any]:
    history: list[dict[str, Any]] = []
    for attempt in range(1, attempts + 1):
        item: dict[str, Any] = {"attempt": attempt}
        try:
            item["ok"] = bool(office.UpdateScripts())
        except Exception as exc:
            item["ok"] = False
            item["error"] = f"{type(exc).__name__}: {exc}"
        history.append(item)
        if item.get("ok"):
            return {"ok": True, "history": history}
        time.sleep(delay_s)
    return {"ok": False, "history": history}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--scripts-user", type=Path, default=DEFAULT_SCRIPTS_USER)
    parser.add_argument("--request-json", type=Path, default=DEFAULT_REQUEST)
    parser.add_argument("--summary-json", type=Path, default=DEFAULT_SUMMARY)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument("--visible", action="store_true")
    parser.add_argument("--startup-wait-s", type=float)
    parser.add_argument("--scripting-wait-s", type=float, default=60)
    parser.add_argument("--connection-strategy")
    parser.add_argument("--module-name", default="qlro_awr_inprocess_runner")
    parser.add_argument("--routine-name", default="Run QLRO AWR Automation")
    parser.add_argument("--skip-install", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config_path = auto.repo_path(args.config)
    overrides: dict[str, Any] = {}
    if args.simulate:
        overrides.setdefault("template", {})["simulate_after_swap"] = True
    if args.visible:
        overrides.setdefault("awr", {})["visible"] = True
        overrides.setdefault("template", {})["visible"] = True
    if args.startup_wait_s is not None:
        overrides.setdefault("awr", {})["startup_wait_s"] = args.startup_wait_s
    if args.connection_strategy:
        overrides.setdefault("awr", {})["connection_strategy"] = args.connection_strategy

    config = auto.load_config(config_path, overrides)
    paths = auto.prepare_paths(config)
    status_path = paths.run_dir / "awr_project" / "awr_global_script_status.json"
    os.environ["PHOTONICMATTER_REPO_ROOT"] = str(REPO_ROOT)
    request = {
        "config_path": str(config_path),
        "overrides": overrides,
        "simulate": bool(args.simulate),
        "status_path": str(status_path),
    }
    write_json(args.request_json, request)
    if status_path.exists():
        status_path.unlink()

    installed_path = None
    if not args.skip_install:
        installed_path = install_user_script(auto.repo_path(args.source), args.scripts_user)

    awr_config = config.get("awr", {})
    if args.visible:
        awr_config["visible"] = True
    if args.startup_wait_s is not None:
        awr_config["startup_wait_s"] = args.startup_wait_s

    mwoffice = auto.import_pyawr(awr_config)
    win32com_client = None
    if awr_config.get("connection_strategy") == "isolated_com":
        try:
            import win32com.client
        except ModuleNotFoundError as exc:
            raise auto.AwrApiUnavailable(
                "AWR isolated_com connection_strategy needs pywin32/win32com."
            ) from exc
        win32com_client = win32com.client

    office, connection_info = auto.launch_or_attach_awr_application(
        mwoffice,
        win32com_client,
        awr_config,
        visible=bool(awr_config.get("visible", False)),
    )
    summary: dict[str, Any] = {
        "installed_script": str(installed_path) if installed_path else None,
        "request_json": str(args.request_json),
        "status_json": str(status_path),
        "connection": connection_info,
    }
    try:
        summary["scripting_available"] = wait_for_scripting_available(
            office, float(args.scripting_wait_s)
        )
        summary["update_scripts"] = update_scripts_with_retries(office)
        if not summary["update_scripts"].get("ok", False):
            raise RuntimeError(f"AWR UpdateScripts failed: {summary['update_scripts']}")
        scripts = office.GlobalScripts
        summary["global_script_count"] = int(scripts.Count)
        module_names = [
            args.module_name,
            Path(args.module_name).stem,
            Path(args.source).stem,
        ]
        module = choose_module(scripts, module_names)
        summary["module"] = {
            "name": str(module.Name),
            "path": str(getattr(module, "Path", "")),
            "routines": [
                str(routine.Name)
                for routine in module.Routines
            ],
        }
        routine = choose_routine(
            module,
            [args.routine_name, "run_qlro_awr_automation_start"],
        )
        summary["routine"] = str(routine.Name)
        summary["routine_result"] = routine.Run()
        if status_path.exists():
            summary["status"] = auto.load_json(status_path)
        else:
            summary["status"] = {"state": "missing_status"}
    finally:
        if "global_scripts_sample" not in summary:
            try:
                summary["global_scripts_sample"] = script_collection_summary(
                    office.GlobalScripts
                )[:40]
            except Exception as exc:
                summary["global_scripts_sample_error"] = f"{type(exc).__name__}: {exc}"
        write_json(args.summary_json, summary)
        if connection_info.get("owns_process", False) or awr_config.get(
            "quit_after_run", False
        ):
            try:
                if office.ProjectOpen:
                    office.Project.Saved = True
                office.Quit()
            except Exception:
                pass

    print(f"Wrote AWR global-script launch summary: {args.summary_json}")
    status = summary.get("status", {})
    if status.get("state") != "done":
        print(f"AWR global-script status: {status}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
