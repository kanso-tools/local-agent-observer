# `widget.py` 拡張② `error` / `stale` 遷移時の 1 回通知 検証記録（`[TASK-037]`）

- **実施日時**: 2026-12-26 19:21 JST（ローカル＆Drive のみ・外部リポジトリ `~/repos/` 変更および `git push` なし）
- **対象ファイル**:
  - `desk/widget_mvp/widget.py`（`296行 → 333行`・単一ファイル維持）
  - `desk/widget_mvp/test_widget.py`（`336行 → 557行`・単体テスト 13 件＋Wayland GTK 4 通知遷移実測ハーネス追加）
  - `desk/widget_mvp/emit_status.py`（保護対象・SHA-256 無改変）
- **検証環境**: Ubuntu 26.04.1 LTS (`Kernel 7.0.0-48-generic`) / Python `3.14.4` / GTK `4.22.4` / GNOME Wayland (`WAYLAND_DISPLAY=wayland-0`, `env -u GSK_RENDERER`) / NVIDIA GeForce GTX 1650 (Driver `620.73.04`)

---

## 1. 設計方針と `compact-code-guard` 準拠（拡張軸と Non-Goals）

`[TASK-036]` の 296 行版に続き、v1.0 拡張ロードマップ第 2 軸「監視中エージェントが `error` / `stale` へ遷移した瞬間の 1 回通知（エッジ検知）」を外部ライブラリゼロ・最小差分で実装した。

- **維持した外部契約**:
  - `emit_status.py`・`status.json` スキーマ・`StatusSnapshot`・ステートレスな `read_status()`・`resolve_status_paths()` の契約を無改変維持。
  - 既存の全 CLI オプション（`--status`・`--backend`/`--ui`・`--interval-ms`/`--interval`・`--stale-seconds`/`--stale-sec`・`--once`）と、単一／複数モードの UI および `create_observer_app(Path)` 後方互換（新引数 `notify: bool = True` は既定値付きキーワード専用）を維持。
- **最小差分で追加した機能**:
  1. **純粋関数 `detect_alert_transitions(prev_states, current_items)`**:
     - `prev_states: Optional[dict[Path, str]]` と現在の `[(Path | None, StatusSnapshot), ...]` を受け取り、初回観測パス（`prev is None`）は基準状態記録のみで非発火とする（起動時に既に `error`/`stale` でも誤通知しない）。
     - 2 ティック目以降で `prev != curr` かつ `curr in ("error", "stale")` となった遷移のみ通知対象リストへ追加し、同時に消失パスを自動除去した最新状態マップ `next_states` を返す。
     - `error -> error` / `stale -> stale` 継続中は再通知せず、正常状態（`running` / `waiting` / `idle`）復帰後の再異常遷移で再び 1 回通知する。
  2. **GTK 4 標準通知送出（外部ライブラリゼロ）**:
     - `ObserverApp._dispatch_alerts()` 内で GTK 4 標準の `Gio.Notification` と `app.send_notification(notif_id, notif)` を使用。DBus 通知デーモン不在や送出例外時も `try/except` で吸収し、ウィジェット本体の監視・描画を継続する。
  3. **CLI `--no-notify` ＆ TUI 非汚染**:
     - `--no-notify` 指定時は通知送出を抑止（既定は通知有効）。TUI（`run_tui()`）は `detect_alert_transitions()` ロジックのみ共通利用し、通知送出を行わず標準出力を汚さない。
- **Non-Goals（今回入れなかったもの）**:
  - 音声再生、Slack / Discord / メール等の外部通知、通知履歴 UI、プロセス再起動を跨ぐ永続状態ファイル、`inotify`/`watchdog`、クロスプラットフォーム互換層、内蔵ベンチマーク足場、外部 `git push`。

---

## 2. 行数・構造ビフォーアフター

| ファイル | 変更前（`[TASK-036]`） | 変更後（`[TASK-037]`） | 増減 | 備考 |
| :--- | ---: | ---: | ---: | :--- |
| `widget.py` | 296 行 / 15,530 B | **333 行 / 17,756 B** | +37 行 (+12.5%) / +2,226 B | `+15%`（340 行）以内厳守・ピーク 897 行比 `-62.9%` |
| `test_widget.py` | 336 行 / 15,872 B | **557 行 / 28,708 B** | +221 行 (+65.8%) / +12,836 B | 単体テスト 9→13 件＋GTK 4 実遷移通知ハーネス追加 |

