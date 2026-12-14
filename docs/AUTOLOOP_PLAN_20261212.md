# 12時間自律開発プラン (2026-12-12 20:00 〜 2026-12-13 08:00 JST)

## ミッション

**Agent Inbox を「スマホから安心してエージェントを走らせて放置できる端末」にする。**
昨日のマラソン(B1–B45)はメール受信箱のメタファ（ピン/スター/ラベル/メモ/スヌーズ）に寄りすぎて、
本来の用途（走らせる→待つ→結果を受ける→次を振る）から外れた。今日はそこに戻す。

新規に作るのは次の3本だけ。それ以外の機能追加は禁止。

- **N3 実行権限ポリシー**（最優先）: スレッド単位で `yolo` / `standard` / `readonly` を選べる。
  現状は全 dispatch が `--yolo` / `--auto` / `--dangerously-skip-permissions` 固定で、
  スマホから振ると常に全権限の無人実行になる。ここを塞ぐ。
- **N1 完了通知**: アプリを閉じていても、返信完了/失敗を端末通知で知らせる。タップでスレッドへ。
- **N2 実行中キュー**: 走っている最中に次の指示を積み、完了後に自動で順次 dispatch する。

## 絶対制約

1. **ヘッドレス前提**: bridge は TTY を持たない。CLI の対話型承認プロンプトに依存する設計は不可。
   承認が必要な操作は「宣言的ポリシー + ツール制限 + 拒否リスト」で表現する。
2. **既定は現行動作を壊さない**: ポリシー未指定は `yolo`（＝今と同じ）。既存スレッドの挙動を変えない。
3. **1サイクル=1項目**。スコープを広げない。終わらなければ次サイクルに送る。
4. **ゲートを通らないコミットは禁止**。落ちたら revert して次へ（粘らない）。
5. 外部公開（push 可・GitHub Release は最終サイクルのみ・Play アップロードは禁止）。

## ゲート（毎サイクル必須）

- bridge を触った場合: `cd bridge && .venv/bin/python3 -m pytest -q` → 全件 pass
  → `systemctl --user restart agent-inbox-bridge` → `curl -s -o /dev/null -w "%{http_code}" 127.0.0.1:8765/api/v1/health` が 200
- Kotlin を触った場合: Docker のユニットテスト → `bash android/build_apk.sh` 成功
  → `curl -s 127.0.0.1:8765/api/v1/app/version` の sha256 が新APKと一致
- 実DBを汚すテストは禁止。E2E は `bridge_state.db` をコピーして別ポート(:8766)で起動した隔離インスタンスに対して行う。
- 失敗時: `git checkout -- .` / `git reset --hard HEAD` で戻し、PROGRESS.md に失敗理由を書く。

## バックログ（この順で上から消化。終わったら [x] にする）

- [x] **B46 (bridge) 権限ポリシー基盤**: `thread_states` に `exec_policy`（`yolo`|`standard`|`readonly`、既定 yolo）を追加。
  `PATCH /api/v1/threads/{id}/state` で更新、`ThreadSummary` に載せる。作成時 `POST /api/v1/threads` でも指定可（既定 yolo）。
  既存DBは自動マイグレーション。pytest 追加（既定値・不正値422・永続化）。
- [x] **B47 (bridge) dispatch へポリシー適用**: `adapters.py` の dispatch 3系統(hermes/agy/opencode)でフラグを解決する。
  - `yolo`: 現行フラグ（`--yolo` / `--auto` / `--dangerously-skip-permissions`）
  - `standard`: 危険操作を抑止する。各CLIの実フラグを実機の `--help` で必ず確認してから決める（推測で書かない）。
    最低要件: 破壊的シェルコマンド（rm -rf / git push --force / dd 等）を実行させない手段があること。
    手段が無いCLIは `readonly` と同じ扱いにフォールバックし、その旨をログとAPIレスポンスに残す。
  - `readonly`: 書き込み系ツールを無効化（hermes は `-t` のツールセット制限、他は各CLIの相当機能）。
  - 検証は偽バイナリ（argv を記録する shell script）で、ポリシーごとに渡る引数が変わることを pytest で固定する。
- [x] **B48 (android) ポリシー選択UI**: 新規セッション作成画面とスレッド詳細（返信ショートカットバー）に3択を追加。
  現在値を表示し、変更は `PATCH /state` で即時保存。strings.xml 日英。
- [x] **B49 (android) 一覧でのポリシー可視化**: `yolo` 以外のスレッドに小さなバッジ（「制限」「読取専用」）。誤操作防止。
- [x] **B50 (android) 通知基盤**: `POST_NOTIFICATIONS` 権限、通知チャンネル、WorkManager の定期ワーカー（最短15分間隔）で
  `GET /api/v1/runs` を叩き、前回観測以降に終了した run を通知。タップで該当スレッドを開く（PendingIntent）。
  アプリが前面の時は通知しない。設定でON/OFF。
  - 実装メモ: `/api/v1/runs` は実行中のみ返すため、「前回観測時に実行中→今回消えた」スレッドを終了候補として
    `GET /threads/{id}/run` で確定する方式にした（差分APIは B51 の担当なので触らない）。
    ポーリング間隔より短く start→finish した run は観測できず通知されない（B51 で解消する既知の制約）。
- [x] **B51 (bridge) 通知用の差分API**: `GET /api/v1/runs?since=<epoch>&finished_only=true` を追加。
  返信ログやDBを増やさず、既存 `_last_runs` をフィルタするだけ。pytest 追加。
- [x] **B52 (bridge) 実行中キュー**: `POST /api/v1/threads/{id}/queue`（本文）、`GET /api/v1/threads/{id}/queue`、`DELETE .../queue/{item_id}`。
  実行中に積まれ、run 終了時に自動で次を dispatch。多重 dispatch を防ぐためスレッド単位のロックを持つ。
  bridge 再起動でキューは失われてよい（sqlite 永続は任意）。pytest 追加（積む/取り消す/順次実行）。
- [x] **B53 (android) キューUI**: 実行中に送信すると「キューに追加」になり、残件数を表示。取り消し可。
- [x] **B54 統合実測**: 隔離bridge(:8766)で、実行中に2件積む→順に走る→通知対象になる、を実ログで示す。
  ポリシー3種で実際に渡る argv を実測して docs に表で残す。
- [x] **B55 (bridge) キューの再起動耐性**: キューを sqlite に永続化し、bridge 再起動後も残る。実行中 run が消えた場合は
  `stale` としてキュー先頭を再 dispatch する。pytest 追加。
- [x] **B56 (bridge) 未テストルートの実テスト**: `/threads/{id}`、`/threads/{id}/state`、`/messages`、`/export`、`/rewind`、
  `/cancel`、`/devices/{id}`、`/labels/{label}`、`/uploads/{filename}`、`/app/version`、`/app/apk` を実HTTP（TestClient）で叩く回帰テストを追加。
- [x] **B57 (android) 通知の精度と省電力**: 通知の重複抑止（run の finished_at で一意化）、画面ON中は通知しない、
  ポーリング間隔の調整（実行中のみ短く）、Doze 中の挙動を実測して docs に残す。
（B58 は下の「保留」節へ移動。BLOCKED 登録済みなのでループは拾わない）

