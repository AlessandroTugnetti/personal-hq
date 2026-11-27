#!/usr/bin/env python3
"""Supervised lossless archive worker; no retention expiry or downsampling."""
from pathlib import Path
import argparse
import json
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from utils.starlink_archive import archive_database
from utils.starlink_store import DISH_DB, MONITOR_DB
from utils.starlink_clients import ROUTER_DB


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--loop', type=float, default=0, help='Repeat interval in seconds; zero runs once')
    parser.add_argument('--keep-seconds', type=int, default=300, help='Recent SQLite buffer, not data retention')
    parser.add_argument('--vacuum', action='store_true')
    args = parser.parse_args()
    while True:
        cutoff = time.time() - max(60, args.keep_seconds)
        for path in (DISH_DB, MONITOR_DB, ROUTER_DB):
            counts = archive_database(path, cutoff, vacuum=args.vacuum)
            print(json.dumps({'archive': path.name, 'moved_samples': counts}), flush=True)
        if args.loop <= 0:
            return 0
        time.sleep(max(10, args.loop))


if __name__ == '__main__':
    raise SystemExit(main())
