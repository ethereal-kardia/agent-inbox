"""B93: 作成時に指定した exec_policy は「その作成 run のスレッド」にだけ効く。

修正前の穴（N3）:
  作成 CLI がセッションを作らずに終了した場合（認証エラー・不正モデル・一時的な失敗など）、
  pending な exec_policy は TTL(900s) まで残り、候補条件が「作成要求の時点で存在しなかった
  直近スレッド」だけだったため、その後に作られた無関係なスレッド（既定 yolo）へ吸い取られていた。
  結果、ユーザーが明示していないのに新しいスレッドが readonly/standard で走る。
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
time.sleep(float(os.environ.get("FAKE_SLEEP", "0.4")))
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
    for key in ("FAKE_NO_SESSION", "FAKE_SESSION_ID", "FAKE_CWD"):
        os.environ.pop(key, None)
    os.environ["FAKE_SLEEP"] = "0.4"
    # セッションを作らずに終わった作成 run の pending 破棄猶予（本番既定 30 秒）を 0 にする
    os.environ["AGENT_INBOX_CREATED_UNBOUND_GRACE"] = "0"
    yield tmp_path
    os.environ.pop("AGENT_INBOX_CREATED_UNBOUND_GRACE", None)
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


def _wait_created_run_exit(pid: int, timeout: float = 8.0) -> None:
    """作成 run のプロセスが終わるまで待つ（スレッドID未確定の run は /runs に出ない）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with ReplyDispatcher._lock:
            rec = ReplyDispatcher._created_runs.get(int(pid))
        if rec is None or rec.get("exited_at") is not None:
            return
        time.sleep(0.05)
    raise AssertionError("create run did not finish")


def _wait_thread(client, headers, thread_id: str, timeout: float = 8.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = client.get(f"/api/v1/threads/{thread_id}", headers=headers)
        if r.status_code == 200:
            return r.json()
        time.sleep(0.05)
    raise AssertionError(f"thread {thread_id} did not appear")


def test_failed_create_does_not_leak_policy_to_next_thread(client):
    """セッションを作らずに終わった作成の readonly が、次の無関係な作成へ漏れない。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SESSION_ID"] = "never-appears"
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "first", "exec_policy": "readonly"},
    )
    assert r.status_code == 202
    _wait_created_run_exit(r.json()["pid"])
    # アプリと同じく一覧を取り直す（ここで pending が解決される）
    assert client.get("/api/v1/threads", headers=headers).status_code == 200
    # 新規スレッドは現れていないので、束縛は起きていない
    assert not any(
        t["id"].startswith("hermes:never-appears")
        for t in client.get("/api/v1/threads", headers=headers).json()["items"]
    )

    # その後に作られた無関係なスレッド（既定 yolo）がポリシーを吸い取らない
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ["FAKE_SESSION_ID"] = "later-1"
    r2 = client.post("/api/v1/threads", headers=headers, json={"agent": "hermes", "prompt": "second"})
    assert r2.status_code == 202
    later = _wait_thread(client, headers, "hermes:later-1")
    assert later["exec_policy"] == "yolo"


def test_failed_create_drops_pending_policy(client):
    """セッションを作らずに終わった作成の pending は破棄される（TTL まで残らない）。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SESSION_ID"] = "never-appears"
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "first", "exec_policy": "standard"},
    )
    assert r.status_code == 202
    assert _store().list_pending_exec_policies(), "前提: 作成直後は pending が積まれる"

    _wait_created_run_exit(r.json()["pid"])
    client.get("/api/v1/threads", headers=headers)
    assert _store().list_pending_exec_policies() == []


def test_create_policy_applies_to_its_own_thread(client):
    """正常な作成では、その作成 run のスレッドにだけ policy が付く（回帰）。"""
    headers = _get_auth_headers(client)
    os.environ["FAKE_SESSION_ID"] = "own-1"
    r = client.post(
        "/api/v1/threads",
        headers=headers,
        json={"agent": "hermes", "prompt": "own", "exec_policy": "readonly"},
    )
    assert r.status_code == 202
    detail = _wait_thread(client, headers, "hermes:own-1")
    assert detail["exec_policy"] == "readonly"
    # 既存スレッド（h1）は影響を受けない
    assert client.get("/api/v1/threads/hermes:h1", headers=headers).json()["exec_policy"] == "yolo"
    assert _store().list_pending_exec_policies() == []