### 保留（無人ループでは実行不可）
- **B58 実端末E2E**: adb にデバイスが刺さっている事が前提。2026-12-12 21:23 に `adb devices` 0台で不成立（未接続）。
  再開条件: USB接続＋USBデバッグ許可、または端末画面でワイヤレスデバッグON＋ペアリング完了。
  内容: ポリシー選択→標準で返信→危険コマンドが拒否される / 完了通知が届く / キューに積んで順次実行される を実操作で確認し、スクショとログを docs に残す。
- [x] **B62 リリース（最優先・実機確認の前提）**: APK ビルド（versionCode 自動採番）→ push →
  GitHub Release（`android/release_github.sh`）→ 未認証DLと `sha256sum -c` で検証。
  完了時に 版番号 / 配信URL(Tailscale・LAN) / sha256 を PROGRESS.md に明記する（実機確認は人間がやるため）。
- [x] **B64 (bridge) コンテキスト使用量API**: `GET /api/v1/threads/{thread_id}/context` を追加。
  返す値: `{thread_id, agent, model, context_length, context_length_source, used_tokens, used_tokens_source,
  cumulative: {input_tokens, output_tokens, cache_read_tokens, estimated_cost_usd}, percent, message_count}`。
  - `context_length`（上限）: 既知モデル表 `MODEL_CONTEXT_LENGTHS`（deepseek/claude/gpt/qwen/GLM 系の主要モデル）→
    config.yaml の `model.context_length` → env `AGENT_INBOX_CONTEXT_OVERRIDES`(JSON) の順で解決。未知は `null`（でっち上げない）。
  - `used_tokens`（現在値）: **実測できるものだけ実測**。
    - hermes: セッションDB(`~/.hermes/state.db`, `HERMES_STATE_DB` で上書き可) の `sessions.input_tokens` 等は累計なので
      `cumulative` に入れる。`messages.token_count` は実DBで全件NULL（2026-12-13 実測）なので当てにせず、
      `active=1` の本文(`content`+`reasoning`)の文字数から推計する。式は ASCII と CJK を分けた近似で、コードにコメントで明記。
      `used_tokens_source="estimated"` を必ず返す。
    - opencode: `session.tokens_input` 等は累計 → `cumulative`。現在値はメッセージ本文から推計（同式）。
    - agy: トークン列が存在しない → `used_tokens=null`, `used_tokens_source="unavailable"`。
  - pytest: 未知モデルで `context_length=null` / agy で `used_tokens=null` / 推計式の単体（英日混在） / 認証必須 / DBが無い時 503 ではなく null 返し。
- [x] **B65 (android) コンテキスト表示**: スレッド詳細の入力バー上に `12.3k / 131k (9%)` のピル。
  取得トリガー（この4つだけ・ポーリングはしない）:
  (1) スレッドを開いた時 (2) 返信完了時 (3) **cancel 成功直後** (4) run status ポーリングで `running` が true→false に
  遷移した時（`exit_code=-15` の中断も必ず拾う）。加えてアプリ前面復帰時に1回。
  `used_tokens=null` の時は「上限 131k / 使用量 不明」と出す（推測値を出さない）。
  80%超で橙、95%超で赤。タップで内訳シート（推計 or 実測の別、累計input/output/コスト、上限の出所、圧縮回数）。
  strings.xml 日英、Compose プレビュー用のダミー値。
- [x] **B59 一覧の性能実測**: 実DBコピー（317状態行/2384スレッド）で `GET /threads` の p50/p95 を計測し、
  ボトルネックを特定して改善。前後の数値を docs に残す。
  - 実施: docs/B59_THREADS_PERF_20261213.md（旧 p50 0.233–0.241s / p95 0.291–0.307s → 新 p50 0.151s / p95 0.176–0.178s）
- [x] **B60 セキュリティ監査**: 認証必須エンドポイントの棚卸し（未認証で 200 を返すルートが無いこと）、
  ペアリングトークンのTTL・失効、`/pair` のIP制限、コマンドインジェクション（query-file 経由）をテストで固定。
  - 実施: docs/B60_SECURITY_AUDIT_20261213.md（43ルート中 認証36/公開7、`/pair/create` にIP制限を追加）
- [x] **B61 ドキュメント整備**: README/ARCHITECTURE に exec_policy・通知・キューの仕様を追記。運用（停止・再開・トラブル時）も書く。
- [x] **B63 端末一覧の掃除（再発防止）**: `/pair/exchange` のスモークで `test-device` 等が実DBに積み上がり、
  アプリの「接続端末」に47件並んだ（2026-12-13 手で削除済み）。対策:
  (1) bridge 起動時と `GET /api/v1/devices` 前に「作成から7日以上・last_seen が created_at と同じ（一度も再訪なし）」
  端末を自動失効させる（実使用端末は last_seen が進むので消えない）。`auto_prune_devices(max_age_days=7)` として実装。
  (2) `POST /api/v1/devices/prune?max_age_days=7&dry_run=true` を追加（手動実行用・既定 dry_run）。
  (3) pytest で「未使用の古い端末だけ消える／使われた端末は残る」を固定する。
  (4) スモーク手順（docs）に「終了時に `DELETE /api/v1/devices/{id}` で後始末」を明記する。
- [x] **B66 (bridge) 初回プロンプトへのポリシー適用（継続モードで発見）**: `POST /api/v1/threads` の
  `create_session` が `--yolo` / `--auto` / `--dangerously-skip-permissions` 固定で、readonly/standard で
  作ったスレッドの初回だけ全権限で走っていた。`resolve_exec_flags` を通すよう修正し、偽バイナリで固定。
- [x] **B67 (bridge) 実行中 reply の二重 dispatch 防止（継続モードで発見）**: 同じスレッドに `/reply` を
  連投すると、先行 run が生きている間に2本目を spawn し、`_active_procs` が上書きされて先行 run を
  cancel できなくなっていた。`RunQueue.dispatch_now()` でスレッドロック内 `is_running` を確認し 409。
  キューは従来どおり 202 で積めることを pytest で固定。
- [x] **B68 (bridge) 完了通知の再起動耐性（継続モードで発見）**: 終了 run がメモリ `_last_runs` だけだったため、
  bridge を再起動すると `GET /runs?finished_only=true&since=` が 0 件になり、再起動前の完了が永久に通知されなかった。
  `finished_runs` テーブル（スレッドごと直近1行）へ永続化し、起動時に復元する。pytest 追加＋実HTTPで再現/解消を実測。
- [x] **B69 (bridge) キューの exec_policy を dispatch 時の最新値で解決（継続モードで発見）**: キュー項目は enqueue 時点の
  ThreadSummary スナップショットで dispatch していたため、積んだ後に `readonly` へ変更しても古い `yolo` の argv で走った
  （run 終了後の自動 dispatch・再起動復元も同じ）。`RunQueue._current_thread()` で dispatch 直前に `thread_states` を読み直す。
  偽バイナリの実 argv で固定（`test_queue_policy_refresh.py` 3件）。
