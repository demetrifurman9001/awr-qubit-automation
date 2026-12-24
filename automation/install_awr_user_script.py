"""Install the QLRO AWR automation script into AWR's user script folder.

This only copies the repo script. AWR still needs to rescan scripts with
Tools > Scripting > Update Scripts before the command appears in the menu.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "automation" / "awr_user_scripts" / "qlro_awr_inprocess_runner.py"
DEFAULT_AWR_SCRIPTS = (
    Path(os.environ.get("LOCALAPPDATA", ""))
    / "AWR"
    / "Design Environment"
    / "19.0"
    / "scripts"
)
SIDECAR_SUFFIX = ".repo.json"


def repo_sidecar_path(script_path: Path) -> Path:
    return script_path.with_name(f"{script_path.stem}{SIDECAR_SUFFIX}")


def write_repo_sidecar(script_path: Path) -> Path:
    sidecar = repo_sidecar_path(script_path)
    data = {"repo_root": str(REPO_ROOT)}
    sidecar.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return sidecar


def install_script(source: Path, scripts_dir: Path) -> Path:
    if not source.exists():
        raise FileNotFoundError(f"Source script does not exist: {source}")
    scripts_dir.mkdir(parents=True, exist_ok=True)
    destination = scripts_dir / source.name
    shutil.copy2(source, destination)
    write_repo_sidecar(destination)
    return destination


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--scripts-dir", type=Path, default=DEFAULT_AWR_SCRIPTS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    destination = install_script(args.source, args.scripts_dir)
    print(f"Installed AWR user script: {destination}")
    print(f"Installed repo-root sidecar: {repo_sidecar_path(destination)}")
    print("Next in AWR: Tools > Scripting > Update Scripts")
    print("Then run: Scripts > Automation > Run QLRO AWR Automation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
