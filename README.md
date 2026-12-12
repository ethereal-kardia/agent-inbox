# Agent Inbox（仮称）

## 世界にエージェントを。

「空のPC（Windows / Mac / Linux）」と「Androidスマートフォン」だけで、誰でも自分だけのエージェント母艦を構築し、Gmail風の受信トレイ＆Androidホーム画面スクロールウィジェットから `agy` / `Hermes` / `Codex` / `Claude` を横断管理できるオールインワン基盤。

### 構成ディレクトリ

- `bridge/`: ローカル Bridge API と QR 認証機能
- `android/`: Android アプリ開発用のプロジェクトフォルダ
- `installer/`: エージェントインストーラー関連のファイル
- `docs/`: ドキュメント類

### 主な機能（v0.1.9x）

- **実行権限ポリシー（exec_policy）**: スレッド単位で `yolo` / `standard` / `readonly` を選べる。
  未指定は `yolo`（従来どおり全権限）。`standard` は hermes では `--yolo` を外して承認ゲート（既定 deny）に任せ、
  `agy` / `opencode` は危険コマンドだけを止めるフラグを持たないため `readonly`（plan モード）へ降格する。
  詳細は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) の「実行権限ポリシー」。
- **完了通知**: アプリを閉じていても返信完了/失敗を端末通知で知らせる。待機中は15分間隔、
  実行中は2分後に追いかける。画面オン中とアプリ前面では通知しない。設定でON/OFF。
- **実行中キュー**: 実行中に次の指示を積むと、終了後に自動で順次 dispatch する。
  キューは sqlite に永続化され、bridge 再起動を跨いで残る（実行中 run が消えていれば先頭を再 dispatch）。

### 運用（停止・再開・トラブル時）

```bash
# 状態確認・再起動（systemd user unit）
systemctl --user status  agent-inbox-bridge
systemctl --user restart agent-inbox-bridge
systemctl --user stop    agent-inbox-bridge

# ヘルスチェック（200 なら正常）
curl -s -o /dev/null -w "%{http_code}\n" 127.0.0.1:8765/api/v1/health

# ログ
tail -f /tmp/agent-inbox-bridge.log

# ペアリングQR（起動中の bridge に対して発行）
bridge/.venv/bin/agent-inbox-bridge pair --api-url http://127.0.0.1:8765

# 回帰テスト（bridge/ で）
cd bridge && .venv/bin/python3 -m pytest -q
```

- 状態DBは `bridge/bridge_state.db`（`AGENT_INBOX_STATE_DB` で上書き可）。
  バックアップはサービス稼働中でも sqlite の backup API を使う（`cp` は書き込み途中のファイルを掴む可能性があるため非推奨）:

```bash
python3 -c 'import sqlite3; s=sqlite3.connect("bridge/bridge_state.db"); d=sqlite3.connect("/path/to/backup.db"); s.backup(d); d.close(); s.close()'
```
- 既知のトラブルと対処は [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) の「運用とトラブルシューティング」に記載。

### ビジネスモデル概要

- BYO母艦（Bring Your Own Host）・無料ダウンロード＋1回500円買い切り（IAP Pro解放: ウィジェット・マルチエージェント統合・検索/ラベル）

### 3フェーズロードマップ

#### Phase 1: ローカルホスト（`agy` + `Hermes`）をリファレンス環境として Bridge API + QR認証 + Android Gmail風アプリ＆スクロールウィジェット構築

#### Phase 2: 空のPC（Windows / Mac / Linux）向け単一バイナリ（Goクロスコンパイル）＋公式エージェント全自動インストーラー（`winget` / `uv` / Node.js 等）＋スリープ抑止・自動起動

#### Phase 3: Google Play ストア公開（内部テスト → 500円買い切り IAP → 本番公開）