- [x] **B70 (bridge) 完了通知の履歴化（継続モードで発見）**: 終了 run はスレッドごと1行（`finished_runs`）しか
  残しておらず、キューで同一スレッドを連続実行すると中間の完了が通知対象から落ちていた
  （実測: 3本実行して `GET /runs?finished_only=true&since=t0` が total=1）。`finished_run_history`
  （同じスレッドで複数・スレッド20件/全体500件に pruning）を追加し、`finished_runs()` が
  `_last_runs` と履歴をマージして返す。`/threads/{id}/run` は従来どおり最新1件。
  pytest 追加（3本全件/再起動復帰/中間の差分/履歴 pruning・冪等）。
- [x] **B71 (bridge) cancel 直後の二重 dispatch 防止（継続モードで発見）**: `cancel()` が `_active_procs` から
  即座に外していたため、SIGTERM を受けた CLI がまだ生きている間に同じスレッドへ `/reply`（またはキュー先頭の
  自動 dispatch）が走り、同一セッションに2プロセスが重なっていた（実測: cancel 直後の reply が 202、run が2.56秒重複）。
  cancel はシグナル送信のみ行い、reaper（`is_running` / `_adopted` 含む）がプロセス終了を観測してから外す。
  2回目 cancel は即 SIGKILL、`CANCEL_KILL_GRACE`(5s) で1回目から escalate（TERM 無視の CLI で詰まらない）。pytest 5件。
- [x] **B72 (bridge) 再起動後に積んだキューが adopted run 終了で流れない（継続モードで発見）**: bridge 再起動で
  引き継いだ（adopted）run が走っている間に `POST /queue` で積むと、boot 時にキューが空だったスレッドには
  watcher が居ないため、run が終わっても誰も pump せず項目が永久に残る（実測: 隔離bridge :8766 で
  `total=1` / `running=false` / 実行は1回のみ）。`pump()` が実行中判定した時点で adopted pid があれば
  `watch_adopted_run()` を登録し、watcher は `(thread_id, pid)` 単位で1本に集約する。pytest 5件。
- [x] **B73 (bridge) キューの先頭が起動失敗すると後続が永久に止まる（継続モードで発見）**: `RunQueue.pump()` は
  失敗項目を捨てたうえで例外を投げていたため、走っている run が無い瞬間は誰も pump を呼び直さず後続が残った
  （実測: 隔離 :8766 で先頭 spawn 失敗 → `total=1` / `running=false` の孤児、後続は未実行）。失敗項目を捨てた後も
  失敗項目を捨てた後も次の先頭を試すよう修正し、`POST /queue` の `status` は「今回積んだ項目が dispatch されたか」で判定する。pytest 5件。
- [x] **B74 (bridge) 再起動を跨いだ run(adopted) の終了が通知されない（継続モードで発見）**: adopted run は reaper を
  持たないため、終了しても `_last_runs` / `finished_runs` / `finished_run_history` に何も残らず、
  `GET /runs?finished_only=true&since=` が 0 件で N1 完了通知が永久に落ちていた（実測: 隔離 :8766 で total=0、
  `active_runs` の孤児1行）。boot 時に全 adopted run へ watcher を張り、終了観測で
  `record_adopted_exit()` が終了 run として記録（exit_code は取れないので null）。`active_runs` に
  agent/log_path/cwd を追加（自動マイグレーション）。pytest 5件＋以前のスキーマテスト更新。

- [x] **B75 (bridge) cancel の pgrep フォールバックが無関係なプロセスを殺す（継続モードで発見・恒久対策）**: in-memory の proc を
  止められない時の `pgrep -f <external_id>` が、ID 文字列を cmdline に含むだけの検証用シェルや
  `opencode session delete <id>` まで SIGTERM していた（2026-12-12 に実作業シェルが死亡、スキルに「未着手」と記録）。
  `/proc/<pid>/cmdline` を読み、argv のどれかの basename が agent バイナリ名（`hermes` / `hermes-inbox-shim` /
  `agy` / `opencode`、`*_BIN` の basename も可）であることを要求。判定不能は殺さず `[cancel] skip pid` を残す。
  偽バイナリ＋無関係プロセスの実プロセスで固定（`test_cancel_agent_scope.py` 5件）。

- [x] **B77 (bridge) adopted run の cancel が SIGTERM 無視でスレッドを永久に詰まらせる（継続モードで発見）**:
  B71 で spawn した run には `CANCEL_KILL_GRACE` 後の SIGKILL escalation があったが、再起動で引き継いだ
  adopted run の分岐は SIGTERM を1回送るだけだった。TERM を無視する CLI では cancel が True を返しても
  プロセスが生存し、`is_running` が True のまま＝reply 409・キュー停止。`_schedule_adopted_kill()` で
  `_pid_alive` をポーリングし猶予後に SIGKILL（直前に B75 と同じ cmdline 再確認、非セッションリーダーには killpg しない）。
  pytest 5件＋隔離 :8766 E2E（実DBコピー・再起動で adopt・cancel → 5.06s で死亡 → 次 reply 202）。

- [x] **B78 (bridge) 再起動を跨いだ run(adopted) が `/runs` と `/threads/{id}/run` から見えない（継続モードで発見）**:
  `active_runs()` が `_runs`/`_active_procs`（Popen 持ち）だけを列挙し、`run_status()` が `_last_runs`
  （再起動前の終了 run が復元済み）を優先していたため、adopted run が走っている間も
  `GET /runs` は total=0、`GET /threads/{id}/run` は `running=false`（実測: 隔離 :8766 で adopt 中に
  `[]` / `running=False pid=<古い run>`）。影響はアプリの実行中表示が消えることと、追いかけポーリングが
  止まり完了通知が定期ワーカー(15分)まで遅れること。`_adopted_record()` で `active_runs` 行から
  `RunRecord` を組み立て `adopted_pid` の生存で判定し、`/threads/{id}/run` は生きた adopted を優先する。
  pytest 6件＋隔離 :8766 E2E（SIGKILL→再起動→adopt で running=true 実測）。

- [x] **B79 (bridge) rewind が実行中 run と競合して切り詰めが書き戻される（継続モードで発見）**:
  B71 で cancel は「シグナル送信のみ」になったのに、`POST /threads/{id}/rewind` は cancel 直後に
  セッションDBを切り詰めていたため、shutdown 中の CLI がターン末尾のメッセージを書き戻した
  （実測: 200 `removed_count=1` / 0.01s、直後 `running=true`、切り詰め対象の assistant が active に復活）。
  `ReplyDispatcher.wait_until_stopped()`（0.1s ポーリング、既定 `CANCEL_KILL_GRACE`+3s、
  `AGENT_INBOX_REWIND_WAIT_SEC` で短縮可）で実終了を待ち、猶予内に止まらなければ DB を触らず 409。
  pytest 4件＋隔離 :8766 E2E（実DBコピー・TERM無視の偽hermes 2s → rewind 2.10s / late 0件）。

- [x] **B80 (bridge) adopted run の cancel が pid 再利用で無関係なプロセスを殺す（継続モードで発見）**:
  bridge が SIGKILL されて `active_runs` 行だけ残り、その pid が再起動後に別プロセスへ再利用されると、
  cancel の adopted 分岐が cmdline を確認せず `killpg` していた（実測: 睡眠プロセスが SIGTERM で死亡、
  VERDICT: SCOPE-LEAK）。同時に `is_running` が永久に true になり reply 409・キュー停止もしていた。
  B75 と同じ cmdline 基準（external_id + agent バイナリ名）を adopted 分岐にも適用し、不一致は
  シグナルを送らず stale 行を捨てる。killpg はセッションリーダーの時だけ。

