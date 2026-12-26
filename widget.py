#!/usr/bin/env python3
"""Minimalist local-agent observation widget for Ubuntu/Linux (GTK 4 / TUI).

Core contract: stateless `read_status()` + `StatusSnapshot` matching `emit_status.py` JSON schema.
Extensions: (1) multi-agent `--status` watching (files & directories), (2) 1-shot `error`/`stale` edge notification (`Gio.Notification`, `--no-notify`).
Non-Goals: `inotify`/`watchdog`, scrollable dashboard UI, external config files, audio/webhook/history alerts, cross-restart alert state, cross-platform GUI (`tk`/`pystray`), premature stat cache, embedded benchmark harness.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

WINDOW_WIDTH, WINDOW_HEIGHT, WINDOW_MARGIN_V, WINDOW_MARGIN_H = 270, 44, 6, 8
DEFAULT_STATUS_PATH = "./status.example.json"
DEFAULT_INTERVAL_MS, DEFAULT_STALE_SECONDS = 1000, 60.0
DEFAULT_LOG_TAIL_LINES, DEFAULT_LOG_MAX_BYTES = 5, 16384
STATE_COLORS = {"idle": "#8B949E", "running": "#3FB950", "waiting": "#D29922", "error": "#F85149", "stale": "#A371F7"}
STATE_SYMBOLS = {"idle": "o", "running": "*", "waiting": "~", "error": "!", "stale": "?"}
ALERT_STATES = ("error", "stale")
GTK_CSS = (
    "window.agent-mini-bar { background-color: #161B22; color: #E6EDF3; border: 1px solid #30363D; }\n"
    "label.msg-label { font-size: 12px; font-weight: 600; color: #E6EDF3; }\n"
    "label.meta-label { font-size: 10px; color: #8B949E; }\n"
    "label.log-tail { font-family: monospace; font-size: 10px; color: #C9D1D9; background-color: #0D1117; padding: 6px; border-radius: 4px; }\n"
)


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


WAITING_SNAPSHOT = StatusSnapshot("agent", "waiting", "waiting", "waiting for *.json", None, None, False, None, None)


def parse_iso_timestamp(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(f"{text[:-1]}+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def format_age(age_seconds: Optional[float]) -> str:
    if age_seconds is None:
        return "--"
    sec = max(0, int(age_seconds))
    if sec < 60:
        return f"{sec}s"
    return f"{sec // 60}m{sec % 60:02d}s" if sec < 3600 else f"{sec // 3600}h{(sec % 3600) // 60:02d}m"


def read_status(status_path: str | Path, *, stale_seconds: float = DEFAULT_STALE_SECONDS, now: Optional[datetime] = None) -> StatusSnapshot:
    """Safely read status.json without raising on missing or corrupt files."""
    path = Path(status_path).expanduser()
    now_dt = now or datetime.now(timezone.utc)
    if not path.exists():
        return StatusSnapshot("agent", "waiting", "stale", f"waiting for {path.name}", None, None, True, None, None, "file_not_found")
    # 監視対象の異常終了や編集中JSON崩れで常駐ウィジェットが落ちないよう例外を送出せず error へフォールバックする。
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("JSON root must be an object")
    except Exception as exc:
        return StatusSnapshot("agent", "error", "error", "invalid status.json", None, None, False, None, None, f"{type(exc).__name__}: {exc}")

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
            age_seconds = max(0.0, (now_dt - datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)).total_seconds())
        except OSError:
            age_seconds = None
    # idle/error は長時間無更新でも自然なため除外し、進行中の running/waiting 無更新放置のみ STALE 扱いとする。
    is_stale = state in ("running", "waiting") and age_seconds is not None and age_seconds > stale_seconds
    progress_val = data.get("progress")
    progress = max(0, min(100, int(progress_val))) if isinstance(progress_val, (int, float)) and not isinstance(progress_val, bool) else None
    raw_log = data.get("log_path")
    return StatusSnapshot(agent_name, state, "stale" if is_stale else state, message, updated_at, age_seconds, is_stale, progress, str(raw_log) if raw_log is not None else None, None)


def read_log_tail(log_path: Optional[str], *, base_dir: Optional[Path] = None, lines: int = DEFAULT_LOG_TAIL_LINES, max_bytes: int = DEFAULT_LOG_MAX_BYTES) -> list[str]:
    """Read up to the last `lines` lines from `log_path` safely."""
    if not log_path:
        return ["(log_path not configured)"]
    path = Path(log_path).expanduser()
    if not path.is_absolute() and base_dir is not None:
        path = (base_dir / path).resolve()
    if not path.exists():
        return [f"(log not found: {path.name})"]
    # ログ肥大化時でも1秒周期更新でI/O・メモリを圧迫しないよう全行走査せず末尾最大 16 KiB のみシーク読込する。
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - max_bytes), os.SEEK_SET)
            chunk = fh.read().decode("utf-8", errors="replace")
        dq: collections.deque[str] = collections.deque(chunk.splitlines(), maxlen=lines)
        return list(dq) if dq else ["(log is empty)"]
    except OSError as exc:
        return [f"(log read error: {exc})"]


def format_one_line(snap: StatusSnapshot) -> str:
    sym = STATE_SYMBOLS.get(snap.effective_state, "?")
    pct = f" {snap.progress}%" if snap.progress is not None else ""
    stale_tag = " [STALE]" if snap.is_stale else ""
    return f"[{sym}] {snap.agent_name} ({snap.effective_state}{pct}) {snap.message}{stale_tag} | {format_age(snap.age_seconds)}"


def detect_backend(requested: str) -> str:
    if requested != "auto":
        return requested
    if sys.platform.startswith("linux") and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        try:
            os.environ.setdefault("GSK_RENDERER", "cairo")
            import gi  # type: ignore

            gi.require_version("Gtk", "4.0")
            from gi.repository import Gtk  # type: ignore  # noqa: F401
            return "gtk4"
        except Exception:
            pass
    return "tui"


def resolve_status_paths(raw_specs: Optional[str | Path | Sequence[str | Path]] = None) -> list[Path]:
    specs = [DEFAULT_STATUS_PATH] if raw_specs is None else ([raw_specs] if isinstance(raw_specs, (str, Path)) else raw_specs)
    resolved: list[Path] = []
    seen: set[Path] = set()
    for raw in specs:
        p = Path(raw).expanduser()
        for c in (sorted(f for f in p.glob("*.json") if f.is_file() and not f.name.startswith(".")) if p.is_dir() else (p,)):
            if (key := c.resolve()) not in seen:
                seen.add(key)
                resolved.append(c)
    return resolved


def detect_alert_transitions(
    prev_states: Optional[dict[Path, str]],
    current_items: Sequence[tuple[Optional[Path], StatusSnapshot]],
) -> tuple[list[tuple[Path, StatusSnapshot]], dict[Path, str]]:
    """Return newly transitioned error/stale items (after baseline tick) and pruned state map."""
    alerts: list[tuple[Path, StatusSnapshot]] = []
    next_states: dict[Path, str] = {}
    for path, snap in current_items:
        if path is None:
            continue
        curr = snap.effective_state
        # 初回観測パスは基準状態の記録のみとし、起動直後の既存 error/stale に対する誤通知を防ぐ。
        if (prev := (prev_states or {}).get(path)) is not None and prev != curr and curr in ALERT_STATES:
            alerts.append((path, snap))
        next_states[path] = curr
    return alerts, next_states


def run_tui(status_specs: str | Path | Sequence[str | Path], *, interval_ms: int, stale_seconds: float, once: bool) -> int:
    prev_states: Optional[dict[Path, str]] = None
    while True:
        items: list[tuple[Optional[Path], StatusSnapshot]] = [(p, read_status(p, stale_seconds=stale_seconds)) for p in resolve_status_paths(status_specs)] or [(None, WAITING_SNAPSHOT)]
        _, prev_states = detect_alert_transitions(prev_states, items)
        for _, snap in items:
            print(format_one_line(snap), flush=True)
        if once:
            return 0
        time.sleep(interval_ms / 1000.0)


def create_observer_app(status_specs: str | Path | Sequence[str | Path], *, interval_ms: int = DEFAULT_INTERVAL_MS, stale_seconds: float = DEFAULT_STALE_SECONDS, notify: bool = True):
    # GPU レンダラは極小バーでも GL/Vulkan 確保で約 205 MiB 消費するため、未指定時は cairo（約 70 MiB）を既定化する。
    os.environ.setdefault("GSK_RENDERER", "cairo")
    import gi  # type: ignore

    # Gtk / Gdk / Pango とも import 前にバージョンを明示しないと PyGIWarning が出力されるため宣言する。
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Pango", "1.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # type: ignore

    spec_paths = [Path(s).expanduser() for s in ([status_specs] if isinstance(status_specs, (str, Path)) else (status_specs or [DEFAULT_STATUS_PATH]))]
    is_multi_mode = any(p.is_dir() for p in spec_paths) or len(resolve_status_paths(spec_paths)) > 1

    class ObserverApp(Gtk.Application):
        def __init__(self) -> None:
            super().__init__(application_id="dev.local.agent.minibar")
            self._active_paths: Optional[list[Path]] = None
            self._log_target: Optional[Path] = None
            self._rows: list[tuple[Gtk.Label, Gtk.Label, Gtk.Label]] = []
            self._prev_states: Optional[dict[Path, str]] = None

        def _quit_btn(self) -> Gtk.Button:
            btn = Gtk.Button(label="x")
            btn.connect("clicked", lambda *_: self.quit())
            return btn

        def do_activate(self) -> None:
            provider = Gtk.CssProvider()
            provider.load_from_data(GTK_CSS.encode("utf-8"))
            if (display := Gdk.Display.get_default()) is not None:
                Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            win = Gtk.ApplicationWindow(application=self, title="Agent Observer", resizable=False, decorated=False, default_width=WINDOW_WIDTH, default_height=WINDOW_HEIGHT, css_classes=["agent-mini-bar"])
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=WINDOW_MARGIN_V, margin_bottom=WINDOW_MARGIN_V, margin_start=WINDOW_MARGIN_H, margin_end=WINDOW_MARGIN_H)
            if is_multi_mode:
                header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                self.header_label = Gtk.Label(xalign=0.0, hexpand=True, css_classes=["meta-label"])
                header.append(self.header_label)
                header.append(self._quit_btn())
                outer.append(header)
            self.rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            self.log_label = Gtk.Label(xalign=0.0, visible=False, css_classes=["log-tail"])
            outer.append(self.rows_box)
            outer.append(self.log_label)
            # 枠なしでも Wayland ネイティブで左ドラッグ移動できるよう Gtk.WindowHandle でラップする（子ボタン操作は維持）。
            win.set_child(Gtk.WindowHandle(child=outer))
            self._refresh()
            win.present()
            GLib.timeout_add(interval_ms, self._refresh)

        def _rebuild_rows(self, current_paths: list[Path]) -> None:
            while (child := self.rows_box.get_first_child()) is not None:
                self.rows_box.remove(child)
            self._rows = []
            if is_multi_mode:
                self.header_label.set_text(f"Agents ({len(current_paths)})")
            for p in current_paths or [None]:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                dot = Gtk.Label()
                text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, hexpand=True)
                msg = Gtk.Label(xalign=0.0, ellipsize=Pango.EllipsizeMode.END, css_classes=["msg-label"])
                meta = Gtk.Label(xalign=0.0, css_classes=["meta-label"])
                for box, widgets in ((text_col, (msg, meta)), (row, (dot, text_col))):
                    for w in widgets:
                        box.append(w)
                if p is not None:
                    log_btn = Gtk.Button(label="Log")
                    log_btn.connect("clicked", lambda _b, target=p: self._toggle_log(target))
                    row.append(log_btn)
                    if not is_multi_mode:
                        row.append(self._quit_btn())
                self.rows_box.append(row)
                self._rows.append((dot, msg, meta))
            self._active_paths = list(current_paths)

        def _toggle_log(self, target: Path) -> None:
            self._log_target = None if self._log_target == target else target
            self.log_label.set_visible(self._log_target is not None)
            if self._log_target is not None:
                self._refresh()

        def _dispatch_alerts(self, items: Sequence[tuple[Optional[Path], StatusSnapshot]]) -> None:
            alerts, self._prev_states = detect_alert_transitions(self._prev_states, items)
            if not notify:
                return
            for path, snap in alerts:
                # DBus 通知送出失敗時でも常駐バー本体の監視・描画を落とさず継続する。
                try:
                    notif = Gio.Notification.new(f"{snap.agent_name} ({snap.effective_state})")
                    notif.set_body(snap.message)
                    self.send_notification(f"alert-{path.resolve().as_posix().strip('/').replace('/', '-')}", notif)
                except Exception:
                    pass

        def _refresh(self) -> bool:
            current_paths = resolve_status_paths(spec_paths)
            # ディレクトリ監視時も定常時は行ウィジェットを再構築せず、構成変化時のみ差し替える。
            if self._active_paths != current_paths:
                self._rebuild_rows(current_paths)
            if self._log_target not in current_paths:
                self._log_target = None
                self.log_label.set_visible(False)
            items: list[tuple[Optional[Path], StatusSnapshot]] = [(p, read_status(p, stale_seconds=stale_seconds)) for p in current_paths] or [(None, WAITING_SNAPSHOT)]
            self._dispatch_alerts(items)
            for (p, snap), (dot, msg, meta) in zip(items, self._rows):
                dot.set_markup(f'<span foreground="{STATE_COLORS.get(snap.effective_state, "#8B949E")}" size="large">&#9679;</span>')
                msg.set_text(f"{snap.message}{f' ({snap.progress}%)' if snap.progress is not None else ''}")
                meta.set_text(f"{snap.agent_name} | {snap.effective_state}{' STALE' if snap.is_stale else ''} | {format_age(snap.age_seconds)}")
                if p is not None and self._log_target == p:
                    self.log_label.set_text("\n".join(read_log_tail(snap.log_path, base_dir=p.parent)))
            return True

    return ObserverApp()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Minimalist Ubuntu/Linux local-agent status observation widget.")
    p.add_argument("--status", action="append", default=None, help=f"Path to status.json or directory (repeatable; default: {DEFAULT_STATUS_PATH})")
    p.add_argument("--backend", "--ui", dest="backend", choices=("auto", "gtk4", "tui"), default="auto", help="UI backend (default: auto)")
    p.add_argument("--interval-ms", "--interval", dest="interval_ms", type=int, default=DEFAULT_INTERVAL_MS, help=f"Polling interval in ms (default: {DEFAULT_INTERVAL_MS})")
    p.add_argument("--stale-seconds", "--stale-sec", dest="stale_seconds", type=float, default=DEFAULT_STALE_SECONDS, help="Mark running/waiting stale after N seconds")
    p.add_argument("--once", action="store_true", help="Print a single formatted snapshot and exit")
    p.add_argument("--no-notify", action="store_true", help="Disable desktop notifications on error/stale transitions")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    status_specs = args.status or [DEFAULT_STATUS_PATH]
    if args.once or detect_backend(args.backend) != "gtk4":
        return run_tui(status_specs, interval_ms=args.interval_ms, stale_seconds=args.stale_seconds, once=args.once)
    return int(create_observer_app(status_specs, interval_ms=args.interval_ms, stale_seconds=args.stale_seconds, notify=not args.no_notify).run([]))


if __name__ == "__main__":
    raise SystemExit(main())
