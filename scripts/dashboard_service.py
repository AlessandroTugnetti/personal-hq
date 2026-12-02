"""Run Personal HQ locally or manage its macOS login service."""
import argparse
import os
from pathlib import Path
import plistlib
from socket import create_connection
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
LABEL = "io.utilities-dashboard"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
SERVER = [sys.executable, "-B", "-m", "app.dashboard"]


def browser_setup(*, check_only=False):
    flags = ["--check"] if check_only else []
    return subprocess.run([sys.executable, "-B", "-m", "app.owner_access", *flags], cwd=ROOT).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "open", "install", "uninstall"])
    parser.add_argument("--no-open", action="store_true", help="Install without authorizing a browser.")
    args = parser.parse_args()
    if args.action == "run":
        os.chdir(ROOT)
        os.execv(sys.executable, SERVER)
    if args.action == "open":
        raise SystemExit(browser_setup())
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

    try:
        with create_connection(("127.0.0.1", 8501), timeout=1):
            parser.error("Port 8501 is already in use. Stop the foreground dashboard before installing the login service.")
    except OSError:
        pass

    logs = ROOT / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    environment = {"PYTHONUNBUFFERED": "1"}
    if os.environ.get("UTILITIES_DATA_DIR"):
        environment["UTILITIES_DATA_DIR"] = str(Path(os.environ["UTILITIES_DATA_DIR"]).expanduser().resolve())
    with AGENT.open("wb") as target:
        plistlib.dump({
            "Label": LABEL,
            "WorkingDirectory": str(ROOT),
            "ProgramArguments": SERVER,
            "RunAtLoad": True,
            "KeepAlive": True,
            "ThrottleInterval": 10,
            "EnvironmentVariables": environment,
            "Umask": 0o077,
            "StandardOutPath": str(logs / "dashboard.log"),
            "StandardErrorPath": str(logs / "dashboard-error.log"),
        }, target)
    subprocess.run(["launchctl", "bootstrap", domain, str(AGENT)], check=True)
    if browser_setup(check_only=args.no_open):
        raise SystemExit(f"Dashboard startup could not be verified. Check {logs / 'dashboard-error.log'}.")
    print("Dashboard login service is running at http://127.0.0.1:8501/.")


if __name__ == "__main__":
    main()
