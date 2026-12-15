"""継続モード(cycle 125): agy の単票取得を会話ID検索にし、一覧全件の再構築を避ける。

`_find_thread()` は詳細・メッセージ・キュー・コンテキスト・state PATCH・reply・
cancel・rewind のすべてが通る。hermes(B91) と opencode(B98) は主キー検索だが、
agy は毎回 `AgyAdapter.get_threads()`（1204会話の JSON パース・モデル構築）を
回していた。実DBコピー実測（DB 版が変わった直後）: cold median 8.9ms / max 50.5ms。

契約:
  - `AgyAdapter.get_thread(conversation_id)` は一覧と同じ SELECT・同じ変換で1件だけ返す
  - 子会話・存在しない ID・DB 無しは None（一覧と同じ可視性）
  - DB が書き換わったら次の取得で新しい行を返す（キャッシュ版は既存の DB 版）
  - 未解決の紐付け（pending exec_policy / 作成 run）が無い間は全列挙しない
  - pending が残っている間は従来どおり全列挙して紐付けを進める（B83 の契約）
"""

import json
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent_inbox_bridge.main as bridge_main  # noqa: E402
from agent_inbox_bridge.adapters import AgyAdapter, ReplyDispatcher, clear_row_cache  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


def _init_db(path):
    conn = sqlite3.connect(str(path))
    conn.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY,
            title TEXT,
            preview TEXT,
            step_count INTEGER,
            last_modified_time TEXT,
            status TEXT,
            not_fully_idle INTEGER,
            workspace_uris TEXT,
            parent_conversation_id TEXT
        )
        """
    )
    return conn


def _add(conn, cid, title, preview, step_count, ts, status="CASCADE_RUN_STATUS_IDLE",
         not_fully_idle=0, workspace_uris='["file:///tmp/ws"]', parent=""):
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
        (cid, title, preview, step_count, ts, status, not_fully_idle, workspace_uris, parent),
    )


@pytest.fixture
def agy_db(tmp_path, monkeypatch):
    db = tmp_path / "agy_summaries.db"
    conn = _init_db(db)
    _add(conn, "a1", "Build App", "Let's build Agent Inbox", 4, "2026-12-15 01:00:00+00:00")
    _add(conn, "a2", "", "preview only", 2, "2026-12-15 02:00:00+00:00",
         status="CASCADE_RUN_STATUS_RUNNING")
    _add(conn, "child", "Child", "sub", 1, "2026-12-15 03:00:00+00:00", parent="a1")
    conn.commit()
    conn.close()
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(db))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    clear_row_cache()
    yield db
    clear_row_cache()


@pytest.fixture(autouse=True)
def _no_pending_bindings():
    """単票の高速経路が効く条件（未解決の紐付けが無い）をテスト毎に保証する。"""
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._created_failed.clear()
    yield
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._created_failed.clear()


def test_get_thread_matches_list_row(agy_db):
    """一覧に載る会話は一覧の行と完全一致（同じ SELECT・同じ変換）。"""
    rows = {t.external_id: t for t in AgyAdapter.get_threads()}
    assert set(rows) == {"a1", "a2"}

    one = AgyAdapter.get_thread("a1")
    assert one is not None
    assert one.model_dump() == rows["a1"].model_dump()
    assert one.title == "Build App"
    assert one.workspace == "/tmp/ws"
    assert one.message_count == 4

    running = AgyAdapter.get_thread("a2")
    assert running is not None
    assert running.model_dump() == rows["a2"].model_dump()
    assert running.status == "running"


def test_get_thread_respects_visibility(agy_db):
    """子会話・不明 ID は一覧と同じく対象外（None）。"""
    assert AgyAdapter.get_thread("child") is None
    assert AgyAdapter.get_thread("no-such") is None


def test_get_thread_without_db_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing.db"))
    assert AgyAdapter.get_thread("a1") is None


def test_get_thread_sees_db_update(agy_db):
    """DB が書き換わったら次の取得で新しい行を返す。"""
    before = AgyAdapter.get_thread("a1")
    assert before is not None and before.title == "Build App"
    time.sleep(0.01)
    conn = sqlite3.connect(str(agy_db))
    conn.execute("UPDATE conversation_summaries SET title = ? WHERE conversation_id = 'a1'", ("Renamed",))
    conn.commit()
    conn.close()
    after = AgyAdapter.get_thread("a1")
    assert after is not None and after.title == "Renamed"


def test_find_thread_skips_full_enumeration(agy_db, monkeypatch):
    """単票検索で済む間は一覧（全列挙）を呼ばない。"""

    def _boom():
        raise AssertionError("get_threads() should not be called for a single lookup")

    monkeypatch.setattr(AgyAdapter, "get_threads", staticmethod(_boom))
    summary = bridge_main._find_thread("agy:a1")
    assert summary is not None
    assert summary.id == "agy:a1"
    assert bridge_main._find_thread("agy:child") is None


def test_pending_binding_falls_back_to_enumeration(agy_db, monkeypatch):
    """未解決の pending exec_policy が残っている間は従来どおり全列挙する（B83 の契約）。"""
    bridge_main.get_state_store().add_pending_exec_policy("agy", "", "standard")
    calls = {"n": 0}
    original = AgyAdapter.get_threads

    def counting():
        calls["n"] += 1
        return original()

    monkeypatch.setattr(AgyAdapter, "get_threads", staticmethod(counting))
    summary = bridge_main._find_thread("agy:a1")
    assert summary is not None
    assert calls["n"] == 1
    bridge_main.get_state_store().set_pending_exec_policies([])


def test_http_detail_and_queue_use_single_lookup(client, monkeypatch):
    """HTTP 経由の詳細/キューが単票経路で 200 を返す（一覧を呼ばない）。"""
    headers = _get_auth_headers(client)

    def _boom():
        raise AssertionError("get_threads() should not be called for a single lookup")

    monkeypatch.setattr(AgyAdapter, "get_threads", staticmethod(_boom))
    detail = client.get("/api/v1/threads/agy:a1", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["id"] == "agy:a1"
    assert body["title"] == "Agy Build App"
    contents = [m["content"] for m in body["messages"]]
    assert contents[0] == "Hello Agy"
    assert "Hi there!" in contents

    assert client.get("/api/v1/threads/agy:a1/queue", headers=headers).status_code == 200
    assert client.get("/api/v1/threads/agy:no-such", headers=headers).status_code == 404
