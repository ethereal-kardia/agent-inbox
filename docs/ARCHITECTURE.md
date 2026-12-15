# Agent Inbox Architecture

## システム全体フロー図（Mermaid `flowchart TB`）

```mermaid
flowchart TB
    subgraph PC
        direction LR
        A["空のPC（Windows / Mac / Linux）"]
        A --> B["Bridge API"]
        A --> C["公式エージェント群"]
        A --> D["Tailscale/将来トンネル"]
    end
    
    subgraph Android
        direction LR
        E["Androidアプリ"]
        F["QR認証"]
        G["Roomキャッシュ"]
        H["Gmail風受信トレイ"]
        I["スクロールウィジェット"]
        
        E --> F
        F --> G
        G --> H
        H --> I
    end
    
    B --> E
    C --> B
    D --> B
```

## データソース実測仕様（ローカル環境確認済み）

- **Hermes** (`~/.hermes/state.db`):
  - `sessions` テーブル（`id`, `title`, `display_name`, `model`, `cwd`, `started_at`, `ended_at`, `last_activity_at`, `last_activity_description`, `message_count`, `archived`, `pinned`, `hidden`, `last_read_at`, `git_branch`）
  - `messages` テーブル（`session_id`, `role`, `content`, `tool_name`, `timestamp`）

- **agy** (`~/.gemini/antigravity-cli/conversation_summaries.db`):
  - `conversation_summaries` テーブル（`conversation_id`, `title`, `preview`, `step_count`, `last_modified_time`, `workspace_uris`, `status`, `not_fully_idle`, `last_user_input_time`）
  - `~/.gemini/antigravity-cli/brain/<conversation_id>/.system_generated/logs/transcript.jsonl`

- **将来アダプタ**:
  - **Codex CLI** (`~/.codex/sessions/.../*.jsonl`)
  - **Claude Code** (`~/.claude/projects/.../*.jsonl`)

## 統一 Thread スキーマ（JSON 定義例）

```json
{
  "id": "thread_id",
  "agent": "agy"|"hermes"|"codex"|"claude_code",
  "external_id": "external_id",
  "title": "title",
  "snippet": "snippet",
  "status": "running"|"waiting_input"|"idle"|"error",
  "workspace": "workspace_uri",
  "updated_at": "datetime",
  "unread": true,
  "starred": false,
  "archived": false,
  "labels": ["label1", "label2"]
}
```

## Bridge REST / WebSocket API 案（Phase 1）

- `GET /api/v1/health`
- `POST /api/v1/pair/exchange`（QRコードのワンタイムトークンを長期セッションJWTに交換）
- `GET /api/v1/threads`（フィルタ: `agent`, `status`, `q`, `unread_only`, `include_archived`, `limit`, `cursor`）
- `GET /api/v1/threads/{id}`（スレッド詳細＋メッセージ一覧）
- `PATCH /api/v1/threads/{id}/state`（`unread`, `starred`, `archived`, `labels`, `exec_policy` 更新）
- `POST /api/v1/threads/{id}/reply`（Phase 1後半〜2: メッセージ送信・再開。実行中 run があるスレッドへは 409）
- `POST /api/v1/threads/{id}/queue` / `GET .../queue` / `DELETE .../queue/{item_id}`（実行中キュー）
- `POST /api/v1/threads/{id}/cancel`（実行中エージェントの停止）
- `GET /api/v1/threads/{id}/run`（実行中ジョブのライブ状態: `running` / `elapsed_seconds` / `exit_code` / ログ末尾 `tail`。未実行でも 200 + `running=false`）
- `GET /api/v1/runs`（同時に走っている全実行の一覧。`since=<epoch>` / `finished_only=true` で終了 run の差分取得）
- `GET /api/v1/threads/{id}/context`（コンテキスト使用量。上限と使用量は実測/推計の別を `*_source` で返す）
- `GET /api/v1/devices`（ペアリング済み端末。返す前に未使用の古い端末を自動失効）
- `POST /api/v1/devices/prune?max_age_days=7&dry_run=true`（未使用端末の手動失効。既定 dry_run）
- `DELETE /api/v1/devices/{id}`（端末の失効）

## 実行権限ポリシー（exec_policy）

`thread_states.exec_policy` に保存し、dispatch 時に実 argv へ解決する。値は `yolo` / `standard` / `readonly`
（`bridge/agent_inbox_bridge/state_store.py` の `EXEC_POLICIES`）。未指定・空値は `yolo`、解釈できない
未知値は fail-closed で `readonly` に正規化する（B191/B204。`state_store._normalize_exec_policy` と
`adapters.normalize_exec_policy` の2つとも同じ意味）。未指定の既定 `yolo` は既存スレッドの挙動を変えない。
DB に列が無い既存DBは起動時に `ALTER TABLE` で自動マイグレーションする。

指定経路:

- `PATCH /api/v1/threads/{id}/state` の `exec_policy`（不正値は 422）
- `POST /api/v1/threads` の `exec_policy`（新規スレッドはIDが起動直後に未確定なので、
  `pending_exec_policies` に積み、そのエージェントのスレッド一覧を読んだ最初のリクエストで
  agent+workspace で一度だけ紐付ける）。一覧系だけでなく、詳細・返信・state PATCH・queue など
  すべてが通る `_find_thread` でも解決する（一覧を踏まずに詳細→返信すると、要求した
  `readonly` ではなく既定 `yolo` で走る穴があった。実測: 詳細 `exec_policy=yolo` /
  返信 argv に `--yolo`。2026-12-13 修正・B83）
  - **B92**: pending は「作成要求の時点で既に存在した（直近1時間に動きのあった）スレッドID」
    を `known_thread_ids` として一緒に保存し、候補から除外する。除外が無いと、CLIが
    セッション行を書く前（アプリは作成直後に一覧を取り直す）に一覧を引いた場合、
    「状態行が無く直近5分に動いただけ」の無関係なスレッドが `max(updated_at)` で勝ち、
    要求した `readonly` を吸い取ったうえ pending を消費し、新規スレッドは `--yolo` で走っていた
    （実測: 隔離 :8766 で別スレッドが `readonly` / 新規スレッドの返信 argv が `--yolo`。
    修正後は新規スレッドに `readonly` / 返信 argv は `-t …` で `--yolo` 0件）。
    候補の時刻条件も「要求時刻-2秒」に締め、`known_thread_ids` の無い旧レコードだけ
    従来の5分猶予で判定する（後方互換）。
- **B162**: 作成時の `exec_policy` 保存（`add_pending_exec_policy`）や束縛時の
  `thread_states` 書き込みが失敗した時の扱いを fail-closed にした。
  - `POST /api/v1/threads` で pending を保存できないと、CLI は spawn 済みのまま未処理の 500 になり、
    pending が無いのでそのスレッドは既定 `yolo` として全権限で返信できた（実測: sqlite
    `OperationalError` を注入すると例外が `create_thread` からそのまま送出。TestClient で再現）。
    現在は spawn した run を SIGKILL し追跡・仮行を片付けて 503
    （`ReplyDispatcher.abort_created_run`）。既定 `yolo` は pending を書かないので従来どおり 202。
  - 束縛時（`_bind_pending_exec_policies`）の `update_thread_state` 失敗は一覧ごと 500 にせず、
    pending を消費せず残して次の一覧取得で再試行する。
- **B164**: bridge 再起動で作成 run のメモリ追跡（`_created_runs` / `_created_pid_thread`）が
  失われた後も、pending の `run_pid` は残る。従来はこの pid を解決できずヒューリスティックへ
  落ち、作成失敗後に現れた無関係な新規スレッド（既定 `yolo`）が `readonly`/`standard` を
  吸い取っていた（実測: 追跡を消して別スレッドを追加→一覧取得でそのスレッドが `readonly`）。
  現在は pending に作成プロンプトを保存し、追跡が無い場合は初回ユーザーメッセージが
  完全一致するスレッドだけに束縛する。一致が無く作成 run の pid も死んでいれば失敗作成と
  みなして pending を破棄する（pid が生存中はセッション出現を待って保留）。
