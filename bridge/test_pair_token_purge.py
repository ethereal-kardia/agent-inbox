"""B179: 失効/使用済み pair_token の自動 purge。

実DBでは pair_tokens が 982 行（有効 0 行）まで溜まっていた。consume は
「used=0 かつ expires_at > now」しか受け付けないので、それ以外は死んだ行。
- StateStore.purge_pair_tokens() が used=1 / expires_at <= now だけを消す
- create_pair_token()（＝/api/v1/pair/create）も発行のたびに掃除する
- 未使用で有効なトークンは消えない・そのまま exchange できる
"""

import os
import sqlite3
import time

from agent_inbox_bridge.state_store import StateStore
from test_bridge import client  # noqa: F401


def _db():
    return os.environ["AGENT_INBOX_STATE_DB"]


def _insert(token: str, expires_at: float, used: int = 0) -> None:
    with sqlite3.connect(_db()) as conn:
        conn.execute(
            "INSERT INTO pair_tokens (token, expires_at, used) VALUES (?, ?, ?)",
            (token, expires_at, used),
        )


def _tokens() -> set[str]:
    with sqlite3.connect(_db()) as conn:
        return {row[0] for row in conn.execute("SELECT token FROM pair_tokens")}


def test_purge_keeps_live_unused_token_only():
    store = StateStore()
    now = time.time()
    _insert("b179-used", now + 300, used=1)
    _insert("b179-expired", now - 1, used=0)
    _insert("b179-live", now + 300, used=0)

    removed = store.purge_pair_tokens()

    assert removed >= 2
    tokens = _tokens()
    assert "b179-used" not in tokens
    assert "b179-expired" not in tokens
    assert "b179-live" in tokens

    # 有効なトークンは purge 後も exchange できる（consume が通る）
    assert store.consume_pair_token("b179-live") is True
    assert store.consume_pair_token("b179-live") is False
    store.purge_pair_tokens()
    assert "b179-live" not in _tokens()


def test_create_pair_token_purges_stale_rows():
    store = StateStore()
    now = time.time()
    _insert("b179-stale", now - 10, used=0)
    _insert("b179-stale-used", now + 300, used=1)

    token, _expires_iso = store.create_pair_token()

    tokens = _tokens()
    assert token in tokens
    assert "b179-stale" not in tokens
    assert "b179-stale-used" not in tokens
    assert store.consume_pair_token(token) is True


def test_pair_create_api_purges_stale_rows(client):  # noqa: F811
    StateStore()  # スキーマ初期化（このファイル単体実行でもテーブルを作る）
    now = time.time()
    _insert("b179-api-stale", now - 10, used=0)
    _insert("b179-api-used", now + 300, used=1)

    r = client.post("/api/v1/pair/create")

    assert r.status_code == 200
    assert r.json()["pair_token"] in _tokens()
    tokens = _tokens()
    assert "b179-api-stale" not in tokens
    assert "b179-api-used" not in tokens