- **`widget.py` AST 構成**: クラス 2 個（`StatusSnapshot`, `ObserverApp` — 増減 0）、トップレベル関数 12 個（`detect_alert_transitions` 1 個のみ追加）。Why コメントを 2 箇所（初回観測基準記録の誤通知防止・DBus 通知送出失敗時の継続フォールバック）追記し、計測足場・`/proc/self/status` は引き続きテスト側へ完全隔離。

---

## 3. 単体テスト＆ファイル読込ベンチマーク（2026-12-26 19:21 JST 実測）

- コマンド: `python3 desk/widget_mvp/test_widget.py`
- 結果: **終了コード `0`** / **`13/13` ケース PASS**（実行時間 `0.072s`） / `stderr` **`0 bytes`**
  - 既存 9 ケース（全維持）: 欠損ファイル `stale`、アトミック書込＆進捗クランプ、`stale` 遷移と `idle`/`error` 除外、`read_log_tail` 末尾 5 行＆16 KiB シーク、破損 JSON フォールバック、CLI オプション後方互換＆撤去済み足場非存在、複数/ディレクトリ展開重複排除＆空ディレクトリ、TUI `--once` 独立 3 状態出力、ディレクトリ動的追加・削除・全削除追従。
  - 新規 4 ケース:
    1. `test_alert_transitions_initial_baseline_and_first_edge`: 初回ティック（`None` / `{}`）で既存 `error`/`stale` があっても非発火で基準記録のみ行い、2 ティック目の `running -> error` / `waiting -> stale` で 1 回発火することを確認。
    2. `test_alert_transitions_duplicate_suppression_and_recovery_refire`: `error -> error` / `stale -> stale` 継続時の重複抑制、`running`/`idle` 復帰後の再発火、および `stale -> error` 異種異常遷移での発火と直後抑制を確認。
    3. `test_alert_transitions_multi_agent_independence_and_vanished_cleanup`: 3 エージェント並列監視時の独立エッジ検知、監視ファイル消失時の状態マップ自動除去（再出現時の誤通知なし）、空ディレクトリ待機時の全クリア `{}` を確認。
    4. `test_no_notify_cli_and_gio_notification_mock`: `--no-notify` CLI 引数と TUI 非汚染、`ObserverApp` の `notify=True` における `Gio.Notification.new`＋`app.send_notification` 呼出モック検証（`running -> error`・継続抑制・`waiting -> stale`）、`notify=False` での 0 回送出、および `send_notification` 例外送出時の非クラッシュ＆状態更新継続を確認。
- **読込性能（キャッシュなし・1,000 回連続計測）**:
  - **1 ファイル 1,000 回 (`read_status`)**: **`33.73 ms`**（**`0.0337 ms/回`** — 変更前 `33.92 ms` と同等）
  - **3 ファイル 1,000 回 (`resolve_status_paths` + 3 × `read_status`)**: **`177.34 ms`**（**`0.1773 ms/ティック`**）
  - テストプロセス `VmRSS`: **`57.16 MiB`**（`Gio` / `Gtk` モックロード含む） / 全体所要 `284.68 ms`。

---

## 4. Wayland GTK 4 回帰実測＆遷移通知送出経路検証

- 実行条件: `env -u GSK_RENDERER XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0`（環境変数未指定でコード内自動 `cairo` 適用）。

### 4-1. 1 エージェント基準（単一 `--status status.example.json`・`--exit-after 1.2`・3 回連続）

| 試行 | `agents` | `VmRSS (MiB)` | `startup_ms (ms)` | `elapsed_ms (ms)` | GTK / PyGI 警告 (`stderr`) | 終了コード |
| :---: | :---: | ---: | ---: | ---: | ---: | :---: |
| 1 回目 | `1` | `72.94` | `114.6` | `1315.4` | `0` 件 (`0 bytes`) | `0` |
| 2 回目 | `1` | `72.50` | `112.4` | `1313.1` | `0` 件 (`0 bytes`) | `0` |
| 3 回目 | `1` | `72.69` | `111.1` | `1311.8` | `0` 件 (`0 bytes`) | `0` |
| **3 回平均** | **`1`** | **`72.71`** | **`112.7`** | **`1313.4`** | **`0` 件 (`0 bytes`)** | **`0`** |