- [x] **B81 (bridge) 一括状態更新が件数分フルスキャンする（継続モードで発見）**: `POST /threads/bulk-state` が
  id ごとに `_find_thread()` を呼んでいた。`_find_thread()` は毎回そのエージェントの全スレッドを列挙するため、
  20件の一括更新で約1秒かかっていた（実DB 2312スレッドコピーで実測: n=1 52ms / n=5 261ms / n=20 959ms、
  隔離 :8766 E2E では 1532ms）。リクエストに現れる接頭辞のエージェントだけを1回ずつ列挙し、存在判定を集合で行う
  （n=20 → 76ms / E2E 207ms）。pytest 5件（列挙回数が件数に依存しないことを固定）。

- [x] **B82 (bridge) 起動時の run 復元が pid の生存だけで同一視する（継続モードで発見）**: bridge 停止中に run が
  終わっても `active_runs` 行を消すだけで終了記録が無く、`/runs?finished_only=true&since=` が 0 件 →
  完了通知(N1)が永久に落ちる（実測: dead pid 行 → finished_total=0）。加えて pid が再利用されていると
  そのまま adopt して running=true の幻の run になり、無関係プロセスの終了時に偽の完了通知が出る
  （実測: phantom_running=True / bystander alive）。`active_runs.start_ticks`（`/proc/<pid>/stat` の
  starttime）を dispatch 時に永続化し、起動時の adopt で pid + 起動時刻を照合。死亡/不一致は
  「停止中に終わった run」として `exit_code=null` で記録してから行を捨てる（`start_ticks=NULL` の
  旧行は従来どおり adopt し起動時刻を補完）。pytest 6件。

- [x] **B83 (bridge) 新規スレッドの exec_policy が一覧取得前は効かない（継続モードで発見）**: 作成時に指定した
  `readonly` は `pending_exec_policies` に積まれ `_load_raw_threads`（一覧系）でしか紐付かなかったため、
  一覧を踏まずに詳細→返信すると既定の `yolo` で走った（実測: 隔離 :8766 で作成直後の詳細 `exec_policy=yolo`、
  `/reply` の偽 hermes argv に `--yolo`。一覧を1回叩いた後の返信は `-t ...` で readonly）。
  `_find_thread`（詳細・返信・state PATCH・queue 等すべてが通る）でも紐付けを解決する。pytest 5件。

- [x] **B84 (bridge) キューに項目が残っているスレッドの rewind を拒否（継続モードで発見）**:
  B79 の rewind は `is_running` が false になるまで待つが、実行中キュー(N2)に項目があると
  reaper が run 終了直後に次を自動 dispatch するため、待つ相手が「cancel した run」ではなく
  「積まれていた次の指示」にすり替わる（実測: キュー1件で rewind が 200 を 2.11 秒後に返し、
  走ったキュー項目のターンごと削除。idle でもキュー行が残っていれば 200 で切り詰められた）。
  cancel の前に `RunQueue.count(thread_id) > 0` を確認して 409（run もキューも触らない）。
  pytest 3件。

- [x] **B85 (bridge) 一括状態更新が pending な exec_policy を潰す（継続モードで発見）**:
  `POST /threads/bulk-state` はアダプタの一覧を自前で引いて `thread_states` を書くため、
  `_bind_pending_exec_policies` を通らずに「状態行」を先に作っていた。pending の候補条件は
  「状態行がまだ無いスレッド」なので、作成直後にアプリの一括既読/アーカイブが走ると
  要求した `readonly` が既定 `yolo` に化け、以後の返信が全権限で走る（実測: 隔離probeで
  詳細 `exec_policy=yolo` / 返信 argv に `--yolo`）。書き込み前に、リクエストに含まれる
  実在スレッドだけを対象に pending を解決する。pytest 4件（明示 patch が勝つ/横取りしない/未知IDで消費しない）。

- [x] **B90 (bridge) 新規スレッドの初回プロンプトを run として追跡（継続モードで発見）**:
  `POST /threads` の create_session はスレッドIDが未確定のため run として追跡されず、
  実行中も `/runs` 0件・`/threads/{id}/run` running=false・`/cancel` 効かず・実行中の `/reply` が
  202 で同じセッションへ二重 spawn・終了しても完了通知(N1)が落ちていた（実測: 202 pid=67190 の
  プロセスが START 711.9→END 714.9 の間、runs total=0 / cancel cancelled=false /
  reply 202 pid=67236 が 712.98→716.0 で**重複** / finished は reply のみ）。
  作成直前のスレッドIDスナップショットとの差分で1:1対応付け（`bind_created_runs`）し、
  dispatch と同じ run 構造に載せる。pytest 6件（可視化＋通知 / 409＋キュー順次 / cancel /
  一覧前終了の通知 / 古い無関係スレッドへ誤対応しない / 2件の同時作成が各自に付く）＋隔離 :8766 E2E。

- [x] **B91 (bridge) 単票取得が一覧相当のコストを払う（継続モードで発見・性能）**:
  `_find_thread()` が毎回 `HermesAdapter.get_threads()`（全セッションに相関サブクエリ3本＋全件の
  `ThreadSummary` 構築）を回していたため、詳細/`/messages`/`/queue`/`/context`/`PATCH /state`/
  `/reply`/`/cancel`/`/rewind` が1件取得でも約95ms かかっていた（実DBコピー1310セッション・
  隔離 :8766 実測: detail 99.7ms / messages 97.7ms / queue 95.1ms / context 101.8ms）。
  `HermesAdapter.get_thread(session_id)`（同じ SELECT・同じ変換、WHERE を主キー＋`hidden=0`）を
  追加し、単票検索を先に試す。未解決の紐付け（pending exec_policy / 作成 run B90）が残っている間は
  従来どおり全列挙へフォールバックして B83/B90 の契約を保つ。pytest 7件＋隔離 :8766 実測
  （detail 5.9ms / messages 5.4ms / queue 4.2ms / context 8.7ms）。

- [x] **B92 (bridge) 作成時の exec_policy が無関係な既存スレッドに吸い取られる（継続モードで発見・N3）**:
  pending exec_policy は「状態行が無い・直近5分に動いた」スレッドを候補にし `max(updated_at)` へ束縛していたため、
  新規スレッドがまだ一覧に無い瞬間の一覧取得（アプリは作成直後に取り直す）で無関係な既存スレッドが
  ポリシーを吸い取り、要求した readonly が効かず `--yolo` で走っていた（実測: 隔離 :8766 で
  `hermes:local-2a31…` が readonly、新規スレッドの返信 argv は `--yolo`）。作成要求時点で存在した
  直近スレッドIDを `known_thread_ids` として pending に保存し候補から除外、時刻条件も要求時刻-2秒に。
  pytest 4件（誤吸い取り防止/新規へ束縛/1時間前のスレッド除外/旧レコード後方互換）。

