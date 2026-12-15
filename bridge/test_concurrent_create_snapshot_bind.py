"""同時作成のうち1本だけスナップショット取得に失敗しても両方の run を束縛する。

`bind_created_runs` は同一エージェントの未対応付け created run に snapshot_missing が
1本でも混ざると、`len(recs) != 1` でエージェント全体の束縛を見送っていた。そのため
「作成1（スナップショット成功）+ 作成2（一覧の一時失敗）」が同時に未束縛だと、
正常な作成1まで束縛されず TTL(900s) の間:
  - GET /runs に出ない / GET /threads/{id}/run が running=false
  - 実行中の POST /reply が 202 で二重 spawn
  - POST /cancel が効かない
  - 完了通知(N1)が落ちる
正常な rec は ID 差分で、失敗した rec はプロンプト完全一致で、それぞれ独立に
束縛できるべき。
"""

import os
import sqlite3
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import HermesAdapter, ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

FAKE_SOURCE = r'''
import os, sqlite3, sys, time
args = sys.argv[1:]
sid = os.environ.get("FAKE_SESSION_ID")
prompt = ""
if "--query-file" in args:
    prompt = open(args[args.index("--query-file") + 1], encoding="utf-8").read()
if not sid:
    sid = "sess-" + (prompt.strip()[:20].replace(" ", "_") or "anon")
log = os.environ["FAKE_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write("START %s %f\n" % (sid, time.time()))
if "--resume" not in args:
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
time.sleep(float(os.environ.get("FAKE_SLEEP", "2")))
with open(log, "a", encoding="utf-8") as fh:
    fh.write("END %s %f\n" % (sid, time.time()))
sys.exit(0)
'''


@pytest.fixture(autouse=True)
def _clean(client, tmp_path):  # noqa: F811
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
    for key in ("FAKE_NO_SESSION", "FAKE_SESSION_ID", "FAKE_CWD", "FAKE_EXIT"):
        os.environ.pop(key, None)
    os.environ["FAKE_SLEEP"] = "3"
    yield tmp_path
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
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
    ReplyDispatcher._cancelling.clear()
    ReplyDispatcher._cancelling_pid.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _fail_second_snapshot(monkeypatch) -> None:
    """create_session のスナップショット（_agent_threads）を2回目だけ失敗させる。"""
    original = ReplyDispatcher._agent_threads
    calls = {"n": 0}

    def flaky(agent):
        calls["n"] += 1
        if calls["n"] == 2:
            return None
        return original(agent)

    monkeypatch.setattr(ReplyDispatcher, "_agent_threads", staticmethod(flaky))


def _wait_thread(client, headers, sid: str, timeout: float = 5.0) -> str:
    want = f"hermes:{sid}"
    deadline = time.time() + timeout
    ids = []
    while time.time() < deadline:
        data = client.get("/api/v1/threads", headers=headers).json()
        ids = [t["id"] for t in data["items"]]
        if want in ids:
            return want
        time.sleep(0.05)
    raise AssertionError(f"{want} not in {ids}")


def test_normal_rec_binds_when_another_create_snapshot_missing(client, _clean, monkeypatch):
    headers = _get_auth_headers(client)
    _fail_second_snapshot(monkeypatch)
    r1 = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "alpha"}, headers=headers)
    assert r1.status_code == 202
    pid1 = r1.json()["pid"]
    r2 = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "beta"}, headers=headers)
    assert r2.status_code == 202
    pid2 = r2.json()["pid"]

    # 両方のスレッドが揃った一覧で束縛が走る（この時点の recs は2本、うち1本 snapshot_missing）
    time.sleep(0.5)
    t1 = _wait_thread(client, headers, "sess-alpha")
    t2 = _wait_thread(client, headers, "sess-beta")

    s1 = client.get(f"/api/v1/threads/{t1}/run", headers=headers).json()
    s2 = client.get(f"/api/v1/threads/{t2}/run", headers=headers).json()
    assert s1["running"] is True and s1["pid"] == pid1
    assert s2["running"] is True and s2["pid"] == pid2

    live = client.get("/api/v1/runs", headers=headers).json()
    by_thread = {x["thread_id"]: x["pid"] for x in live["runs"]}
    assert by_thread.get(t1) == pid1
    assert by_thread.get(t2) == pid2
