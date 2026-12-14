# B54 統合実測 (2026-12-12, サイクル9)

隔離 bridge (:8766) に対して、実行中のキュー投入 → 順次実行 → 通知差分APIでの取得、および
exec_policy 3種で実CLIに渡る argv を実測した。すべて偽バイナリ（argv とメッセージを記録し
2.0 秒 sleep して exit 0）で行い、実エージェントは起動していない。

## 環境

- bridge: `agent_inbox_bridge.main:app` を uvicorn で 127.0.0.1:8766 に起動（プロセスは実測後に停止）
- DB: `bridge/bridge_state.db` を sqlite backup API でコピー（`thread_states` 317行）
  - 実DB: sha256 `eeff52a87f5ae83f3d1d559eaf6b0c64a2b32188888d27273b1d7fd09a3abdc9`
- agents: `AGENT_INBOX_AGENTS=hermes,agy,opencode`、`HERMES_BIN` / `AGY_BIN` / `OPENCODE_BIN` = 記録用偽CLI
- run 長: 2.0 秒固定（キュー投入が実行中に間に合う長さ）

## 実測1: exec_policy → 実 argv

`PATCH /api/v1/threads/{id}/state` でポリシーを変え、`POST .../reply` で dispatch したときの
実際の argv（偽CLIが記録）。1回ずつ終了を待って直列に実施。

| agent | request | effective | 実 argv（メッセージ部は省略） | policy_note |
|---|---|---|---|---|
| hermes | yolo | yolo | `chat --resume <sid> --query-file <tmp> --oneshot --yolo` | null |
| hermes | standard | standard | `chat --resume <sid> --query-file <tmp> --oneshot` | null |
| hermes | readonly | readonly | `chat --resume <sid> --query-file <tmp> --oneshot -t web,search,vision,session_search,todo` | null |
| agy | yolo | yolo | `--conversation <id> --dangerously-skip-permissions --print=<msg>` | null |
| agy | standard | readonly | `--conversation <id> --mode plan --print=<msg>` | agy has no destructive-command deny flag; standard downgraded to readonly (--mode plan) |
| agy | readonly | readonly | `--conversation <id> --mode plan --print=<msg>` | null |
| opencode | yolo | yolo | `run --session <id> --auto`（本文は stdin） | null |
| opencode | standard | readonly | `run --session <id> --agent plan`（本文は stdin） | opencode has no destructive-command deny flag; standard downgraded to readonly (--agent plan) |
| opencode | readonly | readonly | `run --session <id> --agent plan`（本文は stdin） | null |

HTTP は PATCH 9/9 が 200、reply 9/9 が 202。202 の `exec_policy` / `policy_note` は上表の effective / note と一致。
B47 のユニットテスト（`resolve_exec_flags` 表）と同じ結果が実 dispatch 経路でも再現した。

> 注（B122・2026-12-14）: 上の hermes readonly の argv は当時の値。`vision` はモデル非対応の時点で
> hermes が run ごと起動失敗させるため削除済み。現在は `-t web,search,session_search,todo`
> （`docs/ARCHITECTURE.md` の解決表を参照）。

## 実測2: 実行中に2件積む → 順に走る

対象: `hermes:local-d676…0a9`（コピーDB上のスレッド、policy=yolo）

| 時刻 (UTC, t0=11:44:37.2256) | 操作 / 観測 | 実測値 |
|---|---|---|
| +0.047s | POST /reply `e2e-m1` | 202 accepted, pid 3768430 |
| +0.489s | POST /queue `e2e-m2` | 202 queued, position 1, total 1, pid null |
| +0.531s | POST /queue `e2e-m3` | 202 queued, position 2, total 2 |
| +0.575s | GET /queue | total 2, running true, items の順序 m2 → m3 |
| 11:44:37.2747 → 39.2770 | m1 実行 | exit 0 |
| 11:44:39.2794 → 41.2819 | m2 実行 | 自動 dispatch、m1 終了から 2.4ms 後 |
| 11:44:41.2845 → 43.2866 | m3 実行 | m2 終了から 2.6ms 後 |
| +6.19s | GET /queue | total 0, running false |

- argv ログ上の実行区間は m1 / m2 / m3 で**重なりゼロ・投入順**。
- m1 実行中に積んだ m2・m3 は、m1 の reaper から `RunQueue.pump` で順に起動された（B52 の設計どおり）。
- 3本とも exit 0、`GET /threads/{id}/run` の最終値は `running=false, exit_code=0, elapsed=2.0`。

## 実測3: 通知対象（差分API）

Android の通知ワーカーが使う形 `GET /api/v1/runs?finished_only=true&since=<epoch>&tail=1` を
t0 から 0.3 秒間隔でポーリングした実測:

| t0+ | 返った run（distinct finished_at） | exit |
|---|---|---|
| 2.38s | m1 `2026-12-12T11:44:39.277330+00:00` | 0 |
| 4.12s | m2 `2026-12-12T11:44:41.282238+00:00` | 0 |
| 6.19s | m3 `2026-12-12T11:44:43.286860+00:00` | 0 |

全終了後の最終呼び出しは `total=1` で最後の run（m3）を返し、`thread_id` は対象スレッドと一致。
未認証での同エンドポイントは従来どおり 401（B51 のゲートは維持）。

## 分かった制約（申し送り）

1. `_last_runs` はスレッドごとに直近1件しか保持しない（B51 の仕様）。上の表は 0.3 秒間隔で
   各 run の終了直後にポーリングしたから3件とも観測できたが、通知ワーカーの間隔（最短15分）で
   ポーリングすると、キューで連続実行された中間の m1・m2 は取得できず、最後の m3 だけが通知対象になる。
   キュー各件を個別通知したい場合は、「スレッドのキューが空になった時点で1回通知」等の集約が要る。
2. Android の `RunWatchWorker` はまだ `GET /api/v1/runs`（実行中のみ）＋「消えたら `/run` で確定」方式で、
   B51 の `finished_only` を使っていない。ポーリング間隔より短い run は今も通知されない。
   差分APIへの切り替えは通知精度の項目（B57）で扱う。

## 隔離性の確認

- 実DB `bridge/bridge_state.db`: `thread_states` 317行 / `exec_policy` 非NULL 0行（実測前後で不変、sha256 上記）
- コピーDB: 321行 / 非NULL 4行（実測で追加した4スレッド分のみ）
- :8766 は実測後に停止（health 000）、本番 :8765 は active のまま health 200
