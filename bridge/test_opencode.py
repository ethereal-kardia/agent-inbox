import json
import os
import sqlite3
import stat
import time

import pytest

from agent_inbox_bridge.adapters import ModelCatalog, OpenCodeAdapter, ReplyDispatcher
from agent_inbox_bridge.models import ThreadSummary
from test_bridge import _get_auth_headers, client  # noqa: F401


def _seed_opencode_db(path):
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
    now_ms = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO session (id, parent_id, directory, title, time_created, time_updated) "
        "VALUES (?,?,?,?,?,?)",
        ("ses_main", None, "/tmp/ws", "Refactor parser", now_ms - 60000, now_ms),
    )
    conn.execute(
        "INSERT INTO session (id, parent_id, directory, title, time_created, time_updated) "
        "VALUES (?,?,?,?,?,?)",
        ("ses_child", "ses_main", "/tmp/ws", "child", now_ms, now_ms),
    )
    conn.execute(
        "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
        ("msg_u1", "ses_main", now_ms - 60000, now_ms - 60000, json.dumps({"role": "user"})),
    )
    conn.execute(
        "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
        ("msg_a1", "ses_main", now_ms - 50000, now_ms - 50000, json.dumps({"role": "assistant"})),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (
            "prt_u1",
            "msg_u1",
            "ses_main",
            now_ms - 60000,
            now_ms - 60000,
            json.dumps({"type": "text", "text": "Please refactor parser"}),
        ),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (
            "prt_a1r",
            "msg_a1",
            "ses_main",
            now_ms - 55000,
            now_ms - 55000,
            json.dumps({"type": "reasoning", "text": "thinking about it"}),
        ),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (
            "prt_a1t",
            "msg_a1",
            "ses_main",
            now_ms - 50000,
            now_ms - 50000,
            json.dumps({"type": "tool", "tool": "bash", "state": {"status": "completed"}}),
        ),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (
            "prt_a1",
            "msg_a1",
            "ses_main",
            now_ms - 49000,
            now_ms - 49000,
            json.dumps({"type": "text", "text": "Refactor done", "time": {}}),
        ),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def opencode_env(tmp_path, monkeypatch):
    db = tmp_path / "opencode.db"
    _seed_opencode_db(db)
    monkeypatch.setenv("OPENCODE_DB", str(db))
    return db


@pytest.fixture
def fake_opencode(tmp_path, monkeypatch):
    """argv と stdin を記録するだけの偽 opencode バイナリ。"""
    record = tmp_path / "opencode_calls.jsonl"
    bin_path = tmp_path / "fake_opencode.sh"
    bin_path.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$(printf \'%s\' "$@" | tr "\\n" "\\001")" >> "$OPENCODE_RECORD"\n'
        'if [ ! -t 0 ]; then cat >> "$OPENCODE_STDIN"; fi\n'
        "if [ \"$1\" = \"models\" ]; then\n"
        "  echo \"opencode/deepseek-v4.1-flash-free\"\n"
        "  echo \"local-vllm/NVFP4/Qwen3-Coder-30B-A3B-Instruct-FP4\"\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("OPENCODE_BIN", str(bin_path))
    monkeypatch.setenv("OPENCODE_RECORD", str(record))
    monkeypatch.setenv("OPENCODE_STDIN", str(tmp_path / "stdin.txt"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    return record, tmp_path / "stdin.txt"


def test_get_threads_reads_opencode_db(opencode_env):
    threads = OpenCodeAdapter.get_threads()
    assert len(threads) == 1  # 子セッションは parent_id で除外される
    t = threads[0]
    assert t.agent == "opencode"
    assert t.id == "opencode:ses_main"
    assert t.external_id == "ses_main"
    assert t.title == "Refactor parser"
    assert t.snippet == "Refactor done"
    assert t.workspace == "/tmp/ws"
    assert t.message_count == 2
    assert t.status == "idle"


def test_get_threads_uses_earliest_user_text_for_title(opencode_env):
    """タイトル未設定時は「最古の user テキスト」をタイトルに、スニペットは最新 assistant テキストにする。"""
    conn = sqlite3.connect(str(opencode_env))
    now_ms = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO session (id, parent_id, directory, title, time_created, time_updated) "
        "VALUES (?,?,?,?,?,?)",
        ("ses_notitle", None, "/tmp/ws", "   ", now_ms - 30000, now_ms - 1000),
    )
    for mid, role, text, ts in [
        ("msg_u_old", "user", "first question", now_ms - 30000),
        ("msg_u_new", "user", "second question", now_ms - 20000),
        ("msg_a_old", "assistant", "old answer", now_ms - 25000),
        ("msg_a_new", "assistant", "newest answer", now_ms - 1000),
    ]:
        conn.execute(
            "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
            (mid, "ses_notitle", ts, ts, json.dumps({"role": role})),
        )
        conn.execute(
            "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
            (f"prt_{mid}", mid, "ses_notitle", ts, ts, json.dumps({"type": "text", "text": text})),
        )
    # 最新の assistant パーツが空文字なら、その前の非空パーツを使う（従来挙動の維持）
    conn.execute(
        "INSERT INTO message (id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?)",
        ("msg_a_empty", "ses_notitle", now_ms - 500, now_ms - 500, json.dumps({"role": "assistant"})),
    )
    conn.execute(
        "INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
        (
            "prt_a_empty",
            "msg_a_empty",
            "ses_notitle",
            now_ms - 500,
            now_ms - 500,
            json.dumps({"type": "text", "text": "   "}),
        ),
    )
    conn.commit()
    conn.close()

    threads = {t.external_id: t for t in OpenCodeAdapter.get_threads()}
    t = threads["ses_notitle"]
    assert t.title == "first question"
    assert t.snippet == "newest answer"
    assert t.message_count == 5


def test_get_messages_maps_parts(opencode_env):
    messages = OpenCodeAdapter.get_messages("ses_main")
    roles = [m.role for m in messages]
    assert roles == ["user", "thinking", "tool", "assistant"]
    assert messages[0].content == "Please refactor parser"
    assert messages[1].tool_name == "Thinking"
    assert messages[2].tool_name == "bash"
    assert messages[2].content == "bash completed"
    assert messages[3].content == "Refactor done"


def test_dispatch_passes_raw_text_via_stdin(opencode_env, fake_opencode):
    record, stdin_path = fake_opencode
    thread = ThreadSummary(
        id="opencode:ses_main",
        agent="opencode",
        external_id="ses_main",
        title="Refactor parser",
        snippet="",
        status="idle",
        workspace="/tmp",
        updated_at="",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=2,
    )
    pid = ReplyDispatcher.dispatch(thread, "next: check \"quotes\"")
    assert pid > 0
    _wait_for(lambda: stdin_path.exists() and stdin_path.stat().st_size > 0)
    argv = record.read_text(encoding="utf-8")
    assert "run" in argv
    assert "--session" in argv and "ses_main" in argv
    assert "--auto" in argv
    # argv に本文は渡さず stdin 経由（引用符付きで保存される CLI 挙動の回避）
    assert "quotes" not in argv
    assert stdin_path.read_text(encoding="utf-8") == "next: check \"quotes\""


def test_create_session_uses_model_and_stdin(opencode_env, fake_opencode):
    record, stdin_path = fake_opencode
    pid = ReplyDispatcher.create_session(
        "opencode", "hello world", workspace="/tmp", model="opencode/deepseek-v4.1-flash-free"
    )
    assert pid > 0
    _wait_for(lambda: stdin_path.exists() and stdin_path.stat().st_size > 0)
    argv = record.read_text(encoding="utf-8")
    assert "-m" in argv
    assert "opencode/deepseek-v4.1-flash-free" in argv
    assert "--auto" in argv
    assert stdin_path.read_text(encoding="utf-8") == "hello world"


def test_model_catalog_lists_opencode_models(fake_opencode):
    models = ModelCatalog.get_models("opencode", force_refresh=True)
    ids = [m.id for m in models]
    assert "opencode/deepseek-v4.1-flash-free" in ids
    assert "local-vllm/NVFP4/Qwen3-Coder-30B-A3B-Instruct-FP4" in ids


def _wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def test_threads_endpoint_includes_opencode(client, opencode_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("AGENT_INBOX_AGENTS", "opencode")
    headers = _get_auth_headers(client)

    res = client.get("/api/v1/threads", headers=headers)
    assert res.status_code == 200
    items = res.json()["items"]
    assert [t["id"] for t in items] == ["opencode:ses_main"]

    detail = client.get("/api/v1/threads/opencode:ses_main/messages", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["total"] == 4

    health = client.get("/api/v1/health")
    assert health.json()["agents"]["opencode"] == 1


def test_create_thread_remembers_default_agent(client, opencode_env, fake_opencode):  # noqa: F811
    headers = _get_auth_headers(client)
    res = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "opencode", "prompt": "hello", "model": "opencode/deepseek-v4.1-flash-free"},
    )
    assert res.status_code == 202
    assert res.json()["agent"] == "opencode"

    prefs = client.get("/api/v1/preferences", headers=headers)
    assert prefs.status_code == 200
    assert prefs.json()["default_agent"] == "opencode"
