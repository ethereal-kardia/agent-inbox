"""cycle 105 / B152: JSON 応答の gzip 済み本文を内容ハッシュで使い回す。

アプリは20秒ごとに同じ一覧（105KB）、実行中は2.5秒ごとに詳細（135〜200KB）を取得する。
B131 で転送量は削ったが、サーバは毎回 compresslevel=6 で同じ本文を圧縮し直していた
（実測: 一覧の gzip 2.5ms / 詳細 200KB の gzip 6.7ms）。

固定する契約:
1. 同じ本文の2回目以降の gzip 応答は gzip.compress を呼ばない（内容ハッシュで再利用）。
2. 解凍後の本文は無圧縮応答とバイト一致（応答の意味を変えない）。
3. 本文が変われば（limit 変更・状態変更）新しい圧縮結果になる。
4. Accept-Encoding が gzip を含まない / q=0 の時は無圧縮。
5. キャッシュは件数上限で有界（古いものから追い出される）。
"""

import gzip
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import main as M  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _clear_gzip_cache():
    M.clear_gzip_body_cache()
    yield
    M.clear_gzip_body_cache()


def _seed_sessions(count: int = 12) -> None:
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    for i in range(count):
        at = now - 1000 + i
        conn.execute(
            "INSERT OR REPLACE INTO sessions "
            "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
            " message_count, ended_at, archived, pinned, hidden, last_activity_description)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                f"gz{i}", f"スレッド{i:02d} の長いタイトル", None, "/home/testuser",
                at, at - 10, None, 1, at, 0, 0, 0,
                "エージェントが長い日本語の抜粋を返している。" * 8,
            ),
        )
    conn.commit()
    conn.close()


def _list(client, headers, **params):
    q = {"limit": "150", "include_archived": "true", **params}
    return client.get("/api/v1/threads", headers=headers, params=q)


def test_second_gzip_request_reuses_compressed_body(client, monkeypatch):
    _seed_sessions()
    headers = _get_auth_headers(client)
    calls = {"n": 0}
    real = M.gzip.compress

    def spy(body, *a, **kw):
        calls["n"] += 1
        return real(body, *a, **kw)

    monkeypatch.setattr(M.gzip, "compress", spy)
    gz_headers = {**headers, "Accept-Encoding": "gzip"}
    first = _list(client, gz_headers)
    second = _list(client, gz_headers)
    assert first.status_code == 200 and second.status_code == 200
    assert first.headers["content-encoding"] == "gzip"
    assert second.headers["content-encoding"] == "gzip"
    # 本文が同じなので圧縮は1回だけ（gzip 2.5ms を毎回払わない）
    assert calls["n"] == 1
    assert first.content == second.content


def test_gzip_body_matches_identity_body_bytes(client):
    _seed_sessions()
    headers = _get_auth_headers(client)
    identity = _list(client, {**headers, "Accept-Encoding": "identity"})
    packed = _list(client, {**headers, "Accept-Encoding": "gzip"})
    assert identity.status_code == 200 and packed.status_code == 200
    assert "content-encoding" not in {k.lower() for k in identity.headers}
    assert packed.headers["content-encoding"] == "gzip"
    assert packed.content == identity.content
    assert "Accept-Encoding" in packed.headers.get("vary", "")


def test_changed_body_is_not_served_from_cache(client, monkeypatch):
    _seed_sessions()
    headers = _get_auth_headers(client)
    calls = {"n": 0}
    real = M.gzip.compress

    def spy(body, *a, **kw):
        calls["n"] += 1
        return real(body, *a, **kw)

    monkeypatch.setattr(M.gzip, "compress", spy)
    gz_headers = {**headers, "Accept-Encoding": "gzip"}
    a = _list(client, gz_headers)
    b = _list(client, gz_headers, limit="50")
    assert calls["n"] == 2
    assert a.content != b.content


def test_no_gzip_when_not_accepted(client):
    _seed_sessions()
    headers = _get_auth_headers(client)
    plain = _list(client, {**headers, "Accept-Encoding": "identity"})
    assert "content-encoding" not in {k.lower() for k in plain.headers}
    from starlette.requests import Request

    refused = Request({"type": "http", "headers": [(b"accept-encoding", b"gzip;q=0")]})
    assert M._accepts_gzip(refused) is False


def test_cache_is_bounded(client, monkeypatch):
    _seed_sessions()
    headers = _get_auth_headers(client)
    gz_headers = {**headers, "Accept-Encoding": "gzip"}
    real = M.gzip.compress
    calls = {"n": 0}

    def spy(body, *a, **kw):
        calls["n"] += 1
        return real(body, *a, **kw)

    monkeypatch.setattr(M.gzip, "compress", spy)
    for limit in range(20, 40):
        r = _list(client, gz_headers, limit=str(limit))
        assert r.status_code == 200
        assert len(M._GZIP_BODY_CACHE) <= M._GZIP_BODY_CACHE_MAX
    assert calls["n"] >= 20
    assert len(M._GZIP_BODY_CACHE) == M._GZIP_BODY_CACHE_MAX


def test_detail_and_messages_also_reuse_gzip(client, monkeypatch):
    _seed_sessions(4)
    headers = _get_auth_headers(client)
    # 詳細・messages が 1KB を超えるよう本文を足す
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ("gz0", "assistant", "長い応答です。" * 400, None, time.time(), 1),
    )
    conn.commit()
    conn.close()
    gz_headers = {**headers, "Accept-Encoding": "gzip"}
    calls = {"n": 0}
    real = M.gzip.compress

    def spy(body, *a, **kw):
        calls["n"] += 1
        return real(body, *a, **kw)

    monkeypatch.setattr(M.gzip, "compress", spy)
    for _ in range(2):
        d = client.get("/api/v1/threads/hermes:gz0", headers=gz_headers)
        m = client.get("/api/v1/threads/hermes:gz0/messages?limit=50", headers=gz_headers)
        assert d.status_code == 200 and m.status_code == 200
        assert d.headers["content-encoding"] == "gzip"
        assert m.headers["content-encoding"] == "gzip"
    # 詳細1種 + messages1種 = 2回だけ圧縮
    assert calls["n"] == 2
