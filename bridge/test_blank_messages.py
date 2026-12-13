"""空のメッセージが表示・件数から除外されること（空のボックス対策）。

Hermes はツール呼び出しのたびに「本文が空の assistant 行」を残す。これをそのまま
返すとアプリに空のバブルが大量に並び、message_count も水増しされる。
_load_thread_messages と get_threads の可視件数で落とす契約を固定する。
"""

import os
import sqlite3
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app


@pytest.fixture(scope="function")
def blank_client(tmp_path, monkeypatch):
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
    # sessions.message_count は空行込みの 6（実DBと同じ「水増しされた」値）
    hcon.execute(
        "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("h1", None, "Blank boxes", "/home/testuser", now, now - 10, None, 6, now, 0, 0, 0, "Done"),
    )
    rows = [
        ("user", "Check server", None),
        ("assistant", "", None),          # ツール呼び出しラッパー（空）
        ("tool", '{"ok": true}', "terminal"),
        ("assistant", "   ", None),       # 空白のみ
        ("assistant", "Server is OK", None),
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
    r = client.post("/api/v1/pair/exchange", json={"pair_token": tok, "device_name": "BlankTest"})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_blank_hermes_messages_are_hidden(blank_client):
    client = blank_client
    headers = _auth_headers(client)

    # 一覧の件数は空行を除いた 3（user / tool / assistant）
    lst = client.get("/api/v1/threads?include_archived=true", headers=headers).json()
    h1 = next(t for t in lst["items"] if t["id"] == "hermes:h1")
    assert h1["message_count"] == 3

    # 詳細にも空バブルが混ざらない
    detail = client.get("/api/v1/threads/hermes:h1", headers=headers).json()
    contents = [m["content"] for m in detail["messages"]]
    assert contents == ["Check server", '{"ok": true}', "Server is OK"]
    assert all(c.strip() for c in contents)


def test_blank_messages_excluded_from_messages_endpoint(blank_client):
    client = blank_client
    headers = _auth_headers(client)

    r = client.get("/api/v1/threads/hermes:h1/messages?limit=100", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert [m["content"] for m in body["items"]] == ["Check server", '{"ok": true}', "Server is OK"]
