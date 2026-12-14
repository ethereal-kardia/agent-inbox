"""cycle 82 / B130: 全件列挙の ThreadSummary も「DB 版が同じ間は組み立て直さない」契約を固定する。

背景（実DBコピー 2760スレッド・2026-12-14 実測）:
  検索（`GET /threads?q=...`）はフィルタが本文に依存するため LIMIT 押し込みが効かず、
  `_load_raw_threads()`＝3アダプタの全件列挙を通る。B128 で SQL の結果「行」は
  DB 版つきでメモ化したが、行 → ThreadSummary の変換は毎回やり直していた:
    hermes 25.5ms（1356件）/ agy 11.2ms（1204件）/ opencode 51.1ms（200件・
    `message` の GROUP BY と `part` の JSON 集計 SQL を毎回実行）= 合計 90.2ms。
  組み立て済みモデルを DB 版つきで使い回した結果、warm 0.80ms（113x）。
  検索 1 リクエストは 232ms → 実測は PROGRESS.md 参照。

このファイルで固定する不変条件:
  1. 同じ版のまま2回呼んだら、2回目は ThreadSummary を組み立て直さない
     （hermes の行→モデル変換・agy/opencode の集計 SQL を呼ばない＝高速経路が生きている）
  2. DB が書き換わったら必ず組み立て直す（古いスレッド一覧を返さない）
  3. 時間依存の `status`（hermes の120秒窓）はキャッシュで凍結されない
  4. 呼び出し側が返り値のリストをいじってもキャッシュ本体を壊さない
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


def test_second_full_list_reuses_built_summaries(client, monkeypatch):
    """同じ DB 版の2回目は行→モデル変換をやり直さない（hermes / agy）。

    キャッシュを外すと `_hermes_thread_from_row` が2回目も件数ぶん呼ばれて落ちる。
    """
    now = time.time()
    for i in range(4):
        _insert_session(f"cache{i}", f"Cached {i}", now - 400 + i, ended_at=now - 300)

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

    first = A.HermesAdapter.get_threads()
    agy_first = A.AgyAdapter.get_threads()
    built_hermes = calls["hermes"]
    built_agy = calls["agy"]
    assert built_hermes == len(first) > 0
    assert built_agy == 1

    second = A.HermesAdapter.get_threads()
    agy_second = A.AgyAdapter.get_threads()
    # 2回目は組み立て直さない＝呼び出し回数が増えない（キャッシュヒット）
    assert calls["hermes"] == built_hermes
    assert calls["agy"] == built_agy
    # それでも中身は同じ（件数・ID順）
    assert [t.id for t in second] == [t.id for t in first]
    assert [t.id for t in agy_second] == [t.id for t in agy_first]


def test_search_endpoint_reuses_thread_summaries(client, monkeypatch):
    """`?q=` の2回目は全件列挙を組み立て直さない（検索のホットパス）。"""
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(3):
        _insert_session(f"search{i}", f"Searchable {i}", now - 200 + i, ended_at=now - 100)

    calls = {"n": 0}
    real = A._hermes_thread_from_row

    def spy(row, at):
        calls["n"] += 1
        return real(row, at)

    monkeypatch.setattr(A, "_hermes_thread_from_row", spy)

    params = {"q": "Searchable", "include_archived": "true", "limit": "150"}
    r1 = client.get("/api/v1/threads", headers=headers, params=params)
    assert r1.status_code == 200, r1.text
    first_calls = calls["n"]
    assert first_calls > 0

    r2 = client.get("/api/v1/threads", headers=headers, params=params)
    assert r2.status_code == 200, r2.text
    assert calls["n"] == first_calls, "2回目の検索が全件列挙を組み立て直している"
    assert r1.content == r2.content


def test_db_change_invalidates_thread_cache(client):
    """DB が書き換わったら新しいスレッドが一覧に出る（古い一覧を返さない）。"""
    headers = _get_auth_headers(client)
    params = {"include_archived": "true", "limit": "150"}

    before = client.get("/api/v1/threads", headers=headers, params=params)
    assert before.status_code == 200
    before_ids = {t["id"] for t in before.json()["items"]}
    assert "hermes:brand-new" not in before_ids

    _insert_session("brand-new", "Brand New Thread", time.time(), ended_at=time.time())

    after = client.get("/api/v1/threads", headers=headers, params=params)
    assert after.status_code == 200
    after_ids = {t["id"] for t in after.json()["items"]}
    assert "hermes:brand-new" in after_ids


def test_hermes_status_not_frozen_by_cache(client, monkeypatch):
    """hermes の status（未終了＋直近120秒で running）はキャッシュで凍結されない。

    実時間を monkeypatch して「DB は変わらないが 120 秒過ぎた」状況を作る。
    refresh を通さない実装にすると2回目も running のままになって落ちる。
    """
    now = time.time()
    _insert_session("live", "Live Session", now - 30, ended_at=None)

    monkeypatch.setattr(A.time, "time", lambda: now)
    first = {t.id: t for t in A.HermesAdapter.get_threads()}
    assert first["hermes:live"].status == "running"

    # DB は触らない（版は同じ）まま 200 秒進める
    monkeypatch.setattr(A.time, "time", lambda: now + 200)
    second = {t.id: t for t in A.HermesAdapter.get_threads()}
    assert second["hermes:live"].status == "idle"

    # 戻せばまた running（キャッシュは現在時刻で作り直される）
    monkeypatch.setattr(A.time, "time", lambda: now)
    third = {t.id: t for t in A.HermesAdapter.get_threads()}
    assert third["hermes:live"].status == "running"


def test_caller_mutation_does_not_poison_cache(client):
    """返り値のリストを呼び出し側がいじっても、次の呼び出しは全件を返す。

    キャッシュヒット経路の返り値をそのまま渡す実装だと、呼び出し側の
    del/extend がキャッシュ本体を壊して次回から欠けた一覧を返す。
    """
    now = time.time()
    for i in range(3):
        _insert_session(f"mut{i}", f"Mutable {i}", now - 60 + i, ended_at=now - 30)

    first = A.HermesAdapter.get_threads()
    total = len(first)
    assert total > 0
    A.HermesAdapter.get_threads()  # 2回目でキャッシュヒット経路に乗せる

    hit = A.HermesAdapter.get_threads()
    del hit[:]  # ヒット経路の返り値を空にしても…

    second = A.HermesAdapter.get_threads()
    assert len(second) == total  # キャッシュ本体は無傷
    assert [t.id for t in second] == [t.id for t in first]


def test_cached_and_uncached_response_bytes_match(client):
    """キャッシュ経由と再構築経由で応答がバイト一致する（意味を変えない）。"""
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(4):
        _insert_session(f"same{i}", f"Same {i}", now - 900 + i, ended_at=now - 800,
                        body=f"same body {i}")

    for params in (
        {"include_archived": "true", "limit": "150"},
        {"include_archived": "true", "limit": "50", "offset": "1"},
        {"q": "Same", "include_archived": "true", "limit": "150"},
    ):
        A.clear_thread_cache()
        cold = client.get("/api/v1/threads", headers=headers, params=params)
        warm = client.get("/api/v1/threads", headers=headers, params=params)
        A.clear_thread_cache()
        rebuilt = client.get("/api/v1/threads", headers=headers, params=params)
        assert cold.status_code == warm.status_code == rebuilt.status_code == 200
        digest = hashlib.sha256(cold.content).hexdigest()
        assert hashlib.sha256(warm.content).hexdigest() == digest
        assert hashlib.sha256(rebuilt.content).hexdigest() == digest
