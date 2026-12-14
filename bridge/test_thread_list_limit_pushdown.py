"""継続モード(cycle 78 / B125): 一覧1ページ分しか要らない時に LIMIT を押し込む。

背景（実DBコピー・2749スレッドで実測）:
  `GET /api/v1/threads?limit=150&include_archived=true` はアプリが一覧更新のたびに叩くが、
  以前は各アダプタが全件（hermes 1347件ぶんの相関サブクエリ3本＋全 ThreadSummary 構築）を
  組み立ててから Python 側で並べ替えて50〜150件に切っていた（p50 198ms）。
  LIMIT をアダプタの ORDER BY に押し込むと p50 74ms になる（2.7x）。

契約（このファイルで固定する）:
  - フィルタ無し・アーカイブ込み・ピン留め無し・紐付け未解決無し の時だけ押し込む
  - 押し込んでも 返る items / total は全列挙経路と完全一致
  - ピン留め（並び順の第一キー）・フィルタ・未解決の紐付け（B83/B90）がある時は全列挙
  - 全列挙経路でだけ走る紐付けの副作用は、押し込み経路では起こさない
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import main  # noqa: E402
from agent_inbox_bridge import main as bridge_main  # noqa: E402
from agent_inbox_bridge.adapters import (  # noqa: E402
    AgyAdapter,
    HermesAdapter,
    OpenCodeAdapter,
    ReplyDispatcher,
)
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _isolate_created_runs():
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
    yield
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()


def _insert_session(session_id, title, activity_at, hidden=0):
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, None, title, "/home/testuser", activity_at, activity_at - 10, None,
         1, activity_at, 0, 0, hidden, "note"),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "user", "hello " + session_id, None, activity_at - 5, 1),
    )
    conn.commit()
    conn.close()


def _record_limits(monkeypatch):
    """3アダプタの get_threads に渡された (limit, ids) を記録する（挙動はそのまま）。"""
    calls = []

    def wrap(adapter, name):
        original = adapter.get_threads

        def wrapper(limit=None, ids=None):
            calls.append((name, limit, ids))
            return original(limit, ids)

        monkeypatch.setattr(adapter, "get_threads", staticmethod(wrapper))

    wrap(HermesAdapter, "hermes")
    wrap(AgyAdapter, "agy")
    wrap(OpenCodeAdapter, "opencode")
    return calls


def _list(client, headers, **params):
    query = {"include_archived": "true", **{k: str(v) for k, v in params.items()}}
    r = client.get("/api/v1/threads", headers=headers, params=query)
    assert r.status_code == 200, r.text
    return r.json()


def test_list_builds_only_the_rows_that_fit_the_page(client, monkeypatch):
    """B127: ページに残らない行の ThreadSummary は組み立てない。

    旧実装は各アダプタに limit=2 を投げ、3アダプタ×2件を組み立ててから切っていた。
    今は「各アダプタで時刻だけの上位2件 → 全体2位でカットオフ → 残った行だけ本構築」。
    """
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(4):
        _insert_session(f"p{i}", f"Pinned {i}", now - 900 + i)

    calls = _record_limits(monkeypatch)
    body = _list(client, headers, limit=2)

    assert calls, "アダプタが呼ばれていない"
    # 盲目的な「全件」構築はしない（limit=None の全列挙はフィルタ時だけ）
    assert all(limit is None for _, limit, _ids in calls), calls
    # 本構築はカットオフ以上の ids だけ（page 件以下。同時刻の同着があれば page を超えうる）
    assert all(ids is not None for _, _limit, ids in calls), calls
    assert sum(len(ids) for _, _, ids in calls) == 2, calls
    assert len(body["items"]) == 2
    assert body["limit"] == 2 and body["offset"] == 0
    # total は全件数（ページに切った件数ではない）
    assert body["total"] >= 5


def test_limited_list_matches_full_enumeration(client, monkeypatch):
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(6):
        _insert_session(f"m{i}", f"Mid {i}", now - 1200 + i * 5)

    for limit, offset in [(1, 0), (3, 0), (3, 2), (5, 3), (50, 0)]:
        limited = _list(client, headers, limit=limit, offset=offset)

        real = bridge_main._can_limit_thread_list
        monkeypatch.setattr(bridge_main, "_can_limit_thread_list", lambda **kw: False)
        full = _list(client, headers, limit=limit, offset=offset)
        monkeypatch.setattr(bridge_main, "_can_limit_thread_list", real)

        assert [i["id"] for i in limited["items"]] == [i["id"] for i in full["items"]], (limit, offset)
        assert limited["total"] == full["total"], (limit, offset)


def test_pinned_state_forces_full_enumeration(client, monkeypatch):
    """pinned は並び順の第一キー。ページ外のピンを取り落とさないため全列挙に落とす。"""
    headers = _get_auth_headers(client)
    now = time.time()
    for i in range(4):
        _insert_session(f"q{i}", f"Queued {i}", now - 2000 + i)

    # 一番古いスレッドをピン留めする（押し込みでは先頭ページに現れない位置）
    pinned_id = "hermes:q0"
    r = client.patch(f"/api/v1/threads/{pinned_id}/state", headers=headers, json={"pinned": True})
    assert r.status_code == 200, r.text

    calls = _record_limits(monkeypatch)
    body = _list(client, headers, limit=1)

    assert all(limit is None for _, limit, _ids in calls), calls
    assert body["items"][0]["id"] == pinned_id


def test_filter_forces_full_enumeration(client, monkeypatch):
    headers = _get_auth_headers(client)
    calls = _record_limits(monkeypatch)
    body = _list(client, headers, limit=5, q="Hermes Task")

    assert all(limit is None for _, limit, _ids in calls), calls
    assert any(t["id"] == "hermes:h1" for t in body["items"])


def test_default_call_without_archived_forces_full_enumeration(client, monkeypatch):
    """アーカイブ除外が既定なので、押し込みは include_archived=true の時だけ。"""
    headers = _get_auth_headers(client)
    calls = _record_limits(monkeypatch)
    r = client.get("/api/v1/threads", headers=headers, params={"limit": "5"})
    assert r.status_code == 200
    assert all(limit is None for _, limit, _ids in calls), calls


def test_pending_policy_forces_full_enumeration_and_binds(client, monkeypatch):
    """B83 の紐付けは全列挙が前提。押し込み経路では副作用を起こさず、全列挙に落とす。"""
    headers = _get_auth_headers(client)
    _insert_session("fresh", "Fresh Task", time.time())
    main.get_state_store().add_pending_exec_policy("hermes", "", "readonly")

    calls = _record_limits(monkeypatch)
    body = _list(client, headers, limit=5)

    assert all(limit is None for _, limit, _ids in calls), calls
    assert main.get_state_store().list_pending_exec_policies() == []
    bound = {t["id"]: t for t in body["items"]}
    assert bound["hermes:fresh"]["exec_policy"] == "readonly"


def test_adapter_limit_returns_newest_first(client):
    now = time.time()
    for i in range(3):
        _insert_session(f"n{i}", f"Newest {i}", now - 300 + i * 10)

    limited = HermesAdapter.get_threads(2)
    assert len(limited) == 2
    epochs = [t.updated_at for t in limited]
    assert epochs == sorted(epochs, reverse=True)
    # 全件経路の先頭2件と同じ
    assert [t.id for t in limited] == [t.id for t in HermesAdapter.get_threads()[:2]]
