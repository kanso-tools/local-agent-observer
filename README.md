# Local Agent Observation Widget (MVP)

裏で動くローカル CLI エージェント、定期バッチ、学習スクリプトなどの稼働状況を、`status.json` 1枚（または複数ファイル・ディレクトリ）を介して画面の片隅に常駐表示する Ubuntu/Linux 向け超軽量ウィジェットの最小実装です。

## 特徴

- **疎結合インターフェース (`status.json`)**: 監視対象のスクリプト側は JSON ファイルをアトミック更新するだけ（付属 CLI `emit_status.py` で 1 行連携可能）。
- **壊れた JSON・停止検知 (`STALE`)・純粋ステートレス読取 (`read_status`)**: 異常 JSON で落ちず、`running` / `waiting` 状態のまま一定時間（既定 60 秒）無更新が続くと `stale` 警告へ自動遷移します。1回約 0.034 ms の軽量 JSON 読取と、ログ展開時のみの 16 KiB 末尾シークにより、余計なキャッシュ層なしで簡潔に保っています。
- **複数エージェント・ディレクトリ監視 (`--status` 複数指定 / ディレクトリ自動展開)**: `inotify` / `watchdog` 不要の 1 秒ポーリング（3件 1,000回 約 174〜177 ms）と構成変化時のみの GTK 4 行ウィジェット再構築により、Wayland GTK 4 で 3 並列監視してもメモリ増分は約 `+0.2〜0.3 MiB`（`VmRSS ~71〜73 MiB`）に収まります。
- **`error` / `stale` 遷移時の 1 回通知（エッジ検知・`--no-notify` で抑止可能）**: GTK 4 標準の `Gio.Notification` を用い、外部ライブラリゼロで異常遷移時のみ 1 回通知します（起動時の誤通知防止・同一異常の重複抑制・正常復帰後の再発火に対応）。
- **Ubuntu/Linux 最小2バックエンド (`--backend auto|gtk4|tui`)**:
  - `gtk4`: Ubuntu Desktop 標準同梱の `PyGObject (GTK 4.0)` により追加パッケージ導入ゼロで動作。コード内で `GSK_RENDERER=cairo` を既定化し（`VmRSS ~71〜73 MiB`）、`Gtk.WindowHandle` で枠なし小窓の左ドラッグ移動に対応。
  - `tui`: GUI ディスプレイのない SSH / ヘッドレス環境向けフォールバック。

## ファイル構成

```text
local-agent-observer/
├── widget.py                    # 監視・描画本体（Ubuntu/Linux GTK4 + TUI 最小構成・333行）
├── test_widget.py               # 標準ライブラリ unittest 単体テスト＆GTK4計測ハーネス（557行）
├── emit_status.py               # アトミック status.json 更新CLI / Pythonモジュール
├── status.example.json          # status.json 契約サンプル
├── examples/
│   └── demo_workload.py         # 連携デモ（状態遷移＋ログ追記）
├── bench_soak_30m.py            # GTK4 cairo 30分連続常駐ソークテスト自動計測スクリプト
├── soak_test_30m.csv            # 30分連続常駐の実測CSV（0〜30分・計31サンプル）
├── README.md
├── verification_log.md          # Ubuntu 26.04.1 LTS 実機検証ログ（30分常駐実測含む）
├── reslim_verification.md       # ステップ② 拡張計画準拠・再スリム化検証ログ（467行→247行）
├── multi_agent_verification.md  # 拡張① 複数エージェント --status 監視検証ログ（247行→296行）
└── notify_verification.md       # 拡張② error/stale 遷移時 1 回通知検証ログ（296行→333行）
```

## `status.json` 契約（最小スキーマ）

```json
{
  "agent_name": "local-batch-worker",
  "state": "running",
  "message": "Step 2/4: indexing markdown notes",
  "updated_at": "2026-12-22T07:45:00+00:00",
  "progress": 50,
  "log_path": "./examples/demo_agent.log"
}
```

- `state`: `idle` / `running` / `waiting` / `error`
- `progress`: 任意（`0..100`）
- `log_path`: 任意（ウィジェットの `Log` ボタンで末尾 5 行を表示）

## クイックスタート

```bash
# 1. ヘッドレス単体テスト＆1ファイル／3ファイル 1,000回計測（GUI不要）
python3 test_widget.py

# 2. 1行CLIで status.json を更新
python3 emit_status.py --file ./status.json --name "nightly-job" --state running --message "Step 1/3: sync" --progress 33

# 3. 1回スナップショット表示（TUI確認）
python3 widget.py --status ./status.json --once

# 4. デスクトップウィジェット起動（GTK 4 / cairo 自動既定化）
python3 widget.py --status ./status.json --backend auto

# 5. 複数ファイル同時監視（--status を複数回指定）
python3 widget.py --status ./statuses/agent_a.json --status ./statuses/agent_b.json --status ./statuses/batch_c.json

# 6. ディレクトリ内の *.json を自動検出して監視（動的追加・削除に追従）
python3 widget.py --status ./statuses/

# 7. error / stale 遷移時のデスクトップ通知を抑止して起動
python3 widget.py --status ./statuses/ --no-notify
```

## 検証済み環境と未検証事項

- **検証済み**: Ubuntu 26.04.1 LTS / Python 3.14.4 上での `emit_status.py`、`test_widget.py`（13/13 PASS、1ファイル 1,000回 `33.73 ms`・3ファイル 1,000回 `177.34 ms`）、環境変数未指定時の Wayland GTK 4.0（`cairo` 自動適用・1並列平均 `VmRSS 72.71 MiB` / 起動 `112.7 ms`、3並列平均 `VmRSS 73.04 MiB`［`+0.33 MiB`］ / 起動 `111.1 ms` / 警告 0 件、`Gio.Notification` 実遷移送出 `sent=3`・`--no-notify` `sent=0`）、および旧版での 30 分連続常駐テスト（`VmRSS 71.27 → 71.40 MiB`・平均 CPU `0.06%`。詳細は `verification_log.md` / `reslim_verification.md` / `multi_agent_verification.md` / `notify_verification.md` を参照）。
- **未検証**: 物理画面上での GNOME デスクトップ通知トースト実表示・複数行 `Log` 切替・`Gtk.WindowHandle` 実マウス左ドラッグ操作感、および 333 行版での 30 分／24 時間超長期常駐・ログ展開パネル常時開放時の推移は**未検証**です。