- [x] **B93 (bridge) 作成 run がセッションを作らず終了すると pending exec_policy が後続の無関係なスレッドへ漏れる（継続モードで発見・N3）**:
  作成 CLI が認証エラー・不正モデル等でセッションを作らず終了すると pending は TTL 900s 残り、
  候補条件が「作成要求時点で存在しなかった直近スレッド」だけなので次の作成スレッド（既定 yolo）が
  readonly を吸い取っていた（実測: 隔離テストで `assert 'readonly' == 'yolo'`＝新規が readonly）。
  pending に作成 run の `run_pid` を保存し、`created_run_thread_id(pid)`（pid→スレッド対応）を優先適用。
  対応付けが無いまま終了した run は `CREATED_RUN_UNBOUND_GRACE`(既定30s, `AGENT_INBOX_CREATED_UNBOUND_GRACE`) 後に
  pending を破棄しヒューリスティックへ流さない。ヒューリスティック候補からは他 run が確保済みの
  スレッド（`created_run_claimed_thread_ids`）を除外。RunQueue のクラス変数を毎テスト初期化する `conftest.py` を追加
  （テスト間漏れで既存 test_pending_policy_bind が落ちたため）。pytest 3件追加（漏れ防止/破棄/正常束縛維持）。

- [x] **B94 (bridge) run 終了直後に次の run が載ると先の完了記録が消える（継続モードで発見・N1）**:
  reaper が終了後に `_runs[thread.id]` を引き直して「自分の proc か」を判定していたため、
  ロック前の後始末中に `/reply` が入って `_runs` が新しい run に置き換わると、先の run を
  `finished_runs` / `finished_run_history` に書かず、`/runs?finished_only=true&since=` から
  落ちて完了通知(N1)が出なかった（実測: 確定再現テストで history に2本目だけが残った）。
  dispatch 時に確定した `RunRecord` で記録し、最新1件はスレッドの最新 run のまま維持。
  pytest 3件（`test_finished_run_record.py`）＋隔離 :8766 E2E（reply→queue で 2 run とも履歴）。

- [x] **B95 (bridge) 状態 PATCH の並行競合で exec_policy が yolo に戻る（継続モードで発見・N3）**:
  `update_thread_state` が SELECT → Python マージ → `INSERT OR REPLACE` だったため、同じスレッドへの
  2つの PATCH（画面を開いた時の `unread=false` と `exec_policy=readonly`）が並行すると片方の列が消えた
  （実測: store 直叩き 300回中 269回、隔離 :8766 の HTTP 30ラウンド中 21ラウンドで
  `exec_policy=yolo` に戻り、返信 argv が `--yolo`）。1文の UPSERT（指定列だけ更新）にして競合をなくす。
  戻り値も同一トランザクションで読み直す。pytest 4件（`test_thread_state_atomic.py`）。

- [x] **B96 (bridge) 失敗した作成 run が後続の作成 run の追跡を潰す（継続モードで発見・N1/N3）**:
  セッションを作らずに終了した作成 run（認証エラー・不正モデル等）は `_created_runs` に未対応付けのまま残り、
  1:1 対応付けの母数に入り続けた。次の作成が成功すると「rec 2 / 新規スレッド 1」で数が合わず束縛されず、
  `/runs` 0件・cancel 不可・完了通知(N1)が落ちる・実行中の `/reply` が 202（二重 spawn）が TTL 900s 続いた
  （実測: 隔離 :8766 で retry run が running=false / finished_only 0件、`/threads/{id}` 104ms）。
  猶予後に失敗 rec を捨て（`_created_failed` に pid を控えて B93 の pending 破棄判定は維持）、
  対応付けの母数から「終了済みで稼働窓に新規スレッドが無い rec」を除外する。pytest 3件。

- [x] **B97 (bridge) export が opencode スレッドで本文ゼロになる（継続モードで発見・結果取得）**:
  `GET /api/v1/threads/{id}/export` が `startswith("hermes:")` の二択（hermes / それ以外=agy）で
  分岐していたため、opencode スレッドは `AgyAdapter` から読んで空 markdown（ヘッダのみ）になっていた
  （実測: 隔離 :8766 で `opencode:ses_d9cd…` は `/messages total=45` なのに `/export message_count=0` /
  235文字）。`summary.agent == "opencode"` を分岐に追加し `OpenCodeAdapter.get_messages` を使う。
  pytest 2件（既定は thinking/tool 除外で2件、include 時は4件）＋隔離 :8766 実測
  （修正後 `message_count=23` / 11,382文字、include 時 `45` / 12,876文字）。

- [x] **B98 (bridge) opencode の単票取得が一覧相当のコストを払い、一覧200件外のスレッドが404（継続モードで発見・性能/バグ）**:
  `_find_thread` の主キー検索は hermes だけ（B91）で、opencode は毎回 `OpenCodeAdapter.get_threads()`
  （最大200セッション×part 集計）を回していた（実DBコピー・隔離 :8766 実測: detail p50 56.5ms / queue 54.5ms。
  hermes は 5.9ms）。さらに一覧の `LIMIT 200` から外れたセッションは DB に実在しても detail/cancel が 404 だった。
  `OpenCodeAdapter.get_thread(session_id)`（一覧と同じ SELECT・同じ変換を `_threads_from_rows` に集約）を追加し、
  `_find_thread` の高速経路に載せる（pending 紐付けが残っている間は従来どおり全列挙）。pytest 7件＋隔離 :8766 実測
  （detail 5.7ms / queue 3.9ms、cap 外セッションの detail・cancel が 200）。

- [x] **B99 (bridge) pending exec_policy の read-modify-write 競合で readonly/standard が消える（継続モードで発見・N3）**:
  `list_pending_exec_policies()` と `set_pending_exec_policies()` が別接続で、
  `add_pending_exec_policy()`（POST /threads）同士や、`GET /threads` の `_bind_pending_exec_policies()` の
  「残りで丸ごと上書き」が互いの書き込みを消していた（実測: store 直叩き 24並行 add で 23件消失、
  bind 書き戻し中の add が 5/5 消失、隔離 :8766 の同時 POST /threads(readonly)×2 で 4/10 消失）。
  消えた pending は初回も以後の返信も既定 yolo（全権限）で走る。add / remove を1トランザクション
  （`BEGIN IMMEDIATE`）にし、bind は「消費した項目だけ」を `remove_pending_exec_policies()` で消す。
  `list_*` は読み取り専用にする（毎リクエスト write-lock を取らない）。pytest 4件＋隔離 :8766 E2E。

- [x] **B100 (bridge) cancel の「中断中」フラグが次の run に漏れ、初回 cancel が即 SIGKILL（継続モードで発見・N2）**:
  `ReplyDispatcher._cancelling` はスレッド単位の dict で、どの run の中断中かを持たず、reaper の
  「終了直後に次の run が載った」分岐（B94）で消していなかった。そのため cancel → 次の reply という
  普通の操作の後もそのスレッドは「cancel の2回目」と判定され続け、次の run の**最初の** cancel が
  SIGTERM ではなく SIGKILL になった（実測: 実プロセス＋window 確定 probe で
  `leaked _cancelling: True` / `signal on first cancel of next run: [SIGKILL]`）。
  SIGKILL は CLI の graceful shutdown（セッションDBのフラッシュ）を丸ごと飛ばす。
  `_cancelling_pid` で run の pid を併記し、`_clear_cancelling(thread_id, pid)` で
  「その run の分だけ」消す（通常/置き換え/created run 終了/adopted 終了の4経路）。
  pytest 2件（`test_cancel_grace_reset.py`）＋実プロセス probe（修正後 `leaked False` / `[SIGTERM]`）。

