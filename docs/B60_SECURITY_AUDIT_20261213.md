# B60 セキュリティ監査（認証必須エンドポイント棚卸し）

実施日: 2026-12-13 / 対象: `bridge/agent_inbox_bridge/main.py`（FastAPI, bind 0.0.0.0:8765）
自動固定テスト: `bridge/test_security_audit.py`（45件）

## 1. 棚卸しの方法（人手リストに頼らない）

ルート一覧は FastAPI の依存グラフから機械的に取り出し、
`authenticate_user` が依存に含まれるかで「認証必須 / 公開」を判定する。
`test_every_api_route_declares_auth_or_is_publicly_allowlisted` が
「公開許可リストに無いのに認証が無いルート」を1本でも検出したら落ちる
（＝今後の新規ルートにも自動で効く）。`test_auth_detector_actually_sees_dependencies`
で検出器自体が素通りしていないことも検査している。

- ルート総数: **43**（認証必須 36 / 公開 7）
- 未認証で 200 を返すルート: 下記 7 本のみ（すべて意図的）

| Method | Path | 認証 | 公開の理由 |
|---|---|---|---|
| GET | `/api/v1/health` | 公開 | 死活監視。秘密情報を返さない（ホスト名・件数・ディスク量のみ） |
| GET | `/api/v1/app/version` | 公開 | 未認証でAPK更新確認（配布用） |
| GET | `/api/v1/app/apk` | 公開 | 未認証でAPK配布 |
| POST | `/api/v1/pair/create` | 公開 | ペアリングトークン発行。**IP制限あり**（B60で追加） |
| POST | `/api/v1/pair/exchange` | 公開 | トークン→JWT交換。256bit単回使用トークン保持が前提 |
| POST | `/api/v1/pair/tailscale` | 公開 | Tailscale `whois` で所有者ログイン一致を検証 |
| GET | `/pair` | 公開 | ペアリングQRページ。**IP制限あり**（既存） |

認証必須 36 本（すべて `Depends(authenticate_user)` を依存グラフに持つ）:
`/threads`, `/threads/stale`, `/threads/{id}`, `/messages`, `/context`, `/export`,
`/state`(PATCH), `/reply`, `/cancel`, `/queue`(GET/POST/DELETE), `/run`, `/rewind`,
`/runs`, `/models`, `/workspaces`, `/workspaces/browse`, `/threads`(POST), `/threads/bulk-state`,
`/uploads`(GET/POST/cleanup), `/uploads/{filename}`(GET/DELETE), `/preferences`(GET/PUT),
`/search/rebuild`, `/labels`, `/labels/rename`, `/labels/{label}`, `/stats`,
`/backup/export`, `/backup/import`, `/devices`, `/devices/{id}`。

各ルートを**実際に未認証で叩いて401**になることも `test_protected_routes_reject_unauthenticated`
（31ケース）で固定した。

## 2. 今回見つけて直した穴

**`POST /api/v1/pair/create` が無制限公開だった（自己ペアリング経路）**

- 症状: bridge は `0.0.0.0:8765` で待ち受けている。LAN 内の任意ホストが
  `POST /api/v1/pair/create` → `pair_token` を受け取り、そのまま `POST /api/v1/pair/exchange`
  に投げると**正規JWT（＝全APIへのフルアクセス）が取れた**。`/pair` ページには
  Tailscale/loopback のIP制限があったのに、API 側の発行口が素通りだった。
- 修正: `/pair` と同じ `is_allowed_pair_ip()`（loopback + 100.64.0.0/10 + fd7a:115c:a1e0::/48 +
  TestClient）を `create_pair` に適用。範囲外は **403**。
- 影響: Android アプリは `/pair/create` を使っていない（`BridgeApiClient` は
  `/pair/exchange` と `/pair/tailscale` のみ）。LAN のブラウザからトークン発行していた
  手順があれば Tailscale 経由に変える必要がある（`/pair` ページは元から同じ制限）。

## 3. ペアリングトークンのTTL・失効（実HTTPで固定）

| 検査 | 実装 | テスト |
|---|---|---|
| TTL 300秒 | `create_pair_token`: `time.time() + 300` | `test_pair_token_ttl_is_300_seconds`（expires_at が 290–305秒先） |
| エントロピー | `secrets.token_urlsafe(32)` = 256bit / 43文字 | 同上（長さ>=43） |
| 単回使用 | `UPDATE ... WHERE used=0` の rowcount==1 | `test_pair_token_single_use`（2回目は401） |
| 期限切れ | `expires_at > now` を WHERE に含む | `test_expired_pair_token_is_rejected` |
| 未知/空トークン | − | `test_unknown_and_malformed_pair_token_rejected` |
| JWT 改ざん | HS256 署名検証 | `test_tampered_jwt_rejected` |
| JWT 期限切れ | `jwt.decode` の exp | `test_expired_jwt_rejected` |
| 端末失効 | `paired_devices.revoked_at` を `validate_jwt` が確認 | `test_revoked_device_jwt_rejected` |
| 未登録 jti | `paired_devices` に無い jti は拒否 | `test_jwt_without_registered_device_rejected` |

## 4. コマンドインジェクション（query-file 経由）

dispatch は `shell=True` を使わず、`subprocess.Popen(list)` + `--query-file <mkstemp>`。
本文は一時ファイルへ**そのまま**書かれ、argv は配列なのでシェル解釈されない。
`test_dispatch_does_not_shell_interpret_message` が
`$(touch …)` / バッククォート / `;` / `|` を含む本文を流し、
(a) 偽 hermes が受け取った本文が1バイトも変わらない（`strip()` のみ）
(b) マーカーファイルが作られない ことを固定。
`test_agy_print_argument_is_not_wrapped_in_shell` は agy の `--print=<body>` が
1引数のまま渡ることを固定。

`grep shell=True` は `adapters.py` に 0件。クエリファイルのパスは
`tempfile.mkstemp()` 生成でユーザー入力由来ではない（パス注入不可）。

## 5. 残リスク（今回は変更せず記録のみ）

1. **JWT TTL が365日**（`generate_jwt`: `exp = now + 365*24*3600`）。失効は端末単位の
   `DELETE /devices/{id}` で可能なので運用でカバー。短命化＋リフレッシュは別項目。
2. **`pair_tokens` が自動purgeされない**（実DBで331行）。失効済み行が溜まるだけで
   認証には影響しないが、掃除APIが無い。
3. **CORS `allow_origins=["*"]`**。Bearer をヘッダで送る設計なので Cookie 窃取型の
   被害は出ないが、ブラウザからの到達性は開いている。
4. `/api/v1/health` がホスト名・件数・ディスク量を未認証で返す（機微情報ではないと判断）。

## 6. 検証結果

- `cd bridge && .venv/bin/python3 -m pytest -q` → **190 passed**（ベースライン145 + 新規45）
- `systemctl --user restart agent-inbox-bridge` → active、
  `GET /api/v1/health` → **200**
- 実サービス実測（loopback）: `POST /pair/create` → **200**（許可IP）/ `GET /pair` → **200** /
  `GET /threads` 未認証 → **401** / `GET /uploads` 未認証 → **401**
- 実DB非破壊: `thread_states` 321行 / `run_queue` 0行（不変）。
  `pair_tokens` は検証で1行増（330→331、失効トークンなので無害）。
