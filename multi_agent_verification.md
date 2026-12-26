# `widget.py` 拡張① 複数エージェント `--status` 監視 検証記録（`[TASK-036]`）

- **実施日時**: 2026-12-26 15:23 JST（ローカル＆Drive のみ・外部リポジトリ `~/repos/` 変更および `git push` なし）
- **対象ファイル**:
  - `desk/widget_mvp/widget.py`（`247行 → 296行`・単一ファイル維持）
  - `desk/widget_mvp/test_widget.py`（`215行 → 336行`・単体テスト 9 件＋複数 `--status` 対応 GTK 4 計測ハーネス）
  - `desk/widget_mvp/emit_status.py`（保護対象・SHA-256 無改変）
- **検証環境**: Ubuntu 26.04.1 LTS (`Kernel 7.0.0-48-generic`) / Python `3.14.4` / GTK `4.22.4` / GNOME Wayland (`WAYLAND_DISPLAY=wayland-0`, `env -u GSK_RENDERER`) / NVIDIA GeForce GTX 1650 (Driver `620.73.04`)

---

## 1. 設計方針と `compact-code-guard` 準拠（拡張軸と Non-Goals）

`[TASK-029]` で確定した 247 行版の拡張計画第 1 軸「複数エージェント `--status` 監視」を最小差分で実装した。

- **維持した外部契約**:
  - `emit_status.py` および `status.json` スキーマ・`StatusSnapshot`・ステートレスな `read_status()` の契約は無改変のまま流用。
  - CLI 引数（`--backend`/`--ui`・`--interval-ms`/`--interval`・`--stale-seconds`/`--stale-sec`・`--once`）と、単一パス指定時の 1 行ミニバー UI・`create_observer_app(Path)` 後方互換を維持。
- **最小差分で追加した機能**:
  1. **純粋関数 `resolve_status_paths(raw_specs)`**: `--status` の `action="append"` 複数ファイル指定（未指定時デフォルト `["./status.example.json"]`）とディレクトリ指定（`sorted(*.json)`・隠しファイル除外）を解決し、初回出現順を維持して重複排除。
  2. **TUI (`run_tui`)**: 1 ティックごとに解決された全パスを 1 行ずつ出力（`--once` は N 行出力して終了）。空ディレクトリ時はクラッシュせず待機 1 行（`waiting for *.json`）を出力。
  3. **GTK 4 UI (`create_observer_app`)**: 単一 `Path`・`Sequence[Path]` の双方を受理。単一ファイル指定時は従来同一の 1 行ミニバー（`dot | msg+meta | Log | x`）を維持し、複数指定・ディレクトリ指定時は `Gtk.WindowHandle(child=outer)` 内にヘッダ（`Agents (N)`＋共通 `x` 終了ボタン）、エージェント行（`dot | msg+meta | Log`）の縦積み、末尾の共通 `self.log_label`（クリックしたエージェントの末尾ログを切替表示）を構成。ディレクトリ監視時は `self._active_paths != current_paths` のときのみ行ウィジェットを再構築し、定常ポーリング時の再生成コストを回避。
- **Non-Goals（今回入れなかったもの）**:
  - `error` / `stale` 1 回通知（次回 `#5` へ分離）
  - `inotify` / `watchdog` 導入（既存の 1 秒ポーリングを維持）
  - スクロール付きダッシュボード UI、外部設定ファイル、クロスプラットフォーム分岐（`tk`/`pystray`）、内蔵ベンチマーク足場

---

## 2. 行数・構造ビフォーアフター

| ファイル | 変更前（`[TASK-029]`） | 変更後（`[TASK-036]`） | 増減 | 備考 |
| :--- | ---: | ---: | ---: | :--- |
| `widget.py` | 247 行 / 12,277 B | **296 行 / 15,530 B** | +49 行 (+19.8%) / +3,253 B | ピーク 897 行比 `-67.0%`、300 行未満を維持 |
| `test_widget.py` | 215 行 / 9,547 B | **336 行 / 15,872 B** | +121 行 (+56.3%) / +6,325 B | 単体テスト 6→9 件＋3 ファイル読込ベンチ＋複数 `--status` 計測対応 |

- **`widget.py` AST 構成**: クラス 2 個（`StatusSnapshot`, `ObserverApp` — 増減 0）、トップレベル関数 11 個（`resolve_status_paths` 1 個のみ追加）。既存の設計意図（Why）日本語コメント 6 箇所に加え、行ウィジェット再構築ガードの意図コメント 1 箇所を追記。

---

## 3. 単体テスト＆ファイル読込ベンチマーク（2026-12-26 15:22 JST 実測）

- コマンド: `python3 desk/widget_mvp/test_widget.py`
- 結果: **終了コード `0`** / **`9/9` ケース PASS**（実行時間 `0.009s`） / `stderr` **`0 bytes`**
  - 既存 6 ケース（全維持）: 欠損ファイル `stale`、アトミック書込＆進捗クランプ、`running`/`waiting` の `stale` 遷移と `idle`/`error` 除外、`read_log_tail` 末尾 5 行＆16 KiB シーク、破損 JSON フォールバック、CLI オプション後方互換＆撤去済み足場の非存在確認。
  - 新規 3 ケース:
    1. `test_resolve_status_paths_multi_dir_dedup_empty`: 複数 `--status`、ディレクトリ `sorted(*.json)` 展開（非 JSON・隠しファイル除外）、順序維持重複排除、空ディレクトリ時の `[]` 返却および TUI 待機 1 行出力（クラッシュなし）。
    2. `test_tui_once_multi_agent_independent_states`: 3 エージェント（`running 65%` / `waiting` 期限超過 `stale` / `error`）を `--status` 3 回指定＋`--once` で独立 3 行出力。
    3. `test_directory_dynamic_add_and_remove`: 監視ディレクトリへの `.json` 動的追加（2→3 件）・削除（3→2 件）・全削除（待機 1 行）追従を確認。