- [x] **B101 (bridge) 状態確認が adopted run の終了を先に観測すると完了記録のメタデータが消える（継続モードで発見・N1/N2）**:
  `is_running()` は adopted pid の死亡を観測すると `record_adopted_exit()` を通さずに `_adopted` と
  `active_runs` 行を捨てていた。watcher は1秒間隔なので、`GET /queue` の `running`・`/reply`・
  キュー pump（すべて `is_running()` を通る）が先に終了を観測すると、終了記録は `active_runs` から
  agent / started_at / log_path / cwd を復元できず agent="" / 実行時間0秒 / log_path=推測値 になり、
  完了通知(N1)の中身が失われていた（実測: 隔離 :8766 で `agent=""` / duration 0.00s）。
  死亡観測時に `record_adopted_exit()` を通してから行を捨てる（(thread_id, pid) で冪等）。
  pytest 4件（`test_adopted_exit_metadata.py`）＋隔離 :8766 E2E。

- [x] **B102 (bridge) adopted run の終了が観測者2つで二重記録され、完了通知が重複する（継続モードで発見・N1）**:
  B101 で `is_running()`（アプリのポーリング・`/reply`・キュー pump が通る）も終了を記録するようになったため、
  adopted run の観測者が「is_running」と「1秒間隔の watcher」の2つになったが、冪等性の条件は
  `_last_runs[thread_id]` が同じ pid を指していることだけだった。両者の間（最大1秒）に同じスレッドで
  次の run が走って終わると `_last_runs` がそちらに置き換わり、watcher が**同じ run をもう一度**記録していた
  （実測: 隔離 :8766 で `/runs?finished_only=true&since=` に同一 pid が2件、しかも2件目は
  `agent=""` / 実行時間 0.00s＝`active_runs` 行が既に消えているためメタデータも欠落。THREAD_ROWS は pid が重複）。
  `_adopted_exit_recorded[(thread_id, pid)]`（TTL 3600s）を追加し、`record_adopted_exit()` の先頭で
  「記録済みなら何もしない」を判定する。pytest 4件（`test_adopted_exit_duplicate.py`）。

- [x] **B103 (bridge) 実行中でないスレッドへの cancel が hermes の共有 state.db を書き換える（継続モードで発見・N2）**:
  `ReplyDispatcher.cancel()` は末尾で無条件に `HermesAdapter.mark_idle()` を呼び、
  `UPDATE sessions SET ended_at = COALESCE(ended_at, now)` を実行していた。止める相手が居ない
  cancel（誤タップ・既に終了した run・追跡を失った run）でも ended_at に「タップ時刻」が刻まれ、
  COALESCE のため後から本当に実行中 run を cancel しても値が更新されず（誤った終了時刻が固定）、
  その行は hermes 側で終了済み扱い（sessions archive/prune は `ended_at IS NOT NULL` が対象）へ
  繰り上がっていた（実測: 隔離 :8766 で `cancelled=false` の cancel が ended_at を書き、
  直後の実 cancel でも同値のまま）。シグナルを実際に送った時（proc / adopted / pgrep）だけ書く。
  pytest 3件（`test_cancel_idle_no_write.py`）＋隔離 :8766 E2E。

- [x] **B104 (bridge) spawn した run の SIGKILL escalation が無検証だった（継続モードで発見・テスト追加・N2）**:
  `cancel()` の escalation は adopted run 側だけがテストされていて、spawn した run の
  `_schedule_kill_escalation()`（猶予後 `killpg(SIGKILL)`）は*一度も実行されていなかった*
  （実測: 全366テスト coverage で当該 killpg 行が missing）。この分岐を無効化しても既存の
  cancel/rewind 19テストは全 pass（＝壊れても気づけない）。SIGTERM を無視する偽 hermes で
  「1回目の cancel → 猶予後 SIGKILL → active_runs 行が消える → 終了 run が履歴に残る（通知の根拠）
  → 以後の reply/キューが 409 で詰まらない」を3件で固定。reply/queue のバイナリ不在 503 も2件追加。
  `test_cancel_escalation_spawned.py` / `test_reply_queue_error_paths.py` 新規6件。

- [x] **B105 (bridge) 作成 run の終了が後から載った run に食われて完了通知が落ちる（継続モードで発見・N1/N2）**:
  `_finalize_created_run()` は `run.proc is proc` の時だけ終了を記録していたが、`is_running()` は
  poll() 済みの proc を `_active_procs` から即座に外すため、プロセス終了直後〜reaper がロックを取る
  までの window に `/reply` が入ると `_runs[thread_id]` が新しい run に置き換わり（または既に終了して
  消え）、作成 run の完了が `finished_runs` / `finished_run_history` のどちらにも残らなかった
  （実測: 新規3テスト 3 failed。完了通知0件＋`active_runs` 行が残り、再起動時に B82 経由で
  exit_code=null の偽の完了が1件増える）。dispatch 側の同型バグ B94 と同じ穴。
  置き換え/消滅時は `RunRecord` を組み立てて履歴だけ残し（最新行はより新しい run に譲る）、
  pid 一致で `active_runs` 行を消す。`_bind_created_run` が先に記録した run は二重に積まない。
  pytest 3件（`test_created_run_reap_replaced.py`）＋隔離 :8766 E2E。

- [x] **B106 (android) 通知タップが cold start で捨てられ「タップでスレッドへ」が効かない（継続モードで発見・N1）**:
  `MainActivity.onCreate` は `handleIncomingIntent` を同期で呼ぶが、`selectThread()` は先頭で
  `auth ?: return` していた。auth は DataStore 由来で非同期にしか入らないため、アプリを閉じていた時の
  通知タップ（＝一番普通のケース）は宛先ごと捨てられ、`saveLastThreadId` も走らず、認証確立後に
  `restoreLastThread()` が前回の別スレッドを開いていた。`NotificationThreadSelection` で auth 未確立の
  要求を1件保留し、`authFlow` の初回 emit で保留を優先して開く（無ければ従来の `restoreLastThread`）。
  一覧へ戻る（null）は保留を破棄。JUnit 7件追加。

- [x] **B107 (android) 実行中判定が古い時に返信が 409 で消える（継続モードで発見・N2）**:
  端末の `isRunActive` は詳細の `status` と runStatus だけを見るため、別端末が始めた run や
  詳細取得〜送信のあいだに始まった run を拾えず `SEND_NOW` を選ぶ。bridge は二重 dispatch 防止で
  `/reply` を 409 にするので、指示が積まれずエラー表示だけで消えていた
  （実測: 隔離 TestClient で `detail.status=idle` → 先行 run 開始 → 後続 `/reply` **409**・
  `GET /queue total=0`）。`shouldQueueAfterReplyConflict(409)` を追加し、送信失敗が 409 の時だけ
  `/queue` へ積み直す。JUnit 6件追加。

