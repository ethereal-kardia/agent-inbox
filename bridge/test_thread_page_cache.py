"""cycle 84 / B132: 一覧1ページ分の組み立て（`get_threads(ids=...)`）も DB 版つきで使い回す。

背景（実DBスナップショット・2026-12-14 実測 / 隔離 :8766 vs :8767・同一DB・p50/12）:
  アプリは20秒ごとに `GET /threads?limit=150&include_archived=true` を叩く。この経路は
  B125/B127 で「1ページ分だけ読む」ようになったが、ページに残った ~150 件の
  ThreadSummary（タイトル組み立て・ISO 時刻化・pydantic 検証、opencode は `part` の
  ROW_NUMBER + JSON 集計 SQL も）を **毎回作り直していた**。B130 は全件列挙
  （`get_threads()`）だけをキャッシュしており、ids 経路は対象外だった。
    limit=150 9.81ms → 6.01ms / limit=200 21.88ms → 6.80ms / offset=50 22.05ms → 6.44ms。

このファイルで固定する不変条件:
  1. 同じ DB 版のまま2回叩いたら、2回目はモデルを組み立て直さない（ids 経路のキャッシュヒット）
  2. DB が変わったら作り直す（新しいスレッドが1ページ目に出る）
  3. 時間依存の hermes `status` はキャッシュで凍結されない
  4. limit が違えば別エントリ（ids をキーにしている）＝ページ内容が混ざらない
  5. キャッシュ経由と再構築経由の応答がバイト一致（レスポンスの意味を変えない）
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


def _insert_session(session_id, title, activity_at, ended_at=None, body="hello"):
    """セッション1件＋本文1件を実 DB へ書く（版が変わるのでキャッシュは無効化される）。"""
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, None, title, "/home/testuser", activity_at, activity_at - 10, None,
         1, ended_at, 0, 0, 0, "note"),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "user", body, None, activity_at - 5, 1),
    )
    conn.commit()
    conn.close()


@pytest.fixture(autouse=True)
def _clean_thread_cache():
    A.clear_thread_cache()
    yield
    A.clear_thread_cache()


def test_page_list_second_request_does_not_rebuild_summaries(client, monkeypatch):
    """1ページ分（ids 経路）の2回目は行→モデル変換をやり直さない。

    キャッシュを外すと2回目も `_hermes_thread_from_row` がページ件数ぶん呼ばれて落ちる。
    """
    now = time.time()
    for i in range(6):
        _insert_session(f"page{i}", f"Paged {i}", now - 400 + i, ended_at=now - 300)

    calls = {"hermes": 0, "agy": 0}
    real_hermes = A._hermes_thread_from_row
    real_agy = A.AgyAdapter._get_threads_uncached

    def spy_hermes(row, at):
        calls["hermes"] += 1
        return real_hermes(row, at)

    def spy_agy(db_path, limit, ids):
        calls["agy"] += 1
        return real_agy(db_path, limit, ids)

    monkeypatch.setattr(A, "_hermes_thread_from_row", spy_hermes)
    monkeypatch.setattr(A.AgyAdapter, "_get_threads_uncached", staticmethod(spy_agy))

    headers = _get_auth_headers(client)
    params = {"include_archived": "true", "limit": "150"}

    first = client.get("/api/v1/threads", headers=headers, params=params)
    assert first.status_code == 200, first.text
    built = dict(calls)
    assert built["hermes"] > 0  # 初回はページに残った行を組み立てる
    assert built["agy"] > 0

    second = client.get("/api/v1/threads", headers=headers, params=params)
    assert second.status_code == 200, second.text
    assert calls == built, "2回目の一覧がページ分のモデルを組み立て直している"
    assert second.content == first.content

    # 3回目も増えない（ヒット経路が安定している）
    third = client.get("/api/v1/threads", headers=headers, params=params)
    assert calls == built
    assert third.content == first.content


def test_page_list_cache_invalidated_by_db_change(client):
    """DB が書き換わったら1ページ目のキャッシュが無効化される（新しいスレッドが出る）。"""
    headers = _get_auth_headers(client)
    params = {"include_archived": "true", "limit": "10"}

    before = client.get("/api/v1/threads", headers=headers, params=params)
    assert before.status_code == 200
    assert "hermes:page-new" not in {t["id"] for t in before.json()["items"]}

    _insert_session("page-new", "Brand New Page Thread", time.time(), ended_at=time.time())

    after = client.get("/api/v1/threads", headers=headers, params=params)
    assert after.status_code == 200
    assert "hermes:page-new" in {t["id"] for t in after.json()["items"]}


def test_page_list_status_not_frozen_by_cache(client, monkeypatch):
    """ids 経路でも hermes の status（未終了＋直近120秒で running）は凍結されない。"""
    now = time.time()
    _insert_session("page-live", "Page Live Session", now - 30, ended_at=None)

    headers = _get_auth_headers(client)
    params = {"include_archived": "true", "limit": "20"}

    monkeypatch.setattr(A.time, "time", lambda: now)
    first = client.get("/api/v1/threads", headers=headers, params=params)
    assert first.status_code == 200
    first_status = {t["id"]: t["status"] for t in first.json()["items"]}
    assert first_status["hermes:page-live"] == "running"

    # DB は触らない（版は同じ）まま 200 秒進める
    monkeypatch.setattr(A.time, "time", lambda: now + 200)
    second = client.get("/api/v1/threads", headers=headers, params=params)
    assert second.status_code == 200
    second_status = {t["id"]: t["status"] for t in second.json()["items"]}
    assert second_status["hermes:page-live"] == "idle"


def test_page_cache_keyed_by_ids_does_not_mix_pages(client):
    """limit が違えば別エントリ（ids がキー）。各ページの応答が再構築経路と一致する。"""
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(8):
        _insert_session(f"mix{i}", f"Mixed {i}", now - 900 + i, ended_at=now - 800)

    snapshots = {}
    for params in (
        {"include_archived": "true", "limit": "3"},
        {"include_archived": "true", "limit": "5"},
        {"include_archived": "true", "limit": "3"},
        {"include_archived": "true", "limit": "5", "offset": "2"},
    ):
        key = tuple(sorted(params.items()))
        if key in snapshots:
            continue
        A.clear_thread_cache()
        cold = client.get("/api/v1/threads", headers=headers, params=params)
        assert cold.status_code == 200
        snapshots[key] = (cold.content, cold.json())

    for params in (
        {"include_archived": "true", "limit": "3"},
        {"include_archived": "true", "limit": "5"},
        {"include_archived": "true", "limit": "5", "offset": "2"},
    ):
        warm = client.get("/api/v1/threads", headers=headers, params=params)
        key = tuple(sorted(params.items()))
        cold_content, cold_json = snapshots[key]
        assert warm.content == cold_content, f"{params} のページ内容がキャッシュでずれた"
        assert warm.json()["items"] == cold_json["items"]
        assert warm.json()["total"] == cold_json["total"]


def test_opencode_page_ids_cached(tmp_path, monkeypatch):
    """opencode の ids 経路も2回目は `message`/`part` の集計をやり直さない。"""
    db_path = tmp_path / "opencode.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE session (id TEXT PRIMARY KEY, title TEXT, directory TEXT,"
        " parent_id TEXT, time_created INTEGER, time_updated INTEGER, time_archived INTEGER)"
    )
    conn.execute("CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, data TEXT)")
    conn.execute(
        "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT,"
        " data TEXT, time_created INTEGER)"
    )
    now_ms = int(time.time() * 1000)
    conn.execute("INSERT INTO session VALUES ('s1', 'OpenCode One', '/tmp/ws', NULL, ?, ?, NULL)",
                 (now_ms - 5000, now_ms))
    conn.execute("INSERT INTO message VALUES ('m1', 's1', ?)",
                 ('{"role": "assistant"}',))
    conn.execute("INSERT INTO part VALUES ('p1', 'm1', 's1', ?, ?)",
                 ('{"type": "text", "text": "hello from opencode"}', now_ms))
    conn.commit()
    conn.close()
    monkeypatch.setenv("OPENCODE_DB", str(db_path))
    A.clear_thread_cache()

    calls = {"n": 0}
    real = A.OpenCodeAdapter._threads_from_rows

    def spy(conn_, rows):
        calls["n"] += 1
        return real(conn_, rows)

    monkeypatch.setattr(A.OpenCodeAdapter, "_threads_from_rows", staticmethod(spy))

    first = A.OpenCodeAdapter.get_threads(ids=["s1"])
    assert [t.id for t in first] == ["opencode:s1"]
    assert first[0].message_count == 1
    built = calls["n"]
    assert built == 1

    second = A.OpenCodeAdapter.get_threads(ids=["s1"])
    assert calls["n"] == built, "ids 経路のキャッシュが効いていない"
    assert second[0].model_dump() == first[0].model_dump()
