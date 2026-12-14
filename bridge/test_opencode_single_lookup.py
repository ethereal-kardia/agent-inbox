"""継続モード(cycle 51): opencode の単票取得を主キー検索にし、一覧の LIMIT 200 を越える。

`_find_thread()` の単票検索は hermes だけが主キー検索で、opencode は毎回
`OpenCodeAdapter.get_threads()`（最大200セッション×part 集計）を回していた。
実DBコピー・隔離 :8766 実測: opencode detail p50 56.5ms / queue 54.5ms
（hermes は B91 後 5.9ms）。さらに一覧の LIMIT 200 から外れたセッションは
DB に実在しても 404 になり、cancel / state PATCH もできなかった。

契約:
  - `OpenCodeAdapter.get_thread(session_id)` は一覧と同じ SELECT・同じ変換で1件だけ返す
  - 一覧の 200 件上限に含まれないセッションでも単票は見つかる
  - 子セッション・アーカイブ済み・存在しない ID は None（一覧と同じ可視性）
  - 未解決の紐付け（pending exec_policy / 作成 run）が無い間は全列挙しない
"""

import json
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent_inbox_bridge.main as bridge_main  # noqa: E402
from agent_inbox_bridge.adapters import OpenCodeAdapter, ReplyDispatcher  # noqa: E402
from test_bridge import _get_auth_headers, client  # noqa: E402,F401


def _init_db(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE session (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL DEFAULT 'p1',
            workspace_id TEXT,
            parent_id TEXT,
            slug TEXT NOT NULL DEFAULT '',
            directory TEXT NOT NULL DEFAULT '',
            path TEXT,
            title TEXT NOT NULL DEFAULT '',
            version TEXT NOT NULL DEFAULT '',
            time_archived INTEGER,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL
        );
        CREATE TABLE message (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        );
        CREATE TABLE part (
            id TEXT PRIMARY KEY,
            message_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL,
            data TEXT NOT NULL
        );
        CREATE INDEX part_session_idx ON part (session_id);
        """
    )
    return conn


def _add_session(conn, sid, title, updated_ms, parent_id=None, archived=None):
    conn.execute(
        "INSERT INTO session (id, parent_id, directory, title, time_archived,"
        " time_created, time_updated) VALUES (?,?,?,?,?,?,?)",
        (sid, parent_id, "/tmp/ws", title, archived, updated_ms - 1000, updated_ms),
    )


def _add_turn(conn, sid, ts):
    """1往復（user → assistant 本文）を足す。スニペット/件数の検証用。"""
    conn.execute(
        "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
        (f"m_u_{sid}", sid, ts, ts, json.dumps({"role": "user"})),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (f"p_u_{sid}", f"m_u_{sid}", sid, ts, ts, json.dumps({"type": "text", "text": f"q {sid}"})),
    )
    conn.execute(
        "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
        (f"m_a_{sid}", sid, ts + 500, ts + 500, json.dumps({"role": "assistant"})),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (f"p_a_{sid}", f"m_a_{sid}", sid, ts + 500, ts + 500, json.dumps({"type": "text", "text": f"a {sid}"})),
    )


@pytest.fixture
def opencode_db(tmp_path, monkeypatch):
    """一覧上限(200)を超える件数の opencode DB を作る。最古が cap 外。"""
    db = tmp_path / "opencode.db"
    conn = _init_db(db)
    now_ms = int(time.time() * 1000)
    # 205件。ses_000 が最古（一覧 200 件から外れる）
    for i in range(205):
        # i が小さいほど古い（ses_000 が最古＝一覧の LIMIT 200 から外れる）
        ts = now_ms - (205 - i) * 1000
        _add_session(conn, f"ses_{i:03d}", f"title {i}", ts)
        _add_turn(conn, f"ses_{i:03d}", ts - 400)
    _add_session(conn, "ses_child", "child", now_ms, parent_id="ses_001")
    _add_session(conn, "ses_arch", "archived", now_ms, archived=now_ms)
    conn.commit()
    conn.close()
    monkeypatch.setenv("OPENCODE_DB", str(db))
    return db


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    """実 bridge_state.db を読まないよう、一時 DB を状態ストアにする。"""
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    return tmp_path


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


def test_get_thread_matches_list_row(opencode_db):
    """一覧に載るセッションは一覧の行と完全一致（同じ SELECT・同じ変換）。"""
    rows = {t.external_id: t for t in OpenCodeAdapter.get_threads()}
    assert len(rows) == OpenCodeAdapter.MAX_SESSIONS  # 200 件上限

    one = OpenCodeAdapter.get_thread("ses_010")
    assert one is not None
    listed = rows["ses_010"]
    assert one.model_dump() == listed.model_dump()
    assert one.title == "title 10"
    assert one.snippet == "a ses_010"
    assert one.message_count == 2


def test_get_thread_reads_session_beyond_list_cap(opencode_db):
    """一覧の LIMIT 200 から外れたセッションも単票では見つかる（404 の解消）。"""
    listed_ids = {t.external_id for t in OpenCodeAdapter.get_threads()}
    assert "ses_000" not in listed_ids

    deep = OpenCodeAdapter.get_thread("ses_000")
    assert deep is not None
    assert deep.id == "opencode:ses_000"
    assert deep.title == "title 0"
    assert deep.snippet == "a ses_000"
    assert deep.message_count == 2


def test_get_thread_respects_visibility(opencode_db):
    """子セッション・アーカイブ済み・不明 ID は一覧と同じく対象外（None）。"""
    assert OpenCodeAdapter.get_thread("ses_child") is None
    assert OpenCodeAdapter.get_thread("ses_arch") is None
    assert OpenCodeAdapter.get_thread("no-such") is None


def test_get_thread_without_db_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing.db"))
    assert OpenCodeAdapter.get_thread("ses_000") is None
    assert OpenCodeAdapter.get_threads() == []


def test_find_thread_skips_full_enumeration(opencode_db, isolated_state, monkeypatch):
    """単票検索で済む間は一覧（全列挙）を呼ばない。"""

    def _boom():
        raise AssertionError("get_threads() should not be called for a single lookup")

    monkeypatch.setattr(OpenCodeAdapter, "get_threads", staticmethod(_boom))
    summary = bridge_main._find_thread("opencode:ses_000")
    assert summary is not None
    assert summary.id == "opencode:ses_000"


def test_pending_binding_falls_back_to_enumeration(opencode_db, isolated_state, monkeypatch):
    """未解決の pending exec_policy が残っている間は従来どおり全列挙する（B83 の契約）。"""
    bridge_main.get_state_store().add_pending_exec_policy("opencode", "", "readonly")
    calls = {"n": 0}
    original = OpenCodeAdapter.get_threads

    def counting():
        calls["n"] += 1
        return original()

    monkeypatch.setattr(OpenCodeAdapter, "get_threads", staticmethod(counting))
    summary = bridge_main._find_thread("opencode:ses_010")
    assert summary is not None
    assert calls["n"] == 1
    bridge_main.get_state_store().set_pending_exec_policies([])


def test_http_detail_and_queue_for_beyond_cap_session(client, opencode_db):
    """HTTP 経由でも cap 外セッションの詳細/キューが 200（従来は 404）。"""
    headers = _get_auth_headers(client)
    detail = client.get("/api/v1/threads/opencode:ses_000", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["title"] == "title 0"
    assert [m["content"] for m in body["messages"]] == ["q ses_000", "a ses_000"]

    assert client.get("/api/v1/threads/opencode:ses_000/queue", headers=headers).status_code == 200
    assert client.get("/api/v1/threads/opencode:ses_child", headers=headers).status_code == 404
