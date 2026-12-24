# `widget.py` ステップ② 拡張計画準拠・再スリム化 検証記録（`[TASK-029]`）

- **実施日時**: 2026-12-24 23:18 JST（ローカル＆Drive のみ・外部リポジトリ `~/repos/` 変更および `git push` なし）
- **対象ファイル**:
  - `desk/widget_mvp/widget.py`（`467行 → 247行`・単一ファイル維持）
  - `desk/widget_mvp/test_widget.py`（`253行 → 215行`・単体テスト＋GTK 4 計測ハーネス分離）
  - `desk/widget_mvp/README.md`（構成・特徴記述の整合更新）
- **検証環境**: Ubuntu 26.04.1 LTS (`Kernel 7.0.0-48-generic`) / Python `3.14.4` / GTK `4.22.4` / GNOME Wayland (`WAYLAND_DISPLAY=wayland-0`, `env -u GSK_RENDERER`) / NVIDIA GeForce GTX 1650 (Driver `620.73.04`)

---

## 1. ステップ② 設計前提（拡張計画と Non-Goals）

明確な拡張計画を先に定め、意図なき AI 肥大化を配布コードから排除する方針に基づき、`widget.py` の将来拡張と非対象（Non-Goals）をモジュール先頭に明文化した。

- **許可する将来拡張（2点に限定）**:
  1. **複数エージェント `--status` 監視**: `read_status(status_path, *, stale_seconds=..., now=...)` を純粋・ステートレスな関数として維持し、複数ファイル巡回へそのまま拡張可能とした。
  2. **`error` / `stale` 遷移時の 1 回通知**: `StatusSnapshot.effective_state` の算出責務を純粋関数側に閉じ込め、UI 側で前回状態との差分 1 行を足すだけで遷移通知を実装できる構造を維持した。
- **Non-Goals（明示的に入れないもの）**:
  - クロスプラットフォーム GUI ラッパー（`tkinter` / `pystray`）
  - 早すぎる `stat` 差分キャッシュ層（`StatusPoller`）
  - 配布本体へのベンチマーク計測足場（`get_process_rss_mib`, `--exit-after`, `--print-metrics`, `_auto_quit`）

---

## 2. 行数推移と構造ビフォーアフター

### 開発フェーズ別の `widget.py` 行数推移

| フェーズ | タスク | `widget.py` 行数 | ピーク比（対 897 行） | 初回比（対 688 行） | 直前比（対 467 行） | 主な内容 |
| :--- | :--- | ---: | ---: | ---: | ---: | :--- |
| 初回 MVP | `[TASK-008]` / `[TASK-012]` | 688 行 | -23.3% | 0.0% | — | GTK 4 + Tk/pystray + TUI + 内蔵 self-test |
| 4点改修ピーク | `[TASK-018]` | 897 行 | 0.0% | +30.4% | — | `WindowHandle` + `cairo` 既定化 + `StatusPoller` 追加 |
| ステップ① 専用化 | `[TASK-020]` | 467 行 | -47.9% | -32.1% | 0.0% | Ubuntu/Linux 専用化（`tk`/`pystray` 削除・`test_widget.py` 分離） |
| **ステップ② 再スリム化** | **`[TASK-029]`** | **247 行** | **-72.5%** | **-64.1%** | **-47.1%** | **`StatusPoller`・計測足場・冗長ガード撤去（12,277 B）** |

- `test_widget.py`: **`253 行 (10,365 B) → 215 行 (9,547 B)`**（`-38 行` / `-15.0%`、`StatusPoller` 用テスト・ベンチを削除し、代わりに `--measure-gtk4` 隔離計測ハーネスを収容）。

### 削減した 3 カテゴリと内訳（`467 行 → 247 行`、計 `-220 行`）

| 削減カテゴリ | 主な撤去対象 | 削減目安 | 根拠・置換先 |
| :--- | :--- | ---: | :--- |
| **① `StatusPoller` クラス撤去** | `class StatusPoller`（86行＋空行2行、`status_parse_count` 等 4 種カウンタ、`dataclasses.replace`） | **約 88 行** | `read_status()` は実測 **0.0336 ms/回**（1 秒周期の CPU 占有約 0.003%）。ログも展開時のみ `read_log_tail()` を直接呼ぶ構成へ簡素化 |
| **② ベンチマーク計測足場の分離** | `get_process_rss_mib()` (9行)、`--exit-after`・`--print-metrics`・`startup_ms`・`_auto_quit()`・`time.monotonic()` 計測分岐 | **約 38 行** | `test_widget.py --measure-gtk4` 側で `create_observer_app()` が返す `ObserverApp` へ `connect_after("activate")`＋`GLib.timeout_add` を差し込んで `/proc/self/status` `VmRSS` を計測 |
| **③ 冗長な `Optional` ガード・フラグ＆UI初期化整理** | `Optional[Gtk.Label] = None` 4 種＋`is not None` 分岐、`status_rendered_once` / `log_rendered_once`、冗長なメソッド連打（`css_classes` / `default_width` 等のコンストラクタ引数化）、2行ラッパー `run_gtk4`・複数行折り返し整理 | **約 94 行** | `do_activate()` で必ず生成されるラベルへの不要ガードを撤去し、GTK 4 コンストラクタプロパティと 1 行 Why コメントで可読性を保ちつつ圧縮 |

### クラス／関数構成のビフォーアフター