- **B171**: 同じく追跡が失われた後に、既読マーク等で `thread_states` に既定 `yolo` の行が
  先に作られると、候補条件 `t.id not in known` から外れてプロンプト完全一致でも pending が
  束縛されず破棄されていた（実測: 状態行 `yolo` を先に作る→一覧取得→`readonly` にならず
  `yolo` のまま / pending 0）。現在はプロンプト完全一致の照合に限り、状態行が既にあっても
  `exec_policy` が既定 `yolo` のスレッドを対象に含める（`readonly`/`standard` の明示指定は上書きしない）。
- 未指定は `yolo`。返信・キュー項目は enqueue 時点のスレッド状態をスナップショットするが、
  キュー・再起動復元の dispatch は実行直前に `thread_states` の現在値を読み直す
  （積んだ後に `readonly` へ変更したのに古い `yolo` で走る穴を塞ぐ。`RunQueue._current_thread`、2026-12-13 修正）。
  現在値を読めないときだけスナップショットにフォールバックする。
- `POST /api/v1/threads` の初回プロンプト（`ReplyDispatcher.create_session`）も同じ `resolve_exec_flags` を通す。
  以前は `--yolo` / `--auto` / `--dangerously-skip-permissions` 固定で、readonly/standard で作ったスレッドの
  「最初の1回」だけ全権限で走っていた（2026-12-13 修正）。dispatch ログには `create_session ... policy=<実効値>` を残す。
- `POST /api/v1/threads/bulk-state` も `thread_states` に状態行を作るため、書き込み前に pending を解決する
  （B85）。解決しないと、作成直後にアプリの一括既読/アーカイブが走った場合、要求した `readonly` が
  既定 `yolo` の状態行に潰され、pending の候補条件（状態行がまだ無い）も満たさず永久に適用されない
  （実測: bulk-state 直後の詳細 `exec_policy=yolo` / 返信 argv に `--yolo`）。
  候補は要求に含まれるIDではなく `existing_threads`（そのエージェントの全スレッド・取得済み）を渡し、
  先に `bind_created_runs` を回す（B165）。リクエスト内のIDだけを渡していたため、作成されたスレッド Y
  （要求に含まれない・より新しい）を無視して、要求に含まれる無関係な新規スレッド X が
  `max(updated_at)` で `readonly` を吸い取っていた（一覧取得の正準経路と結果が食い違う。実測: bulk-state 後
  `hermes:x=readonly` / `hermes:y=未設定`）。明示 `exec_policy` を含む patch は従来どおり patch が勝つ。

- `PATCH /api/v1/threads/{id}/state` と bulk-state の状態書き込みは 1文の UPSERT
  （`ON CONFLICT(thread_id) DO UPDATE SET <指定列のみ>`）で行う。以前は SELECT → Python マージ →
  `INSERT OR REPLACE` だったため、同じスレッドへの2つの PATCH（例: 画面を開いた時の `unread=false` と
  ポリシー変更の `exec_policy=readonly`）が並行すると両方が同じ古い行を読み、後勝ちで片方の列が
  消えていた（実測: 別フィールドへの並行 PATCH 30ラウンド中21回で `exec_policy` が `yolo` に戻り、
  返信 argv が `--yolo`＝要求した readonly が効かない。2026-12-14 修正・B95。修正後は 0/30 で
  `readonly` のまま、argv は `-t …`）。

解決表（`adapters.py: resolve_exec_flags` の実装。実バイナリの `--help` で確認したフラグのみ使用）:

| agent | 要求 | 実効 | 追加 argv | 備考 |
|---|---|---|---|---|
| hermes | yolo | yolo | `--yolo` | 従来どおり |
| hermes | standard | standard | （なし） | `--yolo` を外す。承認ゲート（single-query 既定 deny）が危険操作を止める |
| hermes | readonly | readonly | `-t web,search,session_search,todo` | terminal/file 系ツールを与えない |
| agy | yolo | yolo | `--dangerously-skip-permissions` | 従来どおり |
| agy | standard | **readonly** | `--mode plan` | 破壊的コマンドだけを除くフラグが無いため降格。`policy_note` に理由を返す |
| agy | readonly | readonly | `--mode plan` | |
| opencode | yolo | yolo | `--auto` | 従来どおり |
| opencode | standard | **readonly** | `--agent plan` | 同上（降格） |
| opencode | readonly | readonly | `--agent plan` | |

`POST /reply` のレスポンスには要求値 `requested_exec_policy`、実効値 `exec_policy`、降格理由 `policy_note` が入る。
`POST /threads` と `POST /queue`（空いていて `status="dispatched"` の即時 dispatch）も同じ3項目を返す（B160/B175）。
例外は `POST /queue` の `status="queued"` で、まだ dispatch 前なので実効値は `null`、要求値だけを返す。
未知 agent は `yolo`（追加フラグなし）。

B191: 保存済みの `exec_policy` が解釈できない値（タイポ例 `read_only`・破損行・別バージョンが
書いた未知のポリシー名）は fail-closed で **`readonly`** として扱う（`state_store._normalize_exec_policy`）。
以前は未知値を既定の `yolo` に丸めていたため、API は `exec_policy=yolo` を返し dispatch の argv も
`--yolo` / `--dangerously-skip-permissions` / `--auto` になっていた（実測: 状態行に `read_only` を入れると
detail/list とも `yolo`、`resolve_exec_flags("hermes","read_only")` → `('yolo','',['--yolo'])`）。
未指定（NULL / 空文字）は従来どおり `yolo`。API のリクエスト値は従来どおり Literal で 422（未変更）。

B204: 実 argv を組む `adapters.resolve_exec_flags()` が使う `adapters.normalize_exec_policy()` も
同じ fail-closed に揃えた。それまでは未知値を `yolo` に丸めており、`resolve_exec_flags("hermes", "read_only")`
→ `("yolo", "", ["--yolo"])`（agy/opencode も `--dangerously-skip-permissions` / `--auto`）＝全権限になっていた。
現在は未知値で `readonly`（`-t …` / `--mode plan` / `--agent plan`）、未指定・空値は従来どおり `yolo`。
未知 agent は従来どおり `yolo`（追加フラグなし）。

B192: 作成時に指定した `exec_policy`（pending）と作成 run の追跡は、作成から 900 秒（TTL）で
無条件に失効していた。長い初回プロンプト（15分超）の間に一覧取得が来ないと、pending が消えて
新規スレッドは既定 `yolo` のまま確定し（N3 fail-open）、作成 run も未対応付けのまま追跡を外れて
`/runs` に出ず、`/reply` の二重 dispatch 防止も完了通知（N1/N2）も効かなかった
（実測: 隔離テストで作成 run 生存中に時刻を 901 秒戻すと `exec_policy='yolo'`・`/run` は `running=false`）。
作成 run が生きている間は TTL で捨てず、TTL 超過の pending は `run_pid`→スレッドの正確な対応付け
（および再起動後のプロンプト完全一致）でだけ束縛する。曖昧なヒューリスティックには TTL 超過の
項目を使わず、作成 run が死んでいれば破棄する（無関係スレッドへの漏れ防止）。
書き込み経路の掃除は絶対上限 `PENDING_EXEC_POLICY_MAX_AGE`(6h) のみ。

readonly の `-t` には **`vision` を入れてはいけない**（B122）。hermes は起動時に「要求したツールセットが
そのモデル/サーフェスで使えるか」を検証し、1つでも不可なら
`invalid_params (toolsets: not available on this surface: vision_analyze)` で **run ごと起動失敗**する
（本文はモデルに1文字も届かず、初回プロンプトではセッションすら作られない）。画像非対応モデル
（クラウドのテキストモデル・ローカル vLLM 等）では常にこれに当たるため、以前は readonly スレッドの
返信が全滅していた（実測 2026-12-14: 修正前 `exit_code` が付かず `/runs` にも出ない／ログに上記エラー、
修正後 readonly 作成 run 3.7s・返信 4.0s で exit 0）。画像を読ませたい時は yolo/standard を使う。

