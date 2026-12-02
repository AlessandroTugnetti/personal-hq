"""Create a local owner key and authorize its browser on this computer."""
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
import argparse
import os
import webbrowser

from config.settings import load_settings

HOST = "127.0.0.1"
PORT = 8501
ORIGIN = f"http://{HOST}:{PORT}"


def owner_key(data_dir: Path) -> str:
    path = data_dir / ".dashboard-owner"
    if not path.exists():
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Publish a complete private file even if setup and startup overlap.
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=data_dir, delete=False) as temporary:
            pending = Path(temporary.name)
            temporary.write(token_urlsafe(32))
        try:
            os.link(pending, path)
        except FileExistsError:
            pass
        finally:
            pending.unlink()
    if path.stat().st_mode & 0o077:
        raise SystemExit("The dashboard owner key must be private to your operating system account.")
    value = path.read_text(encoding="ascii").strip()
    if len(value) != 43 or any(not (char.isalnum() or char in "-_") for char in value):
        raise SystemExit("The dashboard owner key is invalid. Restore it or remove it to authorize your browser again.")
    return value


def wait_until_ready():
    opener = build_opener(ProxyHandler({}))
    deadline = monotonic() + 20
    while True:
        try:
            with opener.open(f"{ORIGIN}/health", timeout=1) as response:
                if response.read(16) == b"ok":
                    return
        except (URLError, TimeoutError):
            pass
        if monotonic() > deadline:
            raise SystemExit("The local dashboard has not started. Check its error log.")
        sleep(0.25)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check startup without opening a browser.")
    args = parser.parse_args()
    wait_until_ready()
    if args.check:
        return
    key = owner_key(load_settings().paths.data_dir)
    # A query distinguishes setup from an already-open dashboard tab.
    if not webbrowser.open(f"{ORIGIN}/?setup#authorize={key}"):
        raise SystemExit("The browser did not open. Start this command from your desktop session.")


if __name__ == "__main__":
    main()
