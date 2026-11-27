"""Keep unit-test settings away from private ledgers and credential files."""
import sys

import pytest

from config.paths import ensure_project_directories, get_paths
from config.settings import Settings


@pytest.fixture(autouse=True)
def isolated_project_settings(monkeypatch, tmp_path):
    def settings(root=None):
        paths = get_paths(root or tmp_path)
        ensure_project_directories(paths)
        return Settings(api_key="",energy_id="",company_id="",electricity_metering_point="",
                        gas_metering_point="",gas_obis_codes="",base_url="https://example.test",
                        timezone="Europe/Luxembourg",historical_start_date="2023-01-01",
                        request_timeout_seconds=45,paths=paths)
    for name,module in list(sys.modules.items()):
        if name.startswith(("pipelines.","utils.","app.","config.")) and hasattr(module,"load_settings"):
            monkeypatch.setattr(module,"load_settings",settings)