## 実行中キュー

- `POST /api/v1/threads/{id}/queue`（202）: 本文を積む。実行中 run が無ければその場で dispatch し
  `status="dispatched"`、あれば `status="queued"` と `position` / `total` を返す。
- `GET /api/v1/threads/{id}/queue`: `items`（`position` は1始まり）/ `total` / `running`。
- `DELETE /api/v1/threads/{id}/queue/{item_id}`: 未 dispatch の1件だけ取り消す（実行中 run には影響しない）。
  `removed=false` / `status="not_found"` は既に dispatch 決定済みか存在しない（B76）。
- 空本文は 400、未知スレッドは 404、エージェントのバイナリが無い・実行できない等の起動失敗は 503
  （B161: `Popen` の失敗は `FileNotFoundError` だけでなく `PermissionError` 等の `OSError` も 503。以前は
  未処理の 500 に化けていた）。
- 順序は積んだ順（FIFO）。run 終了時に reaper が次を pump する。スレッド単位ロックで
  「実行中判定 → spawn」を直列化し、reply 経由と競合しても二重起動しない。
- B170: `enqueue()` は項目の作成（`created_at`）・`run_queue` への永続化・メモリ追加を
  1つのロックで直列化する。以前はロック外で行っていたため、先に積まれた項目の DB 書き込みが
  遅れている間に後続がメモリへ並び、永続側（`ORDER BY created_at ASC`）と逆順になって
  bridge 再起動で待機中の指示の実行順が入れ替わった
  （実測: memory `['second','first']` / db `['first','second']` / 再起動後 `['first','second']`）。
- 永続化: `run_queue` テーブル（`id`, `thread_id`, `message`, `created_at`, `thread_json`）。
  積む時点のスレッド情報（workspace / exec_policy / external_id）を `thread_json` に保持する。
  bridge 再起動時は `RunQueue.attach()` で復元し、`recover_stale()` が
  「再起動を跨いで生きている PID は adopt（終了後に続行）／消えていればキュー先頭を再 dispatch」する。
- dispatch に失敗した項目は再試行ループを避けるためキューから捨てる（1項目につき試行は1回だけ）。
- B73: 先頭項目の起動に失敗しても、その後ろの項目は試す（`pump()` は失敗項目を捨てて次の先頭へ進む）。
  以前は失敗項目を捨てたうえで例外を投げていたため、そのスレッドに走っている run が無い瞬間
  （run 終了直後の reaper からの pump、再起動時の `recover_stale()`）は誰も pump を呼び直さず、
  後続の指示が永久にキューに残った（隔離 :8766 の実測: 先頭 spawn 失敗で `total=1` の孤児が残存）。
  捨てた項目は `[run_queue] dropped item <id> on <thread>: <error>` を stdout に残す。
  なお `POST .../queue` の `status` は「今回積んだ項目が実際に dispatch されたか」で判定する
  （先に残っていた項目が dispatch された場合は `status=\"queued\"` / `pid=null` を返す）。
- B76: 先頭項目は dispatch の**前**に原子的に確保する（`_lock` 内で `pop(0)` し、`run_queue` 行も削除）。
  以前は `_lock` 内で先頭を読むだけで、dispatch（数百 ms）完了後に `_drop()` していたため、その窓に
  `DELETE .../queue/{item_id}` が入ると `removed=true` を返しながら dispatch が続行し、
  「取り消したはずの指示が走る」競合があった（実測: remove=True かつ `run SHOULD-NOT-RUN` が実行）。
  確保後に届いた取り消しは `removed=false` / `not_found` になる（＝二重実行より「取り消し不能」を選ぶ）。
- B163: キューの永続行（sqlite）削除が失敗した時の整合性:
  - `RunQueue.remove()` は **先に** `run_queue` 行を消してからメモリから外す（失敗時は項目がキューに残る）。
    逆順だと DB 削除失敗でメモリだけ消え、再起動で取り消した指示が復活する
    （実測: readonly DB で memory 1件 / DB 2行 → 再起動後 2件）。
  - `pump()` は dispatch 前の永続行削除失敗を記録して続行する（`[run_queue] failed to delete persisted
    item ...`）。例外を投げると指示が実行されず、reaper が握り潰して後続も停止する
    （実測: readonly DB で OperationalError・dispatch 0回・memory から1件消失）。
  - `POST /queue` と `DELETE /queue/{item_id}` の `sqlite3.Error` は 503 で返す（以前は未処理 500）。
- B195: `run_queue` に `dispatched` 列（自動マイグレーション）を追加し、`pump()` は dispatch の**前**に
  `mark_run_queue_item_dispatched(id)` で目印を付けてから行を削除する。行削除に失敗して行が残っても
  `attach()` は `dispatched=1` の行を復元せず掃除するため、再起動で同じ指示を二重実行しない
  （実測: 削除失敗→dispatch→再起動で `['first','second']` が復活していた）。目印すら書けない時は
  dispatch せずキュー先頭へ項目を戻して例外を返す（fail closed・指示は消さず次回 pump で再試行）。
- B72: 再起動で引き継いだ（adopted）run が走っているスレッドに後から積んだ場合も、
  run 終了時にキューが続行する。`pump()` は「実行中なので dispatch しない」判定をした時点で
  adopted pid があれば `watch_adopted_run()` の watcher を必ず登録する
  （boot 時にキューが空だったスレッドには watcher が居ないため、これが無いと項目が永久に残る）。
  watcher は `(thread_id, pid)` 単位で1本に集約するので `/queue` を連投してもスレッドは増えない。
- 実行中 run があるスレッドへの `POST .../reply` は **409**（`detail` に `/queue` へ積むよう案内）。
  `RunQueue.dispatch_now()` がスレッドロック内で `ReplyDispatcher.is_running()` を確認するため、
  同じセッションに2プロセスを走らせてセッションDB/出力を壊したり、
  先行 run が `_active_procs` から外れて cancel できなくなる事故を防ぐ。
  Android 側は `status=="running"` / `runStatus.running` で `/queue` に振り分けるので通常は 409 にならない
  （状態が古い端末からの連投だけがここで止まる）。
- cancel は「シグナルを送った時点」ではなく「プロセスが実際に終了した時点」で running が false になる（B71）。
  `POST .../cancel` は `_active_procs` / `_adopted` から即座に外さず SIGTERM を送り、reaper（または watcher）が
  終了を観測してから外す。これにより cancel 直後の `/reply` は 409、キュー先頭の pump は待機になり、
  shutdown 中の CLI と同じセッションに2本目が重ならない。SIGTERM を無視する CLI は
  `CANCEL_KILL_GRACE`（既定5秒。2回目の cancel は即時）で SIGKILL するのでスレッドが詰まらない。
  B77 以降は再起動を跨いだ adopted run にも同じ escalation が付く（spawn 済みは `proc.wait()`、
  adopted は `_pid_alive` のポーリングで猶予後に SIGKILL。SIGKILL 直前は B75 と同じ cmdline 再確認）。
- in-memory に proc が無い時の最後の手段は `pgrep -f <external_id>` だが、これは外部ID文字列を
  cmdline に含むだけの無関係なシェル（検証スクリプト・`opencode session delete <id>` 等）も拾う。
  B75 以降は `/proc/<pid>/cmdline` を読み、argv のどれかの basename が agent バイナリ名
  （`hermes` / `hermes-inbox-shim` / `agy` / `opencode`、`*_BIN` の basename も可）であることを
  要求する。判定できないプロセスは殺さず `[cancel] skip pid …` をログに残す（誤殺より取りこぼしを選ぶ）。
