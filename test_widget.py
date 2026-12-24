#!/usr/bin/env python3
"""Unit tests, read_status benchmark, and GTK 4 measurement harness for widget.py."""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import widget  # noqa: E402
from emit_status import write_status  # noqa: E402


def get_process_rss_mib() -> Optional[float]:
    """Read current process VmRSS in MiB from /proc/self/status."""
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024.0, 2)
    except OSError:
        pass
    return None


def measure_gtk4(status_path: Path, *, exit_after: float = 1.2) -> int:
    """Measure isolated GTK 4 startup latency and VmRSS via ObserverApp + GLib.timeout_add."""
    t0 = time.monotonic()
    app = widget.create_observer_app(status_path.expanduser())
    from gi.repository import GLib  # type: ignore

    state: dict[str, Optional[float]] = {"startup_ms": None}

    def on_timeout() -> bool:
        rss = get_process_rss_mib()
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        print(
            f"METRICS backend=gtk4 rss_mib={rss} startup_ms={state['startup_ms']} elapsed_ms={elapsed_ms}",
            flush=True,
        )
        app.quit()
        return False

    def on_activated(_app) -> None:
        state["startup_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        GLib.timeout_add(max(100, int(exit_after * 1000)), on_timeout)

    app.connect_after("activate", on_activated)
    return int(app.run([]))


def run_read_status_benchmark(iterations: int = 1000) -> float:
    """Measure uncached read_status() execution time over `iterations` calls."""
    now = datetime(2026, 12, 24, 23, 15, 0, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory(prefix="widget_bench_") as tmp:
        status_file = Path(tmp) / "status.json"
        write_status(
            status_file,
            agent_name="bench",
            state="idle",
            message="done",
            updated_at=now.isoformat(timespec="seconds"),
        )
        t0 = time.monotonic()
        for _ in range(iterations):
            widget.read_status(status_file, now=now)
        return round((time.monotonic() - t0) * 1000.0, 2)


def run_unit_suite() -> int:
    import unittest

    class WidgetUnitTests(unittest.TestCase):
        def setUp(self) -> None:
            self._tmp = tempfile.TemporaryDirectory(prefix="widget_test_")
            self.tmp_dir = Path(self._tmp.name)
            self.status_file = self.tmp_dir / "status.json"
            self.log_file = self.tmp_dir / "agent.log"
            self.log_file.write_text("\n".join(f"line-{i}" for i in range(1, 9)) + "\n", encoding="utf-8")
            self.now = datetime(2026, 12, 24, 23, 15, 0, tzinfo=timezone.utc)

        def tearDown(self) -> None:
            self._tmp.cleanup()

        def test_missing_status_file(self) -> None:
            snap = widget.read_status(self.status_file, now=self.now)
            self.assertTrue(snap.is_stale)
            self.assertEqual(snap.effective_state, "stale")
            self.assertEqual(snap.parse_error, "file_not_found")

        def test_atomic_write_and_normal_running(self) -> None:
            write_status(
                self.status_file,
                agent_name="test-runner",
                state="running",
                message="building index",
                progress=42,
                log_path=str(self.log_file),
                updated_at=self.now.isoformat(timespec="seconds"),
            )
            snap = widget.read_status(self.status_file, stale_seconds=60, now=self.now + timedelta(seconds=5))
            self.assertEqual(snap.effective_state, "running")
            self.assertEqual(snap.progress, 42)
            self.assertFalse(snap.is_stale)
            self.assertEqual(widget.format_age(snap.age_seconds), "5s")
            self.assertIn("test-runner (running 42%) building index", widget.format_one_line(snap))

            self.status_file.write_text(
                '{"agent_name":"test-runner","state":"running","message":"clamp","progress":142}',
                encoding="utf-8",
            )
            self.assertEqual(widget.read_status(self.status_file, now=self.now).progress, 100)

        def test_stale_transition_and_idle_exemption(self) -> None:
            for active_state in ("running", "waiting"):
                write_status(
                    self.status_file,
                    agent_name="test-runner",
                    state=active_state,
                    message="working",
                    updated_at=self.now.isoformat(timespec="seconds"),
                )
                stale_snap = widget.read_status(
                    self.status_file, stale_seconds=widget.DEFAULT_STALE_SECONDS, now=self.now + timedelta(seconds=95)
                )
                self.assertTrue(stale_snap.is_stale)
                self.assertEqual(stale_snap.effective_state, "stale")

            for exempt_state in ("idle", "error"):
                write_status(
                    self.status_file,
                    agent_name="test-runner",
                    state=exempt_state,
                    message="settled",
                    updated_at=self.now.isoformat(timespec="seconds"),
                )
                snap = widget.read_status(
                    self.status_file, stale_seconds=widget.DEFAULT_STALE_SECONDS, now=self.now + timedelta(seconds=600)
                )
                self.assertFalse(snap.is_stale)
                self.assertEqual(snap.effective_state, exempt_state)

        def test_log_tail_and_16kib_seek(self) -> None:
            tail = widget.read_log_tail(str(self.log_file), base_dir=self.tmp_dir, lines=widget.DEFAULT_LOG_TAIL_LINES)
            self.assertEqual(tail, ["line-4", "line-5", "line-6", "line-7", "line-8"])

            big_log = self.tmp_dir / "big.log"
            big_log.write_text("x" * 20000 + "\nfinal-a\nfinal-b\n", encoding="utf-8")
            self.assertEqual(widget.read_log_tail(str(big_log), base_dir=self.tmp_dir, lines=2), ["final-a", "final-b"])
            self.assertEqual(widget.read_log_tail(None), ["(log_path not configured)"])
            self.assertEqual(widget.read_log_tail(str(self.tmp_dir / "nope.log")), ["(log not found: nope.log)"])

        def test_corrupt_json_fallback(self) -> None:
            for payload in ("{corrupt json", '["not-a-dict"]'):
                self.status_file.write_text(payload, encoding="utf-8")
                snap = widget.read_status(self.status_file, now=self.now)
                self.assertEqual(snap.effective_state, "error")
                self.assertIsNotNone(snap.parse_error)

        def test_cli_options_and_removed_scaffolding(self) -> None:
            parser = widget.build_parser()
            a1 = parser.parse_args(["--status", "./s.json", "--backend", "gtk4", "--interval-ms", "500", "--stale-seconds", "30", "--once"])
            self.assertEqual((a1.backend, a1.interval_ms, a1.stale_seconds, a1.once), ("gtk4", 500, 30.0, True))
            a2 = parser.parse_args(["--ui", "tui", "--interval", "250", "--stale-sec", "15"])
            self.assertEqual((a2.backend, a2.interval_ms, a2.stale_seconds), ("tui", 250, 15.0))
            self.assertEqual(widget.detect_backend("tui"), "tui")
            self.assertEqual(widget.detect_backend("gtk4"), "gtk4")

            self.assertFalse(hasattr(widget, "StatusPoller"))
            self.assertFalse(hasattr(widget, "get_process_rss_mib"))
            with contextlib.redirect_stderr(io.StringIO()):
                for removed in (["--exit-after", "1"], ["--print-metrics"], ["--backend", "tk"], ["--self-test"]):
                    with self.assertRaises(SystemExit):
                        parser.parse_args(removed)

    t_start = time.monotonic()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WidgetUnitTests)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    if not result.wasSuccessful():
        return 1

    read_1k_ms = run_read_status_benchmark(1000)
    per_call_ms = round(read_1k_ms / 1000.0, 4)
    total_ms = round((time.monotonic() - t_start) * 1000.0, 2)
    print(
        f"TEST_WIDGET PASSED ({result.testsRun}/{result.testsRun} cases) | "
        f"1000x_read_ms={read_1k_ms} ({per_call_ms} ms/call) | "
        f"rss_mib={get_process_rss_mib()} | total_ms={total_ms}",
        flush=True,
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Unit tests and GTK 4 regression harness for widget.py.")
    parser.add_argument("--measure-gtk4", action="store_true", help="Run isolated GTK 4 startup/VmRSS measurement")
    parser.add_argument("--status", default=str(SCRIPT_DIR / "status.example.json"), help="Path to status.json")
    parser.add_argument("--exit-after", type=float, default=1.2, help="Auto-exit delay in seconds for --measure-gtk4")
    args = parser.parse_args(argv)
    if args.measure_gtk4:
        return measure_gtk4(Path(args.status), exit_after=args.exit_after)
    return run_unit_suite()


if __name__ == "__main__":
    raise SystemExit(main())