- **読込性能（キャッシュなし・1,000 回連続計測）**:
  - **1 ファイル 1,000 回 (`read_status`)**: **`33.92 ms`**（**`0.0339 ms/回`** — 変更前 `33.64 ms` と同等）
  - **3 ファイル 1,000 回 (`resolve_status_paths` + 3 × `read_status`)**: **`174.31 ms`**（**`0.1743 ms/ティック`** — 1 秒周期ポーリングに対する CPU 時間比率 約 `0.017%`）
  - テストプロセス `VmRSS`: **`19.09 MiB`** / 全体所要 `217.81 ms`。

---

## 4. Wayland GTK 4 回帰実測（1 エージェント基準 vs 3 エージェント同時監視）

- 実行条件: `env -u GSK_RENDERER XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0`（環境変数未指定でコード内自動 `cairo` 適用）、`--exit-after 1.2`。

### 4-1. 1 エージェント基準（単一 `--status status.example.json`・3 回連続）

| 試行 | `agents` | `VmRSS (MiB)` | `startup_ms (ms)` | `elapsed_ms (ms)` | GTK / PyGI 警告 (`stderr`) | 終了コード |
| :---: | :---: | ---: | ---: | ---: | ---: | :---: |
| 1 回目 | `1` | `71.04` | `137.8` | `1338.5` | `0` 件 (`0 bytes`) | `0` |
| 2 回目 | `1` | `70.55` | `134.8` | `1335.5` | `0` 件 (`0 bytes`) | `0` |
| 3 回目 | `1` | `70.88` | `133.7` | `1334.5` | `0` 件 (`0 bytes`) | `0` |
| **3 回平均** | **`1`** | **`70.82`** | **`135.4`** | **`1336.2`** | **`0` 件 (`0 bytes`)** | **`0`** |

### 4-2. 3 エージェント同時監視（`--status a1.json --status a2.json --status a3.json`・3 回連続）

| 試行 | `agents` | `VmRSS (MiB)` | `startup_ms (ms)` | `elapsed_ms (ms)` | GTK / PyGI 警告 (`stderr`) | 終了コード |
| :---: | :---: | ---: | ---: | ---: | ---: | :---: |
| 1 回目 | `3` | `70.95` | `133.3` | `1334.0` | `0` 件 (`0 bytes`) | `0` |
| 2 回目 | `3` | `70.94` | `133.9` | `1334.6` | `0` 件 (`0 bytes`) | `0` |
| 3 回目 | `3` | `71.23` | `131.7` | `1332.5` | `0` 件 (`0 bytes`) | `0` |
| **3 回平均** | **`3`** | **`71.04`** | **`133.0`** | **`1333.7`** | **`0` 件 (`0 bytes`)** | **`0`** |

### 4-3. 比較サマリ＆ディレクトリ監視スモーク

| 比較項目 | 1 エージェント平均 | 3 エージェント平均 | 差分 (3 − 1) | 判定 |
| :--- | ---: | ---: | ---: | :--- |
| `VmRSS (MiB)` | `70.82` | **`71.04`** | **`+0.22 MiB` (`+0.31%`)** | メモリ増加は誤差範囲・`cairo` 軽量性維持 |
| `startup_ms (ms)` | `135.4` | **`133.0`** | **`-2.4 ms`** | 起動遅延劣化なし |
| GTK / PyGI 警告 (`stderr`) | `0` 件 (`0 B`) | **`0` 件 (`0 B`)** | `0` | クリーン |

- **ディレクトリ監視モードスモーク（各 1 回・`env -u GSK_RENDERER`）**:
  - 3 ファイル格納ディレクトリ（`--status <dir>`）: `agents=3` / `VmRSS = 71.16 MiB` / `startup_ms = 133.1 ms` / `elapsed_ms = 1333.9 ms` / `stderr = 0 bytes` / `rc = 0`。
  - 空ディレクトリ（`--status <empty_dir>`）: `agents=0` / `VmRSS = 70.86 MiB` / `startup_ms = 132.8 ms` / `elapsed_ms = 1333.5 ms` / `stderr = 0 bytes` / `rc = 0`（クラッシュなしで待機表示）。

---

## 5. 適用範囲と残存未検証事項

- **確認済み範囲**: Ubuntu 26.04.1 LTS / GNOME Wayland / Python 3.14.4 / GTK 4.22.4 環境における単体テスト 9 件（`stderr 0 bytes`）、1 ファイル・3 ファイル 1,000 回読込性能、`env -u GSK_RENDERER` 下での 1 エージェント vs 3 エージェント GTK 4 3 回連続計測、およびディレクトリ監視（3 件・0 件）スモーク起動。
- **未検証事項**:
  - 物理モニタ上での複数行 `Log` ボタン切替表示・共通 `x` 終了・`Gtk.WindowHandle` 実マウス左ドラッグ操作の目視確認（ヘッドレス CLI 実行のため未検証）。
  - 296 行版（複数エージェント同時監視／ディレクトリ動的増減あり）での 30 分連続常駐ソークテスト。
  - 公開リポジトリ `~/repos/local-agent-observer` への反映・`git push`（外部公開操作禁止制約に従い未実施・オーナー承認待ち）。