- adopted run の cancel も cmdline を確認してから撃つ（B80）。`active_runs` の行は bridge が
  SIGKILL されて run も同時に死んだ後に残り、その pid は再起動後に別プロセスへ再利用され得る。
  その状態で「停止」を押すと無関係なプロセスを SIGTERM していた（実測: probe で睡眠プロセスが死亡）。
  B80 以降は `_active_procs` に無い＝adopted 分岐でも B75 と同じ基準（external_id を argv に含み、
  argv の basename が agent バイナリ名）を要求し、合わない場合はシグナルを送らず
  `[cancel] skip pid <pid>` を記録して **stale 行（`_adopted` と `active_runs`）を捨てる**
  （捨てないと `is_running` が永久に true になり reply 409 / キュー停止が続く）。
  killpg は `os.getsid(pid) == pid`（セッションリーダー）の時だけで、非リーダーには `os.kill`。
- rewind は「run が実際に終わってから」セッションDBを切り詰める（B79）。
  `POST .../rewind` は cancel を投げたあと `ReplyDispatcher.wait_until_stopped()`（`is_running` が
  false になるまで 0.1s 間隔でポーリング、既定 `CANCEL_KILL_GRACE`+3秒 =
  `AGENT_INBOX_REWIND_WAIT_SEC` で短縮可）で待つ。猶予内に止まらなければ DB を触らず **409**。
  従来はシグナル直後に切り詰めており、shutdown 中の CLI がターン末尾の assistant メッセージを
  書き戻して「rewind したのに返信が復活」していた（実測: 200 `removed_count=1` の直後、
  `running=true`、切り詰め対象メッセージが active に戻る）。
- キューに項目が残っているスレッドの rewind は **409 で即拒否する**（B84・fail-closed）。
  実行中 run が終わると reaper が次のキュー項目を自動 dispatch するため、`wait_until_stopped()`
  が待つ相手が「cancel した run」ではなく「積まれていた次の指示」にすり替わる。実測（修正前）:
  キュー1件で rewind が 200 を 2.11 秒後に返し、走ったキュー項目のターンごと削除された
  （idle でもキュー行が残っていれば 200 で切り詰められた）。修正後は cancel の前に
  `RunQueue.count(thread_id) > 0` を確認し、409 `Cannot rewind while queued instructions are
  pending; cancel the queued items first` を返す（run もキューも触らない）。
- その count チェックは cancel 待ちの「前」の一発判定なので、それだけでは窓が残る（B120）。
  rewind は `RunQueue.hold_dispatch(thread_id)` で **cancel → 実終了待ち → 切り詰めの間だけ
  このスレッドの新規 dispatch を保留**し、`pump()`（reaper の自動 dispatch）はキュー項目を
  残したまま何もせず、`/reply`（`dispatch_now`）は 409
  `Thread is being rewound; retry after rewind finishes` を返す（アプリは 409 をキュー投入へ回す）。
  待ちの間に積まれた項目があれば DB を触らず 409
  `Cannot rewind: instructions were queued while the run was stopping; retry after they finish`。
  保留は `finally` で必ず解除し、そのあと `pump()` で積まれていた指示を通常どおり続行する
  （静かに止めない）。実測（修正前の偽hermes E2E / TestClient）: 待ち中に積んだ1件が走り、
  rewind が **200 removed_count=3** でそのターンごと削除。修正後は **409**・
  `queued_turn_writes=2` のまま・対象メッセージ active・キューは最後まで実行される。

## 新規スレッド作成の初回プロンプトの追跡（B90）

`POST /api/v1/threads` の初回プロンプト（`ReplyDispatcher.create_session()`）は、その時点で
スレッドIDが存在しないため run として追跡されていなかった。修正前の実測（TestClient / 偽hermes）:
作成 202 のプロセスが生きている間も `GET /runs` は **total=0**、`GET /threads/{id}/run` は
**running=false / pid=null**、`POST .../cancel` は **cancelled=false (not_running)**、実行中の
`POST .../reply` は **202（同じセッションへ2本目を spawn）**、終了後も `finished_only` は
初回 run を返さず完了通知(N1)が落ちていた。

- 作成直前にそのエージェントのスレッドID集合をスナップショットし、以後の一覧／詳細
  （`_load_raw_threads` / `_find_thread` → `ReplyDispatcher.bind_created_runs()`）で
  「スナップショットに無い新しいスレッド」と1:1で対応付ける。
  対応付けは **新規スレッド数と未対応付け run 数が一致する時だけ**（曖昧なら何もしない＝
  従来どおり未追跡）。作成より前に始まっていたスレッド（`updated_at < 作成時刻-5s`）は候補にしない。
  一覧を踏む前にプロセスが終わった場合は reaper が終了時に1回だけ対応付けを試す。
- 対応付け後は dispatch と同じ構造に載る: 生存中は `_active_procs` / `_runs` / `active_runs`、
  終了済みなら `_last_runs` + `finished_runs` / `finished_run_history`。
  これにより実行中表示（`/runs`・`/threads/{id}/run`）、`/reply` の 409、`/cancel`、
  完了通知の差分API、bridge 再起動時の adopt がすべて通常の run と同じに効く。
- 初回 run の終了時も reaper がキューを pump するので、実行中に積んだ指示(N2)は止まらない。
- 制約: スレッドIDはCLIが作るため、対応付けは「新規IDの1:1一致」というヒューリスティック。
  作成と同時に無関係な新規セッションが現れた場合は対応付けを見送る（誤った完了通知より未追跡を選ぶ）。
- B96: 「セッションを作らずに終了した作成 run」が未対応付けのまま `_created_runs` に残り、
  1:1 対応付けの母数を汚染していた。実測（隔離 :8766 / 実DBコピー1315セッション・偽hermes）:
  失敗作成 → 3秒後に成功作成しても `GET /threads/{id}/run` は **running=false / pid=null**、
  `GET /runs` は **total=0**、完了後も `finished_only` は **0件**（N1通知が落ちる）、
  `/threads/{id}` は **104ms**（未解決 rec がある間は単票の高速経路 B91 が無効）だった。
  対応:
  (1) 猶予（`CREATED_RUN_UNBOUND_GRACE`）を過ぎてもセッションが現れない rec は
      `_created_runs` から捨てる（`_forget_failed_created_run`）。捨てた pid は
      `_created_failed` に終了時刻で控え、B93 の pending 破棄判定が引き続き True を返す。
  (2) 対応付けの母数から「終了済みで、自分の稼働窓（開始-5s〜終了+1s）に新規スレッドが
      1本も現れていない rec」を除く（生きている rec は対象外）。猶予中でも即時リトライの
      成功 run が束縛される。
  (3) `has_unbound_created_runs()` も (1)(2) の失敗 rec を数えない（高速経路が戻る）。
  修正後の実測: 同手順で `/threads/{id}` **7.7ms**、retry run は **running=true / pid 一致 /
  `/runs` total=1**、完了後 `finished_only` **1件**（N1通知が届く）。pytest 3件。

## 単票取得の高速経路（B91）

`_find_thread()` は詳細・`/messages`・`/queue`・`/context`・`PATCH /state`・`/reply`・
`/cancel`・`/rewind` のすべてが通る。以前はここで毎回 `HermesAdapter.get_threads()`
（全セッションに相関サブクエリ3本＋全件の `ThreadSummary` 構築）を回していたため、
**1スレッドを取るだけのリクエストが一覧取得と同じコスト**だった。
実DBコピー（1310セッション / 66,295メッセージ）の隔離 bridge(:8766) 実測:

| エンドポイント | 修正前 p50 | 修正後 p50 |
|---|---|---|
| `GET /threads/{id}` | 99.7ms | 5.9ms |
| `GET /threads/{id}/messages` | 97.7ms | 5.4ms |
| `GET /threads/{id}/queue` | 95.1ms | 4.2ms |
| `GET /threads/{id}/context` | 101.8ms | 8.7ms |

- `HermesAdapter.get_thread(session_id)` を追加。一覧と同じ SELECT（`_HERMES_THREAD_SELECT`）と
  同じ変換関数（`_hermes_thread_from_row`）を使い、WHERE を主キー＋`hidden=0` に絞るだけ。
  行が返る内容は一覧経路と完全一致（テストで固定）。
