"""B105: 新規スレッド作成の初回 run が、終了直後に次の run が載ると完了記録を失う。

バグ（実測）: `_finalize_created_run()` は `cls._runs[thread_id]` を引き直し、
`run.proc is proc` の時だけ終了を記録していた。一方 `is_running()` は poll() が
終わった proc を `_active_procs` から即座に外すため、プロセス終了直後〜reaper が
ロックを取るまでの間（log/query file の後始末はロックの前）に `/reply` が入ると
同じスレッドへ新しい run が載り、作成 run の完了が
`finished_runs` / `finished_run_history` のどちらにも残らない。

影響（N1/N2）:
  - 初回プロンプトの完了通知が永久に出ない（`/runs?finished_only=true&since=` 0件）
  - `active_runs` の行も pid 一致削除が走らず残り、bridge 再起動時に
    B82 の「停止中に終わった run」として exit_code=null の偽の完了が1件増える

dispatch 側の同型バグ（B94）は修正済み。作成 run のこの経路だけが未修正だった。
再現 window は reaper のロック前処理（unlink）で止めて確定的に作る。
"""

import os
import sqlite3
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge import adapters  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

NEW_FILE_PREFIX = "agent_inbox_new_"

FAKE_SOURCE = r'''
import os, sqlite3, sys, time
args = sys.argv[1:]
prompt = ""
if "--query-file" in args:
    prompt = open(args[args.index("--query-file") + 1], encoding="utf-8").read()
sid = "sess-" + (prompt.strip()[:20].replace(" ", "_") or "anon")
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("START %s %f\n" % (sid, time.time()))
if "--resume" not in args:
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    now = time.time()
    con.execute(
        "INSERT OR REPLACE INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, None, None, os.environ.get("HOME", "/tmp"), now, now, None, 1,
         None, 0, 0, 0, "started"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        (sid, "user", prompt or "hi", None, now, 1),
    )
    con.commit()
    con.close()
time.sleep(float(os.environ.get("FAKE_SLEEP", "1.5")))
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as fh:
    fh.write("END %s %f\n" % (sid, time.time()))
'''


@pytest.fixture(autouse=True)
def _clean(client, tmp_path, monkeypatch):  # noqa: F811 - client を先に初期化する
    _clear_memory()
    RunQueue.reset()
    ReplyDispatcher.attach_store(_store())
    RunQueue.attach(_store())
    fake_py = tmp_path / "fake_hermes.py"
    fake_py.write_text(FAKE_SOURCE, encoding="utf-8")
    fake_sh = tmp_path / "fake_hermes.sh"
    fake_sh.write_text(f"#!/usr/bin/env bash\nexec python3 {fake_py} \"$@\"\n", encoding="utf-8")
    fake_sh.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake_sh))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "fake.log"))
    monkeypatch.setenv("FAKE_SLEEP", "1.5")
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
        ReplyDispatcher._created_pid_thread.clear()
        ReplyDispatcher._created_pid_thread_ts.clear()
    ReplyDispatcher._cancelling.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _auth_headers(client) -> dict:
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    jwt_token = client.post("/api/v1/pair/exchange", json={"pair_token": tok}).json()[
        "access_token"
    ]
    return {"Authorization": f"Bearer {jwt_token}"}


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _wait_new_thread(client, headers, known: set, timeout: float = 10.0) -> str:
    found = {}

    def _poll() -> bool:
        for t in client.get("/api/v1/threads", headers=headers).json()["items"]:
            if t["id"] not in known:
                found["id"] = t["id"]
                return True
        return False

    assert _wait_until(_poll, timeout=timeout), "created thread did not appear"
    return found["id"]


def _hold_reaper_in_cleanup(monkeypatch):
    """作成 run の reaper をロック前処理（query file の unlink）で一度だけ止める。"""
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    real_unlink = os.unlink

    def slow_unlink(path, *args, **kwargs):
        if NEW_FILE_PREFIX in str(path) and calls["n"] == 0:
            calls["n"] += 1
            entered.set()
            release.wait(timeout=20)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(adapters.os, "unlink", slow_unlink)
    return entered, release


def _history_pids(store: StateStore, thread_id: str):
    return sorted(int(r["pid"]) for r in store.list_finished_run_history(thread_id=thread_id))


def _open_created_run(client, headers):
    known = {t["id"] for t in client.get("/api/v1/threads", headers=headers).json()["items"]}
    resp = client.post(
        "/api/v1/threads", json={"agent": "hermes", "prompt": "first prompt"}, headers=headers
    )
    assert resp.status_code == 202, resp.text
    pid = resp.json()["pid"]
    tid = _wait_new_thread(client, headers, known)
    assert _wait_until(lambda: ReplyDispatcher.is_running(tid)), "created run is not tracked"
    status = client.get(f"/api/v1/threads/{tid}/run", headers=headers).json()
    assert status["pid"] == pid and status["running"] is True, status
    return tid, pid


