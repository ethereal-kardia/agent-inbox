"""B189: JSON 系エンドポイントのリクエスト本文サイズ上限（DoS 対策）。

B182 でアップロード（`/api/v1/uploads`）は 20MB 上限つきでストリーム読みする
ようにしたが、それ以外の JSON エンドポイント（`/reply` `/queue` `/threads`
`/state` など）は本文サイズが無制限だった。FastAPI はハンドラを呼ぶ前に本文を
全部読み、JSON をパースしてメモリへ展開するため、巨大な本文 1 本で bridge の
RSS が膨らむ（実測: 隔離 :8766 の実DBコピーへ 5MiB の `/queue` POST →
202 で受理され、RSS 78.0MB → ピーク 108.2MB (+29.5MB)、
bridge_state.db も 5,144,576 バイト肥大）。

対策: `/api/v1/uploads` 以外の書き込みメソッドで本文が `MAX_JSON_BODY_BYTES` を
超えたら 413 を返す。`Content-Length` がある時は本文を読む前に即拒否し、
チャンク転送（Content-Length 無し）は上限+1 バイトまで読んで超過を検知したら
そこで打ち切る（上限を超える分はバッファしない）。上限内の本文は読み切って
アプリへそのまま渡す。

注: `receive()` の中で例外を投げて打ち切る方式は使えない。FastAPI は本文パース中の
例外を 400 "There was an error parsing the body" に変換してしまうため、
413 を返すにはミドルウェア側で読み切ってから応答する必要がある。
"""

import json

# 4 MiB: 通常のプロンプト/返信（数百 KB はまず無い）には十分な余裕があり、
# メモリを膨らませる巨大 JSON は弾ける値。
MAX_JSON_BODY_BYTES = 4 * 1024 * 1024
# アップロードは独自の上限（uploads.MAX_UPLOAD_BYTES = 20MB）つきストリーム読み。
EXEMPT_PATHS = frozenset({"/api/v1/uploads"})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


async def _send_413(send) -> None:
    body = json.dumps(
        {
            "detail": (
                f"Request body exceeds {MAX_JSON_BODY_BYTES // (1024 * 1024)}MB limit"
            )
        }
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class BodyLimitMiddleware:
    """本文サイズ上限の ASGI ミドルウェア（pure ASGI・レスポンスは JSON 413）。"""

    def __init__(
        self,
        app,
        max_bytes: int = MAX_JSON_BODY_BYTES,
        exempt_paths=frozenset(EXEMPT_PATHS),
    ):
        self.app = app
        self.max_bytes = int(max_bytes)
        self.exempt_paths = frozenset(exempt_paths)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        method = (scope.get("method") or "").upper()
        path = scope.get("path") or ""
        if method not in _BODY_METHODS or path in self.exempt_paths:
            return await self.app(scope, receive, send)

        headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
        raw_length = headers.get(b"content-length")
        if raw_length:
            try:
                if int(raw_length) > self.max_bytes:
                    # 本文を1バイトもアプリへ渡さない（読む前に拒否）
                    return await _send_413(send)
            except ValueError:
                pass

        # チャンク転送はここで数える。上限を超えたらそれ以上バッファせずに 413。
        chunks: list[bytes] = []
        received = 0
        pending: list[dict] = []
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                pending.append(message)
                break
            body = message.get("body") or b""
            received += len(body)
            if received > self.max_bytes:
                return await _send_413(send)
            if body:
                chunks.append(body)
            if not message.get("more_body"):
                break

        buffered = b"".join(chunks)
        queued: list[dict] = [
            {"type": "http.request", "body": buffered, "more_body": False},
            *pending,
        ]

        async def replay_receive():
            if queued:
                return queued.pop(0)
            return await receive()

        await self.app(scope, replay_receive, send)
