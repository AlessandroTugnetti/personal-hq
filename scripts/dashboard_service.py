"""Install the dashboard as a macOS login service."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
LABEL = "io.utilities-dashboard"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install", "uninstall"])
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("This installer requires macOS.")

    domain = f"gui/{os.getuid()}"
    if AGENT.exists():
        with AGENT.open("rb") as source:
            previous = plistlib.load(source)
        if previous.get("WorkingDirectory") != str(ROOT):
            parser.error(f"The service belongs to another checkout. Remove it from {previous.get('WorkingDirectory')} first.")
        subprocess.run(["launchctl", "bootout", domain, str(AGENT)], capture_output=True)
    if args.action == "uninstall":
        AGENT.unlink(missing_ok=True)
        print("Dashboard login service removed.")
        return

    logs = ROOT / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    with AGENT.open("wb") as target:
        plistlib.dump({
            "Label": LABEL,
            "WorkingDirectory": str(ROOT),
            "ProgramArguments": [sys.executable, "-B", "-m", "app.dashboard"],
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
            "Umask": 0o077,
            "StandardOutPath": str(logs / "dashboard.log"),
            "StandardErrorPath": str(logs / "dashboard-error.log"),
        }, target)
    subprocess.run(["launchctl", "bootstrap", domain, str(AGENT)], check=True)
    print("Dashboard login service installed. Open http://127.0.0.1:8501/ or the configured Tailscale address.")


if __name__ == "__main__":
    main()
