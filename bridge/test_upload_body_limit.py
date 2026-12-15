"""B182: アップロード本文を上限つきでストリーム読み出しする回帰テスト。

旧実装の `await request.body()` は上限超過のリクエストでも本文全体をメモリへ
読み込んでから 413 を返していた（実測: 25MB で 25.0MB 消費）。Content-Length が
上限を超える場合は1バイトも読まずに拒否し、長さ不明（chunked 等）の場合は
上限を超えた時点で読むのを止めることを固定する。
"""

import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import agent_inbox_bridge.main as bridge_main
import agent_inbox_bridge.uploads as uploads_mod
from test_bridge import _get_auth_headers, client  # noqa: F401


def _streaming_request(chunks, content_length=None):
    """ASGI receive で本文を chunk ごとに返し、実際に消費したバイト数を数える。"""
    state = {"index": 0, "delivered": 0}

    async def receive():
        idx = state["index"]
        if idx >= len(chunks):
            return {"type": "http.request", "body": b"", "more_body": False}
        body = chunks[idx]
        state["index"] += 1
        state["delivered"] += len(body)
        return {
            "type": "http.request",
            "body": body,
            "more_body": state["index"] < len(chunks),
        }

    headers = [(b"content-type", b"application/octet-stream")]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/uploads",
        "headers": headers,
        "query_string": b"",
    }
    return Request(scope, receive), state


def test_oversized_content_length_is_rejected_without_reading_body(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads_mod, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(tmp_path))
    req, state = _streaming_request([b"x" * 1024] * 5, content_length=5 * 1024)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(bridge_main.upload_file(req, x_filename="big.bin", _auth={}))

    assert exc.value.status_code == 413
    assert state["delivered"] == 0
    assert list(tmp_path.iterdir()) == []


def test_stream_without_content_length_stops_reading_at_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads_mod, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(tmp_path))
    req, state = _streaming_request([b"y" * 1024] * 10, content_length=None)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(bridge_main.upload_file(req, x_filename="big.bin", _auth={}))

    assert exc.value.status_code == 413
    # 上限 1024 を超えた 2 chunk 目で止まる（10KB 全部は読まない）
    assert state["delivered"] == 2048
    assert state["delivered"] < 10 * 1024
    assert list(tmp_path.iterdir()) == []


def test_spoofed_small_content_length_cannot_bypass_stream_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads_mod, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(tmp_path))
    # Content-Length は小さいが実際のストリームは上限超過
    req, state = _streaming_request([b"z" * 1024] * 4, content_length=10)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(bridge_main.upload_file(req, x_filename="big.bin", _auth={}))

    assert exc.value.status_code == 413
    assert state["delivered"] == 2048
    assert list(tmp_path.iterdir()) == []


def test_real_http_upload_ok_and_over_limit_413(client, tmp_path, monkeypatch):
    monkeypatch.setattr(uploads_mod, "MAX_UPLOAD_BYTES", 1024)
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(tmp_path))
    headers = _get_auth_headers(client)
    headers["X-Filename"] = "small.bin"

    ok = client.post("/api/v1/uploads", content=b"a" * 1024, headers=headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["size"] == 1024

    headers["X-Filename"] = "too-big.bin"
    too_big = client.post("/api/v1/uploads", content=b"b" * 1025, headers=headers)
    assert too_big.status_code == 413, too_big.text
    assert len([p for p in tmp_path.iterdir() if p.name.endswith(".bin")]) == 1