### 4-2. 3 エージェント同時監視（`--status a1.json --status a2.json --status a3.json`・`--exit-after 1.2`・3 回連続）

| 試行 | `agents` | `VmRSS (MiB)` | `startup_ms (ms)` | `elapsed_ms (ms)` | GTK / PyGI 警告 (`stderr`) | 終了コード |
| :---: | :---: | ---: | ---: | ---: | ---: | :---: |
| 1 回目 | `3` | `73.38` | `110.4` | `1311.1` | `0` 件 (`0 bytes`) | `0` |
| 2 回目 | `3` | `72.91` | `110.8` | `1311.5` | `0` 件 (`0 bytes`) | `0` |
| 3 回目 | `3` | `72.84` | `112.0` | `1312.6` | `0` 件 (`0 bytes`) | `0` |
| **3 回平均** | **`3`** | **`73.04`** | **`111.1`** | **`1311.7`** | **`0` 件 (`0 bytes`)** | **`0`** |

### 4-3. 1 並列 vs 3 並列比較＆実遷移通知送出経路（`--measure-notify-gtk4`）

| 比較項目 | 1 エージェント平均 | 3 エージェント平均 | 差分 (3 − 1) | 判定 |
| :--- | ---: | ---: | ---: | :--- |
| `VmRSS (MiB)` | `72.71` | **`73.04`** | **`+0.33 MiB` (`+0.45%`)** | 軽量 `cairo` 維持（GPU 版 ~205 MiB 比 1/3 未満） |
| `startup_ms (ms)` | `112.7` | **`111.1`** | **`-1.6 ms`** | 起動遅延劣化なし |
| GTK / PyGI 警告 (`stderr`) | `0` 件 (`0 B`) | **`0` 件 (`0 B`)** | `0` | クリーン |

- **実遷移 `Gio.Notification` 送出経路実測（3 エージェント・`interval_ms=150`・シナリオ：`[running, waiting, idle]` 基準 → `a1: running->error`［発火 1］→ `a1: error->error` 抑制＋`a2: waiting->stale`［発火 2］→ `a1: error->running` 復帰 → `a1: running->error`［再発火 3］、終了時 `withdraw_notification` で清掃）**:

| モード | `notify` | 実 `send_notification` 呼出回数 | `VmRSS (MiB)` | `startup_ms (ms)` | `elapsed_ms (ms)` | エラー / 警告 (`stderr`) | 終了コード |
| :--- | :---: | :---: | ---: | ---: | ---: | ---: | :---: |
| 既定（通知有効） | `True` | **`3` 回（期待通り）** | `72.76` | `111.1` | `1561.7` | `0` 件 (`0 bytes`) | `0` |
| `--no-notify`（通知無効） | `False` | **`0` 回（期待通り）** | `72.84` | `112.9` | `1563.5` | `0` 件 (`0 bytes`) | `0` |

---

## 5. 適用範囲と残存未検証事項

- **確認済み範囲**: Ubuntu 26.04.1 LTS / GNOME Wayland / Python 3.14.4 / GTK 4.22.4 環境における単体テスト 13 件（`stderr 0 bytes`）、1 ファイル・3 ファイル 1,000 回読込性能、`env -u GSK_RENDERER` 下での 1 エージェント vs 3 エージェント GTK 4 3 回連続計測、および実セッション D-Bus 上での `Gio.Notification` / `app.send_notification` 遷移送出経路（既定 3 回発火・`--no-notify` 0 回・警告 0 件）。
- **未検証事項**:
  - 物理モニタ上での GNOME デスクトップ通知トースト実表示（文言折返し・通知センター履歴表示・クリック時のウィンドウフォーカス挙動）の目視確認（ヘッドレス CLI 実行のため未検証）。
  - 333 行版（複数エージェント監視＋1 回通知有効）での 30 分連続常駐ソークテスト、および複数行 `Log` 切替・`Gtk.WindowHandle` 実マウス左ドラッグ操作の目視確認。
  - 公開リポジトリ `~/repos/local-agent-observer` への反映・`git push`（外部公開操作禁止制約に従い未実施・オーナー承認待ち）。
