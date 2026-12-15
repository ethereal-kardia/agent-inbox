"""B164: 再起動で作成 run の追跡が失われた pending exec_policy が無関係なスレッドへ漏れる。

bridge 再起動後は `_created_runs` / `_created_failed` / `_created_pid_thread`（メモリ）が
消えるため、作成時に保存した pending の `run_pid` は「追跡されていない pid」になる。
従来はこの時もヒューリスティック（直近の新規スレッドへ max(updated_at)）へ落ちていたため、
作成 run がセッションを作らずに終わっていた後に作られた無関係なスレッド（既定 yolo）が
readonly/standard を吸い取っていた。プロンプト一致で元スレッドだけを特定する。
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401
from test_pending_policy_bind import (  # noqa: E402
    _insert_hermes_session,
    _install_fake_hermes,
)

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    _clear_created_tracking()
    RunQueue.reset()
    yield
    _clear_created_tracking()
    RunQueue.reset()


def _clear_created_tracking() -> None:
    """bridge 再起動相当: 作成 run のインメモリ追跡だけを失わせる。"""
    with ReplyDispatcher._lock:
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
        ReplyDispatcher._create_policy_info.clear()


def _wait_created_exit(pid: int, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with ReplyDispatcher._lock:
            rec = ReplyDispatcher._created_runs.get(int(pid))
        if rec is None or rec.get("exited_at") is not None:
            return
        time.sleep(0.05)
    raise AssertionError("create run did not finish")


def _insert_hermes_user_message(session_id: str, text: str, ts: float) -> None:
    conn = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    conn.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, "user", text, None, ts, 1),
    )
    conn.commit()
    conn.close()


def _pending_count() -> int:
    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        row = conn.execute(
            "SELECT value FROM config WHERE key = 'pending_exec_policies_json'"
        ).fetchone()
    finally:
        conn.close()
    if not row or not row[0]:
        return 0
    import json

    try:
        data = json.loads(row[0])
    except Exception:
        return 0
    return len(data) if isinstance(data, list) else 0


def _state_policy(thread_id: str):
    conn = sqlite3.connect(os.environ["AGENT_INBOX_STATE_DB"])
    try:
        row = conn.execute(
            "SELECT exec_policy FROM thread_states WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    finally:
        conn.close()
    return row[0] if row else None


def test_lost_tracking_does_not_leak_policy_to_unrelated_thread(client, tmp_path, monkeypatch):
    """再起動後に現れた無関係な新規スレッドは yolo のまま。pending は破棄される。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)  # セッションを作らず即終了

    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={
            "agent": "hermes",
            "prompt": "first-prompt",
            "workspace": "/home/testuser",
            "exec_policy": "readonly",
        },
    )
    assert r.status_code == 202, r.text
    _wait_created_exit(r.json()["pid"])
    assert _pending_count() == 1

    # bridge 再起動: 作成 run の追跡が失われる（pending は state DB に残る）
    _clear_created_tracking()

    # その後に作られた無関係な新規スレッド（既定 yolo）
    _insert_hermes_session("later", "/home/testuser", time.time())
    listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert listed.status_code == 200
    policies = {item["id"]: item["exec_policy"] for item in listed.json()["items"]}
    assert policies["hermes:later"] == "yolo"
    assert _state_policy("hermes:later") in (None, "yolo")
    assert _pending_count() == 0


def test_lost_tracking_binds_own_thread_by_prompt_match(client, tmp_path, monkeypatch):
    """再起動後でも、プロンプトが一致する元スレッドには readonly が付く。"""
    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)

    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={
            "agent": "hermes",
            "prompt": "own-prompt",
            "workspace": "/home/testuser",
            "exec_policy": "readonly",
        },
    )
    assert r.status_code == 202, r.text
    _wait_created_exit(r.json()["pid"])

    _clear_created_tracking()

    now = time.time()
    _insert_hermes_session("own", "/home/testuser", now)
    _insert_hermes_user_message("own", "own-prompt", now)
    # 無関係な新規スレッドも同時に存在する（ヒューリスティックの max(updated_at) ならこちらを選ぶ）
    _insert_hermes_session("unrelated", "/home/testuser", now + 1)

    listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert listed.status_code == 200
    policies = {item["id"]: item["exec_policy"] for item in listed.json()["items"]}
    assert policies["hermes:own"] == "readonly"
    assert policies["hermes:unrelated"] == "yolo"
    assert _pending_count() == 0


def test_lost_tracking_binds_own_thread_even_after_state_row_created(client, tmp_path, monkeypatch):
    """状態行（既読などで既定 yolo の行）が先に出来ていても、プロンプト一致の元スレッドへ束縛する。

    B171: 再起動で作成 run の追跡が失われた後、アプリが既読マーク等で thread_states に
    行を作ると（exec_policy は既定 yolo）、pending の候補条件 `t.id not in known` から
    外れてしまい、プロンプト完全一致でも束縛されず pending が破棄されていた。
    ユーザーが readonly で作成したスレッドが、以後の /reply で --yolo 実行になる。
    """
    from agent_inbox_bridge.models import ThreadStatePatch
    from agent_inbox_bridge.state_store import StateStore

    headers = _get_auth_headers(client)
    _install_fake_hermes(tmp_path, monkeypatch)

    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={
            "agent": "hermes",
            "prompt": "own-prompt",
            "workspace": "/home/testuser",
            "exec_policy": "readonly",
        },
    )
    assert r.status_code == 202, r.text
    _wait_created_exit(r.json()["pid"])

    _clear_created_tracking()

    now = time.time()
    _insert_hermes_session("own", "/home/testuser", now)
    _insert_hermes_user_message("own", "own-prompt", now)
    # 既読マーク等で状態行が先に出来ている（exec_policy は既定 yolo）
    store = StateStore(os.environ["AGENT_INBOX_STATE_DB"])
    store.update_thread_state("hermes:own", ThreadStatePatch(unread=False))
    assert _state_policy("hermes:own") == "yolo"

    listed = client.get("/api/v1/threads?agent=hermes", headers=headers)
    assert listed.status_code == 200
    policies = {item["id"]: item["exec_policy"] for item in listed.json()["items"]}
    assert policies["hermes:own"] == "readonly"
    assert _state_policy("hermes:own") == "readonly"
    assert _pending_count() == 0