def test_created_run_completion_survives_slot_replacement(client, monkeypatch):
    """作成 run の終了直後に同じスレッドへ次の run が載っても、完了が記録される。"""
    headers = _auth_headers(client)
    store = _store()
    entered, release = _hold_reaper_in_cleanup(monkeypatch)
    tid, pid1 = _open_created_run(client, headers)
    try:
        assert entered.wait(10), "created-run reaper never reached the pre-lock cleanup"
        # 実運用の window: プロセスは終了済みだが reaper はまだロックを取っていない。
        assert ReplyDispatcher.is_running(tid) is False
        monkeypatch.setenv("FAKE_SLEEP", "0.15")
        resp = client.post(
            f"/api/v1/threads/{tid}/reply", json={"message": "second"}, headers=headers
        )
        assert resp.status_code == 202, resp.text
        pid2 = resp.json()["pid"]
        assert pid2 != pid1
    finally:
        release.set()

    assert _wait_until(lambda: pid2 in _history_pids(store, tid)), _history_pids(store, tid)
    assert _wait_until(lambda: pid1 in _history_pids(store, tid)), (
        "created run pid %s finished but was dropped from finished history: %s"
        % (pid1, _history_pids(store, tid))
    )
    finished = {
        run["pid"]
        for run in client.get(
            "/api/v1/runs?finished_only=true&since=0", headers=headers
        ).json()["runs"]
    }
    assert {pid1, pid2} <= finished, finished


def test_created_run_does_not_regress_latest(client, monkeypatch):
    """遅れて届いた作成 run の終了記録が、より新しい終了 run の行を上書きしない。"""
    headers = _auth_headers(client)
    store = _store()
    entered, release = _hold_reaper_in_cleanup(monkeypatch)
    tid, pid1 = _open_created_run(client, headers)
    try:
        assert entered.wait(10)
        assert ReplyDispatcher.is_running(tid) is False
        monkeypatch.setenv("FAKE_SLEEP", "0.1")
        resp = client.post(
            f"/api/v1/threads/{tid}/reply", json={"message": "second"}, headers=headers
        )
        assert resp.status_code == 202, resp.text
        pid2 = resp.json()["pid"]
        assert _wait_until(
            lambda: any(r["pid"] == pid2 for r in store.list_finished_runs())
        ), store.list_finished_runs()
    finally:
        release.set()

    assert _wait_until(lambda: pid1 in _history_pids(store, tid)), _history_pids(store, tid)
    latest = [r["pid"] for r in store.list_finished_runs() if r["thread_id"] == tid]
    assert latest == [pid2], latest
    status = ReplyDispatcher.run_status(tid)
    assert status is not None and status["pid"] == pid2


def test_created_run_leaves_no_stale_active_row(client, monkeypatch):
    """置き換えられても、作成 run の active_runs 行は pid 一致で消える。"""
    headers = _auth_headers(client)
    store = _store()
    entered, release = _hold_reaper_in_cleanup(monkeypatch)
    tid, pid1 = _open_created_run(client, headers)
    try:
        assert entered.wait(10)
        assert ReplyDispatcher.is_running(tid) is False
        monkeypatch.setenv("FAKE_SLEEP", "0.1")
        resp = client.post(
            f"/api/v1/threads/{tid}/reply", json={"message": "second"}, headers=headers
        )
        assert resp.status_code == 202, resp.text
        pid2 = resp.json()["pid"]
    finally:
        release.set()

    assert _wait_until(lambda: not ReplyDispatcher.is_running(tid))
    assert _wait_until(lambda: pid1 in _history_pids(store, tid)), _history_pids(store, tid)
    # B176: `is_running()` は proc.poll() が終了を返した時点で False になるが、reaper は
    # その後で履歴を書き、最後に active_runs 行を消す（B118 と同じ同期不足）。
    # 行の消滅を猶予つきで待たないと、負荷時に「消える前の行」を見て flake する
    # （実測: full pytest 1 failed / 620 passed、4ファイル連続6回中1回
    #  test_created_run_reap_replaced.py:254 で pid2 の行が残存）。
    assert _wait_until(
        lambda: not any(int(r["pid"]) in (pid1, pid2) for r in store.list_active_runs()),
        timeout=5.0,
    ), store.list_active_runs()
    active_pids = {int(r["pid"]) for r in store.list_active_runs()}
    assert pid1 not in active_pids, active_pids
    assert pid2 not in active_pids, active_pids
