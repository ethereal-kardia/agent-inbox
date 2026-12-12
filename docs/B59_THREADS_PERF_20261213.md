# B59 GET /threads 性能実測と改善 (2026-12-13)

対象: `GET /api/v1/threads`（Agent Inbox bridge）
計測環境: 本ホスト（LAN内, Linux 6.8.12）, bridge は隔離インスタンス `127.0.0.1:8766`。

## 計測条件

- 実DBのコピーを使う（実DBは読み取りもしない）:
  - `bridge/bridge_state.db` → `~/.hermes/cache/scratch/b59/state_copy.db`（thread_states **317行**）
  - `~/.hermes/state.db` → `~/.hermes/cache/scratch/b59/hermes_state_copy.db`
- 一覧の総数: **2659 スレッド**（hermes 1261 / agy 1198 / opencode 200。
  プラン記載の 2384 は当時の値で、今回のコピー時点は 2659。フィルタ既定 `include_archived=false, include_snoozed=true` で 2364）。
- 隔離起動: `AGENT_INBOX_STATE_DB=<copy> HERMES_STATE_DB=<copy> HERMES_BIN=/bin/false agent-inbox-bridge start --port 8766`
- 計測スクリプト: `~/.hermes/cache/scratch/b59/bench_threads.py`（5回ウォームアップ後、`limit=50` と `limit=200` を交互に n=30 ずつ）
- 比較は同一手順で「旧コード → 新コード → 旧コード」ではなく **新→旧→新** の A/B/A で実施し、
  マシン負荷ドリフトを相殺した（旧コードは `git stash` で入れ替えて同じDB・同じスクリプトで計測）。

## 実測値（HTTP レイテンシ, ローカルループバック）

| 版 | limit | n | p50 | p95 | mean |
|----|-------|---|-----|-----|------|
| 旧 (HEAD 9a4b062) | 50  | 30 | **0.241s** | **0.291s** | 0.245s |
| 旧 (HEAD 9a4b062) | 200 | 30 | **0.233s** | **0.307s** | 0.246s |
| 新 (このサイクル) | 50  | 30 | **0.151s** | **0.178s** | 0.155s |
| 新 (このサイクル) | 200 | 30 | **0.151s** | **0.176s** | 0.157s |

- p50: 0.233–0.241s → 0.151s（**−35〜37%**）
- p95: 0.291–0.307s → 0.176–0.178s（**−39〜42%**）
- 参考: 同じ新コードの別ラン (n=20) は p50 0.123–0.132s / p95 0.209s。負荷により ±10% 程度ぶれる。

## ボトルネックの特定

`_load_raw_threads` 内の3アダプタを個別に計測（ウォーム後 p50）。

| アダプタ | 旧 | 新 | スレッド数 |
|----------|-----|-----|-----------|
| HermesAdapter.get_threads | 44–47ms | 39–47ms | 1261 |
| AgyAdapter.get_threads | 11–13ms | 11–13ms | 1198 |
| **OpenCodeAdapter.get_threads** | **127ms** | **51ms** | 200 |
| 合計（直列） | 184ms | ~105ms | |

エンドポイント内の内訳（旧）:
- `_load_raw_threads` が総時間の約 70%、うち **OpenCode アダプタが単独で 127ms（全体の ~50%）**。
- その他: `get_all_thread_states` 1.3ms / `apply_state_override` 全2659件 2.7ms /
  フィルタ+ソート+シリアライズ 2.4ms。→ 状態オーバーレイや JSON 化はボトルネックではない。

### 原因（OpenCodeAdapter）

`part` テーブルの全行を Python で `json.loads` してから `type == "text"` を判定し、
さらに `message` 全行の `data` も `json.loads` して role を引いていた。
実データは message 3,729行 / part 13,121行 → **1リクエストあたり約17,000回の JSON パース**が発生。
DBは小さくインデックスも効いているので、コストは SQL ではなく Python 側のパースだった。

## 変更内容

`bridge/agent_inbox_bridge/adapters.py` の `OpenCodeAdapter.get_threads` のみ:

1. `msg_counts` は `SELECT session_id, COUNT(*) ... GROUP BY session_id` に置換（行データを取らない）。
2. スニペット/タイトル用のテキストは SQLite JSON1 で絞り込む:
   - `json_extract(p.data,'$.type')='text'`、`typeof(json_extract(p.data,'$.text'))='text'`、
     `TRIM(...) <> ''`、`json_valid(...)`（不正JSONでクエリ全体を落とさない）、
     role は `message` と JOIN して `json_extract(m.data,'$.role') IN ('user','assistant')`。
   - `ROW_NUMBER() OVER (PARTITION BY session_id, role ORDER BY ...)` で
     **assistant は最新 / user は最古**の1行ずつだけ取得（従来の「DESC走査で上書き＝最古のuser」「最初に見つかったassistantテキスト」と同じ意味）。
3. Python 側のパースはスレッドあたり最大2行（計 ~400行）だけになる。

## 意味論の等価性チェック

同一DBコピー・同一リクエスト列（`limit=200` で全2659件をページング、`include_archived=true`）で
旧コードと新コードのレスポンス JSON を丸ごと比較 → **diff 0 行（完全一致）**。
対象フィールド: id / title / snippet / message_count / updated_at / workspace / 並び順すべて。

## 試して捨てた案

- **3アダプタの並列化**（`ThreadPoolExecutor`）: 実測で 直列 117.7ms → 並列 135.6ms と **悪化**。
  Python 側の行処理とモデル構築が GIL を握るため。採用せず revert 済み。

## 残っているボトルネック（次にやるなら）

- OpenCode 51ms: クエリ自体（13k part の JSON1 評価）が支配的。`part.time_created` と
  `message.role` を列に持つ外部DBは変更できないため、これ以上の短縮はキャッシュ（短TTL）頼みになる。
- Hermes 39–47ms: 1261件の `ThreadSummary` 構築と 2.5MB の content 転送（先頭60/120字しか使わない）。
  SQL 側 `substr()` で転送量を削れるが、空白圧縮後の文字数が変わる可能性があり今回は触っていない。

## 再現手順

```
# 1. DBコピー
.venv/bin/python3 - <<'PY'  # sqlite3 backup API で state_copy.db / hermes_state_copy.db を作る
# 2. 隔離起動
AGENT_INBOX_STATE_DB=~/.hermes/cache/scratch/b59/state_copy.db \
HERMES_STATE_DB=~/.hermes/cache/scratch/b59/hermes_state_copy.db \
HERMES_BIN=/bin/false .venv/bin/agent-inbox-bridge start --host 127.0.0.1 --port 8766 --no-qr
# 3. 計測
AGENT_INBOX_STATE_DB=~/.hermes/cache/scratch/b59/state_copy.db .venv/bin/python3 bench_threads.py 60
```
