#!/usr/bin/env python3
"""Atomic status.json writer for the minimalist local-agent observation widget.

Uses only the Python standard library. Writes to a temporary file in the same
directory and replaces the target via os.replace() so polling readers never see
a partially written JSON file.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

VALID_STATES = ("idle", "running", "waiting", "error")


def write_status(
    status_path: str | Path,
    *,
    agent_name: str,
    state: str,
    message: str,
    progress: Optional[int] = None,
    log_path: Optional[str] = None,
    updated_at: Optional[str] = None,
) -> dict:
    """Atomically write a status snapshot JSON file and return the payload."""
    if state not in VALID_STATES:
        raise ValueError(f"state must be one of {VALID_STATES}, got {state!r}")

    if progress is not None:
        if not (0 <= int(progress) <= 100):
            raise ValueError(f"progress must be between 0 and 100, got {progress!r}")
        progress = int(progress)

    payload: dict = {
        "agent_name": agent_name.strip() or "agent",
        "state": state,
        "message": message.strip(),
        "updated_at": updated_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if progress is not None:
        payload["progress"] = progress
    if log_path:
        payload["log_path"] = str(log_path)

    target = Path(status_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    # 1秒周期でポーリングする widget.py が書き込み途中の半端な JSON を読んで
    # パースエラーになるのを防ぐため、同一ディレクトリ（同一ファイルシステム）に
    # 一時ファイルを作成し、fsync 後に os.replace() でアトミックに差し替える。
    fd, tmp_name = tempfile.mkstemp(prefix=".status_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Atomically update status.json for the local agent observation widget."
    )
    parser.add_argument(
        "--file",
        default="./status.json",
        help="Path to status.json (default: ./status.json)",
    )
    parser.add_argument("--name", default="local-agent", help="Display name of the agent/job")
    parser.add_argument("--state", required=True, choices=VALID_STATES, help="Current state")
    parser.add_argument("--message", required=True, help="One-line status summary")
    parser.add_argument("--progress", type=int, default=None, help="Optional progress (0..100)")
    parser.add_argument("--log", default=None, help="Optional path to a log file for tail view")
    parser.add_argument(
        "--updated-at",
        default=None,
        help="Optional ISO8601 timestamp override (defaults to current UTC time)",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    write_status(
        args.file,
        agent_name=args.name,
        state=args.state,
        message=args.message,
        progress=args.progress,
        log_path=args.log,
        updated_at=args.updated_at,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
