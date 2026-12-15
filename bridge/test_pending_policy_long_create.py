"""B192: 15分を超える作成 run でも exec_policy と run 追跡が失われない（N1/N2/N3）。

作成時の pending exec_policy と作成 run の追跡は、どちらも作成から 900 秒で
無条件に失効する。長い初回プロンプト（15分超）の間に一覧取得が来ないと、
(1) pending が消えて新規スレッドが既定 yolo のまま確定する（N3 fail-open）
(2) 作成 run が未対応付けのまま追跡を外れ、そのスレッドは /runs に出ず
    /reply で二重 spawn 可能・完了通知も落ちる（N1/N2）
実際には「作成 run がまだ生きている」ので、失効させる理由が無い。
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
time.sleep(float(os.environ.get("FAKE_SLEEP", "6")))
sys.exit(0)
'''


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._created_runs.clear()
        ReplyDispatcher._created_claimed.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
    ReplyDispatcher._cancelling.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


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
    for key in ("FAKE_NO_SESSION", "FAKE_SESSION_ID", "FAKE_CWD"):
        os.environ.pop(key, None)
    os.environ["FAKE_SLEEP"] = "6"
    os.environ["AGENT_INBOX_CREATED_UNBOUND_GRACE"] = "0"
    yield tmp_path
    os.environ["FAKE_SLEEP"] = "0.1"
    os.environ.pop("AGENT_INBOX_CREATED_UNBOUND_GRACE", None)
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ.pop("FAKE_SESSION_ID", None)
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _age_pending_and_create_run(pid: int, seconds: float = 901.0) -> None:
    """15分経過を再現する（pending と作成 run の時計だけを戻す）。"""
    store = _store()
    items = store.list_pending_exec_policies()
    assert len(items) == 1, f"前提: pending が1件積まれている (実際: {items})"
    old = time.time() - seconds
    store.set_pending_exec_policies([{**items[0], "created_at": old}])
    with ReplyDispatcher._lock:
        rec = ReplyDispatcher._created_runs.get(int(pid))
        assert rec is not None, "前提: 作成 run を追跡している"
        rec["started_at"] = old


def _wait_session_row(session_id: str, timeout: float = 6.0) -> None:
    """偽 hermes がセッション行を書くまで待つ（bridge へは問い合わせない）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
        try:
            row = con.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone()
        finally:
            con.close()
        if row:
            return
        time.sleep(0.05)
    raise AssertionError(f"session {session_id} was not written")


def _wait_create_run_exit(pid: int, timeout: float = 6.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with ReplyDispatcher._lock:
            rec = ReplyDispatcher._created_runs.get(int(pid))
        if rec is None or rec.get("exited_at") is not None:
            return
        time.sleep(0.05)
    raise AssertionError("create run did not finish")


def test_long_running_create_keeps_policy_and_tracking(client):
    """作成 run が生きている間、900秒を過ぎても policy と run 追跡を失わない。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_SESSION_ID"] = "slow-1"
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "long one", "exec_policy": "readonly"},
    )
    assert r.status_code == 202
    pid = r.json()["pid"]
    _wait_session_row("slow-1")

    # アプリを開かないまま15分経過（CLI はまだ走っている）
    _age_pending_and_create_run(pid)

    list_resp = client.get("/api/v1/threads", headers=headers)
    assert list_resp.status_code == 200
    detail = client.get("/api/v1/threads/hermes:slow-1", headers=headers)
    assert detail.status_code == 200
    run = client.get("/api/v1/threads/hermes:slow-1/run", headers=headers).json()
    policy = detail.json()["exec_policy"]
    assert (policy, run["running"]) == ("readonly", True), (
        f"policy={policy!r} running={run['running']!r} (期待: 'readonly' / True)"
    )


def test_expired_pending_of_dead_create_is_dropped(client):
    """作成 run が死んでいるのに期限切れの pending が残り、後の新規スレッドに漏れない。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SESSION_ID"] = "never-appears"
    os.environ["FAKE_SLEEP"] = "0.1"
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "first", "exec_policy": "readonly"},
    )
    assert r.status_code == 202
    store = _store()
    items = store.list_pending_exec_policies()
    assert len(items) == 1
    store.set_pending_exec_policies([{**items[0], "created_at": time.time() - 901.0}])
    # 作成 run は失敗して死んでいる（一覧取得で追跡が外れる）
    _wait_create_run_exit(r.json()["pid"])
    client.get("/api/v1/threads", headers=headers)
    assert store.list_pending_exec_policies(include_expired=True) == []

    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ["FAKE_SESSION_ID"] = "later-1"
    os.environ["FAKE_SLEEP"] = "2"
    r2 = client.post("/api/v1/threads", headers=headers, json={"agent": "hermes", "prompt": "second"})
    assert r2.status_code == 202
    _wait_session_row("later-1")
    later = client.get("/api/v1/threads/hermes:later-1", headers=headers)
    assert later.status_code == 200
    assert later.json()["exec_policy"] == "yolo"


def test_mutate_keeps_expired_pending_within_max_age(client):
    """pending の書き込み（add）で、TTL 超過でも上限内なら項目を消さない。"""
    store = _store()
    store.add_pending_exec_policy(agent="hermes", workspace="", policy="readonly", run_pid=999999)
    items = store.list_pending_exec_policies()
    assert len(items) == 1
    store.set_pending_exec_policies([{**items[0], "created_at": time.time() - 901.0}])
    # 別の作成要求が pending を書き込む（mutate）
    store.add_pending_exec_policy(agent="hermes", workspace="", policy="standard", run_pid=999998)
    kept = store.list_pending_exec_policies(include_expired=True)
    assert len(kept) == 2, f"期限切れの生きている pending が書き込みで消えた: {kept}"
    # 絶対上限（PENDING_EXEC_POLICY_MAX_AGE）を超えたものは掃除される
    too_old = time.time() - store.PENDING_EXEC_POLICY_MAX_AGE - 10.0
    store.set_pending_exec_policies([{**items[0], "created_at": too_old}])
    store.add_pending_exec_policy(agent="hermes", workspace="", policy="standard", run_pid=999997)
    kept2 = store.list_pending_exec_policies(include_expired=True)
    assert len(kept2) == 1, f"上限超過の pending が残った: {kept2}"
