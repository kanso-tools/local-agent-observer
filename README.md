# Local Agent Observation Widget (MVP)

裏で動くローカル CLI エージェント、定期バッチ、学習スクリプトなどの稼働状況を、`status.json` 1枚を介して画面の片隅に常駐表示する超軽量ウィジェットの最小プロトタイプです。

## 特徴

- **疎結合インターフェース (`status.json`)**: 監視対象のスクリプト側は JSON ファイルをアトミック更新するだけ（付属 CLI `emit_status.py` で 1 行連携可能）。
- **壊れた JSON・停止検知 (`STALE`)**: ポーリング読み込み時に異常 JSON で落ちず、`running` / `waiting` 状態のまま一定時間（既定 60 秒）無更新が続くと `stale` 警告へ自動遷移します。
- **マルチバックエンド自動選択 (`--backend auto|gtk4|tk|tui`)**:
  - `gtk4`: Ubuntu Desktop 標準同梱の `PyGObject (GTK 4.0)` により、追加パッケージ導入ゼロでコンパクト常駐バーを表示。
  - `tk`: `tkinter` による枠なし・最前面・画面右下ドッキング小窓（`pystray` + `Pillow` 導入環境ではシステムトレイも併用、未導入時は小窓単体へ自動フォールバック）。
  - `tui`: GUI ディスプレイのない SSH / ヘッドレス環境向けフォールバック。

## ファイル構成

```text
widget_mvp/
├── widget.py                # 監視・描画本体（GTK4 / Tk / TUI + --self-test）
├── emit_status.py           # アトミック status.json 更新CLI / Pythonモジュール
├── status.example.json      # status.json 契約サンプル
├── examples/
│   └── demo_workload.py     # 連携デモ（状態遷移＋ログ追記）
├── bench_soak_30m.py        # GTK4 cairo 30分連続常駐ソークテスト自動計測スクリプト
├── soak_test_30m.csv        # 30分連続常駐の実測CSV（0〜30分・計31サンプル）
├── README.md
└── verification_log.md      # Ubuntu 26.04.1 LTS 実機検証ログ（30分常駐実測含む）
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
- `log_path`: 任意（ウィジェットの `Log` ボタン／クリックで末尾 5 行を表示）

## クイックスタート

```bash
# 1. ヘッドレス単体テスト（GUI不要）
python3 widget.py --self-test

# 2. 1行CLIで status.json を更新
python3 emit_status.py --file ./status.json --name "nightly-job" --state running --message "Step 1/3: sync" --progress 33

# 3. 1回スナップショット表示（TUI確認）
python3 widget.py --status ./status.json --once

# 4. デスクトップウィジェット起動（バックエンド自動選択）
python3 widget.py --status ./status.json --backend auto

# Linux (GTK 4) でメモリ消費を抑えたい場合（GPUコンテキスト確保を回避）
GSK_RENDERER=cairo python3 widget.py --status ./status.json --backend gtk4
```

## 検証済み環境と未検証事項

- **検証済み**: Ubuntu 26.04.1 LTS / Python 3.14.4 上での `emit_status.py`、`widget.py --self-test`、および GTK 4.0（`GSK_RENDERER=cairo`）の30分連続常駐テスト（`VmRSS 71.27 → 71.40 MiB`・15分→30分増減 `0.00 MiB`・平均CPU `0.06%`、詳細は `verification_log.md` を参照）。
- **未検証**: Windows 10/11・macOS 実機における `tkinter` 枠なし右下ドッキング表示、`pystray` システムトレイ常駐動作、および24時間〜数日単位の超長期常駐は**未検証**です。