- `_find_thread` は単票検索を先に試し、**未解決の紐付けが残っている間だけ**従来の全列挙へ落とす
  （`_pending_bindings_exist()`: pending exec_policy（B83）または未対応付けの作成 run（B90））。
  高速経路は一覧を列挙しないので、紐付けの副作用も従来どおり全列挙経路でだけ起きる。
- hidden なセッション・存在しないIDは従来どおり 404（単票の WHERE に `COALESCE(hidden,0)=0`）。
- **B172**: agy も同様に単票化した（`AgyAdapter.get_thread(conversation_id)`、一覧と同じ SELECT・
  同じ `_thread_from_row` 変換）。以前は `get_threads()` の1204会話分モデル構築を毎回やり直し、
  DB版が変わった直後は実DBコピー実測 cold median **8.9ms** / max 50.5ms だったのが
  cold median **0.40ms**（22倍。warm はどちらも 0.17〜0.3ms）。子会話・不明IDは一覧と同じく None。
- `GET /threads` / `/stats` / `/labels` は全件集計が本質なので対象外（従来どおり約100ms）。

## 一覧の LIMIT 押し込み（B125）

`GET /api/v1/threads` の1ページ取得も、以前は各アダプタが全件を `ThreadSummary` に組み立ててから
Python 側で `(pinned, updated_at)` 降順に並べ替えて切っていた。アプリは一覧更新のたびに
`?limit=150&include_archived=true` を叩くので、2750スレッドでは毎回 240ms 前後かかっていた。

- フィルタ無し・アーカイブ込み・ピン留め無し・未解決の紐付け無し（B83/B90 は全列挙が前提）の時だけ、
  各アダプタの `ORDER BY`（更新の新しい順）に `LIMIT (offset+limit)` を押し込む（`_can_limit_thread_list()`）。
- 押し込む時の `total` は本文を読まない `count_threads()` の合計で数える。
- 並び順・`items`・`total` は全列挙経路と一致（`test_thread_list_limit_pushdown.py` で5通りの
  limit/offset を固定）。実DBコピー実測: `limit=50` 242.6ms → **34.7ms**、`limit=150` 241.1ms → **97.9ms**
  （レスポンスはバイト一致）。
- ピン留めが1つでもある・フィルタ付き・アーカイブ除外の時は従来どおり全列挙（ページ外のピンや
  該当スレッドを取り落とさないため）。


## 完了通知（Android）

- 権限: `POST_NOTIFICATIONS`（Android 13+）。チャンネルは「Agent runs」。
- 取得API: `GET /api/v1/runs?finished_only=true&since=<epoch秒>&tail=1`。
  bridge 側は `finished_run_history`（同じスレッドで複数。スレッドごと直近20件/全体500件に pruning）と
  メモリ上の `_last_runs`（スレッドごと最新1件）を合わせ、重複を `thread_id+finished_at` で除いたうえで
  `finished_at > since` で絞る。`finished_only=false`（既定）は実行中 run の一覧。
  履歴は通知の差分取得専用で、`GET /threads/{id}/run` は従来どおり最新1件（`_last_runs`）を返す。
  B68: 以前はメモリのみで bridge 再起動で根拠が消えていたため、reaper が終了時に
  `state_store.set_finished_run()` / `set_finished_run_history()` で永続化し、
  `ReplyDispatcher.attach_store()` が起動時に復元する（再起動前の完了も次回ポーリングで通知される）。
  B70: スレッドごと1行だけだったため、キューで同一スレッドを連続実行すると中間の完了が
  通知対象から落ちていた（実測: 3本実行で `finished_only` が total=1）。履歴化して3件返るようにした。
- ポーリング: 待機時は WorkManager の定期ワーカー15分間隔。実行中 run を観測している間だけ
  120秒後に単発ワーカーを積む（`ExistingWorkPolicy.REPLACE` で1本に集約、`Mutex` で直列化）。
- B173: 追いかけワーカーは active run 一覧の取得に失敗すると（`active == null`）、
  `fastFollowUpDelaySeconds(0)` で2分追いかけを積まず15分定期まで通知が遅れていた。
  取得失敗時は前回スナップショットの実行中スレッド数を引き継ぐ
  （`activeRunCountForFollowUp`、取得成功時は実際の件数だけを使う）。
- B201: 追いかけはワーカーが「実行中 run を観測した後」にしか積めないため、返信を
  送った直後にアプリを閉じると15分定期が起きるまで誰も実行中を観測せず、完了通知が
  最大15分遅れていた。`MainActivity.onStop` で実行中（一覧 status / runStatus /
  詳細 status のいずれかが running）かつ通知ONなら、2分の追いかけを1回積む
  （`shouldScheduleFastFollowUpOnBackground` / `isAnyRunActive`、以後はワーカーの連鎖）。
- 重複抑止: `thread_id + finished_at(ms)` を一意キーにし、watermark でも二重通知を防ぐ。
  初回は `baselineSet` を永続化して通知せず基準合わせだけ行う（インストール直後の一斉通知を防ぐ）。
- 抑制: アプリが前面、または画面点灯中（`PowerManager.isInteractive`）は通知しない。抑制時も watermark は前進する。
- タップで該当スレッドを開く（PendingIntent）。設定画面でON/OFF。
- B68 で bridge 再起動を跨いだ終了 run も通知できるようになった（旧・既知の限界は解消）。
- B74: bridge 再起動を跨い*で生き続けた* run（adopted）の終了も通知対象になった。
  adopted run は reaper を持たないため、以前は終了しても `_last_runs` / `finished_runs` /
  `finished_run_history` のどこにも残らず、`finished_only` 差分が 0 件になって完了通知が
  永久に落ちていた（隔離 :8766 実測: total=0、`active_runs` の孤児が1行残留）。
  boot 時に `ReplyDispatcher.adopted_runs()` の全件へ watcher を張り、pid 終了の観測時に
  `record_adopted_exit()` が終了 run として記録（`_last_runs` + 両テーブル）して
  `active_runs` 行も消す。`active_runs` は `agent` / `log_path` / `cwd` 列を持つ（自動マイグレーション）。
  exit_code は spawn していないため取れない（`null`。推測しない）。
  B167: ただし cancel（停止ボタン）で止めた adopted run は、bridge 自身が SIGTERM を
  送ったことを知っているので `-15` を記録する（`_cancelling_pid` がその pid を指している時）。
  `null` のままだと Android の `notificationKind()`（`isInterruptedExit()`）が「完了」と
  判定し、停止直後に完了通知・完了表示が出ていた（実測: cancel 後の記録 exit_code=None →
  修正後 -15、`/runs?finished_only=true` と `finished_run_history` の両方に -15）。
  cancel を経由しない adopted run の終了は従来どおり `null`（推測しない）。
  B168: watcher 経路の終了記録後にも `_clear_cancelling(thread_id, pid)` を呼ぶ（記録の後）。
  従来は is_running 経路だけが clear しており、watcher が先に終了を観測した通常ケースでは
  cancel した adopted run の `_cancelling_pid` / `_cancelling` がスレッドに残り続けた
  （実測: watcher の記録後も `_cancelling_pid = {'hermes:...': pid}` が残留）。
  既に新しい終了 run がある場合・同じ pid の二度目は記録しない（冪等）。
  watcher は従来どおり `(thread_id, pid)` で1本に集約し、boot 後にキュー用の `on_exit` が
  遅れて渡されても `_adopted_on_exit` 経由で呼ばれる（B72 のキュー継続と共存）。
  B169: cancel の pgrep フォールバック（追跡を失った run に SIGTERM を送る経路・B109）で
  送った pid も adopted run と同じく `_adopted` / `_cancelling_pid` に登録し、watcher を張る。
  従来は猶予中も `is_running()` が False（次の `/reply` が 202 で二重 spawn）・2回目の cancel が
  SIGKILL にならない・終了記録が残らない（`/runs?finished_only=true` に出ない＝中断通知が
  落ちる）だった（実測: cancel 後 `is_running=False`、記録 0 件、2回目 cancel 後も TERM 無視
  CLI が生存 → 修正後 running=True・終了記録 exit_code=-15・2回目 cancel で即死）。
  Doze 中は定期ワーカーがメンテナンスウィンドウまで遅延する（watermark 差分なので取りこぼしはしない）。
  ポーリング間隔より短い run も差分APIで次回観測時に拾える（B57 実測は `docs/B57_NOTIFICATIONS_20261212.md`）。
