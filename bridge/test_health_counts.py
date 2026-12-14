"""B108: `/api/v1/health` の件数取得を「一覧の構築」から「COUNT だけ」に変えた回帰テスト。

health は認証不要の公開エンドポイントで、実DB（hermes 1327セッション・69kメッセージ）では
3エージェント分の `get_threads()` で 1リクエスト約 200ms かかっていた。16並列で叩くと
認証付きの `/runs`（N1通知の差分取得）や詳細取得が数百msまで遅れる（同時実行で実測）。
`count_threads()` は一覧と同じ WHERE で件数だけを数え、応答の `agents` / `total_threads` は
従来と完全に同じ値を返す必要がある。

このテストは「3アダプタで count_threads() == len(get_threads())」と
「health の件数がアダプタの一覧と一致」を固定する。件数が実装ごとにズレると
アプリの診断画面や監視が誤った数字を出すため、等式を契約として残す。
"""

import json
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app
from agent_inbox_bridge.adapters import AgyAdapter, HermesAdapter, OpenCodeAdapter


@pytest.fixture()
def dbs(tmp_path, monkeypatch):
    hermes_db = tmp_path / "hermes_state.db"
    agy_db = tmp_path / "agy_summaries.db"
    opencode_db = tmp_path / "opencode.db"
    state_db = tmp_path / "bridge_state.db"

    # --- hermes: 通常2件 + hidden 1件（hidden は一覧に出ない） ---
    hcon = sqlite3.connect(str(hermes_db))
    hcon.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, display_name TEXT, title TEXT, cwd TEXT,
            last_activity_at REAL, started_at REAL, last_read_at REAL,
            message_count INTEGER, ended_at REAL, archived INTEGER, pinned INTEGER,
            hidden INTEGER, last_activity_description TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
            content TEXT, tool_name TEXT, timestamp REAL, active INTEGER
        );
        """
    )
    now = time.time() - 600
    for sid, hidden in (("h1", 0), ("h2", 0), ("h_hidden", 1)):
        hcon.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, None, f"Task {sid}", "/tmp/ws", now, now - 10, None, 1, now, 0, 0, hidden, "done"),
        )
        hcon.execute(
            "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
            "VALUES (?,?,?,?,?,?)",
            (sid, "assistant", f"reply of {sid}", None, now, 1),
        )
    hcon.commit()
    hcon.close()

    # --- agy: 親1件 + 子1件（子は parent_conversation_id 付きなので一覧に出ない） ---
    acon = sqlite3.connect(str(agy_db))
    acon.executescript(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT,
            step_count INTEGER, last_modified_time TEXT, status TEXT,
            not_fully_idle INTEGER, workspace_uris TEXT, parent_conversation_id TEXT
        );
        """
    )
    ago = "2026-11-27 04:00:00+00:00"
    acon.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
        ("a1", "Agy one", "preview", 2, ago, "CASCADE_RUN_STATUS_IDLE", 0, "", ""),
    )
    acon.execute(
        "INSERT INTO conversation_summaries VALUES (?,?,?,?,?,?,?,?,?)",
        ("a_child", "child", "", 1, ago, "CASCADE_RUN_STATUS_IDLE", 0, "", "a1"),
    )
    acon.commit()
    acon.close()

    # --- opencode: 通常2件 + 子1件 + archived 1件（子/archived は一覧に出ない） ---
    ocon = sqlite3.connect(str(opencode_db))
    ocon.executescript(
        """
        CREATE TABLE session (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL DEFAULT 'p1', workspace_id TEXT,
            parent_id TEXT, slug TEXT NOT NULL DEFAULT '', directory TEXT NOT NULL DEFAULT '',
            path TEXT, title TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
            time_archived INTEGER, time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL
        );
        CREATE TABLE message (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, time_created INTEGER NOT NULL,
            time_updated INTEGER NOT NULL, data TEXT NOT NULL
        );
        CREATE TABLE part (
            id TEXT PRIMARY KEY, message_id TEXT NOT NULL, session_id TEXT NOT NULL,
            time_created INTEGER NOT NULL, time_updated INTEGER NOT NULL, data TEXT NOT NULL
        );
        """
    )
    now_ms = int(time.time() * 1000)

    def add_session(sid, parent=None, archived=None):
        ocon.execute(
            "INSERT INTO session (id, parent_id, directory, title, time_archived, time_created, time_updated) "
            "VALUES (?,?,?,?,?,?,?)",
            (sid, parent, "/tmp/ws", sid, archived, now_ms - 1000, now_ms),
        )

    add_session("ses_a")
    add_session("ses_b")
    add_session("ses_child", parent="ses_a")
    add_session("ses_archived", archived=now_ms)
    ocon.commit()
    ocon.close()

    monkeypatch.setenv("HERMES_STATE_DB", str(hermes_db))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(agy_db))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("OPENCODE_DB", str(opencode_db))
    monkeypatch.setenv("OPENCODE_BIN", str(tmp_path / "no-such-opencode"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(state_db))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("AGENT_INBOX_CONTEXT_CATALOG", str(tmp_path / "catalog.json"))
    (tmp_path / "catalog.json").write_text(json.dumps({"fetched_at": time.time(), "limits": {}}))
    return {"hermes": hermes_db, "agy": agy_db, "opencode": opencode_db}


def test_count_threads_matches_list_for_all_adapters(dbs):
    assert HermesAdapter.count_threads() == len(HermesAdapter.get_threads()) == 2
    assert AgyAdapter.count_threads() == len(AgyAdapter.get_threads()) == 1
    assert OpenCodeAdapter.count_threads() == len(OpenCodeAdapter.get_threads()) == 2


def test_count_threads_respects_filters(dbs):
    """hidden / 子会話 / archived を数えないこと（一覧と同条件）。"""
    assert HermesAdapter.count_threads() == 2  # h_hidden を除外
    assert AgyAdapter.count_threads() == 1  # a_child を除外
    ids = {t.id for t in OpenCodeAdapter.get_threads()}
    assert ids == {"opencode:ses_a", "opencode:ses_b"}


def test_count_threads_caps_opencode_at_max_sessions(dbs, monkeypatch):
    """opencode は一覧が MAX_SESSIONS で打ち切られるので、件数も同じ上限で数える。"""
    monkeypatch.setattr(OpenCodeAdapter, "MAX_SESSIONS", 1)
    assert OpenCodeAdapter.count_threads() == len(OpenCodeAdapter.get_threads()) == 1


def test_count_threads_does_not_read_messages(dbs):
    """hermes の件数取得は messages を読まない（messages が無いDBでも数えられる）。

    従来の `get_threads()` はメッセージ行の読み出し（実DBで52ms）を含んでいた。
    """
    only_sessions = dbs["hermes"].parent / "only_sessions.db"
    con = sqlite3.connect(str(only_sessions))
    con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, hidden INTEGER)")
    con.execute("INSERT INTO sessions VALUES ('s1', 0)")
    con.execute("INSERT INTO sessions VALUES ('s2', 1)")
    con.commit()
    con.close()
    os.environ["HERMES_STATE_DB"] = str(only_sessions)
    try:
        assert HermesAdapter.count_threads() == 1
    finally:
        os.environ["HERMES_STATE_DB"] = str(dbs["hermes"])


def test_health_reports_same_counts_as_adapters(dbs):
    client = TestClient(app)
    body = client.get("/api/v1/health")
    assert body.status_code == 200
    data = body.json()
    assert data["agents"] == {
        "agy": len(AgyAdapter.get_threads()),
        "hermes": len(HermesAdapter.get_threads()),
        "opencode": len(OpenCodeAdapter.get_threads()),
    }
    assert data["total_threads"] == sum(data["agents"].values())


def test_health_missing_agent_dbs_report_zero(dbs, monkeypatch):
    """DBが無いエージェントは 0（例外にしない）。"""
    monkeypatch.setenv("HERMES_STATE_DB", str(dbs["hermes"].parent / "missing.db"))
    client = TestClient(app)
    data = client.get("/api/v1/health").json()
    assert data["agents"]["hermes"] == 0
    assert isinstance(data["total_threads"], int)
