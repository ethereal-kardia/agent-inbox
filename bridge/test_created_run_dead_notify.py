"""B117: bridge 停止中に終わった「作成 run（初回プロンプト）」の完了が通知されない。

(a) 現状（修正前）の実測:
  `active_runs` に仮行 `created:<pid>` が残り、bridge が止まっている間にその CLI が
  終了すると、起動時の `adopt_persisted_runs()` は `_adopt_created_row()` の
  「死んでいる」分岐で行を消すだけで、対応付け（スレッドIDの確定）も終了記録も行わない。
  セッション行は残っているのに `GET /runs?finished_only=true&since=0` は 0 件、
  `GET /threads/{id}/run` は running=false の全 null、完了通知(N1)は永久に落ちる。
  （通常 run は B82 で `_record_vanished_run()` が記録するが、作成 run は仮IDのため
   その経路を通らない）

(b) 修正: 死亡/pid再利用を検出したら、残っている一時クエリファイルのプロンプトと
  初回ユーザーメッセージが**完全一致**する新規スレッドが1本だけある場合に限り、
  そのスレッドへ対応付けてから終了 run として記録する（exit_code は推測せず None）。
  一致しない/曖昧な時は従来どおり通知しない（存在しない・別スレッドの thread_id を
  通知しないという契約は維持）。
"""

import os
import sqlite3
import subprocess
import sys
import time
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean(client):  # noqa: F811 - client を先に初期化して env を張る
    _clear_memory()
    RunQueue.reset()
    store = _store()
    ReplyDispatcher.attach_store(store)
    RunQueue.attach(store)
    yield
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
        ReplyDispatcher._created_failed.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
        ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._cancelling.clear()
    ReplyDispatcher._cancelling_pid.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _restart() -> StateStore:
    """bridge 再起動と同じ順序（メモリ破棄 → DB から復元 → adopt）。"""
    _clear_memory()
    RunQueue.reset()
    store = _store()
    ReplyDispatcher.attach_store(store)
    ReplyDispatcher.adopt_persisted_runs(store)
    RunQueue.attach(store)
    return store


def _seed_thread(prompt: str, updated_ago: float = 20.0) -> str:
    sid = "sess-" + uuid.uuid4().hex[:8]
    now = time.time()
    con = sqlite3.connect(os.environ["HERMES_STATE_DB"])
    con.execute(
        "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, None, None, "/tmp", now - updated_ago, now - updated_ago, None, 1, None, 0, 0, 0, "started"),
    )
    con.execute(
        "INSERT INTO messages (session_id, role, content, tool_name, timestamp, active) "
        "VALUES (?,?,?,?,?,?)",
        (sid, "user", prompt, None, now - updated_ago, 1),
    )
    con.commit()
    con.close()
    return f"hermes:{sid}"


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def _insert_created_row(store: StateStore, pid: int, started_ago: float, query_file: str) -> None:
    store.set_active_run(
        f"created:{pid}",
        pid,
        time.time() - started_ago,
        agent="hermes",
        log_path="/dev/null",
        query_file=query_file,
    )


def _auth_headers(client) -> dict:
    tok = client.post("/api/v1/pair/create").json()["pair_token"]
    jwt_token = client.post("/api/v1/pair/exchange", json={"pair_token": tok}).json()["access_token"]
    return {"Authorization": f"Bearer {jwt_token}"}


def test_dead_created_run_with_matching_prompt_is_notified(client, tmp_path):
    """一致するスレッドが1本だけなら、終了 run として記録され通知差分に出る。"""
    prompt = f"recover me {uuid.uuid4().hex[:8]}"
    tid = _seed_thread(prompt)
    prompt_file = tmp_path / "query.txt"
    prompt_file.write_text(prompt, encoding="utf-8")

    pid = _dead_pid()
    store = _store()
    _insert_created_row(store, pid, started_ago=30.0, query_file=str(prompt_file))

    store = _restart()

    finished = ReplyDispatcher.finished_runs(since=0)
    assert [(r["thread_id"], r["pid"]) for r in finished] == [(tid, pid)], finished
    assert finished[0]["agent"] == "hermes"
    assert finished[0]["exit_code"] is None  # 取れない値を捏造しない
    assert finished[0]["finished_at"] is not None
    assert store.list_active_runs() == []
    assert ReplyDispatcher.is_running(tid) is False

    headers = _auth_headers(client)
    runs = client.get("/api/v1/runs?finished_only=true&since=0", headers=headers).json()["runs"]
    assert [(r["thread_id"], r["pid"]) for r in runs] == [(tid, pid)], runs


def test_dead_created_run_with_unrelated_thread_is_not_notified(client, tmp_path):
    """プロンプトが一致しないスレッドを完了扱いにしない（偽の通知を出さない）。"""
    tid = _seed_thread("an unrelated prompt")
    prompt_file = tmp_path / "query.txt"
    prompt_file.write_text("the run I could not find", encoding="utf-8")

    pid = _dead_pid()
    store = _store()
    _insert_created_row(store, pid, started_ago=30.0, query_file=str(prompt_file))

    store = _restart()

    assert ReplyDispatcher.finished_runs(since=0) == []
    assert store.list_active_runs() == []
    assert ReplyDispatcher.is_running(tid) is False


def test_dead_created_run_with_ambiguous_prompt_is_not_bound(client, tmp_path):
    """同じプロンプトのスレッドが複数ある時は対応付けない（どちらか分からない）。"""
    prompt = f"duplicated {uuid.uuid4().hex[:8]}"
    tids = {_seed_thread(prompt), _seed_thread(prompt)}
    prompt_file = tmp_path / "query.txt"
    prompt_file.write_text(prompt, encoding="utf-8")

    pid = _dead_pid()
    store = _store()
    _insert_created_row(store, pid, started_ago=30.0, query_file=str(prompt_file))

    store = _restart()

    assert ReplyDispatcher.finished_runs(since=0) == []
    assert store.list_active_runs() == []
    for tid in tids:
        assert ReplyDispatcher.is_running(tid) is False


def test_dead_created_run_without_query_file_is_not_notified(client, tmp_path):
    """一時クエリファイルが無い（旧レコード等）なら対応付けず、通知もしない。"""
    tid = _seed_thread("no prompt file available")
    pid = _dead_pid()
    store = _store()
    store.set_active_run(
        f"created:{pid}", pid, time.time() - 30.0, agent="hermes", log_path="/dev/null", query_file=None
    )

    store = _restart()

    assert ReplyDispatcher.finished_runs(since=0) == []
    assert store.list_active_runs() == []
    assert ReplyDispatcher.is_running(tid) is False