- B82: bridge が落ちている間に run が終わった場合（`active_runs` の pid が死亡）も、
  起動時の復元で「終了 run」として記録する（`finished_at` は観測時刻、`exit_code` は `null`）。
  以前は行を消すだけで、完了通知の根拠がどこにも残らず永久に落ちていた。
  同時に、`active_runs.start_ticks`（`/proc/<pid>/stat` の starttime）を dispatch 時に残し、
  起動時の adopt で **pid + 起動時刻** を照合する（pid 再利用対策・B80 と同クラス）。
  不一致なら adopt せず「停止中に終わった run」として記録して行を捨てるので、
  無関係プロセスを実行中と誤表示せず（`/reply` 409 で詰まらない）、その終了時に偽の完了通知も出さない。
  `start_ticks` が `NULL` の古い行（B82 以前）は従来どおり adopt し、起動時刻を補完して次回から検証する。
- B117: 同じ「停止中に終わった run」でも、初回プロンプト（`created:<pid>` の仮行）はスレッドIDが
  未確定のため B82 の記録経路を通らず、セッションが残っているのに `finished_only` 差分が 0 件だった
  （隔離 :8766 実測: total=0 / `/threads/{id}/run` pid=null）。復元時に残っている一時クエリファイルの
  プロンプトと**初回ユーザーメッセージが完全一致**するスレッドがちょうど1本ある時だけ対応付けて
  終了 run として記録する（`_recover_finished_created_run`）。一致しない・曖昧な時は従来どおり
  行を捨てるだけで通知しない（存在しない/別スレッドの thread_id を作らない）。`exit_code` は `null`。
  記録後にキュー(N2)も pump するので、初回プロンプト中に積んだ指示も流れる。
  B178: 最新1行（`finished_runs`）への書き込みは SQL 側で `finished_at` が新しい時だけ
  更新する（`ON CONFLICT ... WHERE excluded.finished_at >= finished_runs.finished_at`）。
  reaper は `_last_runs` の確認後・ロック外で永続化するため、古い run の reaper が遅れて
  書くと新しい run の行を後から上書きし、再起動後の `/threads/{id}/run` が古い
  pid/exit_code を返していた（実測: 遅延注入で older run の上書きを確定再現）。
- B94: 終了直後に同じスレッドへ次の run が載ると、先の run の完了が履歴から消えていた。
  reaper は終了後にロックを取ってから `_runs[thread.id]` を引き直していたが、`is_running()` は
  終了済み proc を `_active_procs` から即座に外すため、ロック前の後始末（log close・一時 query file の
  unlink）中に `/reply` が入ると新しい run が同じキーへ載り、`record.proc is proc` が False になって
  先の run を `finished_runs` / `finished_run_history` に書かなかった。現在は dispatch 時に確定した
  `RunRecord` を使って記録し、スレッドの「最新1件」（`_last_runs` / `finished_runs` 行）は
  そのスレッドの最新 run のまま維持する（古い run で巻き戻さない）。pytest は
  `test_finished_run_record.py`（reaper のロック前処理で止めて window を確定再現）。

## アプリの実行中ライブ追跡（返信ポーリング）（B174）

`startReplyPolling` は返信後（または実行中スレッドを開いた時）に 2.5 秒間隔で `/run`・`/queue`・
詳細を取り直し、実行カードとメッセージを更新する。ループの終了条件は「run もキューも無い
（`shouldKeepPolling` が false）状態が続いた時」だが、安全上限 `REPLY_POLL_MAX_MINUTES`（60分）を
`while (now < deadlineMillis)` だけで見ていたため、60分を超えて走る run は**まだ実行中でも**
追跡を打ち切っていた（実測: 抽出した期限更新 `replyPollDeadlineAfterObservation` の新規 JUnit
4件のうち3件が failure＝期限が据え置き）。打ち切り後は `/run`・詳細・使用量が更新されず、
完了しても実行カードは `running=true` のまま経過時間だけ進み、メッセージも更新されない（N1/N2）。

- 期限は「実行中またはキュー残を実測した」時に `now + REPLY_POLL_MAX_MINUTES` へ更新する
  （`replyPollDeadlineAfterObservation`。`maxOf` で戻さない）。
- 観測に失敗し続けて `continue` する間は期限が延びないので、無限ポーリングにはならない。
- テスト: `android/app/src/test/java/com/agentinbox/app/data/ReplyPollDeadlineTest.kt`（4件）。

## 通知タップの `thread_id` extra 消費（B177）

通知/ウィジェットのタップ Intent は `thread_id` extra を MainActivity に渡す。従来は
`getStringExtra("thread_id")` で読むだけで extra を消していなかった。Android は Activity の
再生成（未宣言の設定変更＝uiMode/フォントサイズ、プロセス死亡からの復元等）で同じ launch Intent を
`onCreate` に再配信するため、通知で開いたスレッド→別スレッドへ移動→再生成で再び通知時の
スレッドへ引き戻されていた（manifest の `configChanges` は orientation/screenSize 系のみ）。

- `consumeThreadIdExtra(read, clear)` で読んだ直後に必ず `removeExtra("thread_id")` する
  （空/空白は選択せず消すだけ）。`onCreate` / `onNewIntent` の両経路が同じヘルパーを通る。
- テスト: `android/app/src/test/java/com/agentinbox/app/IntentThreadIdHelperTest.kt`（3件）。

## 実行中 run の見え方（adopted も含む）（B78）

`GET /api/v1/runs` と `GET /api/v1/threads/{id}/run` は、`_active_procs` / `_runs`（Popen を持つ run）
だけでなく `_adopted`（bridge 再起動で引き継いだ run）も返す。以前は adopted run が
どちらにも出ず、実行中なのに `/runs` が 0 件・`/threads/{id}/run` が `running=false` になっていた
（隔離 :8766 実測）。影響は2つ: アプリの「実行中」表示が消える／Android の追いかけポーリングが
止まり完了通知が定期ワーカー（15分）まで遅れる。

- adopted run は `active_runs` 行（`agent` / `started_at` / `log_path` / `cwd`）から `RunRecord` を組み立て、
  `adopted_pid` の生存確認で `running` を判定する（`RunRecord.is_alive()`）。
- `/threads/{id}/run` は「生きている adopted run」を `_last_runs`（再起動前の終了 run が復元されている）
  より優先する。ここを逆にすると、走っているのに古い終了 run が返って `running=false` になる。
- `since` フィルタは adopted にも効く（`started_at` 基準）。
- `GET /threads/{id}/queue` の `running` は従来から `is_running()`（adopted を見る）なので変更なし。

## 接続端末の自動失効（B63）

`paired_devices` は `/api/v1/pair/exchange` のたびに1行増える。ブリッジのスモークや試行錯誤で
`test-device` のような使い捨て端末が積み上がり、アプリの「接続端末」に数十件並ぶ事故が起きた。
再発防止として `StateStore.auto_prune_devices(max_age_days=7, dry_run=False)` を用意し、

- bridge 起動時（lifespan）と `GET /api/v1/devices` の前に自動実行する（環境変数での無効化はしない）
- 対象は「`created_at` が7日以上前」かつ「`last_seen_at` が `created_at` と完全一致（一度も認証していない）」
  の未失効端末だけ。実使用端末は認証のたびに `validate_jwt` が `last_seen_at` を進める（初回は必ず記録、
  以降は60秒間隔）ので残る
