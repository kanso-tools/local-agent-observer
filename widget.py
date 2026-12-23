#!/usr/bin/env python3
"""Minimalist local-agent observation widget (multi-backend: GTK 4 / Tk / TUI).

Reads a single loosely-coupled `status.json` file every second and displays:
- status color dot (idle / running / waiting / error / stale)
- 1-line summary + optional progress % + elapsed age
- click-to-toggle tail of the last 5 lines from `log_path`

Backends:
- `gtk4`: Zero-extra-install native UI on standard Ubuntu Desktop (PyGObject GTK 4.0)
- `tk`:   Standard-library Tkinter borderless bottom-right mini-bar (+ optional pystray)
- `tui`:  Headless / SSH single-line terminal watcher
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

STATE_COLORS = {
    "idle": "#8B949E",
    "running": "#3FB950",
    "waiting": "#D29922",
    "error": "#F85149",
    "stale": "#A371F7",
}

STATE_SYMBOLS = {
    "idle": "o",
    "running": "*",
    "waiting": "~",
    "error": "!",
    "stale": "?",
}


@dataclass(frozen=True)
class StatusSnapshot:
    agent_name: str
    state: str
    effective_state: str
    message: str
    updated_at: Optional[datetime]
    age_seconds: Optional[float]
    is_stale: bool
    progress: Optional[int]
    log_path: Optional[str]
    parse_error: Optional[str] = None


def parse_iso_timestamp(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def format_age(age_seconds: Optional[float]) -> str:
    if age_seconds is None:
        return "--"
    sec = max(0, int(age_seconds))
    if sec < 60:
        return f"{sec}s"
    if sec < 3600:
        return f"{sec // 60}m{sec % 60:02d}s"
    return f"{sec // 3600}h{(sec % 3600) // 60:02d}m"


def read_status(
    status_path: str | Path,
    *,
    stale_seconds: float = 60.0,
    now: Optional[datetime] = None,
) -> StatusSnapshot:
    """Safely read status.json without ever raising on missing or corrupt files."""
    path = Path(status_path).expanduser()
    now_dt = now or datetime.now(timezone.utc)

    if not path.exists():
        return StatusSnapshot(
            agent_name="agent",
            state="waiting",
            effective_state="stale",
            message=f"waiting for {path.name}",
            updated_at=None,
            age_seconds=None,
            is_stale=True,
            progress=None,
            log_path=None,
            parse_error="file_not_found",
        )

    # 監視対象の異常終了や手動編集中の構文崩れに巻き込まれて常駐ウィジェットが
    # クラッシュしないよう、例外は送出せず error 状態のスナップショットへ安全にフォールバックする。
    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
        if not isinstance(data, dict):
            raise ValueError("JSON root must be an object")
    except Exception as exc:
        return StatusSnapshot(
            agent_name="agent",
            state="error",
            effective_state="error",
            message="invalid status.json",
            updated_at=None,
            age_seconds=None,
            is_stale=False,
            progress=None,
            log_path=None,
            parse_error=f"{type(exc).__name__}: {exc}",
        )

    agent_name = str(data.get("agent_name") or "agent")
    state = str(data.get("state") or "idle").lower()
    if state not in ("idle", "running", "waiting", "error"):
        state = "error"
    message = str(data.get("message") or "").strip() or state

    updated_at = parse_iso_timestamp(data.get("updated_at"))
    age_seconds: Optional[float] = None
    if updated_at is not None:
        age_seconds = max(0.0, (now_dt - updated_at.astimezone(timezone.utc)).total_seconds())
    else:
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
            age_seconds = max(0.0, (now_dt - mtime).total_seconds())
        except OSError:
            age_seconds = None

    # idle（正常待機）や error（異常確定）は長時間無更新でも自然な状態のため除外し、
    # 進行中のはずの running / waiting が無更新のまま放置された場合（無言停止・ハング疑い）のみ STALE 扱いとする。
    is_stale = (
        state in ("running", "waiting")
        and age_seconds is not None
        and age_seconds > stale_seconds
    )
    effective_state = "stale" if is_stale else state

    progress_val = data.get("progress")
    progress: Optional[int] = None
    if isinstance(progress_val, (int, float)) and not isinstance(progress_val, bool):
        clamped = max(0, min(100, int(progress_val)))
        progress = clamped

    log_path = data.get("log_path")
    if log_path is not None:
        log_path = str(log_path)

    return StatusSnapshot(
        agent_name=agent_name,
        state=state,
        effective_state=effective_state,
        message=message,
        updated_at=updated_at,
        age_seconds=age_seconds,
        is_stale=is_stale,
        progress=progress,
        log_path=log_path,
        parse_error=None,
    )


def read_log_tail(
    log_path: Optional[str],
    *,
    base_dir: Optional[Path] = None,
    lines: int = 5,
    max_bytes: int = 16384,
) -> list[str]:
    """Read up to the last `lines` lines from `log_path` safely."""
    if not log_path:
        return ["(log_path not configured)"]
    path = Path(log_path).expanduser()
    if not path.is_absolute() and base_dir is not None:
        path = (base_dir / path).resolve()
    if not path.exists():
        return [f"(log not found: {path.name})"]
    # 長期バッチでログが数百MB以上に肥大化しても 1 秒周期の UI 更新で I/O・メモリを
    # 圧迫しないよう、全行走査は行わず末尾最大 16 KiB（max_bytes）のみをシーク読み出しする。
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes), os.SEEK_SET)
            chunk = fh.read().decode("utf-8", errors="replace")
        dq: collections.deque[str] = collections.deque(maxlen=lines)
        for line in chunk.splitlines():
            dq.append(line)
        return list(dq) if dq else ["(log is empty)"]
    except OSError as exc:
        return [f"(log read error: {exc})"]


def format_one_line(snap: StatusSnapshot) -> str:
    sym = STATE_SYMBOLS.get(snap.effective_state, "?")
    pct = f" {snap.progress}%" if snap.progress is not None else ""
    stale_tag = " [STALE]" if snap.is_stale else ""
    age = format_age(snap.age_seconds)
    return f"[{sym}] {snap.agent_name} ({snap.effective_state}{pct}) {snap.message}{stale_tag} | {age}"


def get_process_rss_mib() -> Optional[float]:
    """Read current process VmRSS in MiB from /proc/self/status (Linux) or psutil."""
    proc_status = Path("/proc/self/status")
    if proc_status.exists():
        try:
            for line in proc_status.read_text(encoding="utf-8").splitlines():
                if line.startswith("VmRSS:"):
                    kib = int(line.split()[1])
                    return round(kib / 1024.0, 2)
        except Exception:
            pass
    try:
        import psutil  # type: ignore

        return round(psutil.Process().memory_info().rss / (1024.0 * 1024.0), 2)
    except Exception:
        return None


def detect_backend(requested: str) -> str:
    if requested != "auto":
        return requested
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    if has_display or sys.platform == "win32" or sys.platform == "darwin":
        if sys.platform.startswith("linux"):
            try:
                import gi  # type: ignore

                gi.require_version("Gtk", "4.0")
                from gi.repository import Gtk  # type: ignore  # noqa: F401

                return "gtk4"
            except Exception:
                pass
        try:
            import tkinter  # noqa: F401

            return "tk"
        except Exception:
            pass
    return "tui"


def run_tui(
    status_path: Path,
    *,
    interval_ms: int,
    stale_seconds: float,
    once: bool,
    exit_after: Optional[float],
    print_metrics: bool,
) -> int:
    start = time.monotonic()
    while True:
        snap = read_status(status_path, stale_seconds=stale_seconds)
        print(format_one_line(snap), flush=True)
        if once:
            break
        if exit_after is not None and (time.monotonic() - start) >= exit_after:
            break
        time.sleep(interval_ms / 1000.0)
    if print_metrics:
        elapsed_ms = round((time.monotonic() - start) * 1000.0, 1)
        print(f"METRICS backend=tui rss_mib={get_process_rss_mib()} elapsed_ms={elapsed_ms}")
    return 0


def run_gtk4(
    status_path: Path,
    *,
    interval_ms: int,
    stale_seconds: float,
    exit_after: Optional[float],
    print_metrics: bool,
) -> int:
    # GTK 4 標準の GPU レンダラは 270x44px の極小バーでも GL/Vulkan コンテキスト確保で
    # 約 205 MiB の RSS を消費するため、常駐運用では GSK_RENDERER=cairo（CPU 2D 描画・約 71 MiB）での起動を前提とする。
    start = time.monotonic()
    import gi  # type: ignore

    # Gtk だけでなく Gdk も import 前に 4.0 を明示しないと PyGIWarning が出力されるため両方宣言する。
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib, Gtk  # type: ignore

    css = """
    window.agent-mini-bar {
        background-color: #161B22;
        color: #E6EDF3;
        border: 1px solid #30363D;
    }
    label.msg-label {
        font-size: 12px;
        font-weight: 600;
        color: #E6EDF3;
    }
    label.meta-label {
        font-size: 10px;
        color: #8B949E;
    }
    label.log-tail {
        font-family: monospace;
        font-size: 10px;
        color: #C9D1D9;
        background-color: #0D1117;
        padding: 6px;
        border-radius: 4px;
    }
    """

    class MiniBarApp(Gtk.Application):
        def __init__(self) -> None:
            super().__init__(application_id="dev.local.agent.minibar")
            self.log_visible = False
            self.dot_label: Optional[Gtk.Label] = None
            self.msg_label: Optional[Gtk.Label] = None
            self.meta_label: Optional[Gtk.Label] = None
            self.log_label: Optional[Gtk.Label] = None
            self.startup_ms: Optional[float] = None

        def do_activate(self) -> None:
            provider = Gtk.CssProvider()
            provider.load_from_data(css.encode("utf-8"))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )

            win = Gtk.ApplicationWindow(application=self)
            win.set_title("Agent Observer")
            win.set_default_size(270, 44)
            win.set_resizable(False)
            win.set_decorated(False)
            win.add_css_class("agent-mini-bar")

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            outer.set_margin_top(6)
            outer.set_margin_bottom(6)
            outer.set_margin_start(8)
            outer.set_margin_end(8)

            top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

            self.dot_label = Gtk.Label()
            top_row.append(self.dot_label)

            text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            text_col.set_hexpand(True)
            self.msg_label = Gtk.Label(xalign=0.0)
            self.msg_label.add_css_class("msg-label")
            self.msg_label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
            self.meta_label = Gtk.Label(xalign=0.0)
            self.meta_label.add_css_class("meta-label")
            text_col.append(self.msg_label)
            text_col.append(self.meta_label)
            top_row.append(text_col)

            log_btn = Gtk.Button(label="Log")
            log_btn.connect("clicked", self._toggle_log)
            top_row.append(log_btn)

            quit_btn = Gtk.Button(label="x")
            quit_btn.connect("clicked", lambda *_: self.quit())
            top_row.append(quit_btn)

            outer.append(top_row)

            self.log_label = Gtk.Label(xalign=0.0)
            self.log_label.add_css_class("log-tail")
            self.log_label.set_visible(False)
            outer.append(self.log_label)

            win.set_child(outer)
            self._refresh()
            win.present()
            self.startup_ms = round((time.monotonic() - start) * 1000.0, 1)

            GLib.timeout_add(interval_ms, self._refresh)
            if exit_after is not None:
                GLib.timeout_add(max(100, int(exit_after * 1000)), self._auto_quit)

        def _toggle_log(self, *_args) -> None:
            self.log_visible = not self.log_visible
            if self.log_label is not None:
                self.log_label.set_visible(self.log_visible)
            self._refresh()

        def _refresh(self) -> bool:
            snap = read_status(status_path, stale_seconds=stale_seconds)
            color = STATE_COLORS.get(snap.effective_state, "#8B949E")
            if self.dot_label is not None:
                self.dot_label.set_markup(f'<span foreground="{color}" size="large">&#9679;</span>')
            if self.msg_label is not None:
                pct = f" ({snap.progress}%)" if snap.progress is not None else ""
                self.msg_label.set_text(f"{snap.message}{pct}")
            if self.meta_label is not None:
                stale_txt = " STALE" if snap.is_stale else ""
                self.meta_label.set_text(
                    f"{snap.agent_name} | {snap.effective_state}{stale_txt} | {format_age(snap.age_seconds)}"
                )
            if self.log_label is not None and self.log_visible:
                tail = read_log_tail(snap.log_path, base_dir=status_path.parent, lines=5)
                self.log_label.set_text("\n".join(tail))
            return True

        def _auto_quit(self) -> bool:
            if print_metrics:
                rss = get_process_rss_mib()
                total_ms = round((time.monotonic() - start) * 1000.0, 1)
                print(
                    f"METRICS backend=gtk4 rss_mib={rss} startup_ms={self.startup_ms} elapsed_ms={total_ms}",
                    flush=True,
                )
            self.quit()
            return False

    app = MiniBarApp()
    return int(app.run([]))


def run_tk(
    status_path: Path,
    *,
    interval_ms: int,
    stale_seconds: float,
    exit_after: Optional[float],
    print_metrics: bool,
) -> int:
    # Windows / macOS や X11 環境向けのクロスプラットフォーム用フォールバック実装。
    # Ubuntu 26.04 標準環境では python3-tk / pystray とも未導入のため実画面表示は未検証。
    start = time.monotonic()
    import tkinter as tk

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    try:
        root.attributes("-alpha", 0.92)
    except tk.TclError:
        pass
    root.configure(bg="#161B22")

    width, height = 270, 44
    screen_w = root.winfo_screenwidth()
    screen_h = root.winfo_screenheight()
    x_pos = max(0, screen_w - width - 16)
    y_pos = max(0, screen_h - height - 56)
    root.geometry(f"{width}x{height}+{x_pos}+{y_pos}")

    log_expanded = {"open": False}
    top = tk.Frame(root, bg="#161B22", padx=8, pady=4)
    top.pack(fill="x")

    dot = tk.Label(top, text="●", font=("Sans", 12), bg="#161B22", fg="#8B949E")
    dot.pack(side="left", padx=(0, 6))

    text_frame = tk.Frame(top, bg="#161B22")
    text_frame.pack(side="left", fill="x", expand=True)
    msg_lbl = tk.Label(text_frame, text="loading...", anchor="w", bg="#161B22", fg="#E6EDF3", font=("Sans", 9, "bold"))
    msg_lbl.pack(fill="x")
    meta_lbl = tk.Label(text_frame, text="", anchor="w", bg="#161B22", fg="#8B949E", font=("Sans", 8))
    meta_lbl.pack(fill="x")

    log_lbl = tk.Label(root, text="", justify="left", anchor="w", bg="#0D1117", fg="#C9D1D9", font=("Monospace", 8), padx=8, pady=4)

    def toggle_log(_event=None) -> None:
        log_expanded["open"] = not log_expanded["open"]
        if log_expanded["open"]:
            log_lbl.pack(fill="both", expand=True)
            root.geometry(f"{width}x136+{x_pos}+{max(0, y_pos - 92)}")
        else:
            log_lbl.pack_forget()
            root.geometry(f"{width}x{height}+{x_pos}+{y_pos}")
        refresh()

    menu = tk.Menu(root, tearoff=0)
    menu.add_command(label="Toggle Log Tail", command=toggle_log)
    menu.add_command(label="Hide (3s)", command=lambda: (root.withdraw(), root.after(3000, root.deiconify)))
    menu.add_separator()
    menu.add_command(label="Quit", command=root.destroy)

    root.bind("<Button-1>", toggle_log)
    root.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))

    # pystray / Pillow 未導入環境でも動作を継続できるよう、システムトレイ連携は任意機能として小窓単体へフォールバックする（実機未検証）。
    tray_icon = None
    try:
        import pystray  # type: ignore
        from PIL import Image, ImageDraw  # type: ignore

        icon_img = Image.new("RGB", (32, 32), "#161B22")
        ImageDraw.Draw(icon_img).ellipse([6, 6, 26, 26], fill="#3FB950")
        tray_menu = pystray.Menu(
            pystray.MenuItem("Show/Hide", lambda: root.after(0, lambda: root.deiconify() if root.state() == "withdrawn" else root.withdraw())),
            pystray.MenuItem("Quit", lambda: root.after(0, root.destroy)),
        )
        tray_icon = pystray.Icon("agent-observer", icon_img, "Agent Observer", tray_menu)
        tray_icon.run_detached()
    except Exception:
        tray_icon = None

    def refresh() -> None:
        snap = read_status(status_path, stale_seconds=stale_seconds)
        dot.configure(fg=STATE_COLORS.get(snap.effective_state, "#8B949E"))
        pct = f" ({snap.progress}%)" if snap.progress is not None else ""
        msg_lbl.configure(text=f"{snap.message}{pct}"[:34])
        stale_txt = " STALE" if snap.is_stale else ""
        meta_lbl.configure(text=f"{snap.agent_name} | {snap.effective_state}{stale_txt} | {format_age(snap.age_seconds)}")
        if log_expanded["open"]:
            tail = read_log_tail(snap.log_path, base_dir=status_path.parent, lines=5)
            log_lbl.configure(text="\n".join(tail))
        root.after(interval_ms, refresh)

    startup_ms = round((time.monotonic() - start) * 1000.0, 1)
    refresh()

    if exit_after is not None:
        def finish() -> None:
            if print_metrics:
                rss = get_process_rss_mib()
                total_ms = round((time.monotonic() - start) * 1000.0, 1)
                print(
                    f"METRICS backend=tk tray={tray_icon is not None} rss_mib={rss} startup_ms={startup_ms} elapsed_ms={total_ms}",
                    flush=True,
                )
            if tray_icon is not None:
                try:
                    tray_icon.stop()
                except Exception:
                    pass
            root.destroy()

        root.after(max(100, int(exit_after * 1000)), finish)

    root.mainloop()
    return 0


def run_self_test() -> int:
    """Headless unit test covering emit_status, stale detection, corrupt JSON, and log tail."""
    from emit_status import write_status

    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="widget_selftest_") as tmp:
        tmp_dir = Path(tmp)
        status_file = tmp_dir / "status.json"
        log_file = tmp_dir / "agent.log"
        log_file.write_text("\n".join(f"line-{i}" for i in range(1, 9)) + "\n", encoding="utf-8")

        # 1. Missing file -> stale waiting
        s0 = read_status(status_file)
        assert s0.is_stale and s0.parse_error == "file_not_found", f"unexpected missing: {s0}"

        # 2. Normal atomic write -> running
        now = datetime.now(timezone.utc)
        write_status(
            status_file,
            agent_name="test-runner",
            state="running",
            message="building index",
            progress=42,
            log_path=str(log_file),
            updated_at=now.isoformat(timespec="seconds"),
        )
        s1 = read_status(status_file, stale_seconds=60, now=now + timedelta(seconds=5))
        assert s1.effective_state == "running" and s1.progress == 42 and not s1.is_stale, f"unexpected normal: {s1}"

        # 3. Stale detection (> 60s while running)
        s2 = read_status(status_file, stale_seconds=60, now=now + timedelta(seconds=95))
        assert s2.is_stale and s2.effective_state == "stale", f"unexpected stale: {s2}"

        # 4. Log tail (last 5 lines of 8)
        tail = read_log_tail(s1.log_path, base_dir=tmp_dir, lines=5)
        assert tail == ["line-4", "line-5", "line-6", "line-7", "line-8"], f"unexpected tail: {tail}"

        # 5. Corrupt JSON resilience
        status_file.write_text("{corrupt json", encoding="utf-8")
        s3 = read_status(status_file)
        assert s3.effective_state == "error" and s3.parse_error is not None, f"unexpected corrupt: {s3}"

        # 6. Benchmark 1,000 reads latency
        write_status(
            status_file,
            agent_name="bench",
            state="idle",
            message="done",
            updated_at=now.isoformat(timespec="seconds"),
        )
        b0 = time.monotonic()
        for _ in range(1000):
            read_status(status_file, now=now)
        read_1k_ms = round((time.monotonic() - b0) * 1000.0, 2)

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
    print(
        f"SELF_TEST PASSED (5/5 cases) | 1000x_read_ms={read_1k_ms} | "
        f"rss_mib={get_process_rss_mib()} | total_ms={elapsed_ms}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Minimalist local-agent status observation widget.")
    parser.add_argument(
        "--status",
        default="./status.example.json",
        help="Path to status.json (default: ./status.example.json)",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "gtk4", "tk", "tui"),
        default="auto",
        help="UI backend (default: auto)",
    )
    parser.add_argument("--interval-ms", type=int, default=1000, help="Polling interval in ms (default: 1000)")
    parser.add_argument("--stale-seconds", type=float, default=60.0, help="Mark running/waiting stale after N seconds")
    parser.add_argument("--once", action="store_true", help="Print a single formatted snapshot and exit")
    parser.add_argument("--exit-after", type=float, default=None, help="Auto-exit after N seconds (for automated tests)")
    parser.add_argument("--print-metrics", action="store_true", help="Print RSS memory and startup latency on exit")
    parser.add_argument("--self-test", action="store_true", help="Run headless unit tests and exit")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_test:
        return run_self_test()

    status_path = Path(args.status).expanduser()
    if args.once:
        return run_tui(
            status_path,
            interval_ms=args.interval_ms,
            stale_seconds=args.stale_seconds,
            once=True,
            exit_after=None,
            print_metrics=args.print_metrics,
        )

    backend = detect_backend(args.backend)
    if backend == "gtk4":
        return run_gtk4(
            status_path,
            interval_ms=args.interval_ms,
            stale_seconds=args.stale_seconds,
            exit_after=args.exit_after,
            print_metrics=args.print_metrics,
        )
    if backend == "tk":
        return run_tk(
            status_path,
            interval_ms=args.interval_ms,
            stale_seconds=args.stale_seconds,
            exit_after=args.exit_after,
            print_metrics=args.print_metrics,
        )
    return run_tui(
        status_path,
        interval_ms=args.interval_ms,
        stale_seconds=args.stale_seconds,
        once=False,
        exit_after=args.exit_after,
        print_metrics=args.print_metrics,
    )


if __name__ == "__main__":
    raise SystemExit(main())
