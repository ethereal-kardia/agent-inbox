"""cycle 80 / B128: 一覧・件数系が「同じ DB 版なら行を読み直さない」契約を固定する。

背景（実DBコピー 2757スレッド・隔離 bench p50/10サンプル）:
  アプリは一覧更新のたびに `/threads`(limit=150) `/stats` `/labels` を叩く。
  どのリクエストも毎回新しい sqlite 接続でヘルメスの state.db（1GB・73k メッセージ）を
  読み直しており、DB が1バイトも変わっていない20秒周期のポーリングでも
  一覧だけで 19.7ms（`visible_message_count` の相関サブクエリ）を払っていた。
  行だけを DB 版（db と -wal の inode/mtime_ns/size）つきでメモ化した結果:
    /threads 39.5 → 13.9ms / /stats 18.3 → 8.3ms / /labels 15.5 → 6.7ms（実測）。

このファイルで固定する不変条件:
  1. 同じ版のまま2回叩いたら、2回目はソース DB を読み直さない（＝高速経路が生きている）
  2. DB が書き換わったら必ず読み直す（古い行を返さない）
  3. キャッシュ経由の応答は非キャッシュ経路と**バイト一致**（意味を変えない）
  4. 時間依存の値（status=running の120秒窓）はキャッシュで凍結されない
"""

import hashlib
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import adapters as A  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


def _insert_session(session_id, title, activity_at, ended_at=0, hidden=0, body="hello"):
    """セッション1件＋本文1件を実 DB へ書く（版が変わるのでキャッシュは無効化される）。"""
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, None, title, "/home/testuser", activity_at, activity_at - 10, None,
         1, ended_at, 0, 0, hidden, "note"),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "user", body, None, activity_at - 5, 1),
    )
    conn.commit()
    conn.close()


def _list(client, headers, **params):
    query = {"include_archived": "true", **{k: str(v) for k, v in params.items()}}
    r = client.get("/api/v1/threads", headers=headers, params=query)
    assert r.status_code == 200, r.text
    return r


@pytest.fixture(autouse=True)
def _clean_cache():
    A.clear_row_cache()
    yield
    A.clear_row_cache()


def test_second_list_request_does_not_reread_hermes_db(client, monkeypatch):
    """2回目の一覧はソース DB を読まない（キャッシュヒット）。

    メモ化を外すと `sqlite3.connect(hermes_state.db)` が毎回走るので落ちる。
    """
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(5):
        _insert_session(f"c{i}", f"Cached {i}", now - 500 + i)

    hermes_db = os.environ["HERMES_STATE_DB"]
    connects = []
    real_connect = sqlite3.connect

    def spy(*args, **kwargs):
        target = args[0] if args else kwargs.get("database", "")
        if hermes_db in str(target):
            connects.append(str(target))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", spy)

    _list(client, headers, limit=5)          # 1回目: 実 DB を読む（キャッシュを温める）
    assert connects, "1回目でソース DB を読んでいない（計測が壊れている）"

    connects.clear()
    body = _list(client, headers, limit=5)   # 2回目: 同じ版なので読まない
    assert connects == [], f"同じ DB 版なのに読み直している: {connects}"
    assert len(body.json()["items"]) == 5

    # stats / labels も同じ DB を読み直さない（1回目は温めるために読む）
    connects.clear()
    assert client.get("/api/v1/stats", headers=headers).status_code == 200
    assert connects, "stats の1回目でソース DB を読んでいない（計測が壊れている）"

    connects.clear()
    assert client.get("/api/v1/stats", headers=headers).status_code == 200
    assert client.get("/api/v1/labels", headers=headers).status_code == 200
    assert connects == [], f"件数系がソース DB を読み直している: {connects}"


def test_db_write_invalidates_cache(client):
    """本文が増えたら message_count も一覧に出る（古い行を返さない）。"""
    headers = _get_auth_headers(client)
    now = time.time()
    _insert_session("w1", "Write Test", now - 100, body="first")

    def message_count():
        body = _list(client, headers, limit=50).json()
        return {t["id"]: t["message_count"] for t in body["items"]}["hermes:w1"]

    assert message_count() == 1

    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("w1", "assistant", "second", None, now, 1),
    )
    conn.commit()
    conn.close()

    assert message_count() == 2, "DB が変わったのにキャッシュが古い行を返した"


def test_cached_response_is_byte_identical(client, monkeypatch):
    """キャッシュ経由の応答は非キャッシュ経路とバイト一致（items/total/並び順/フィールド不変）。"""
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(8):
        _insert_session(f"e{i}", f"Equal {i}", now - 300 + i * 3)

    urls = [
        ("/api/v1/threads", {"limit": "3", "include_archived": "true"}),
        ("/api/v1/threads", {"limit": "50", "include_archived": "true"}),
        ("/api/v1/threads", {"limit": "3", "offset": "2", "include_archived": "true"}),
        ("/api/v1/threads", {"q": "Equal", "limit": "50", "include_archived": "true"}),
        ("/api/v1/stats", None),
        ("/api/v1/labels", None),
    ]

    def snapshot():
        out = {}
        for url, params in urls:
            r = client.get(url, headers=headers, params=params)
            assert r.status_code == 200, (url, r.text)
            out[url] = hashlib.sha256(r.content).hexdigest()
        return out

    A.clear_row_cache()
    cold = snapshot()
    warm = snapshot()  # キャッシュヒット

    # 版を毎回変えて「必ずミスする」状態を作る
    real_version = A._db_version
    counter = {"n": 0}

    def always_new(path):
        counter["n"] += 1
        return ("nocache", counter["n"])

    monkeypatch.setattr(A, "_db_version", always_new)
    A.clear_row_cache()
    uncached = snapshot()

    assert cold == warm == uncached


def test_running_status_window_is_not_frozen(client, monkeypatch):
    """status=running の120秒判定は行のキャッシュに焼き付かない（時間で idle に落ちる）。"""
    headers = _get_auth_headers(client)
    now = time.time()
    # ended_at が無く、直近60秒に動いたセッション → "running"
    _insert_session("run1", "Running", now - 60, ended_at=None)

    def status_of(thread_id):
        body = _list(client, headers, limit=50).json()
        return {t["id"]: t["status"] for t in body["items"]}[thread_id]

    assert status_of("hermes:run1") == "running"

    class _Clock:
        """now だけ進んだ時計（他の属性は本物の time モジュールへ委譲）。"""

        def time(self):
            return now + 130

        def __getattr__(self, name):
            return getattr(time, name)

    monkeypatch.setattr(A, "time", _Clock())
    assert status_of("hermes:run1") == "idle", "キャッシュが status=running を凍結している"
