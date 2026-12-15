"""作成時のスレッド一覧取得が失敗しても初回プロンプトの run を追跡する。

`create_session()` は作成直前のスレッド一覧（`_agent_threads`）が取れないと
`created_known_ids is None` になり、作成 run を `_created_runs` / `active_runs`
に一切載せずに戻っていた（fail-open）。その状態では:
  - GET /runs に出ない / GET /threads/{id}/run が running=false
  - 実行中の POST /reply が 202 で同じセッションへ二重 spawn
  - POST /cancel が効かない（初回プロンプトの argv にセッションIDが無い）
  - 終了しても完了通知(N1)の差分に現れない
一覧の一時的な失敗（DB ロック・CLI エラー）でこの穴に入るため、
スナップショット無しでも追跡し、プロンプト完全一致の1本にだけ束縛する。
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
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
    ReplyDispatcher._cancelling.clear()
    ReplyDispatcher._cancelling_pid.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _fail_snapshot_once(monkeypatch) -> None:
    """create_session の作成直前スナップショット（最初の1回）だけ失敗させる。"""
    original = HermesAdapter.get_threads
    state = {"failed": False}

    def flaky(*args, **kwargs):
        if not state["failed"]:
            state["failed"] = True
            raise RuntimeError("transient listing failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(HermesAdapter, "get_threads", staticmethod(flaky))


def _insert_thread(session_id: str, prompt: str, ts: float) -> None:
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    con.execute(
        "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (session_id, None, None, "/home/testuser", ts, ts, None, 1, None, 0, 0, 0, "started"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        (session_id, "user", prompt, None, ts, 1),
    )
    con.commit()
    con.close()


def test_created_run_is_tracked_when_snapshot_listing_fails(client, _clean, monkeypatch):
    os.environ["FAKE_SLEEP"] = "3"
    headers = _get_auth_headers(client)
    _fail_snapshot_once(monkeypatch)
    r = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": "snapshot_probe_181"},
        headers=headers,
    )
    assert r.status_code == 202
    pid = r.json()["pid"]

    # 追跡対象に入っている（修正前は _created_runs にも active_runs にも載らない）
    assert ReplyDispatcher.created_run_tracked(pid) is True
    row = _store().get_active_run(f"created:{pid}", pid)
    assert row is not None and row["pid"] == pid

    # 一覧が復帰したらプロンプト一致の新規スレッドへ束縛され、実行中として見える
    thread_id = None
    ids: list = []
    deadline = time.time() + 5.0
    while time.time() < deadline:
        data = client.get("/api/v1/threads", headers=headers).json()
        ids = [t["id"] for t in data["items"]]
        if "hermes:sess-snapshot_probe_181" in ids:
            thread_id = "hermes:sess-snapshot_probe_181"
            break
        time.sleep(0.1)
    assert thread_id is not None, ids
    live = client.get("/api/v1/runs", headers=headers).json()
    mine_live = [x for x in live["runs"] if x["thread_id"] == thread_id]
    assert mine_live and mine_live[0]["pid"] == pid and mine_live[0]["running"] is True
    status = client.get(f"/api/v1/threads/{thread_id}/run", headers=headers).json()
    assert status["running"] is True and status["pid"] == pid
    # 実行中の reply は二重 spawn せず 409（キューへ誘導）
    rep = client.post(f"/api/v1/threads/{thread_id}/reply", json={"message": "second"}, headers=headers)
    assert rep.status_code == 409


def test_snapshot_failure_does_not_bind_unrelated_recent_thread(client, _clean, monkeypatch):
    os.environ["FAKE_NO_SESSION"] = "1"
    os.environ["FAKE_SLEEP"] = "2"
    headers = _get_auth_headers(client)
    # 作成より前から存在する無関係なスレッド（直近に更新済み）
    _insert_thread("foreign-recent", "someone else's prompt", time.time() - 1.0)
    _fail_snapshot_once(monkeypatch)
    r = client.post("/api/v1/threads", json={"agent": "hermes", "prompt": "snapshot_probe_181"}, headers=headers)
    assert r.status_code == 202
    time.sleep(0.3)
    client.get("/api/v1/threads", headers=headers)
    with ReplyDispatcher._lock:
        assert "hermes:foreign-recent" not in ReplyDispatcher._last_runs
        assert "hermes:foreign-recent" not in ReplyDispatcher._active_procs
    live = client.get("/api/v1/runs", headers=headers).json()
    assert live["total"] == 0


def test_snapshot_failure_policy_is_not_stolen_by_unrelated_thread(client, _clean, monkeypatch):
    os.environ["FAKE_SLEEP"] = "2"
    headers = _get_auth_headers(client)
    _insert_thread("foreign-recent", "someone else's prompt", time.time() - 1.0)
    _fail_snapshot_once(monkeypatch)
    r = client.post(
        "/api/v1/threads",
        json={"agent": "hermes", "prompt": "snapshot_probe_181", "exec_policy": "readonly"},
        headers=headers,
    )
    assert r.status_code == 202
    deadline = time.time() + 4.0
    by_id = {}
    while time.time() < deadline:
        data = client.get("/api/v1/threads", headers=headers).json()
        by_id = {t["id"]: t for t in data["items"]}
        if "hermes:sess-snapshot_probe_181" in by_id:
            break
        time.sleep(0.1)
    assert by_id["hermes:foreign-recent"]["exec_policy"] == "yolo"
    assert by_id["hermes:sess-snapshot_probe_181"]["exec_policy"] == "readonly"
