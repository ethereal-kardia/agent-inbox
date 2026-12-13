"""B90: 新規スレッド作成(POST /threads)の初回プロンプトも run として追跡する。

修正前は create_session のプロセスがどの構造にも載らず、
  - GET /runs に出ない（アプリの実行中表示が出ない）
  - GET /threads/{id}/run が running=false
  - POST /cancel が not_running（止められない）
  - 実行中の POST /reply が同じセッションへ二重 spawn（202）
  - 終了しても完了通知(N1)の差分APIに現れない
という穴があった（実測は .autoloop/PROGRESS.md サイクル43）。
修正後は「作成直前のスレッド一覧」との差分でスレッドIDを1:1対応付け、
dispatch と同じ run 構造に載せる。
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
sid = os.environ.get("FAKE_SESSION_ID")
prompt = ""
if "--query-file" in args:
    prompt = open(args[args.index("--query-file") + 1], encoding="utf-8").read()
elif any(a.startswith("--print=") for a in args):
    prompt = [a for a in args if a.startswith("--print=")][0][8:]
if not sid:
    sid = "sess-" + (prompt.strip()[:20].replace(" ", "_") or "anon")
log = os.environ["FAKE_LOG"]
with open(log, "a", encoding="utf-8") as fh:
    fh.write("START %s %f\n" % (sid, time.time()))
if "--resume" not in args and not os.environ.get("FAKE_NO_SESSION"):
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
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


@pytest.fixture(autouse=True)
def _clean(client, tmp_path):  # noqa: F811 - client を先に初期化するため依存させる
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
    os.environ.pop("FAKE_NO_SESSION", None)
    os.environ.pop("FAKE_SESSION_ID", None)
    os.environ.pop("FAKE_CWD", None)
    os.environ.pop("FAKE_EXIT", None)
    os.environ["FAKE_SLEEP"] = "2"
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
    ReplyDispatcher._cancelling.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _wait_thread(client, headers, prefix: str, timeout: float = 6.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = client.get("/api/v1/threads", headers=headers).json()
        for t in data["items"]:
            if t["id"].startswith(prefix):
                return t["id"]
        time.sleep(0.05)
    raise AssertionError(f"thread {prefix} did not appear")


def _wait_not_running(client, headers, thread_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers).json()
        if not last["running"]:
            return last
        time.sleep(0.1)
    raise AssertionError(f"run did not finish: {last}")


def _wait_finished(client, headers, thread_id: str, count: int, timeout: float = 12.0) -> list:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = client.get(
            "/api/v1/runs",
            params={"finished_only": "true", "since": 0, "tail": 0},
            headers=headers,
        ).json()["runs"]
        hits = [r for r in rows if r["thread_id"] == thread_id]
        if len(hits) >= count:
            return hits
        time.sleep(0.1)
    raise AssertionError(f"finished runs for {thread_id} < {count}: {rows}")


def _events(tmp_path) -> list:
    path = tmp_path / "fake.log"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 3:
            out.append((parts[0], parts[1], float(parts[2])))
    return out


def test_initial_run_is_visible_and_notified(client, _clean):
    headers = _get_auth_headers(client)
    r = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": "hello", "exec_policy": "readonly"},
        headers=headers,
    )
    assert r.status_code == 202
    pid = r.json()["pid"]

    thread_id = _wait_thread(client, headers, "hermes:sess-hello")
    live = client.get("/api/v1/runs", headers=headers).json()
    mine = [x for x in live["runs"] if x["thread_id"] == thread_id]
    assert mine and mine[0]["running"] is True and mine[0]["pid"] == pid
    status = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers).json()
    assert status["running"] is True and status["pid"] == pid

    _wait_not_running(client, headers, thread_id)
    hits = _wait_finished(client, headers, thread_id, 1)
    assert hits[0]["exit_code"] == 0
    assert client.get("/api/v1/runs", headers=headers).json()["total"] == 0
    assert os.listdir(os.environ["AGENT_INBOX_REPLY_LOG_DIR"])


def test_reply_during_initial_run_is_rejected_and_queued(client, _clean):
    headers = _get_auth_headers(client)
    r = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "hello"}, headers=headers)
    assert r.status_code == 202
    thread_id = _wait_thread(client, headers, "hermes:sess-hello")

    rep = client.post(f"/api/v1/threads/{thread_id}/reply", json={"message": "second"}, headers=headers)
    assert rep.status_code == 409

    q = client.post(f"/api/v1/threads/{thread_id}/queue", json={"message": "queued"}, headers=headers)
    assert q.status_code == 202
    assert q.json()["status"] == "queued"

    hits = _wait_finished(client, headers, thread_id, 2)
    assert {h["exit_code"] for h in hits} == {0}
    # 2本が重なっていないこと（作成 run → キュー run の順）
    events = _events(_clean)
    assert len(events) == 4
    assert events[0][0] == "START" and events[1][0] == "END"
    assert events[2][0] == "START" and events[3][0] == "END"
    assert events[2][2] >= events[1][2]


def test_cancel_stops_initial_run(client, _clean):
    os.environ["FAKE_SLEEP"] = "30"
    headers = _get_auth_headers(client)
    r = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "hello"}, headers=headers)
    assert r.status_code == 202
    thread_id = _wait_thread(client, headers, "hermes:sess-hello")

    can = client.post(f"/api/v1/threads/{thread_id}/cancel", headers=headers)
    assert can.status_code == 200 and can.json()["cancelled"] is True
    status = _wait_not_running(client, headers, thread_id, timeout=8.0)
    assert status["running"] is False and status["exit_code"] == -15
    hits = _wait_finished(client, headers, thread_id, 1)
    assert hits[0]["exit_code"] == -15


def test_run_that_finishes_before_first_listing_is_still_notified(client, _clean):
    os.environ["FAKE_SLEEP"] = "0.4"
    headers = _get_auth_headers(client)
    r = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "hello"}, headers=headers)
    assert r.status_code == 202
    time.sleep(1.5)  # 一覧を踏まずに終わらせる（reaper 側の対応付け経路）
    hits = _wait_finished(client, headers, "hermes:sess-hello", 1)
    assert hits[0]["exit_code"] == 0
    assert hits[0]["running"] is False


def test_created_run_is_not_bound_to_an_older_unrelated_thread(client, _clean):
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SLEEP"] = "0.5"
    headers = _get_auth_headers(client)
    r = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "hello"}, headers=headers)
    assert r.status_code == 202
    time.sleep(0.1)
    # 作成より前に始まっていた無関係なスレッドが後から見えるようになる（スナップショット外）
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    old = time.time() - 120
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("foreign-1", None, "unrelated", "/home/testuser", old, old, None, 1, old, 0, 0, 0, None),
    )
    con.commit()
    con.close()
    time.sleep(1.2)
    client.get("/api/v1/threads", headers=headers)
    with ReplyDispatcher._lock:
        assert "hermes:foreign-1" not in ReplyDispatcher._last_runs
        assert "hermes:foreign-1" not in ReplyDispatcher._active_procs
    rows = client.get(
        "/api/v1/runs", params={"finished_only": "true", "since": 0}, headers=headers
    ).json()["runs"]
    assert [x for x in rows if x["thread_id"] == "hermes:foreign-1"] == []


def test_each_created_session_binds_to_its_own_thread(client, _clean):
    os.environ["FAKE_SLEEP"] = "1.5"
    headers = _get_auth_headers(client)
    first = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "alpha"}, headers=headers)
    assert first.status_code == 202
    a = _wait_thread(client, headers, "hermes:sess-alpha")
    second = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "beta"}, headers=headers)
    assert second.status_code == 202
    b = _wait_thread(client, headers, "hermes:sess-beta")

    sa = client.get(f"/api/v1/threads/{a}/run", headers=headers).json()
    sb = client.get(f"/api/v1/threads/{b}/run", headers=headers).json()
    assert sa["pid"] == first.json()["pid"]
    assert sb["pid"] == second.json()["pid"]
    assert sa["running"] is True and sb["running"] is True
    _wait_finished(client, headers, a, 1)
    _wait_finished(client, headers, b, 1)
