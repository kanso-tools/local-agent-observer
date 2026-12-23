#!/usr/bin/env python3
"""Minimal workload simulator demonstrating 1-line emit_status.py integration."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from emit_status import write_status  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate a short background job updating status.json.")
    parser.add_argument("--status", default="./status.json", help="Target status.json path")
    parser.add_argument("--log", default="./demo_agent.log", help="Log file path")
    parser.add_argument("--delay", type=float, default=0.2, help="Delay between steps in seconds")
    args = parser.parse_args()

    log_path = Path(args.log).resolve()
    steps = [
        ("running", 10, "Step 1/4: loading configuration"),
        ("running", 40, "Step 2/4: scanning local files"),
        ("running", 75, "Step 3/4: summarizing output"),
        ("waiting", 90, "Step 4/4: waiting for sync confirmation"),
        ("idle", 100, "Completed without errors"),
    ]
    with log_path.open("a", encoding="utf-8") as log_fh:
        for state, pct, msg in steps:
            log_fh.write(f"[{state.upper()} {pct}%] {msg}\n")
            log_fh.flush()
            write_status(
                args.status,
                agent_name="demo-batch",
                state=state,
                message=msg,
                progress=pct,
                log_path=str(log_path),
            )
            time.sleep(args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