- [x] **B108 (bridge) 公開 `/health` が3エージェント分の一覧を毎回構築する（継続モードで発見・性能/可用性）**:
  `/api/v1/health` は認証不要なのに件数のために `len(get_threads())` を3回呼び、実DBで
  1リクエスト **162ms**（うち hermes の `visible_message_count` 相関サブクエリが69kメッセージ行を読んで52ms）。
  16並列で叩くと認証付きの `/runs`（N1完了通知の差分取得）が p50 **248ms**（idle 3.8ms）、
  詳細取得が p50 **515ms** まで遅れ、認証なしで N1/N2 の応答を潰せた。
  各アダプタに `count_threads()`（一覧と同じ WHERE の COUNT のみ）を追加し health から使う。

- [x] **B109 (bridge) cancel の pgrep フォールバックに SIGKILL escalation が無い（継続モードで発見・N2）**:
  bridge が追跡を失った run（in-memory proc なし・`active_runs` 行なし・adopted なし）は
  `pgrep -f <external_id>` で SIGTERM を1回送るだけで、B77(adopted)/B104(spawn) のような
  猶予後 SIGKILL が無かった。TERM を無視する CLI では `cancelled=true` を返したまま実体が生き残り、
  次に同じスレッドへ `/reply` すると同一セッションに2本目が載る（B67/B71 が防いでいる事故）。
  実測: 追跡外の TERM 無視偽 hermes で `/cancel` が True、9秒後もプロセス生存。
  cmdline 検証を通った pid に `_schedule_adopted_kill`（猶予後 SIGKILL・直前再確認・非リーダーは killpg しない）を張る。pytest 3件。

- [x] **B110 (android) 完了通知が同一スレッドの最古の run を表示する（継続モードで発見・N1）**:
  通知IDはスレッド単位で1つ（`notificationIdFor`）なのに、1回のポーリングで観測した
  同一スレッドの終了 run を全部 post していた。`runsToNotify` は新しい順に並ぶため、
  最後に post した**最古**の run が通知スロットに残り、キュー(N2)で「失敗→成功」と
  連続しても「失敗」と表示され、しかも同じスレッドで複数回鳴っていた
  （実測: 同一スレッド3 run で posts=3 / surviving=01:00:00・failed=true）。
  `latestRunPerThread` で1スレッド=最新1件に落とす。JUnit 9件追加。

- [x] **B112 (android) 停止した run が「失敗」通知になる（継続モードで発見・N1）**:
  cancel は SIGTERM を送るので終了 run の `exit_code` は -15（TERM 無視 CLI は猶予後 SIGKILL で -9）。
  通知文面は `ThreadRunStatus.failed()`（exit_code != 0）だけで決めていたため、スマホから停止した直後に
  「エージェント失敗（終了コード -15）」が届いていた（実測: 隔離bridgeの `/runs?finished_only=true` が
  exit_code=-15 を返し failed()=true＝失敗文面）。シグナル由来の終了コード（-15/-9/130/137/143）を
  `notificationKind()` で `INTERRUPTED` として扱い、「エージェント停止」通知にする。JUnit 9件。

- [x] **B113 (bridge) pytest が本番DB(bridge_state.db)を汚染する（継続モードで発見・N1/端末管理）**:
  `default_state_db_path()` は env 未設定時にリポジトリ内の本番DBへフォールバックし、`AGENT_INBOX_STATE_DB` を
  設定していないテストが35ファイルあった。実測（2026-12-14）: 本番 `paired_devices` 240行のうち227行が
  `test-device`(121)/`Android`(106)、`finished_run_history` の20行が pytest の tmp ログを指し、
  存在しない `hermes:h1` の完了が通知差分に混ざっていた（アプリの「接続端末」がテスト端末で埋まる）。
  ガードを入れて full pytest を回すと **5 failed**（test_bridge の pair 3件 / test_security_audit の pair 1件 /
  test_queue_adopted_resume 1件）＝この5本が本番DBへ書いていた。`conftest.py` でテスト収集前に
  状態DB/検索DBを一時ディレクトリへ隔離し、`StateStore` は pytest 配下で本番DBを開こうとしたら
  `ProductionStateDbInTestsError` を投げる（二重の安全弁）。pytest 6件追加。

- [x] **B114 (bridge) 再起動後に引き継いだ作成 run（初回プロンプト）の cancel が効かない（継続モードで発見・N2）**:
  初回プロンプトの argv は `hermes chat --query-file <tmp> --oneshot` でセッションIDを含まないため、
  B75/B80 の「argv に external_id を要求」する adopted 判定が「別プロセス」と誤認し、cancel が
  シグナルを送らずに追跡だけ捨てていた（実測: 隔離 :8766 で `cancelled=false` / プロセス生存 /
  `/threads/{id}/run` running=false / 直後の `/reply` が 202 で同一セッションへ二重 spawn）。
  `_adopted_process_is_run()` を追加し、作成 run は起動時に永続化した一時クエリファイル
  （`active_runs.query_file`、mkstemp で一意）が argv に現れ、starttime も一致する時だけ同一とみなす
  （cancel と SIGKILL escalation の両方）。`_bind_created_run` でも query_file を保持する。pytest 5件追加。

- [x] **B115 (android) cancel 後のキュー継続が画面に出ない（継続モードで発見・N2）**:
  bridge の `/cancel` は実行中 run だけを止め、キュー(N2)は reaper が次を dispatch する（仕様）。
  実測（隔離 :8766・偽 hermes 1.5s）: reply→queue×2→cancel で `cancelled=true` の後も
  残り2件が順に走り、終了履歴3件（-15 / 0 / 0）。しかしアプリは cancel 成功で `replyPollJob` を
  止めたまま追跡を再開せず、キューが走っている間も idle 表示のまま（進捗・停止・完了が出ない）。
  cancel 成功後に `/run` と `/queue` を1回読み、残っていれば追跡を再開する（`shouldResumeTrackingAfterCancel`）。
  JUnit 7件。

- [x] **B116 (android) 通知OFF→ONで過去の完了が一斉通知される（継続モードで発見・N1）**:
  通知設定をOFFにするとワーカーは解除されるが `runWatchSnapshot.finishedWatermark` はOFF前のまま残る。
  ONに戻すと `GET /runs?finished_only=true&since=<OFF前>` がOFF中に終わった run を全部返し、
  通知IDがスレッド単位でも別スレッドの古い完了がまとめて通知される（実測: 3スレッド×OFF中の完了で
  `runsToNotify` が3件）。`shouldRebaselineOnEnable` でOFF→ONの遷移だけを検出し、ワーカー再開前に
  watermarkを今へ進める（起動直後の初回emitは対象外）。JUnit 4件追加。

- [x] **B118 (bridge・テスト) cancel escalation のテストが reaper の書き込みとレースして27%で落ちる（継続モードで発見・テスト修正）**:
  `test_first_cancel_escalates_spawned_run_ignoring_sigterm` が「`is_running()` が False になった直後」に
  `store.list_active_runs() == []` を assert していたが、`is_running()` は `proc.poll()` が終了を返した時点で
  False になるだけで、reaper はその後で finished_run / history を書き最後に active_runs 行を消す
  （実測: 単体15回中4回・20回中2回 fail、失敗時の行は 8.5〜9.6ms 後に消え history は 1 件＝データ欠損ではなく
  テストの同期不足。B117 の full pytest でも同テストが1件 flake していた）。`_wait_until` で
  「active_runs 行が消える」不変条件を猶予つきで待ち、あわせて history がこの pid ちょうど1件・exit_code=-9 を固定。
  修正後 **40回連続 0 fail**／`test_cancel_escalation_spawned.py` 10回連続 0 fail／full pytest **403 passed**。

