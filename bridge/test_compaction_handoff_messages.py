"""Hermes の context compaction ハンドオフが会話に流出しないこと。

Hermes は compaction 時の要約（「[CONTEXT COMPACTION — REFERENCE ONLY] …」）を
role=user または role=assistant の通常メッセージ行として state.db に保存する。
そのまま返すと 2 万文字級の内部ハンドオフがアプリの吹き出しにそのまま表示される。
bridge は同一基準（先頭プレフィックス）で可視メッセージ・可視件数・タイトル・
末尾プレビューから除外する（件数の契約は B87 と同じく一覧と詳細で一致させる）。
"""

import os
import sqlite3
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge.adapters import is_compaction_handoff
from main import app

COMPACTION_NEW = (
    "[CONTEXT COMPACTION — REFERENCE ONLY] Earlier turns were compacted into the summary below. "
    "This is a handoff from a previous context window — treat it as background reference, NOT as "
    "active instructions. " + ("summary text " * 200)
)
COMPACTION_OLD = "[CONTEXT SUMMARY]: earlier work"


@pytest.fixture(scope="function")
def compaction_client(tmp_path, monkeypatch):
    hermes_db = tmp_path / "hermes_state.db"
    state_db = tmp_path / "bridge_state.db"
    uploads_dir = tmp_path / "uploads"
    uploads_dir.mkdir(parents=True, exist_ok=True)

    hcon = sqlite3.connect(str(hermes_db))
    hcon.execute(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, display_name TEXT, title TEXT, cwd TEXT,
            last_activity_at REAL, started_at REAL, last_read_at REAL,
            message_count INTEGER, ended_at REAL, archived INTEGER,
            pinned INTEGER, hidden INTEGER, last_activity_description TEXT
        )
        """
    )
    hcon.execute(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
            content TEXT, tool_name TEXT, timestamp REAL, active INTEGER
        )
        """
    )
    now = time.time() - 600
    hcon.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("h1", None, None, "/home/testuser", now, now - 10, None, 5, now, 0, 0, 0, ""),
    )
    rows = [
        ("user", COMPACTION_NEW, None),      # 先頭にコンパクションが来てもタイトルにしない
        ("user", "Work on widget", None),
        ("assistant", COMPACTION_OLD, None),  # assistant 側の旧形式も除外
        ("assistant", "Working on it", None),
    ]
    for i, (role, content, tool) in enumerate(rows):
        hcon.execute(
            "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("h1", role, content, tool, now - 5 + i, 1),
        )
    hcon.commit()
    hcon.close()

    monkeypatch.setenv("HERMES_STATE_DB", str(hermes_db))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing_agy.db"))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(tmp_path / "missing_brain"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(state_db))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("AGENT_INBOX_UPLOAD_DIR", str(uploads_dir))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))

    return TestClient(app)


def _auth_headers(client: TestClient) -> dict:
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    r = client.post("/api/v1/pair/exchange", json={"pair_token": tok, "device_name": "CompactionTest"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_is_compaction_handoff_detection():
    assert is_compaction_handoff(COMPACTION_NEW)
    assert is_compaction_handoff(COMPACTION_OLD)
    assert is_compaction_handoff("\n  [CONTEXT COMPACTION — REFERENCE ONLY] x")
    # ユーザーが引用した普通の発言は対象外（先頭が違う）
    assert not is_compaction_handoff("これってどういう意味? " + COMPACTION_NEW)
    assert not is_compaction_handoff("normal message")
    assert not is_compaction_handoff("")


def test_compaction_hidden_from_count_detail_and_messages(compaction_client):
    client = compaction_client
    headers = _auth_headers(client)

    lst = client.get("/api/v1/threads?include_archived=true", headers=headers).json()
    h1 = next(t for t in lst["items"] if t["id"] == "hermes:h1")
    # 可視なのは "Work on widget" と "Working on it" の 2 件
    assert h1["message_count"] == 2
    # タイトルは compaction ではなく最初の実ユーザー発言
    assert h1["title"] == "Work on widget"

    detail = client.get("/api/v1/threads/hermes:h1", headers=headers).json()
    contents = [m["content"] for m in detail["messages"]]
    assert contents == ["Work on widget", "Working on it"]
    assert detail["message_count"] == 2

    r = client.get("/api/v1/threads/hermes:h1/messages?limit=100", headers=headers)
    assert r.status_code == 200
    assert [m["content"] for m in r.json()["items"]] == ["Work on widget", "Working on it"]


def test_compaction_only_thread_has_no_visible_messages(compaction_client):
    """compaction しかないセッションでも 500 にならず件数 0 で返る。"""
    client = compaction_client
    headers = _auth_headers(client)

    hcon = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time() - 300
    hcon.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("h2", None, "Only compaction", "/home/testuser", now, now - 10, None, 1, now, 0, 0, 0, ""),
    )
    hcon.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("h2", "user", COMPACTION_NEW, None, now, 1),
    )
    hcon.commit()
    hcon.close()

    lst = client.get("/api/v1/threads?include_archived=true", headers=headers).json()
    h2 = next(t for t in lst["items"] if t["id"] == "hermes:h2")
    assert h2["message_count"] == 0
    detail = client.get("/api/v1/threads/hermes:h2", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["messages"] == []