- 削除ではなく `revoked_at` を立てる（`include_revoked=true` で監査できる）。失効した端末の JWT は即401
- 手動実行: `curl -X POST -H "Authorization: Bearer $TOKEN" '127.0.0.1:8765/api/v1/devices/prune?max_age_days=7&dry_run=false'`
  （既定 `dry_run=true` で候補だけ返す）

スモーク手順での後始末: `/api/v1/pair/exchange` で作った端末は、テスト終了時に
`DELETE /api/v1/devices/{device_id}` で失効させること（7日待たずに一覧から消える）。
隔離インスタンス（:8766, DBはコピー）でスモークする場合も、実DBへ向けた検証では必ずこの後始末を入れる。

## 失効 pair_token の自動 purge（B179）

`pair_tokens` は `/api/v1/pair/create` のたびに1行増えるが、掃除が無く実DBで **982 行
（有効 0 行 / used 301 行 / 失効 681 行）** まで溜まっていた。`consume_pair_token` は
`used=0 かつ expires_at > now` しか受け付けないので、それ以外はもう認証に使えない死んだ行。

- `StateStore.purge_pair_tokens(now=None)` が `used=1 OR expires_at <= now` の行だけを削除する
- `create_pair_token()`（＝`POST /api/v1/pair/create`）が発行のたびに同じ条件で掃除する
  （長時間稼働でも増え続けない）
- bridge 起動時（lifespan）にも1回実行し、既存の滞留行を掃除する（`[pair] purged N ...` をログ）
- 未使用で有効なトークン・使用済み端末（`paired_devices`）には触らない。API 仕様は不変

## スレッド切替時の runStatus 持ち越し（B180）

スレッドを切り替えても Android の `InboxViewModel.selectThread()` は `runStatus` を
クリアしておらず、`InboxScreen` の実行カード条件（`isRunning || runStatus.isWorthShowing(now)`）と
`sendReply()` のキュー判定（`runStatus?.running == true`）が**別スレッドの実行状態**を参照していた。
結果: 実行中スレッドAから idle スレッドBへ移ると、B に A の実行カード（ログ末尾・経過時間）が
ずっと残り（A のポーリングは切替時に停止するため running=true のまま）、B への返信も
`/reply` ではなく `/queue` 経路へ回っていた。

- `Models.kt`: `runStatusForThread(run, threadId)`（thread_id が一致する時だけ返す）、
  `shouldShowRunCardForThread(...)`、`isRunActiveForThread(...)` を追加
- `selectThread()` で `runStatus = null` にクリア（`queue` / `contextUsage` と同じ扱い）
- `InboxScreen` の実行カード表示・引数、`sendReply()` の実行中判定、cancel 成功時の
  `runStatus.copy(running=false)` をすべて thread_id 一致時のみに限定
- 新規 JUnit `StaleRunStatusTest` 3件（別スレッドの runStatus 遮断・カード条件・返信ルート）

## 作成時の一覧取得失敗で初回プロンプトが未追跡になる（B181）

`create_session()` は作成直前のスレッド一覧（`HermesAdapter.get_threads()` 等）をスナップショットし、
その差分で初回プロンプトの run をスレッドへ束縛する（B90）。一覧取得が一時的な失敗
（DB ロック・CLI エラー）で `None` になると `created_known_ids is None` となり、従来は
`_created_runs` にも `active_runs` にも記録せずに戻っていた（fail-open）。
その間は `/runs` 0件・`/threads/{id}/run` running=false・実行中の `/reply` が 202（同一セッションへ
二重 spawn）・`/cancel` 不可・終了しても完了通知(N1)が落ちる。

- `create_session()` は一覧が取れなくても `created_rec` を作り、`snapshot_missing=True` と
  `prompt` を保持して `_created_runs` と `active_runs`（`created:<pid>`）へ載せる
- `bind_created_runs()` は `snapshot_missing` の rec を ID 差分では絞らず、
  **初回ユーザーメッセージがプロンプトと完全一致するスレッド1本**にだけ束縛する（0本/複数は次回の一覧で再試行）
- `_bind_pending_exec_policies()` は `known_thread_ids` が無い（＝作成前IDを控えられなかった）
  pending を B164 と同じプロンプト完全一致でスレッド特定する（無関係な直近スレッドへ
  `readonly`/`standard` が吸われる経路を塞ぐ）
- 新規 pytest `test_created_run_snapshot_failure.py` 3件

## アップロード本文が上限超過でも全体をバッファする（B182）

`POST /api/v1/uploads` は `await request.body()` で本文全体をメモリへ読み込んでから
`save_uploaded_bytes()` の 20MB チェックに渡していた。上限超過のリクエストでも全本文を
バッファするため、認証済み端末（またはトークン漏洩時）から巨大 POST を送るだけで bridge の
RAM を枯渇させ、N1 通知・N2 キューを含む全 API を落とせた
（実測: 25MB 送信時に 413 を返すまでに 25.0MB すべて消費。Content-Length 有無とも同じ）。

- `uploads.read_upload_body(request)` を追加: Content-Length が上限超過なら1バイトも読まずに拒否、
  chunked など長さ不明の場合は `request.stream()` で読みながら上限超過時点で停止（413）
- `test_upload_body_limit.py` 4件（Content-Length 事前拒否で消費0 / chunked は上限+1chunkで停止 /
  小さい Content-Length 偽装でもストリーム側で拒否 / 実HTTPで 1024 bytes は200・1025 bytes は413）

## 実行中ポーリングの取得量（B183）

`startReplyPolling` は 2.5 秒ごとに `/run`・`/queue` と「詳細」を取り直していたが、詳細
（`GET /threads/{id}`）は**全メッセージ**を含むため、長いスレッドでは毎回巨大なレスポンスを
読み捨てていた（隔離 :8766 実測、gzip 後の on-wire バイト数）:

| スレッドのメッセージ数 | `/threads/{id}` (gzip) | `/threads/{id}/messages?limit=50&order=desc` (gzip) |
|---|---|---|
| 212 | 100,378 B | 17,606 B |
| 192 | 216,925 B | 15,946 B |
| 156 | 124,415 B | 20,736 B |

さらに詳細置き換えで読み込み済みの過去ページ（`loadOlderMessages` の結果）を捨て、
`hasOlderMessages` を false に戻していた。

- ポーリングのメッセージ取得を `/threads/{id}/messages?limit=MESSAGE_PAGE_SIZE&offset=0&order=desc`
  に変更。既存の読み込み済みメッセージ列へ末尾1ページだけを `mergeNewestMessages` でマージする
  （接続点は新ページ最古 id の既存列内位置。見つからない時は新ページを正とする）
- `hasOlderMessages` は `merged.size < totalMessageCount` で判定、`totalMessageCount` は
  `max(total, merged.size)`（過去ページを読み込んだまま New が来ても失われない）
- run が取れなかった時の `running` 判定は楽観更新済みの `selectedDetail.status` にフォールバック
- 完了時は `replyPollJob = null`（`pollingOwnsDetail` を手放す）してから `refreshThreads()` を呼び、
  詳細1回で status 等を最新化する（従来は詳細が更新されないまま終わっていた）
- テスト: `MessagePaginationTest` に `mergeNewestMessages` 4件（計9件）

## /messages の role フィルタが notification を 422 で拒否（B187）

`GET /api/v1/threads/{id}/messages?role=...` の `role` は `Literal[...]` で列挙されており、
B186 で内部通知を返すようになった `notification` が列挙に無かった。応答に現れる role を
自分自身のフィルタが 422 (`literal_error: expected 'user', 'assistant', 'tool', 'system' or 'thinking'`)
で拒否しており、内部通知だけを絞り込めない（`role=user` は内部通知を除いた本物の発言のみになる）。

- `main.get_thread_messages` の `role` の列挙に `notification` を追加
- `adapters.normalize_role()` も `notification` をそのまま通すよう修正（未登録だと `system` に
  倒れて、再正規化で内部通知が一般メッセージに化ける）