- [x] **B119 (bridge) 件数系エンドポイントが一覧と同じ全走査を毎回払う（継続モードで発見・性能）**:
  `/stats` と `/labels` は件数しか要らないのに `_load_raw_threads()` + 全件 `apply_state_override()` を回していた
  （実DB 2742スレッドで p50 165.3ms / 179.4ms、アプリは1更新で `/threads` と合わせて同じ全走査を3回）。
  各アダプタに `list_thread_flags()`（`visible_message_count` の COUNT を EXISTS に置換・本文を読まない）を追加し、
  `/stats` `/labels` を軽量経路へ。**30.3ms / 25.3ms（5.5倍 / 7.1倍）**、値は旧実装と完全一致。pytest 7件追加・410 passed。

- [x] **B120 (bridge) rewind のキューガードが一発判定で、cancel 待ちに始まった run と競合する（継続モードで発見・N2）**:
  `POST /threads/{id}/rewind` の `RunQueue.count()` チェックは cancel の前に1回だけなので、
  「cancel → 実終了待ち（最大8秒）」の窓に積まれた指示を reaper が自動 dispatch し、そのターンごと
  切り詰めていた（実測: 偽hermes TestClient で **200 removed_count=3**、走ったキュー項目の書き込みが消える）。
  `RunQueue.hold_dispatch()` で rewind 中だけそのスレッドの新規 dispatch を保留し（`pump` は項目を残して
  no-op、`/reply` は 409）、待ちの間に積まれたら DB を触らず 409。`finally` で解除＋pump で続行。
  pytest 3件追加・413 passed。

- [x] **B121 (android) 停止した run を実行カードで「失敗」と表示する（継続モードで発見・N1/N2/N3）**:
  B112 で完了通知は停止(-15/-9)を INTERRUPTED 扱いにしたが、スレッド詳細の実行カード（`AgentRunCard`）は
  `ThreadRunStatus.failed()`（exit_code != 0）だけで色と文面を決めており、スマホから停止した直後に
  赤い「失敗 · 00:03」が出ていた。停止判定を data 層の `isInterruptedExit()` に1本化し、
  `failed()` からシグナル終了コードを除外、カードは「停止 %1$s」を中立色で出す。JUnit 3件追加。

- [x] **B122 (bridge) readonly の hermes ツールセットが run ごと起動失敗する（継続モードで発見・N3）**:
  `HERMES_READONLY_TOOLSETS` に `vision` が入っており、hermes は起動時にツールセットをモデル/サーフェスへ
  照合して 1 つでも不可なら `invalid_params (toolsets: not available on this surface: vision_analyze)` で
  **本文を送らずに終了**する（実測: 隔離 :8766＋実 hermes で readonly 作成が 202 のままセッション未作成・
  `/runs` にも出ない／readonly スレッドの返信は1文字も届かない）。画像非対応モデルでは常にこれに当たる。
  `vision` を外して `web,search,session_search,todo` にし、reply/create の両経路の argv を pytest で固定。

- [x] **B123 (android) 通知の基準が端末時計で、時計がずれると完了通知が永久に止まる（継続モードで発見・N1）**:
  `finishedWatermark` は bridge の `finished_at`（bridge 時計）とだけ比較されるのに、OFF 中・OFF→ON の
  基準作りだけ `System.currentTimeMillis()` を使っていた。端末時計が進んでいると `since` が未来になり
  `GET /runs?finished_only=true&since=` が常に 0 件、watermark は max のみで自己回復しない
  （実測: 隔離 :8766 で newest finished_at より 0.001 秒先の since でも total=0）。
  基準を bridge の `finished_at` から作る純関数（`maxFinishedAt` / `offlineBaseline`）に統一し、
  取れない時は `baselineSet=false` で次の観測に基準合わせを任せる。JUnit 6件追加。

- [x] **B124 (bridge・テスト追加) 並列 enqueue で「積んだ指示が消えない・二重に走らない」不変条件が無テスト（継続モードで発見・N2）**:
  `RunQueue` は `_thread_lock` と pump 内の原子的 pop（B76）で直列化されているが、既存の queue テストは
  逐次1〜2件のみ（test_queue.py 6本・test_queue_cancel_claim.py 3本）で、アプリの連打・リトライ・
  複数端末同時投入を固定するテストは **0本**だった。手動E2E（隔離 :8766 + 偽 hermes、3ms間隔で
  60件並列 POST /queue）では 202×60・dispatch 60/60・run_queue 0行・重複0 と健全だったが、
  この不変条件はコードを1行壊しても検出できない状態（B104/B118 と同じ穴）。
  `test_queue_concurrent_enqueue.py` を新規3件追加: 24本並列 enqueue の永続化/再起動復元、
  8本並列 pump の直列化（同一スレッドで in_flight が 1 を超えない）、実行中に積んだ24件の drain が
  ちょうど1回ずつ走ること。pump の thread lock を外す mutation で2本目が fail（in_flight=14）することを確認済み。

- [x] **B125 (bridge) 一覧の1ページ取得が全件列挙のコストを払う（継続モードで発見・性能）**:
  アプリは一覧更新のたびに `GET /api/v1/threads?limit=150&include_archived=true` を叩くが、
  各アダプタは全件（hermes 1347件の相関サブクエリ3本＋全 ThreadSummary 構築）を組み立ててから
  Python 側で並べ替えて150件に切っていた。実DBコピー（2750スレッド）実測: `limit=50` p50 **242.6ms** /
  `limit=150` p50 **241.1ms**。
  対応: フィルタ無し・アーカイブ込み・ピン留め無し・未解決の紐付け無し（B83/B90 が全列挙を要する）の
  時だけ、各アダプタの ORDER BY（更新の新しい順）に LIMIT を押し込む（`_can_limit_thread_list()`）。
  total は本文を読まない `count_threads()` の合計、並び順は従来と同じ (pinned, updated_at) 降順。
  修正後実測: `limit=50` **34.7ms**（7.0x）/ `limit=150` **97.9ms**（2.5x）。レスポンスは**バイト一致**
  （34778 / 104943 bytes）。隔離 :8766（DBコピー）E2E: `/threads?limit=150` **200 / 150件 / total=2750 /
  70.1ms**・更新降順・`?q=` は従来経路で 200。全列挙経路と items/total の一致を5通り（limit/offset）で固定する
  `test_thread_list_limit_pushdown.py` 7件を追加。

## 禁止事項（昨日の反省）

- ピン留め/スター/ラベル/メモ/スヌーズの拡張・新規メタデータ機能の追加
- 使われない設定画面項目の追加
- テスト未実行のコミット
- Play Store へのアップロード、署名キーの変更
- 実DB (`bridge/bridge_state.db`) への破壊的変更（バックアップは `bridge_state.db.bak-autoloop` に取る）
