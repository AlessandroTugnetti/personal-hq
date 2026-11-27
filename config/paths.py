from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    app_dir: Path
    config_dir: Path
    pipelines_dir: Path
    utils_dir: Path
    scripts_dir: Path
    logs_dir: Path
    data_dir: Path
    electricity_dir: Path
    gas_dir: Path
    c3_dir: Path
    electricity_master: Path
    electricity_bills_master: Path
    electricity_sharing_bills_master: Path
    gas_master: Path
    gas_bills_master: Path
    gas_advances_master: Path
    c3_master: Path


def get_paths(root: Path | None = None) -> ProjectPaths:
    project_root = Path(root or Path(__file__).resolve().parents[1]).resolve()
    external_data = None
    if root is None:
        load_dotenv(project_root / ".env")
        external_data = os.environ.get("UTILITIES_DATA_DIR")
    data_dir = Path(external_data).expanduser().resolve() if external_data else project_root / "data"
    return ProjectPaths(
        root=project_root,
        app_dir=project_root / "app",
        config_dir=project_root / "config",
        pipelines_dir=project_root / "pipelines",
        utils_dir=project_root / "utils",
        scripts_dir=project_root / "scripts",
        logs_dir=project_root / "logs",
        data_dir=data_dir,
        electricity_dir=data_dir / "electricity",
        gas_dir=data_dir / "gas",
        c3_dir=data_dir / "c3",
        electricity_master=data_dir / "electricity" / "electricity_master.csv",
        electricity_bills_master=data_dir / "electricity" / "electricity_bills_master.csv",
        electricity_sharing_bills_master=data_dir / "electricity" / "electricity_sharing_bills_master.csv",
        gas_master=data_dir / "gas" / "gas_master.csv",
        gas_bills_master=data_dir / "gas" / "gas_bills_master.csv",
        gas_advances_master=data_dir / "gas" / "gas_advances_master.csv",
        c3_master=data_dir / "c3" / "c3_master.csv",
    )


def ensure_project_directories(paths: ProjectPaths) -> None:
    for directory in (
        paths.app_dir,
        paths.config_dir,
        paths.pipelines_dir,
        paths.utils_dir,
        paths.scripts_dir,
        paths.logs_dir,
        paths.electricity_dir,
        paths.gas_dir,
        paths.c3_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)
