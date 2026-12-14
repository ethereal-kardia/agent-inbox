"""B131: GET /threads（と他の JSON）を gzip で返す経路の回帰テスト。

背景（実DB・ライブ :8765 実測 2026-12-14）:
- アプリは20秒ごとに `GET /api/v1/threads?limit=150&include_archived=true` を叩き、
  106,061 バイトを受け取っていた（150件・日本語のタイトル/抜粋入り）。
- サーバ側の処理は 13ms まで落ちているので、体感を決めるのは回線ごしの転送量。
  同じ本文を gzip にすると 28.7KB（3.7x）。gzip 化コストは p50 1.71ms（level 6）。

固定する契約:
1. `Accept-Encoding: gzip` を送るクライアント（OkHttp は既定で送る）には
   `Content-Encoding: gzip` で返し、**解凍した本文は無圧縮の本文とバイト一致**する。
2. `Accept-Encoding` を送らないクライアントには従来どおり無圧縮を返す（意味を変えない）。
3. 小さい JSON（1024 バイト未満）は圧縮しない（ヘッダだけ増やして得が無い）。
4. JSON 以外（/pair の HTML・APK/アップロード等のバイナリ）は圧縮しない。
"""

import gzip
import json
import os
import sqlite3
import time

import pytest

from test_bridge import _get_auth_headers, client  # noqa: F401


def _seed_many_sessions(count: int = 40) -> None:
    """一覧が 1KiB を超えるよう、日本語タイトル/抜粋付きのセッションを積む。"""
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    for i in range(count):
        activity_at = now - 5000 + i
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
            " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"gzip{i}",
                f"スレッド{i:02d} の長いタイトル（日本語の一覧ペイロード）",
                None,
                "/home/testuser/workspace/agent-inbox",
                activity_at,
                activity_at - 10,
                None,
                3,
                activity_at,
                0,
                0,
                0,
                "エージェントが長い日本語の抜粋を返している。この行が一覧ペイロードの大半を占める。"
                * 2,
            ),
        )
    conn.commit()
    conn.close()


def _list(client, headers):
    return client.get(
        "/api/v1/threads",
        headers=headers,
        params={"limit": "150", "include_archived": "true"},
    )


def test_gzip_list_decodes_to_the_identity_body(client):
    """① gzip 応答の解凍後本文は無圧縮応答とバイト一致（意味を変えない）。"""
    _seed_many_sessions()
    headers = _get_auth_headers(client)

    identity = _list(client, {**headers, "Accept-Encoding": "identity"})
    assert identity.status_code == 200
    assert "content-encoding" not in {k.lower() for k in identity.headers}, identity.headers
    assert len(identity.content) > 1024, len(identity.content)

    packed = _list(client, {**headers, "Accept-Encoding": "gzip"})
    assert packed.status_code == 200
    assert packed.headers["content-encoding"] == "gzip"
    # gzip を解凍した本文は無圧縮と完全一致（items/total/並び順/全フィールド）
    assert packed.content == identity.content
    # 転送量は減っている（この時点で content-length は圧縮後のサイズ）
    assert int(packed.headers["content-length"]) < len(identity.content)
    assert "accept-encoding" in packed.headers.get("vary", "").lower()


def test_no_accept_encoding_keeps_identity_bytes(client):
    """② Accept-Encoding を送らないクライアント（旧アプリ・curl）は従来どおり。"""
    _seed_many_sessions()
    headers = _get_auth_headers(client)
    r = client.get(
        "/api/v1/threads",
        headers={**headers, "Accept-Encoding": "identity"},
        params={"limit": "150", "include_archived": "true"},
    )
    assert r.status_code == 200
    assert "content-encoding" not in {k.lower() for k in r.headers}
    assert json.loads(r.content)["total"] >= 40


def test_small_json_is_not_compressed(client):
    """③ 1024 バイト未満の JSON は圧縮しない（minimum_size）。"""
    headers = {**_get_auth_headers(client), "Accept-Encoding": "gzip"}
    r = client.get("/api/v1/labels", headers=headers)
    assert r.status_code == 200
    assert len(r.content) < 1024
    assert "content-encoding" not in {k.lower() for k in r.headers}


def test_html_and_binary_responses_are_not_compressed(client):
    """④ JSON 以外（/pair の HTML）は転送量の利得が無いので除外する。"""
    r = client.get("/pair", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "content-encoding" not in {k.lower() for k in r.headers}


def test_gzip_repeated_requests_stay_consistent(client):
    """⑤ 何度叩いても解凍後本文が同じ（圧縮器の状態がリクエスト間で漏れない）。"""
    _seed_many_sessions()
    headers = {**_get_auth_headers(client), "Accept-Encoding": "gzip"}
    bodies = set()
    for _ in range(3):
        r = client.get(
            "/api/v1/threads",
            headers=headers,
            params={"limit": "150", "include_archived": "true"},
        )
        assert r.status_code == 200
        assert r.headers["content-encoding"] == "gzip"
        bodies.add(r.content)
    assert len(bodies) == 1
