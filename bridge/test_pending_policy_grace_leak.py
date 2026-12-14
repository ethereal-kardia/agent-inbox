"""失敗作成の直後（猶予30s内・1秒未満）に別の作成が成功した時の複合障害を防ぐ（N1/N2/N3）。

`_exited_without_thread_in_window()` の窓の上限が `exited_at + 1.0` だったため、
失敗作成 rec が直後の成功スレッドを「自分のスレッド」と数えて母数から外れず、
`bind_created_runs()` は「失敗 rec + 成功 rec = 2 / 新規スレッド 1」で束縛を見送っていた。
結果、猶予(30s)の間:
  (1) 失敗作成の pending readonly が、`_bind_pending_exec_policies()` の
      ヒューリスティックで無関係な新規スレッド（既定 yolo）へ吸い取られる（N3）
  (2) 成功した作成 run が未追跡になり /runs に出ず /reply が二重 spawn 可能（N1/N2）
窓の上限を終了時刻にすれば、失敗 rec は母数から外れ成功 rec が束縛されて両方解消する。
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

FAKE_SOURCE = r'''
import os, sqlite3, sys, time
args = sys.argv[1:]
sid = os.environ.get("FAKE_SESSION_ID") or "sess-new"
prompt = ""
if "--query-file" in args:
    prompt = open(args[args.index("--query-file") + 1], encoding="utf-8").read()
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("START %s %f\n" % (sid, time.time()))
if not os.environ.get("FAKE_NO_SESSION"):
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    con.execute(
        "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, None, None, os.environ.get("FAKE_CWD") or "/home/testuser",
         now, now, None, 1, None, 0, 0, 0, "started"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        (sid, "user", prompt or "hi", None, now, 1),
    )
    con.commit()
    con.close()
time.sleep(float(os.environ.get("FAKE_SLEEP", "0.1")))
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("END %s %f\n" % (sid, time.time()))
sys.exit(0)
'''


@pytest.fixture(autouse=True)
def _fake_hermes(client, tmp_path):  # noqa: F811 - client を先に初期化する
    _clear_memory()
    RunQueue.reset()
    ReplyDispatcher.attach_store(_store())
    RunQueue.attach(_store())
    fake_py = tmp_path / "fake_hermes.py"
    fake_py.write_text(FAKE_SOURCE, encoding="utf-8")
    fake_sh = tmp_path / "fake_hermes.sh"
    fake_sh.write_text(f"#!/usr/bin/env bash\nexec python3 {fake_py} \"$@\"\n", encoding="utf-8")
    fake_sh.chmod(0o755)
    os.environ["HERMES_BIN"] = str(fake_sh)
    os.environ["AGENT_INBOX_REPLY_LOG_DIR"] = str(tmp_path / "logs")
    os.environ["FAKE_LOG"] = str(tmp_path / "fake.log")
    os.environ["FAKE_SLEEP"] = "0.1"
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ.pop("FAKE_SESSION_ID", None)
    # 本番既定の猶予(30s)のまま再現する
    os.environ.pop("AGENT_INBOX_CREATED_UNBOUND_GRACE", None)
    yield tmp_path
    os.environ.pop("AGENT_INBOX_CREATED_UNBOUND_GRACE", None)
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ.pop("FAKE_SESSION_ID", None)
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
    ReplyDispatcher._cancelling.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _pending_rows():
    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        row = conn.execute(
            "SELECT value FROM config WHERE key = 'pending_exec_policies_json'"
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return []
    import json

    try:
        data = json.loads(row[0])
    except Exception:
        return []
    return data if isinstance(data, list) else []


def _state_rows():
    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        return {
            row[0]: row[1]
            for row in conn.execute("SELECT thread_id, exec_policy FROM thread_states")
        }
    finally:
        conn.close()


def _wait_created_run_exit(pid: int, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with ReplyDispatcher._lock:
            rec = ReplyDispatcher._created_runs.get(int(pid))
            failed = int(pid) in ReplyDispatcher._created_failed
        if rec is not None and rec.get("exited_at") is not None:
            return
        if rec is None or failed:
            return
        time.sleep(0.01)
    raise AssertionError("create run did not finish")


def _wait_thread(client, headers, thread_id: str, timeout: float = 8.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/v1/threads/{thread_id}", headers=headers)
        if r.status_code == 200:
            return r.json()
        time.sleep(0.02)
    raise AssertionError(f"thread {thread_id} did not appear")


def test_failed_create_within_grace_does_not_leak_policy_to_next_thread(client):
    """失敗作成の直後（<1s）に別の作成が成功しても、新スレッドは yolo のまま。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SESSION_ID"] = "never-appears"
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "first", "exec_policy": "readonly"},
    )
    assert r.status_code == 202, r.text
    _wait_created_run_exit(r.json()["pid"])
    assert _pending_rows(), "前提: 失敗作成の pending readonly が猶予内は残っている"

    # 猶予(30s)を待たずに、既定 yolo の次の作成が成功する
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ["FAKE_SESSION_ID"] = "retry-fast"
    os.environ["FAKE_SLEEP"] = "4"
    r2 = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "second"},
    )
    assert r2.status_code == 202, r2.text
    detail = _wait_thread(client, headers, "hermes:retry-fast")

    assert detail["exec_policy"] == "yolo", detail
    rows = _state_rows()
    assert rows.get("hermes:retry-fast") in (None, "yolo"), rows
    # 失敗した作成の readonly は heuristics で消費されず猶予まで保持される
    assert len(_pending_rows()) == 1, _pending_rows()

    # 成功した作成 run は追跡されている（未追跡だと /runs 非表示・/reply が二重 spawn）
    status = client.get("/api/v1/threads/hermes:retry-fast/run", headers=headers).json()
    assert status["running"] is True, status
    assert status["pid"] == r2.json()["pid"], status
    rep = client.post(
        "/api/v1/threads/hermes:retry-fast/reply",
        headers=headers,
        json={"message": "dup"},
    )
    assert rep.status_code == 409, "reply during a tracked created run must not double-spawn"

    # 片付け
    os.environ["FAKE_SLEEP"] = "0.1"
    client.post("/api/v1/threads/hermes:retry-fast/cancel", headers=headers)


def test_legacy_pending_without_run_pid_still_uses_heuristic(client):
    """run_pid の無い旧レコードは従来どおりヒューリスティックで束縛する（後方互換）。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_SESSION_ID"] = "legacy-1"
    os.environ["FAKE_NO_SESSION"] = "1"
    # 旧形式（run_pid なし）の pending を直接積む
    _store().add_pending_exec_policy("hermes", "", "readonly", known_thread_ids=None)

    # 新しいスレッドが一覧に現れる
    import sqlite3 as _sql

    conn = _sql.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    conn.execute(
        "INSERT INTO sessions "
        "(id, display_name, title, cwd, last_activity_at, started_at, last_read_at,"
        " message_count, ended_at, archived, pinned, hidden, last_activity_description) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("legacy-1", None, "New Task", "/home/testuser", now, now - 5, None,
         1, None, 0, 0, 0, "started"),
    )
    conn.commit()
    conn.close()

    client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert _state_rows().get("hermes:legacy-1") == "readonly"
    assert _pending_rows() == []