- テスト: `bridge/test_internal_notice_messages.py` に3件追加
  （`?role=notification` が200で通知1件 / `?role=user` が引用発言+通常発言の2件のみ /
  `?role=bogus` は従来どおり422）

## キュー項目の取り消しが「既に dispatch 決定済み」の挿話（B188）

`DELETE /api/v1/threads/{id}/queue/{item_id}` は、項目がまだキューに残っていれば
`removed=true` で消えるが、既に pump が先頭を原子的に確保した後（B76）は
`removed=false / status="not_found"` を返す。この時点で指示はもう走っており、
`GET /threads/{id}/run` は `running=true` になる（隔離 bridge 実測: 1本目終了後に reaper が
2本目を dispatch → DELETE が `removed=false`、直後の `/run` が `running=true`）。

Android の `cancelQueueItem` はこの応答を無視し、成功なら常にローカルキューの表示から
項目を消していた。結果、実際には走っている run の進捗・停止・完了が画面に出ないまま
「取り消せた」と見えていた（B115 の cancel 後と同じ穴）。

- `shouldResumeTrackingAfterQueueCancel(removed) = !removed` を追加（`removed=false` は
  追跡を始める。dispatch 決定直後は `/run` にまだ現れない窓があるので、
  `shouldResumeTrackingAfterCancel(false, 0)` に頼らず無条件に追跡する）
- `cancelQueueItem` は `removed=false` の時だけ、実行中表示へ戻し・`refreshQueue` で
  キューを取り直し・`startReplyPolling` でライブ追跡を再開する（`removed=true` は従来どおり）
- テスト: Android JUnit `QueueCancelTrackingTest` 3件、bridge 契約固定
  `test_queue_cancel_dispatched_contract.py` 1件

## Popen 前の失敗で一時クエリファイルが残る（B190）

`ReplyDispatcher.dispatch()` / `create_session()` は hermes/opencode の本文を
`agent_inbox_reply_*.txt` / `agent_inbox_new_*.txt` へ書いて CLI に渡すが、
ログファイルの open/write（`log_fp = open(log_path, "a")`）が Popen 失敗時の
try/except の外にあった。ログを開けない状況（`<safe_id>.log` がディレクトリ・
書込不可・ディスク満杯など）では、例外で 503 になるたびに本文入りの一時ファイルが
回収されず残っていた（実測: 失敗3回で3ファイル。opencode は traceback を保持している間
開いた FD も3本残る）。`create_session` も同じ構造だった。

- Popen に至るまで（引数組み立て・一時ファイル作成・ログ open/write）を try で囲み、
  例外時は `log_fp`/`extra_fp` を close し一時ファイルを unlink する
- テスト: `bridge/test_dispatch_temp_cleanup.py` 5件
  （dispatch のログ失敗で残骸0[hermes/opencode]、create_session のログ失敗で残骸0[hermes/opencode]、
  正常経路は従来どおり dispatch でき終了後に一時ファイルが消える）

## cancel 後のライブ追跡を一発の観測で判断しない（B200）

`/cancel` は走っている run を止めるだけで、キューに積まれた次の指示は reaper が
そのまま dispatch する。B115 で cancel 後のライブ追跡再開を入れたが、再開の可否は
`shouldResumeTrackingAfterCancel(run?.running, queue?.total)` の一発の観測で決めていた。

- bridge の `pump` はキュー項目を先頭から pop してから `_active_procs`/`_runs` へ登録する。
  その間は `GET /threads/{id}/run` が `running=false`、`GET /threads/{id}/queue` が
  `total=0` を返す（dispatch 実測 0.5〜2.3ms。0.5 秒に拡大したプローブでは 49 サンプル中
  20 サンプルが該当し、その直後にキュー項目が実行された）
- `/run`・`/queue` の取得失敗（null）も同じく「空」と判定され、追跡を再開しなかった
- 結果: 「止めたのに指示が裏で走り、進捗・停止・完了が画面に出ない」状態が残る

- `cancelTrackingPlan(runRunning, queuedCount)` を追加。`startTracking` は常に true
  （何も走っていなければ poll が3回の空観測で終了する）、`optimisticRunning` だけを
  観測結果で切り替える
- `resumeTrackingAfterCancel` は plan を使い、楽観的な実行中表示は
  `optimisticRunning` の時だけ行う。追跡開始は常に行う
- テスト: Android JUnit `CancelTrackingPlanTest` 3件

## 運用とトラブルシューティング

サービスは systemd user unit `agent-inbox-bridge`（`~/.config/systemd/user/`）。
`ExecStart` は `bridge/.venv/bin/agent-inbox-bridge start --host 0.0.0.0 --port 8765 --no-qr`、
ログは `/tmp/agent-inbox-bridge.log`、状態DBは `bridge/bridge_state.db`。

| 症状 | 確認 | 対処 |
|---|---|---|
| アプリが繋がらない | `curl -w "%{http_code}" 127.0.0.1:8765/api/v1/health` | 000 なら `systemctl --user restart agent-inbox-bridge`。ログの bind エラー（ポート競合）を確認 |
| 401 が返る | `Authorization: Bearer` の有無、端末の失効 | 再ペアリング（`agent-inbox-bridge pair` → QR読み取り）。`GET /api/v1/devices` で失効状態を確認 |
| 返信が 503 | エージェントCLIのパス | `agent-inbox-bridge doctor` で検出状況を確認。`HERMES_BIN` 等の環境変数を確認 |
| キューが進まない | `GET /threads/{id}/queue` の `running` | 実行中 run の終了待ち。`POST /threads/{id}/cancel` で止めると reaper が次を pump する |
| 再起動後にキューが残っている | ログの `[run_queue]` | 仕様どおり。`recover_stale()` が先頭を再 dispatch する。意図しない項目は `DELETE .../queue/{item_id}` |
| 通知が来ない | 設定のON/OFF、OSの通知権限、画面オン | 画面オフ＋アプリ背景で15分待つ。bridge再起動前の終了・再起動を跨いで生き続けた run（adopted）の終了も B68/B74 以降は通知対象 |
| 状態DBを壊した | — | サービス停止後、事前に backup API で取ったコピーを戻す。実DBを直接編集しない |
| cancel したのに他のシェルが死ぬ | bridge ログの `[cancel] skip pid` | B75/B80 以降は agent バイナリらしい argv を持つプロセスだけを止める。`skip` 行は「ID 文字列を含むだけの無関係プロセス、または pid 再利用率の別人」なので正常（adopted 行だった場合は stale として捨てる） |

バックアップ: python3 の sqlite backup API を使う（稼働中でも安全。`sqlite3` CLI はこのホストに未導入）:

```bash
python3 -c 'import sqlite3; s=sqlite3.connect("bridge/bridge_state.db"); d=sqlite3.connect("/path/to/backup.db"); s.backup(d); d.close(); s.close()'
```

テストは実DBを使わず、`AGENT_INBOX_STATE_DB` にコピーを指定した隔離インスタンス（別ポート）で行う。

## セキュリティ＆利用規約（ToS）絶対遵守ルール

- Google AI Pro / Ultra 等の個人サブスク OAuth トークンをサードパーティアプリやプロキシで流用すること（OAuth piggybacking）は **厳禁**（Antigravity / Gemini CLI 追加利用規約 Section 6 違反、`403 ToS Violation` によるアカウント停止リスク）。
- ユーザー自身のPCに公式CLIを公式手順で導入・正規ログインさせ、Bridge はローカルDB読み取り・公式CLI連携に徹する。直接推論が必要な場合は正規の開発者 API キー（BYOK: Google AI Studio / OpenRouter 等）またはローカルLLMのみを使用する。
- SSH サーバー・鍵設定は必須にせず、Bridge の HTTPS / WebSocket + QRペアリング認証で完結させる。接続はまず Tailscale ベース（維持費0円）、Phase 2 で `tsnet` 内蔵または Cloudflare Tunnel オプションを追加する。
