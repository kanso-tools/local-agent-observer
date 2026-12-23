#!/usr/bin/env python3
"""30-minute continuous soak test for widget.py (GTK 4.0 + GSK_RENDERER=cairo).

Launches widget.py with GSK_RENDERER=cairo, rotates status.json via emit_status.py
and appends to a log file every 10 seconds, and samples VmRSS, VmSize, and CPU%
every 60 seconds into a CSV file.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psutil

JST = timezone(timedelta(hours=9))
STATE_CYCLE = ("running", "waiting", "idle")


def read_proc_memory_mib(pid: int) -> tuple[float, float]:
    """Read (VmRSS_MiB, VmSize_MiB) from /proc/<pid>/status."""
    status_path = Path(f"/proc/{pid}/status")
    vm_rss_kib = None
    vm_size_kib = None
    for line in status_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("VmRSS:"):
            vm_rss_kib = int(line.split()[1])
        elif line.startswith("VmSize:"):
            vm_size_kib = int(line.split()[1])
        if vm_rss_kib is not None and vm_size_kib is not None:
            break
    if vm_rss_kib is None or vm_size_kib is None:
        raise RuntimeError(f"Failed to read VmRSS/VmSize from {status_path}")
    return round(vm_rss_kib / 1024.0, 2), round(vm_size_kib / 1024.0, 2)


def build_child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GSK_RENDERER"] = "cairo"
    env["PYTHONUNBUFFERED"] = "1"
    if not env.get("WAYLAND_DISPLAY") and not env.get("DISPLAY"):
        uid = os.getuid()
        runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
        wayland_sock = Path(runtime_dir) / "wayland-0"
        if wayland_sock.exists():
            env["XDG_RUNTIME_DIR"] = runtime_dir
            env["WAYLAND_DISPLAY"] = "wayland-0"
        elif Path("/tmp/.X11-unix/X0").exists():
            env["DISPLAY"] = ":0"
    return env


def emit_update(
    emit_script: Path,
    status_file: Path,
    log_file: Path,
    update_idx: int,
) -> tuple[str, int]:
    state = STATE_CYCLE[update_idx % len(STATE_CYCLE)]
    if state == "idle":
        progress = 100
    else:
        progress = ((update_idx * 10) % 100)
    now_jst = datetime.now(JST).isoformat(timespec="seconds")
    msg = f"soak tick #{update_idx + 1}: {state} workload"

    with log_file.open("a", encoding="utf-8") as lfh:
        lfh.write(f"[{now_jst}] tick={update_idx + 1} state={state} progress={progress}%\n")

    cmd = [
        sys.executable,
        str(emit_script),
        "--file",
        str(status_file),
        "--name",
        "soak-worker",
        "--state",
        state,
        "--message",
        msg,
        "--progress",
        str(progress),
        "--log",
        str(log_file),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    return state, progress


def run_soak(
    *,
    duration_sec: int,
    update_interval_sec: int,
    sample_interval_sec: int,
    csv_path: Path,
) -> dict:
    base_dir = Path(__file__).resolve().parent
    widget_script = base_dir / "widget.py"
    emit_script = base_dir / "emit_status.py"
    if not widget_script.exists() or not emit_script.exists():
        raise FileNotFoundError("widget.py or emit_status.py not found in script directory")

    csv_path = csv_path.expanduser().resolve()
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    env = build_child_env()

    samples: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="widget_soak_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        status_file = tmp_path / "status.json"
        log_file = tmp_path / "soak_agent.log"

        updates_count = 0
        current_state, current_progress = emit_update(emit_script, status_file, log_file, updates_count)
        updates_count += 1

        proc = subprocess.Popen(
            [
                sys.executable,
                str(widget_script),
                "--status",
                str(status_file),
                "--backend",
                "gtk4",
                "--interval-ms",
                "1000",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            # Allow GTK4 window initialization to settle before baseline sample
            time.sleep(1.5)
            rc = proc.poll()
            if rc is not None:
                out, err = proc.communicate(timeout=2)
                raise RuntimeError(
                    f"widget.py exited early during startup (rc={rc}): stdout={out!r} stderr={err!r}"
                )

            ps_proc = psutil.Process(proc.pid)
            ps_proc.cpu_percent(None)  # prime interval counter

            start_mono = time.monotonic()
            total_samples = duration_sec // sample_interval_sec

            with csv_path.open("w", encoding="utf-8", newline="") as cfh:
                writer = csv.writer(cfh)
                writer.writerow(
                    [
                        "timestamp_jst",
                        "elapsed_min",
                        "elapsed_sec",
                        "state",
                        "progress",
                        "updates_count",
                        "vm_rss_mib",
                        "vm_size_mib",
                        "cpu_percent",
                    ]
                )

                def record_sample(sample_idx: int, cpu_pct: float) -> dict:
                    rss_mib, size_mib = read_proc_memory_mib(proc.pid)
                    elapsed_s = round(time.monotonic() - start_mono, 1)
                    nominal_s = sample_idx * sample_interval_sec
                    if sample_interval_sec % 60 == 0:
                        elapsed_m: int | float = nominal_s // 60
                    else:
                        elapsed_m = round(nominal_s / 60.0, 2)
                    ts_jst = datetime.now(JST).isoformat(timespec="seconds")
                    row = {
                        "timestamp_jst": ts_jst,
                        "elapsed_min": elapsed_m,
                        "elapsed_sec": elapsed_s,
                        "state": current_state,
                        "progress": current_progress,
                        "updates_count": updates_count,
                        "vm_rss_mib": rss_mib,
                        "vm_size_mib": size_mib,
                        "cpu_percent": round(cpu_pct, 2),
                    }
                    writer.writerow(
                        [
                            row["timestamp_jst"],
                            row["elapsed_min"],
                            row["elapsed_sec"],
                            row["state"],
                            row["progress"],
                            row["updates_count"],
                            f"{row['vm_rss_mib']:.2f}",
                            f"{row['vm_size_mib']:.2f}",
                            f"{row['cpu_percent']:.2f}",
                        ]
                    )
                    cfh.flush()
                    samples.append(row)
                    return row

                # Sample 0 (baseline at t=0)
                s0 = record_sample(0, 0.0)
                print(
                    f"SOAK_START pid={proc.pid} renderer={env.get('GSK_RENDERER')} "
                    f"wayland={env.get('WAYLAND_DISPLAY', '')} display={env.get('DISPLAY', '')} "
                    f"t=0s rss_mib={s0['vm_rss_mib']:.2f} vmsize_mib={s0['vm_size_mib']:.2f}",
                    flush=True,
                )

                next_update_idx = 1
                next_sample_idx = 1
                end_target = start_mono + duration_sec

                while next_sample_idx <= total_samples:
                    next_update_t = start_mono + next_update_idx * update_interval_sec
                    next_sample_t = start_mono + next_sample_idx * sample_interval_sec

                    # Only schedule updates up to duration_sec
                    if next_update_t <= end_target + 1e-6:
                        next_event_t = min(next_update_t, next_sample_t)
                    else:
                        next_event_t = next_sample_t

                    sleep_for = next_event_t - time.monotonic()
                    if sleep_for > 0:
                        time.sleep(sleep_for)

                    rc = proc.poll()
                    if rc is not None:
                        out, err = proc.communicate(timeout=2)
                        raise RuntimeError(
                            f"widget.py exited unexpectedly during soak (rc={rc}): stdout={out!r} stderr={err!r}"
                        )

                    now_m = time.monotonic()

                    if next_update_t <= end_target + 1e-6 and now_m >= next_update_t - 0.02:
                        current_state, current_progress = emit_update(
                            emit_script, status_file, log_file, updates_count
                        )
                        updates_count += 1
                        next_update_idx += 1

                    if now_m >= next_sample_t - 0.02:
                        cpu_pct = ps_proc.cpu_percent(None)
                        row = record_sample(next_sample_idx, cpu_pct)
                        if (
                            total_samples <= 10
                            or next_sample_idx % 5 == 0
                            or next_sample_idx == total_samples
                        ):
                            print(
                                f"SOAK_TICK sample={next_sample_idx}/{total_samples} "
                                f"min={row['elapsed_min']} updates={row['updates_count']} "
                                f"rss_mib={row['vm_rss_mib']:.2f} vmsize_mib={row['vm_size_mib']:.2f} "
                                f"cpu_pct={row['cpu_percent']:.2f}",
                                flush=True,
                            )
                        next_sample_idx += 1

        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)

    rss_vals = [s["vm_rss_mib"] for s in samples]
    size_vals = [s["vm_size_mib"] for s in samples]
    cpu_non_zero_idx = [s["cpu_percent"] for s in samples[1:]] if len(samples) > 1 else [0.0]
    mid_idx = len(samples) // 2

    summary = {
        "csv_path": str(csv_path),
        "duration_sec": duration_sec,
        "samples": len(samples),
        "updates_count": samples[-1]["updates_count"] if samples else 0,
        "start_rss_mib": samples[0]["vm_rss_mib"],
        "mid_min": samples[mid_idx]["elapsed_min"],
        "mid_rss_mib": samples[mid_idx]["vm_rss_mib"],
        "end_min": samples[-1]["elapsed_min"],
        "end_rss_mib": samples[-1]["vm_rss_mib"],
        "min_rss_mib": min(rss_vals),
        "max_rss_mib": max(rss_vals),
        "start_vmsize_mib": samples[0]["vm_size_mib"],
        "end_vmsize_mib": samples[-1]["vm_size_mib"],
        "max_vmsize_mib": max(size_vals),
        "mean_cpu_percent": round(sum(cpu_non_zero_idx) / len(cpu_non_zero_idx), 2),
        "max_cpu_percent": round(max(cpu_non_zero_idx), 2),
        "delta_end_vs_start_mib": round(samples[-1]["vm_rss_mib"] - samples[0]["vm_rss_mib"], 2),
        "delta_end_vs_mid_mib": round(samples[-1]["vm_rss_mib"] - samples[mid_idx]["vm_rss_mib"], 2),
    }
    print("SUMMARY_JSON: " + json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run continuous GTK4 cairo soak test for widget.py")
    parser.add_argument("--duration-sec", type=int, default=1800, help="Total duration in seconds (default: 1800)")
    parser.add_argument("--update-interval-sec", type=int, default=10, help="emit_status.py interval (default: 10)")
    parser.add_argument("--sample-interval-sec", type=int, default=60, help="CSV sampling interval (default: 60)")
    parser.add_argument("--csv", default="./soak_test_30m.csv", help="Output CSV path")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run_soak(
        duration_sec=args.duration_sec,
        update_interval_sec=args.update_interval_sec,
        sample_interval_sec=args.sample_interval_sec,
        csv_path=Path(args.csv),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
