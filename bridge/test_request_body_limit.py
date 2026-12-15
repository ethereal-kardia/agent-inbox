"""B189: JSON 系エンドポイントの本文サイズ上限（413）を固定する。

実測（修正前、隔離 :8766・実DBコピー）: 5MiB の `/queue` POST が 202 で受理され、
bridge RSS 78.0MB → ピーク 108.2MB (+29.5MB)、bridge_state.db も +5,144,576 bytes。
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.body_limit import MAX_JSON_BODY_BYTES  # noqa: E402


def _big_json(extra_bytes: int = 4096) -> dict:
    """上限を確実に超える message 1件（JSON 全体で MAX+ になる）。"""
    return {"message": "x" * (MAX_JSON_BODY_BYTES + extra_bytes)}


def test_oversized_json_body_rejected_with_413(client):
    headers = _get_auth_headers(client)
    body = json.dumps(_big_json())
    r = client.post(
        "/api/v1/threads/hermes:h1/queue",
        headers={**headers, "Content-Type": "application/json"},
        content=body.encode("utf-8"),
    )
    assert r.status_code == 413
    assert "exceeds" in r.json()["detail"]
    # キューには何も入っていない（本文はハンドラに届いていない）
    q = client.get("/api/v1/threads/hermes:h1/queue", headers=headers)
    assert q.status_code == 200
    assert q.json()["total"] == 0 and q.json()["items"] == []


def test_oversized_chunked_body_rejected_without_content_length(client):
    """Content-Length が無いチャンク転送でも受信バイト数で 413 に打ち切る。"""
    headers = _get_auth_headers(client)

    def gen():
        chunk = b'{"message":"' + b"y" * (1024 * 1024)
        for _ in range(6):  # 計 6MB+ > 4MB
            yield chunk
        yield b'"}'

    r = client.post(
        "/api/v1/threads/hermes:h1/queue",
        headers={**headers, "Content-Type": "application/json"},
        content=gen(),
    )
    assert r.status_code == 413
    q = client.get("/api/v1/threads/hermes:h1/queue", headers=headers)
    assert q.json()["total"] == 0


def test_small_json_body_still_reaches_handler(client):
    """上限内の本文は従来どおりルーティングされる（404 はハンドラ到達の証拠）。"""
    headers = _get_auth_headers(client)
    r = client.post(
        "/api/v1/threads/hermes:nope/queue",
        headers=headers,
        json={"message": "ok"},
    )
    assert r.status_code == 404


def test_exactly_at_limit_is_allowed(client):
    """境界ちょうどは通す（比較は > のみ）。"""
    headers = _get_auth_headers(client)
    prefix = '{"message":"'
    suffix = '"}'
    fill = MAX_JSON_BODY_BYTES - len(prefix) - len(suffix)
    body = (prefix + "z" * fill + suffix).encode("utf-8")
    assert len(body) == MAX_JSON_BODY_BYTES
    r = client.post(
        "/api/v1/threads/hermes:nope/queue",
        headers={**headers, "Content-Type": "application/json"},
        content=body,
    )
    assert r.status_code == 404  # 413 ではない＝上限超えの拒否に当たっていない


def test_uploads_path_is_exempt_from_json_limit(client):
    """アップロードは独自の 20MB 上限つきストリーム読みなのでここでは弾かない。"""
    headers = _get_auth_headers(client)
    r = client.post(
        "/api/v1/uploads",
        headers={**headers, "Content-Type": "application/octet-stream", "X-Filename": "big.bin"},
        content=b"a" * (MAX_JSON_BODY_BYTES + 1024),
    )
    # 上限(4MB)を超えているが 413 にはならず、アップロード側の処理に到達する
    assert r.status_code == 200
    assert r.json()["size"] == MAX_JSON_BODY_BYTES + 1024