- **変更前 `widget.py`（467 行・20,690 B）**:
  - クラス 3 個: `StatusSnapshot` (11L), `StatusPoller` (86L: `__init__`, `poll_status`, `poll_log_tail`), `MiniBarApp` (110L: `__init__`, `do_activate`, `_toggle_log`, `_refresh`, `_auto_quit`)
  - 関数 11 個: `parse_iso_timestamp`, `format_age`, `read_status`, `read_log_tail`, `format_one_line`, `get_process_rss_mib`, `detect_backend`, `run_tui`, `run_gtk4`, `build_parser`, `main`
- **変更後 `widget.py`（247 行・12,277 B）**:
  - クラス 2 個: `StatusSnapshot` (11L), `ObserverApp` (57L: `__init__`, `do_activate`, `_toggle_log`, `_refresh`)
  - 関数 10 個: `parse_iso_timestamp` (9L), `format_age` (7L), `read_status` (34L), `read_log_tail` (19L), `format_one_line` (5L), `detect_backend` (14L), `run_tui` (6L), `create_observer_app` (70L), `build_parser` (8L), `main` (6L)
- **既存実用機能・契約の維持確認**:
  - `GSK_RENDERER=cairo` 既定化、`Gtk.WindowHandle` 枠なしドラッグ移動、`Pango.EllipsizeMode.END`、TUI フォールバック、クリックログ展開（16 KiB 末尾シーク）、CLI 引数（`--status`・`--backend`/`--ui`・`--interval-ms`/`--interval`・`--stale-seconds`/`--stale-sec`・`--once`）、および `emit_status.py` との `status.json` 契約と 5 箇所の設計意図（Why）日本語コメントをすべて保持。

---

## 3. 回帰テスト・実測結果（2026-12-24 23:18 JST 実機計測）

### 3-1. 単体テスト＆`read_status()` 1,000 回実測
- コマンド: `python3 desk/widget_mvp/test_widget.py`
- 結果: **終了コード `0`** / **`6/6` ケース PASS** / `stderr` **`0 bytes`**
  - 検証内容: 欠損ファイル `stale`、アトミック書込＆`running`・進捗 `[0, 100]` クランプ、`running`/`waiting` の `stale` 遷移と `idle`/`error` 除外、`read_log_tail` 末尾 5 行＆16 KiB シーク、破損 JSON / 非オブジェクト JSON の安全フォールバック、新旧 CLI オプション（`--backend`/`--ui`, `--interval-ms`/`--interval`, `--stale-seconds`/`--stale-sec`, `--once`）および撤去済み要素（`StatusPoller`, `get_process_rss_mib`, `--exit-after`, `--print-metrics`, `--backend tk`, `--self-test`）の非存在確認。
- **`read_status()` 1,000 回実行時間**: **`33.64 ms`**（**`0.0336 ms/回`** / テストプロセス `VmRSS = 18.59 MiB` / 総所要 `38.49 ms`）。

### 3-2. Wayland GTK 4 起動 3 回連続実測（`env -u GSK_RENDERER`）
- コマンド: `env -u GSK_RENDERER XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 python3 desk/widget_mvp/test_widget.py --measure-gtk4 --status desk/widget_mvp/status.example.json --exit-after 1.2`

| 試行 | `VmRSS (MiB)` | `startup_ms (ms)` | `elapsed_ms (ms)` | GTK / PyGI 警告 (`stderr`) | 終了コード |
| :---: | ---: | ---: | ---: | ---: | :---: |
| 1 回目 | `70.29` | `134.5` | `1335.2` | `0` 件 (`0 bytes`) | `0` |
| 2 回目 | `70.18` | `133.7` | `1334.4` | `0` 件 (`0 bytes`) | `0` |
| 3 回目 | `70.12` | `132.4` | `1333.1` | `0` 件 (`0 bytes`) | `0` |
| **3 回平均** | **`70.20`** | **`133.5`** | **`1334.2`** | **`0` 件 (`0 bytes`)** | **`0`** |

- 直前 `[TASK-020]`（467 行版）の 3 回平均（`70.47 MiB` / `135.1 ms` / 警告 0 件）と比べ、`VmRSS`・起動時間とも同等以上（`-0.27 MiB` / `-1.6 ms`）を維持し、環境変数未指定でも自動的に `cairo` が適用されることを確認した。

### 3-3. バックエンド自動判定・TUI 起動確認
- **`detect_backend("auto")`（`env -u GSK_RENDERER`・Wayland）**: `gtk4` / `GSK_RENDERER=cairo` 自動設定 / `rc=0` / `stderr=0 bytes`。
- **TUI 単発表示（`--once`）**: `[?] local-batch-worker (stale 50%) Step 2/4: indexing markdown notes [STALE] | 54h38m` / `rc=0` / `stderr=0 bytes`。
- **TUI 継続ポーリング（`timeout 1.3s ... --ui tui --interval 500`）**: 1.3 秒間に 3 行出力 / `stderr=0 bytes`。

---

## 4. 適用範囲と残存未検証事項

- **確認済み範囲**: Ubuntu 26.04.1 LTS / GNOME Wayland / Python 3.14.4 / GTK 4.22.4 環境における単体テスト 6 件、`read_status()` 1,000 回性能、`env -u GSK_RENDERER` 下の GTK 4 起動 3 回計測、および TUI 出力。
- **未検証事項**:
  - 物理モニタ上での `Gtk.WindowHandle` 実マウス左ドラッグ移動および `Log` / `x` ボタンの実クリック操作感（ヘッドレス CLI 実行のため未検証）。
  - 247 行版 `widget.py` 単体での 30 分連続常駐ソークテスト（旧 688 行版での 30 分常駐 `71.27→71.40 MiB` は別途 `soak_test_30m.csv` で実測済みだが、247 行版での再ソークは未実施）。
  - 公開リポジトリ `~/repos/local-agent-observer` への反映・`git push`（制約に従い未実施・オーナー承認待ち）。
