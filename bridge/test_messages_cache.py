"""B143: get_messages() の版つきメモ化（詳細・/messages・ページングの再パース除去）。

- ソース（hermes/opencode DB, agy transcript.jsonl）が変わらない間は再パースしない
- ソースが変わったら必ず作り直す（古い内容を返さない）
- 呼び出し側が返り値のリストを破壊してもキャッシュは壊れない
- HTTP 応答はキャッシュヒットでもミスと同一（並び順・件数・各フィールド）
"""

import json
import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent_inbox_bridge import adapters as A
from test_bridge import _get_auth_headers, client  # noqa: F401
from test_opencode import _seed_opencode_db


def _seed_hermes(path):
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, display_name TEXT, title TEXT, cwd TEXT,
            last_activity_at REAL, started_at REAL, last_read_at REAL,
            message_count INTEGER, ended_at REAL, archived INTEGER,
            pinned INTEGER, hidden INTEGER, last_activity_description TEXT
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
            content TEXT, tool_name TEXT, timestamp REAL, active INTEGER
        );
        """
    )
    now = time.time() - 600
    conn.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("h1", None, "Hermes cache", "/home/testuser", now, now - 10, None, 2, now, 0, 0, 0, "Done"),
    )
    for role, content, ts in [("user", "Hello cache", now - 5), ("assistant", "Cached reply", now)]:
        conn.execute(
            "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
            "VALUES (?,?,?,?,?,?)",
            ("h1", role, content, None, ts, 1),
        )
    conn.commit()
    conn.close()


@pytest.fixture
def env(tmp_path, monkeypatch):
    hermes_db = tmp_path / "hermes_state.db"
    _seed_hermes(hermes_db)
    opencode_db = tmp_path / "opencode.db"
    _seed_opencode_db(opencode_db)
    brain_dir = tmp_path / "brain"
    transcript = brain_dir / "a1" / ".system_generated" / "logs" / "transcript.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(
        json.dumps({"step_index": 0, "type": "USER_INPUT", "created_at": "2026-11-27T04:00:00Z",
                    "content": "<USER_REQUEST>\nHello Agy\n</USER_REQUEST>"}) + "\n" +
        json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "created_at": "2026-11-27T04:00:05Z",
                    "response": "Hi there!"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_STATE_DB", str(hermes_db))
    monkeypatch.setenv("OPENCODE_DB", str(opencode_db))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("AGY_BRAIN_DIR", str(brain_dir))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing_agy.db"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    A.clear_row_cache()
    yield {"hermes": hermes_db, "opencode": opencode_db, "transcript": transcript}
    A.clear_row_cache()


def _spy(monkeypatch, owner, name):
    calls = {"n": 0}
    orig = getattr(owner, name)

    def wrapper(*args, **kwargs):
        calls["n"] += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(owner, name, staticmethod(wrapper))
    return calls


def test_hermes_messages_cache_hit_and_invalidate(env, monkeypatch):
    calls = _spy(monkeypatch, A.HermesAdapter, "_get_messages_uncached")
    first = A.HermesAdapter.get_messages("h1")
    second = A.HermesAdapter.get_messages("h1")
    assert calls["n"] == 1, "DB版が同じなら再読込しない"
    assert [m.model_dump() for m in first] == [m.model_dump() for m in second]

    # 返り値のリストを破壊してもキャッシュは壊れない
    second.clear()
    assert len(A.HermesAdapter.get_messages("h1")) == 2

    # 新メッセージを追加したら版が変わり、作り直されて新しい行が見える
    conn = sqlite3.connect(str(env["hermes"]))
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        ("h1", "assistant", "Fresh row", None, time.time(), 1),
    )
    conn.commit()
    conn.close()
    after = A.HermesAdapter.get_messages("h1")
    assert calls["n"] == 2
    assert [m.content for m in after][-1] == "Fresh row"


def test_agy_messages_cache_hit_and_append_invalidate(env, monkeypatch):
    calls = _spy(monkeypatch, A.AgyAdapter, "_get_messages_uncached")
    first = A.AgyAdapter.get_messages("a1")
    second = A.AgyAdapter.get_messages("a1")
    assert calls["n"] == 1, "transcript の stat が同じなら再パースしない"
    assert len(first) == len(second) == 2
    assert [m.content for m in first] == [m.content for m in second]

    # transcript に行を追記したら版が変わり、新しい行が見える
    with env["transcript"].open("a", encoding="utf-8") as f:
        f.write(json.dumps({"step_index": 2, "type": "PLANNER_RESPONSE",
                            "created_at": "2026-11-27T04:01:00Z", "response": "Appended!"}) + "\n")
    after = A.AgyAdapter.get_messages("a1")
    assert calls["n"] == 2
    assert len(after) == 3
    assert "Appended!" in [m.content for m in after]


def test_opencode_messages_cache_hit_and_invalidate(env, monkeypatch):
    calls = _spy(monkeypatch, A.OpenCodeAdapter, "_get_messages_uncached")
    first = A.OpenCodeAdapter.get_messages("ses_main")
    second = A.OpenCodeAdapter.get_messages("ses_main")
    assert calls["n"] == 1, "DB版が同じなら part を再パースしない"
    assert len(first) == 4  # user + assistant(reasoning/text/tool)
    assert [m.model_dump() for m in first] == [m.model_dump() for m in second]

    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(str(env["opencode"]))
    conn.execute(
        "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
        ("msg_u2", "ses_main", now_ms, now_ms, json.dumps({"role": "user"})),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) "
        "VALUES (?,?,?,?,?,?)",
        ("prt_u2", "msg_u2", "ses_main", now_ms, now_ms,
         json.dumps({"type": "text", "text": "New opencode line"})),
    )
    conn.commit()
    conn.close()
    after = A.OpenCodeAdapter.get_messages("ses_main")
    assert calls["n"] == 2
    assert len(after) == 5
    assert after[-1].content == "New opencode line"


def test_http_detail_and_messages_identical_on_cache_hit(client):  # noqa: F811
    headers = _get_auth_headers(client)
    for path in [
        "/api/v1/threads/hermes:h1",
        "/api/v1/threads/hermes:h1/messages?limit=1",
        "/api/v1/threads/hermes:h1/messages?limit=1&offset=1",
        "/api/v1/threads/agy:a1",
        "/api/v1/threads/agy:a1/messages?limit=50",
    ]:
        A.clear_row_cache()
        cold = client.get(path, headers=headers)
        assert cold.status_code == 200, path
        warm = client.get(path, headers=headers)
        assert warm.status_code == 200, path
        assert warm.json() == cold.json(), f"{path} はキャッシュヒットで内容が変わってはいけない"
