"""継続モード(cycle 44): 単票取得を主キー検索にして一覧相当のコストを払わない。

`_find_thread()` は詳細・メッセージ・キュー・コンテキスト・state PATCH・reply・cancel・
rewind のすべてが通る。従来はここで `HermesAdapter.get_threads()`（全セッションに
相関サブクエリ3本＋1310件のモデル構築。実DB実測 約95ms）を回していたため、
1スレッドを取るだけのリクエストが一覧取得と同じコストだった。

契約:
  - 未解決の紐付け（pending exec_policy / 作成 run B90）が無い間は単票検索だけ
  - 未解決が残っている間は従来どおり全列挙（B83/B90 の挙動を変えない）
  - 返す内容は一覧経路と完全一致（同じ SELECT・同じ変換関数）
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import main  # noqa: E402
from agent_inbox_bridge.adapters import HermesAdapter, ReplyDispatcher  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _isolate_created_runs():
    """作成 run の対応付け状態をテスト間で持ち越さない（他テストの残骸で分岐しない）。"""
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
    yield
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()


def _count_enumerations(monkeypatch):
    """HermesAdapter.get_threads（＝全列挙）の呼び出し回数を数える。"""
    calls = {"n": 0, "rows": 0}
    original = HermesAdapter.get_threads

    def counting():
        calls["n"] += 1
        rows = original()
        calls["rows"] += len(rows)
        return rows

    monkeypatch.setattr(HermesAdapter, "get_threads", staticmethod(counting))
    return calls


def _insert_session(session_id, title, activity_at, hidden=0, cwd="/home/testuser"):
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, None, title, cwd, activity_at, activity_at - 10, None,
         0, activity_at, 0, 0, hidden, "note"),
    )
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "user", "hello " + session_id, None, activity_at - 5, 1),
    )
    conn.commit()
    conn.close()


def test_detail_matches_list_row_without_full_enumeration(client, monkeypatch):
    headers = _get_auth_headers(client)
    # 先に一覧を取る（monkeypatch.undo は fixture の env 設定まで巻き戻すので使わない）
    listed = client.get("/api/v1/threads?include_archived=true", headers=headers).json()["items"]
    row = next(t for t in listed if t["id"] == "hermes:h1")

    calls = _count_enumerations(monkeypatch)
    detail = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert detail.status_code == 200
    body = detail.json()

    # 一覧経路と完全一致（同じ SELECT/変換であることの固定）
    for key in ("id", "agent", "title", "snippet", "status", "workspace", "updated_at",
                "unread", "starred", "archived", "message_count", "labels"):
        assert body[key] == row[key], key
    assert [m["content"] for m in body["messages"]] == ["Check server", "Server is OK"]

    # 詳細は一覧を列挙しない
    assert calls["n"] == 0, calls


def test_single_thread_endpoints_skip_enumeration(client, monkeypatch):
    headers = _get_auth_headers(client)
    calls = _count_enumerations(monkeypatch)

    assert client.get("/api/v1/threads/hermes:h1/messages?limit=50", headers=headers).status_code == 200
    assert client.get("/api/v1/threads/hermes:h1/queue", headers=headers).status_code == 200
    assert client.get("/api/v1/threads/hermes:h1/context", headers=headers).status_code == 200

    assert calls["n"] == 0, calls


def test_hidden_session_is_still_not_found(client):
    headers = _get_auth_headers(client)
    _insert_session("h_hidden", "Secret", time.time(), hidden=1)

    r = client.get("/api/v1/threads/hermes:h_hidden", headers=headers)
    assert r.status_code == 404
    ids = [t["id"] for t in client.get("/api/v1/threads?include_archived=true", headers=headers).json()["items"]]
    assert "hermes:h_hidden" not in ids


def test_unknown_thread_is_404(client):
    headers = _get_auth_headers(client)
    assert client.get("/api/v1/threads/hermes:no-such", headers=headers).status_code == 404


def test_pending_exec_policy_forces_full_enumeration_and_binds(client, monkeypatch):
    """B83 の契約: pending が残っている間は全列挙し、紐付けを進める。"""
    headers = _get_auth_headers(client)
    _insert_session("h_new", "Fresh", time.time())
    main.get_state_store().add_pending_exec_policy("hermes", "", "readonly")
    calls = _count_enumerations(monkeypatch)

    detail = client.get("/api/v1/threads/hermes:h_new", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["exec_policy"] == "readonly"
    assert calls["n"] >= 1, calls
    assert main.get_state_store().list_pending_exec_policies() == []

    # 紐付けが済んだ後は高速経路に戻る
    calls["n"] = 0
    assert client.get("/api/v1/threads/hermes:h_new", headers=headers).json()["exec_policy"] == "readonly"
    assert calls["n"] == 0, calls


def test_unbound_created_run_forces_full_enumeration(client, monkeypatch):
    """B90 の契約: 未対応付けの作成 run がある間は全列挙（対応付けを進める）。"""
    headers = _get_auth_headers(client)
    monkeypatch.setattr(ReplyDispatcher, "has_unbound_created_runs", classmethod(lambda cls: True))
    calls = _count_enumerations(monkeypatch)

    detail = client.get("/api/v1/threads/hermes:h1", headers=headers)
    assert detail.status_code == 200
    assert calls["n"] >= 1, calls


def test_adapter_get_thread_matches_list(client):
    threads = {t.id: t for t in HermesAdapter.get_threads()}
    single = HermesAdapter.get_thread("h1")
    assert single is not None
    assert single.model_dump() == threads["hermes:h1"].model_dump()
    assert HermesAdapter.get_thread("does-not-exist") is None
