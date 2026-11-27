from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from dotenv import load_dotenv

from config.paths import ProjectPaths, ensure_project_directories, get_paths


@dataclass(frozen=True)
class Settings:
    api_key: str
    energy_id: str
    company_id: str
    electricity_metering_point: str
    gas_metering_point: str
    gas_obis_codes: str
    base_url: str
    timezone: str
    historical_start_date: str
    request_timeout_seconds: int
    paths: ProjectPaths

    def missing_leneda_fields(self, energy_type: str | None = None) -> list[str]:
        missing = []
        if not self.api_key:
            missing.append("LENEDA_API_KEY")
        if not self.energy_id:
            missing.append("LENEDA_ENERGY_ID")
        if energy_type in (None, "electricity") and not self.electricity_metering_point:
            missing.append("LENEDA_ELECTRICITY_METERING_POINT")
        if energy_type in (None, "gas") and not self.gas_metering_point:
            missing.append("LENEDA_GAS_METERING_POINT")
        return missing

    def has_leneda_live_sync(self, energy_type: str) -> bool:
        return not self.missing_leneda_fields(energy_type)


def load_settings(root: Path | None = None) -> Settings:
    paths = get_paths(root)
    ensure_project_directories(paths)
    if root is not None:
        load_dotenv(paths.root / ".env")
    return Settings(
        api_key=os.getenv("LENEDA_API_KEY", "").strip(),
        energy_id=os.getenv("LENEDA_ENERGY_ID", "").strip(),
        company_id=os.getenv("LENEDA_COMPANY_ID", "").strip(),
        electricity_metering_point=os.getenv("LENEDA_ELECTRICITY_METERING_POINT", "").strip(),
        gas_metering_point=os.getenv("LENEDA_GAS_METERING_POINT", "").strip(),
        gas_obis_codes=os.getenv("LENEDA_GAS_OBIS_CODES", "").strip(),
        base_url=os.getenv("LENEDA_BASE_URL", "https://api.leneda.eu/api").rstrip("/"),
        timezone=os.getenv("LENEDA_TIMEZONE", "Europe/Luxembourg"),
        historical_start_date=(
            os.getenv("LENEDA_HISTORICAL_START_DATE", "").strip()
            or os.getenv("LENEDA_CONTRACT_START_DATE", "").strip()
            or "2023-01-01"
        ),
        request_timeout_seconds=int(os.getenv("LENEDA_TIMEOUT_SECONDS", "45")),
        paths=paths,
    )
