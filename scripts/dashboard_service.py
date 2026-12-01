"""Run Personal HQ locally or manage its macOS login service."""
import argparse
import os
from pathlib import Path
import plistlib
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
LABEL = "io.utilities-dashboard"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def open_dashboard():
    subprocess.run([sys.executable, "-B", "-m", "app.owner_access"], cwd=ROOT, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "open", "install", "uninstall"])
    parser.add_argument("--no-open", action="store_true", help="Install without authorizing a browser.")
    args = parser.parse_args()
    if args.action == "run":
        os.chdir(ROOT)
        os.execv(sys.executable, [sys.executable, "-B", "-m", "app.dashboard"])
    if args.action == "open":
        open_dashboard()
        return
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
    print("Dashboard login service installed.")
    if not args.no_open:
        open_dashboard()


if __name__ == "__main__":
    main()
