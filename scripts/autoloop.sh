#!/usr/bin/env bash
# autoloop.sh — Agent Inbox 12時間自律開発ドライバ
#
# 使い方:
#   bash scripts/autoloop.sh <hours>
#
# 1サイクル = 1項目。毎サイクル新しい hermes セッション(oneshot)を立てるので
# コンテキストは膨らまない。状態は .autoloop/ 配下のファイルだけに持つ。
# 停止: touch .autoloop/STOP   （現在のサイクルが終わり次第止まる）

set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOOP="$REPO/.autoloop"
PLAN="docs/AUTOLOOP_PLAN_20261212.md"
MODEL="${AUTOLOOP_MODEL:-deepseek-v4.1-flash}"
PROVIDER="${AUTOLOOP_PROVIDER:-opencode-go}"
HOURS="${1:-12}"
BUDGET_PER_CYCLE="${AUTOLOOP_BUDGET:-3300}"   # 55分/サイクル
MAX_NO_COMMIT=3                                # コミット無しが3連続で自動停止

mkdir -p "$LOOP"
DEADLINE=$(( $(date +%s) + HOURS*3600 ))
[ -f "$LOOP/deadline" ] && DEADLINE=$(cat "$LOOP/deadline")   # 既存の期限を尊重
echo "$DEADLINE" > "$LOOP/deadline"
echo "deadline=$(date -d "@$DEADLINE" '+%Y-%m-%d %H:%M ') model=$MODEL"

log() { printf '[%s] %s\n' "$(date '+%m-%d %H:%M:%S')" "$*" | tee -a "$LOOP/driver.log"; }

# 同じループの二重起動を防ぐ
exec 9>"$LOOP/.lock"
if ! flock -n 9; then
  log "ERROR: 既に autoloop が動いてる。中止"
  exit 1
fi

no_commit=0
while :; do
  [ -f "$LOOP/STOP" ] && { log "STOP ファイル検出。終了"; break; }
  [ "$(date +%s)" -ge "$DEADLINE" ] && { log "期限到達。終了"; break; }
  [ "$no_commit" -ge "$MAX_NO_COMMIT" ] && { log "コミット無しが${MAX_NO_COMMIT}連続。異常とみて停止"; break; }

  cycle=$(( $(cat "$LOOP/cycle" 2>/dev/null || echo 0) + 1 ))
  echo "$cycle" > "$LOOP/cycle"
  head_before=$(git -C "$REPO" rev-parse HEAD)

  next_item=""
  next_id=""
  while IFS= read -r line; do
    case "$line" in
      "- [ ] "*) ;;
      *) continue ;;
    esac
    item="${line#- \[ \] }"
    id=$(printf '%s' "$item" | grep -oE 'B[0-9]+' | head -1)
    if [ -n "$id" ] && [ -f "$LOOP/BLOCKED" ] && grep -qxF "$id" "$LOOP/BLOCKED"; then
      continue   # 前提が揃わず失敗した項目はスキップ
    fi
    next_item="$item"; next_id="$id"; break
  done < "$REPO/$PLAN"

  if [ -z "$next_item" ]; then
    # バックログ完走後は「検証・品質モード」で期限まで回す（新機能追加は禁止）
    next_item="**継続モード**: 明示バックログは完走済み。ミッション(N1通知/N2キュー/N3権限ポリシー)の範囲内で、
      実測にもとづく弱点を1つ自分で選んで直す。必ず (a)現状の実測値 (b)原因 (c)修正 (d)修正後の実測値 を残す。
      選べる種類は バグ修正 / テスト追加 / 性能改善 / セキュリティ / ドキュメント のみ。
      新しいUI機能・新しいメタデータ機能の追加は禁止。PROGRESS.md の直近サイクルと同じ作業の繰り返しも禁止。
      外部デバイス・実機・人手の操作が前提の作業は選ばない（このループは無人で走る）。"
    log "バックログ空 → 継続モードで cycle $cycle 開始"
  fi

  # 明示の優先項目: .autoloop/item.md があればそれだけを回す（速度改善モード等）
  if [ -s "$LOOP/item.md" ]; then
    next_item="$(cat "$LOOP/item.md")"
    next_id=""
    log "item.md を優先: $(echo "$next_item" | tr '\n' ' ' | cut -c1-90)"
  fi

  cat > "$LOOP/prompt.md" <<EOF
これは Agent Inbox の12時間自律開発ループ、サイクル ${cycle} だ。作業ディレクトリは ${REPO}。

最初に必ずこの2つを読む:
1. ${REPO}/${PLAN}（ミッション・絶対制約・ゲート・禁止事項）
2. ${REPO}/.autoloop/PROGRESS.md の末尾120行（前サイクルまでの実測と失敗）

今回やる項目はこれ1つだけ（他の項目に手を出さない）:
${next_item}

進め方:
- まず現行コードを読んで設計を決め、変更は最小限にする。推測でAPIやフラグを書かず、CLIの実フラグは --help で確認する。
- 実装したら、プランに書かれたゲートを全部実行する（pytest / service restart / health 200 / KotlinならJUnitとAPKビルド）。
- ゲートが通ったら ${PLAN} の該当行を [x] にし、.autoloop/PROGRESS.md に「変更点 / 実行した検証コマンドと実測値(テスト件数・HTTPコード・sha256等) / コミットハッシュ」を追記する。
- 1つのコミットにまとめ、日本語でなく英語のconventional commitメッセージにする。最後に git push origin main する。
- ゲートが通らない、または設計が成立しないと判断したら、git checkout -- . と git reset --hard ${head_before} で完全に戻し、PROGRESS.md に「不成立の理由」を書いて終了する。壊れたまま次に進むのは禁止。
- 実DB(bridge/bridge_state.db)を直接壊す操作は禁止。E2EはコピーしたDBで別ポート(:8766)を使う。
- アプリの起動や常駐プロセスの停止はしない。bridge の再起動だけ許可。

最後に、やったことを5行以内で報告して終了しろ。
EOF

  log "cycle $cycle 開始: $(echo "$next_item" | cut -c1-90)"
  timeout $((BUDGET_PER_CYCLE+600)) hermes chat \
    --query-file "$LOOP/prompt.md" --oneshot --quiet --yolo \
    -m "$MODEL" --provider "$PROVIDER" \
    --in "$REPO" --source tool \
    --run-budget "$BUDGET_PER_CYCLE" --max-turns 400 \
    > "$LOOP/cycle_${cycle}.log" 2>&1
  rc=$?

  head_after=$(git -C "$REPO" rev-parse HEAD)
  if [ "$head_before" = "$head_after" ]; then
    if [ -n "$next_id" ]; then
      echo "$next_id" >> "$LOOP/BLOCKED"
      log "cycle $cycle 終了 rc=$rc $next_id を BLOCKED に追加して次へ（前提が揃わない項目でループを止めない）"
      no_commit=0
    else
      no_commit=$((no_commit+1))
      log "cycle $cycle 終了 rc=$rc コミットなし (連続 $no_commit) — 詳細: $LOOP/cycle_${cycle}.log 末尾"
    fi
    tail -n 15 "$LOOP/cycle_${cycle}.log" >> "$LOOP/PROGRESS.md"
  else
    no_commit=0
    log "cycle $cycle 完了 rc=$rc $(git -C "$REPO" log -1 --format='%h %s')"
    git -C "$REPO" log -1 --format='- %h %s' >> "$LOOP/PROGRESS.md"
  fi
  sleep 20
done
echo "$(date '+%Y-%m-%d %H:%M') loop end" >> "$LOOP/driver.log"
