# Google Play Console 提出用原稿・チェックリスト

本ドキュメントは、Google Play Console（内部テスト / クローズドテスト / 本番）へ申請する際の入力内容・審査員向け手順をまとめたコピペ用ガイドです。

---

## 1. 基本情報・URL

- **アプリ名**: `Agent Inbox`
- **パッケージ名 (`applicationId`)**: `io.github.kirintrop.agentinbox`（初回アップロード時に採番・変更不可。ソース/ポリシーの名義は `ethereal-kardia`。ブランド表記はそちらに揃える）
- **プライバシーポリシー URL**: `https://ethereal-kardia.github.io/agent-inbox/privacy-policy.html`
- **サポート / ソースコード URL**: `https://github.com/ethereal-kardia/agent-inbox`
- **カテゴリ**: 仕事効率化（Productivity）または ツール（Tools）
- **広告**: いいえ（広告を含まない）

---

## 2. ストア掲載情報（日本語）

### 簡単な説明（80文字以内）
`ローカルPCのAIエージェントとスマホからやり取りできる受信トレイ型クライアント`

### 詳しい説明
```text
Agent Inbox は、あなたの PC 上で動作する AI コーディングエージェント（agy / hermes など）のセッションを、スマートフォンからメールの受信トレイのように確認・返信できるオープンソースのクライアントアプリです。

【主な機能】
- スレッド一覧・未読/スター/アーカイブ管理・キーワード検索
- リアルタイムの会話閲覧とマークダウン/コードブロック表示
- 外出先からの返信・新規セッション開始・モデル選択
- Tailscale 連携または QR コードによるかんたん安全な接続
- オフライン「デモモード」搭載（Bridge サーバーなしで操作感を体験可能）

【ご利用にあたって】
実環境でのご利用には、PC 側にオープンソースの Agent Inbox Bridge サーバーを起動する必要があります。
導入手順: https://github.com/ethereal-kardia/agent-inbox
```

---

## 3. ストア掲載情報（英語 / Default English）

### Short description (max 80 chars)
`Mobile inbox client for your self-hosted AI coding agents.`

### Full description
```text
Agent Inbox is an open-source mobile client that lets you monitor and reply to AI coding agent sessions running on your own computer—just like an email inbox.

Key Features:
- Inbox-style thread list with unread, starred, archive filters, and instant search
- Clean conversation viewer with Markdown and code block support
- Reply to ongoing sessions or start new sessions with model selection
- Simple and secure pairing via QR code or your private Tailscale network
- Built-in Offline Demo Mode so you can explore the UI without setting up a server first

Self-Hosted Bridge:
To connect to your own agents, run the open-source Agent Inbox Bridge on your PC.
Setup guide & source code: https://github.com/ethereal-kardia/agent-inbox
```

---

## 4. データセーフティ（Data safety）申告内容

| 質問項目 | 回答 |
| :--- | :--- |
| ユーザーデータを収集または共有しますか？ | **いいえ（No）** |
| 根拠メモ | 開発者サーバーや第三者へのデータ送信・アナリティクス・広告 SDK は一切なし。ユーザーが自身でホストする Bridge サーバーとの直接通信のみ。 |

---

## 5. アプリアクセス権（App access）— Google Play 審査員向け手順

Play Console の「アプリアクセス権」で **「一部の機能またはすべての機能が制限されている（All or some functionality is restricted）」** を選び、以下をコピペして登録する。

- **手順名**: `Offline Demo Mode (No Server Required)`
- **手順（英語・そのままコピペ用）**:
```text
Agent Inbox normally connects to a self-hosted Bridge server running on the user's own PC.
For review purposes, an offline Demo Mode is built directly into the app:

1. Launch the app. On the "Pair with Bridge" screen, scroll down and tap "Try Demo Mode".
2. The app immediately opens the inbox with offline sample agent threads (no login or server required).
3. You can browse threads, filter by All / Unread / Starred / Archived, search, open a conversation, send a simulated reply, toggle star/archive, create a new demo session, and open Settings.
4. Tap "Exit Demo" in the top banner (or Disconnect in Settings) to return to the pairing screen.
```

---

## 6. ストアアセット準備チェックリスト

- [x] アプリアイコン: 512 x 512 px（32-bit PNG）→ `docs/store-assets/icon_512.png`
- [x] フィーチャーグラフィック: 1024 x 500 px（PNG）→ `docs/store-assets/feature_graphic_1024x500.png`
- [ ] スマホスクリーンショット: 最低2枚（デモモード画面で撮影可能: ペアリング画面、受信トレイ一覧、会話詳細、設定）
- [ ] リリースビルド `.aab`: `bash android/build_aab.sh` で生成した `android/app/build/outputs/bundle/playRelease/app-play-release.aab`