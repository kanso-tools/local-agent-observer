#!/usr/bin/env python3
"""Unit tests, read_status benchmark, and GTK 4 measurement harness for widget.py."""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import tempfile
import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from unittest import mock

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


def measure_gtk4(status_specs: Path | Sequence[str | Path], *, exit_after: float = 1.2, notify: bool = True) -> int:
    """Measure isolated GTK 4 startup latency and VmRSS via ObserverApp + GLib.timeout_add."""
    raw = [status_specs] if isinstance(status_specs, (str, Path)) else list(status_specs)
    arg: Path | list[Path] = (
        Path(raw[0]).expanduser()
        if len(raw) == 1 and not Path(raw[0]).expanduser().is_dir()
        else [Path(s).expanduser() for s in raw]
    )
    agent_count = len(widget.resolve_status_paths(arg))
    t0 = time.monotonic()
    app = widget.create_observer_app(arg, notify=notify)
    from gi.repository import GLib  # type: ignore

    state: dict[str, Optional[float]] = {"startup_ms": None}

    def on_timeout() -> bool:
        rss = get_process_rss_mib()
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        print(
            f"METRICS backend=gtk4 agents={agent_count} rss_mib={rss} "
            f"startup_ms={state['startup_ms']} elapsed_ms={elapsed_ms}",
            flush=True,
        )
        app.quit()
        return False

    def on_activated(_app) -> None:
        state["startup_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        GLib.timeout_add(max(100, int(exit_after * 1000)), on_timeout)

    app.connect_after("activate", on_activated)
    return int(app.run([]))


def measure_notify_gtk4(*, notify: bool = True) -> int:
    """Measure live GTK 4 Wayland transition notification path (running->error->dup->stale->recover->error)."""
    with tempfile.TemporaryDirectory(prefix="widget_notify_gtk4_") as tmp:
        tmp_dir = Path(tmp)
        f1, f2, f3 = tmp_dir / "a1.json", tmp_dir / "a2.json", tmp_dir / "a3.json"
        fresh = datetime.now(timezone.utc).isoformat(timespec="seconds")
        write_status(f1, agent_name="alpha", state="running", message="booting", progress=10, updated_at=fresh)
        write_status(f2, agent_name="beta", state="waiting", message="queued", updated_at=fresh)
        write_status(f3, agent_name="gamma", state="idle", message="ready", updated_at=fresh)

        t0 = time.monotonic()
        app = widget.create_observer_app([f1, f2, f3], interval_ms=150, stale_seconds=60.0, notify=notify)
        from gi.repository import GLib  # type: ignore

        state: dict[str, Optional[float]] = {"startup_ms": None}
        sent_ids: list[str] = []
        orig_send = app.send_notification

        def tracked_send(notif_id: Optional[str], notif) -> None:
            sent_ids.append(str(notif_id or ""))
            orig_send(notif_id, notif)

        app.send_notification = tracked_send  # type: ignore[method-assign]

        def step_error_a1() -> bool:
            now_s = datetime.now(timezone.utc).isoformat(timespec="seconds")
            write_status(f1, agent_name="alpha", state="error", message="unit test failed", updated_at=now_s)
            return False

        def step_dup_and_stale_a2() -> bool:
            now_dt = datetime.now(timezone.utc)
            write_status(f1, agent_name="alpha", state="error", message="still failing", updated_at=now_dt.isoformat(timespec="seconds"))
            stale_s = (now_dt - timedelta(seconds=120)).isoformat(timespec="seconds")
            write_status(f2, agent_name="beta", state="waiting", message="stalled worker", updated_at=stale_s)
            return False

        def step_recover_a1() -> bool:
            now_s = datetime.now(timezone.utc).isoformat(timespec="seconds")
            write_status(f1, agent_name="alpha", state="running", message="recovered", progress=50, updated_at=now_s)
            return False

        def step_refire_a1() -> bool:
            now_s = datetime.now(timezone.utc).isoformat(timespec="seconds")
            write_status(f1, agent_name="alpha", state="error", message="retry failed", updated_at=now_s)
            return False

        def on_finish() -> bool:
            rss = get_process_rss_mib()
            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
            print(
                f"NOTIFY_METRICS backend=gtk4 notify={notify} sent={len(sent_ids)} "
                f"rss_mib={rss} startup_ms={state['startup_ms']} elapsed_ms={elapsed_ms}",
                flush=True,
            )
            for nid in set(sent_ids):
                if nid:
                    app.withdraw_notification(nid)
            app.quit()
            return False

        def on_activated(_app) -> None:
            state["startup_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            GLib.timeout_add(220, step_error_a1)
            GLib.timeout_add(520, step_dup_and_stale_a2)
            GLib.timeout_add(820, step_recover_a1)
            GLib.timeout_add(1120, step_refire_a1)
            GLib.timeout_add(1450, on_finish)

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


def run_multi_read_benchmark(file_count: int = 3, iterations: int = 1000) -> float:
    """Measure uncached multi-file resolution + read_status() across `file_count` files."""
    now = datetime(2026, 12, 26, 15, 15, 0, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory(prefix="widget_bench_multi_") as tmp:
        files = [Path(tmp) / f"agent_{i}.json" for i in range(1, file_count + 1)]
        for i, f in enumerate(files, start=1):
            write_status(
                f,
                agent_name=f"bench-{i}",
                state="running",
                message=f"step {i}",
                progress=i * 25,
                updated_at=now.isoformat(timespec="seconds"),
            )
        t0 = time.monotonic()
        for _ in range(iterations):
            for p in widget.resolve_status_paths(files):
                widget.read_status(p, now=now)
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
            self.assertEqual((a1.status, a1.backend, a1.interval_ms, a1.stale_seconds, a1.once), (["./s.json"], "gtk4", 500, 30.0, True))
            a2 = parser.parse_args(["--ui", "tui", "--interval", "250", "--stale-sec", "15"])
            self.assertEqual((a2.status, a2.backend, a2.interval_ms, a2.stale_seconds), (None, "tui", 250, 15.0))
            self.assertEqual(widget.resolve_status_paths(a2.status), [Path(widget.DEFAULT_STATUS_PATH)])
            a3 = parser.parse_args(["--status", "./a.json", "--status", "./b.json"])
            self.assertEqual(a3.status, ["./a.json", "./b.json"])
            self.assertEqual(widget.detect_backend("tui"), "tui")
            self.assertEqual(widget.detect_backend("gtk4"), "gtk4")

            self.assertFalse(hasattr(widget, "StatusPoller"))
            self.assertFalse(hasattr(widget, "get_process_rss_mib"))
            with contextlib.redirect_stderr(io.StringIO()):
                for removed in (["--exit-after", "1"], ["--print-metrics"], ["--backend", "tk"], ["--self-test"]):
                    with self.assertRaises(SystemExit):
                        parser.parse_args(removed)

        def test_resolve_status_paths_multi_dir_dedup_empty(self) -> None:
            watch_dir = self.tmp_dir / "statuses"
            watch_dir.mkdir()
            for name in ("b.json", "a.json", "c.json"):
                write_status(watch_dir / name, agent_name=name[:-5], state="idle", message="ok", updated_at=self.now.isoformat(timespec="seconds"))
            (watch_dir / "notes.txt").write_text("ignore me", encoding="utf-8")
            (watch_dir / ".hidden.json").write_text("{}", encoding="utf-8")

            expanded = widget.resolve_status_paths([watch_dir])
            self.assertEqual([p.name for p in expanded], ["a.json", "b.json", "c.json"])

            rel_dup = watch_dir / ".." / "statuses" / "b.json"
            deduped = widget.resolve_status_paths([watch_dir / "b.json", watch_dir, rel_dup])
            self.assertEqual([p.name for p in deduped], ["b.json", "a.json", "c.json"])

            empty_dir = self.tmp_dir / "empty_statuses"
            empty_dir.mkdir()
            self.assertEqual(widget.resolve_status_paths([empty_dir]), [])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = widget.run_tui([empty_dir], interval_ms=10, stale_seconds=60.0, once=True)
            lines = buf.getvalue().strip().splitlines()
            self.assertEqual(rc, 0)
            self.assertEqual(len(lines), 1)
            self.assertIn("waiting for *.json", lines[0])

        def test_tui_once_multi_agent_independent_states(self) -> None:
            f1 = self.tmp_dir / "alpha.json"
            f2 = self.tmp_dir / "beta.json"
            f3 = self.tmp_dir / "gamma.json"
            fresh = datetime.now(timezone.utc).isoformat(timespec="seconds")
            stale = (datetime.now(timezone.utc) - timedelta(seconds=180)).isoformat(timespec="seconds")
            write_status(f1, agent_name="alpha", state="running", message="compiling", progress=65, updated_at=fresh)
            write_status(f2, agent_name="beta", state="waiting", message="awaiting input", updated_at=stale)
            write_status(f3, agent_name="gamma", state="error", message="build failed", updated_at=fresh)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = widget.main(["--status", str(f1), "--status", str(f2), "--status", str(f3), "--once"])
            lines = buf.getvalue().strip().splitlines()
            self.assertEqual(rc, 0)
            self.assertEqual(len(lines), 3)
            self.assertIn("alpha (running 65%) compiling", lines[0])
            self.assertIn("beta (stale) awaiting input [STALE]", lines[1])
            self.assertIn("gamma (error) build failed", lines[2])

        def test_directory_dynamic_add_and_remove(self) -> None:
            watch_dir = self.tmp_dir / "dyn_statuses"
            watch_dir.mkdir()
            fresh = datetime.now(timezone.utc).isoformat(timespec="seconds")
            f1 = watch_dir / "01_a.json"
            f2 = watch_dir / "02_b.json"
            f3 = watch_dir / "03_c.json"
            write_status(f1, agent_name="agent-a", state="running", message="task a", updated_at=fresh)
            write_status(f2, agent_name="agent-b", state="idle", message="task b", updated_at=fresh)

            def tick_lines() -> list[str]:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = widget.run_tui([watch_dir], interval_ms=10, stale_seconds=60.0, once=True)
                self.assertEqual(rc, 0)
                return buf.getvalue().strip().splitlines()

            lines_init = tick_lines()
            self.assertEqual(len(lines_init), 2)
            self.assertIn("agent-a", lines_init[0])
            self.assertIn("agent-b", lines_init[1])

            write_status(f3, agent_name="agent-c", state="waiting", message="task c", updated_at=fresh)
            lines_added = tick_lines()
            self.assertEqual(len(lines_added), 3)
            self.assertIn("agent-c", lines_added[2])

            f1.unlink()
            lines_removed = tick_lines()
            self.assertEqual(len(lines_removed), 2)
            self.assertIn("agent-b", lines_removed[0])
            self.assertIn("agent-c", lines_removed[1])

            f2.unlink()
            f3.unlink()
            lines_empty = tick_lines()
            self.assertEqual(len(lines_empty), 1)
            self.assertIn("waiting for *.json", lines_empty[0])

        def _snap(self, name: str, eff_state: str, msg: str = "msg") -> widget.StatusSnapshot:
            raw_state = "running" if eff_state == "stale" else eff_state
            return widget.StatusSnapshot(name, raw_state, eff_state, msg, self.now, 0.0, eff_state == "stale", None, None)

        def test_alert_transitions_initial_baseline_and_first_edge(self) -> None:
            p_err = self.tmp_dir / "err.json"
            p_stale = self.tmp_dir / "stale.json"
            p_run = self.tmp_dir / "run.json"
            p_wait = self.tmp_dir / "wait.json"
            init_items = [
                (p_err, self._snap("e", "error", "already failed")),
                (p_stale, self._snap("s", "stale", "already stale")),
                (p_run, self._snap("r", "running", "active")),
                (p_wait, self._snap("w", "waiting", "queued")),
            ]
            for initial_prev in (None, {}):
                alerts, states = widget.detect_alert_transitions(initial_prev, init_items)
                self.assertEqual(alerts, [])
                self.assertEqual(states, {p_err: "error", p_stale: "stale", p_run: "running", p_wait: "waiting"})

            alerts2, states2 = widget.detect_alert_transitions(
                states,
                [
                    (p_err, self._snap("e", "error", "still failed")),
                    (p_stale, self._snap("s", "stale", "still stale")),
                    (p_run, self._snap("r", "error", "crashed")),
                    (p_wait, self._snap("w", "stale", "timed out")),
                ],
            )
            self.assertEqual([(p, s.effective_state) for p, s in alerts2], [(p_run, "error"), (p_wait, "stale")])
            self.assertEqual(states2[p_run], "error")
            self.assertEqual(states2[p_wait], "stale")

        def test_alert_transitions_duplicate_suppression_and_recovery_refire(self) -> None:
            p1 = self.tmp_dir / "a1.json"
            p2 = self.tmp_dir / "a2.json"
            _, states = widget.detect_alert_transitions({}, [(p1, self._snap("a1", "running")), (p2, self._snap("a2", "waiting"))])

            # running -> error, waiting -> stale: 1回発火
            alerts, states = widget.detect_alert_transitions(states, [(p1, self._snap("a1", "error", "e1")), (p2, self._snap("a2", "stale", "s1"))])
            self.assertEqual([(p, s.effective_state) for p, s in alerts], [(p1, "error"), (p2, "stale")])

            # error -> error, stale -> stale 継続: 重複抑制
            for _ in range(2):
                alerts, states = widget.detect_alert_transitions(states, [(p1, self._snap("a1", "error", "e2")), (p2, self._snap("a2", "stale", "s2"))])
                self.assertEqual(alerts, [])

            # 正常復帰 (running / idle): 非発火
            alerts, states = widget.detect_alert_transitions(states, [(p1, self._snap("a1", "running")), (p2, self._snap("a2", "idle"))])
            self.assertEqual(alerts, [])
            self.assertEqual(states, {p1: "running", p2: "idle"})

            # 復帰後の再異常: 再発火
            alerts, states = widget.detect_alert_transitions(states, [(p1, self._snap("a1", "error", "e3")), (p2, self._snap("a2", "stale", "s3"))])
            self.assertEqual([(p, s.effective_state) for p, s in alerts], [(p1, "error"), (p2, "stale")])

            # stale -> error の異種異常遷移も1回発火し、直後の error -> error は抑制
            alerts, states = widget.detect_alert_transitions(states, [(p1, self._snap("a1", "error")), (p2, self._snap("a2", "error", "now err"))])
            self.assertEqual([(p, s.effective_state) for p, s in alerts], [(p2, "error")])
            alerts, states = widget.detect_alert_transitions(states, [(p1, self._snap("a1", "error")), (p2, self._snap("a2", "error"))])
            self.assertEqual(alerts, [])

        def test_alert_transitions_multi_agent_independence_and_vanished_cleanup(self) -> None:
            p1, p2, p3 = self.tmp_dir / "1.json", self.tmp_dir / "2.json", self.tmp_dir / "3.json"
            _, states = widget.detect_alert_transitions(
                None,
                [(p1, self._snap("a1", "running")), (p2, self._snap("a2", "running")), (p3, self._snap("a3", "error"))],
            )
            # p1 のみ error 遷移、p2 維持、p3 ファイル消失
            alerts, states = widget.detect_alert_transitions(
                states,
                [(p1, self._snap("a1", "error")), (p2, self._snap("a2", "running"))],
            )
            self.assertEqual([p for p, _ in alerts], [p1])
            self.assertNotIn(p3, states)
            self.assertEqual(states, {p1: "error", p2: "running"})

            # p3 が再出現しても初回観測扱いで誤通知せず、p2 -> stale のみ発火
            alerts, states = widget.detect_alert_transitions(
                states,
                [(p1, self._snap("a1", "error")), (p2, self._snap("a2", "stale")), (p3, self._snap("a3", "error"))],
            )
            self.assertEqual([p for p, _ in alerts], [p2])
            self.assertEqual(states, {p1: "error", p2: "stale", p3: "error"})

            # 全消失（空ディレクトリ待機）で状態マップが空になる
            alerts, states = widget.detect_alert_transitions(states, [(None, widget.WAITING_SNAPSHOT)])
            self.assertEqual(alerts, [])
            self.assertEqual(states, {})

        def test_no_notify_cli_and_gio_notification_mock(self) -> None:
            parser = widget.build_parser()
            self.assertFalse(parser.parse_args([]).no_notify)
            self.assertTrue(parser.parse_args(["--no-notify"]).no_notify)

            f1 = self.tmp_dir / "cli_a.json"
            write_status(f1, agent_name="cli-a", state="error", message="boom", updated_at=self.now.isoformat(timespec="seconds"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = widget.main(["--status", str(f1), "--no-notify", "--once"])
            self.assertEqual(rc, 0)
            self.assertIn("cli-a (error) boom", buf.getvalue().strip())

            # GTK 4 ObserverApp の通知送出モック検証（notify=True / notify=False / 例外耐性）
            app_on = widget.create_observer_app([f1], notify=True)
            from gi.repository import Gio  # type: ignore

            with mock.patch.object(app_on, "send_notification") as m_send, mock.patch(
                "gi.repository.Gio.Notification.new", wraps=Gio.Notification.new
            ) as m_new:
                app_on._dispatch_alerts([(f1, self._snap("cli-a", "error", "startup err"))])
                self.assertEqual(m_send.call_count, 0)
                app_on._dispatch_alerts([(f1, self._snap("cli-a", "running", "ok"))])
                app_on._dispatch_alerts([(f1, self._snap("cli-a", "error", "compile failed"))])
                self.assertEqual(m_send.call_count, 1)
                self.assertEqual(m_new.call_count, 1)
                self.assertEqual(m_new.call_args[0][0], "cli-a (error)")
                self.assertIsInstance(m_send.call_args[0][1], Gio.Notification)
                # 継続 error は重複抑制
                app_on._dispatch_alerts([(f1, self._snap("cli-a", "error", "still failed"))])
                self.assertEqual(m_send.call_count, 1)
                # 復帰後の stale 遷移で再送出
                app_on._dispatch_alerts([(f1, self._snap("cli-a", "waiting", "wait"))])
                app_on._dispatch_alerts([(f1, self._snap("cli-a", "stale", "no heartbeat"))])
                self.assertEqual(m_send.call_count, 2)
                self.assertEqual(m_new.call_args[0][0], "cli-a (stale)")

            # notify=False (--no-notify) では送出 0 回
            app_off = widget.create_observer_app([f1], notify=False)
            with mock.patch.object(app_off, "send_notification") as m_send_off:
                app_off._dispatch_alerts([(f1, self._snap("cli-a", "running"))])
                app_off._dispatch_alerts([(f1, self._snap("cli-a", "error", "should skip"))])
                app_off._dispatch_alerts([(f1, self._snap("cli-a", "waiting"))])
                app_off._dispatch_alerts([(f1, self._snap("cli-a", "stale", "should skip"))])
                self.assertEqual(m_send_off.call_count, 0)

            # send_notification 失敗時も例外を落とさず状態更新を維持
            app_err = widget.create_observer_app([f1], notify=True)
            with mock.patch.object(app_err, "send_notification", side_effect=RuntimeError("dbus down")) as m_fail:
                app_err._dispatch_alerts([(f1, self._snap("cli-a", "running"))])
                app_err._dispatch_alerts([(f1, self._snap("cli-a", "error", "crash"))])
                self.assertEqual(m_fail.call_count, 1)
                self.assertEqual(app_err._prev_states, {f1: "error"})

    t_start = time.monotonic()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WidgetUnitTests)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    if not result.wasSuccessful():
        return 1

    read_1k_ms = run_read_status_benchmark(1000)
    per_call_ms = round(read_1k_ms / 1000.0, 4)
    multi_1k_ms = run_multi_read_benchmark(3, 1000)
    total_ms = round((time.monotonic() - t_start) * 1000.0, 2)
    print(
        f"TEST_WIDGET PASSED ({result.testsRun}/{result.testsRun} cases) | "
        f"1000x_read_ms={read_1k_ms} ({per_call_ms} ms/call) | "
        f"1000x_3files_ms={multi_1k_ms} ({round(multi_1k_ms / 1000.0, 4)} ms/tick) | "
        f"rss_mib={get_process_rss_mib()} | total_ms={total_ms}",
        flush=True,
    )
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Unit tests and GTK 4 regression harness for widget.py.")
    parser.add_argument("--measure-gtk4", action="store_true", help="Run isolated GTK 4 startup/VmRSS measurement")
    parser.add_argument("--measure-notify-gtk4", action="store_true", help="Run live GTK 4 Wayland transition notification check")
    parser.add_argument("--no-notify", action="store_true", help="Disable desktop notifications during GTK 4 measurement")
    parser.add_argument("--status", action="append", default=None, help="Path(s) to status.json or directory (repeatable)")
    parser.add_argument("--exit-after", type=float, default=1.2, help="Auto-exit delay in seconds for --measure-gtk4")
    args = parser.parse_args(argv)
    if args.measure_notify_gtk4:
        return measure_notify_gtk4(notify=not args.no_notify)
    if args.measure_gtk4:
        specs = args.status or [str(SCRIPT_DIR / "status.example.json")]
        return measure_gtk4(specs, exit_after=args.exit_after, notify=not args.no_notify)
    return run_unit_suite()


if __name__ == "__main__":
    raise SystemExit(main())
