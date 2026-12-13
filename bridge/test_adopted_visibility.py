"""B78: 再起動で引き継いだ(adopted) run が /runs と /threads/{id}/run から見えない。

前提の実測（修正前）: 隔離環境で「生きている CLI プロセス + active_runs 行」を用意して
`adopt_persisted_runs()` すると、`is_running()` は True なのに
`active_runs()` は []、`run_status()` は None だった（VERDICT: INVISIBLE）。
原因は `_runs` / `_active_procs`（Popen 持ち）だけを見ていたこと。adopted run は
Popen を持たないため、`/api/v1/runs` が空 → Android の「実行中」表示が消え、
追いかけポーリングも止まり、完了通知が最大15分遅れていた。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

import agent_inbox_bridge.main as bridge_main  # noqa: E402,F401
from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

THREAD = "hermes:h1"


@pytest.fixture(autouse=True)
def _clean(client, tmp_path):  # noqa: F811 - client を先に初期化するため依存させる
    _clear_memory()
    RunQueue.reset()
    ReplyDispatcher.attach_store(_store())
    RunQueue.attach(_store())
    procs = []
    yield procs
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()
    ReplyDispatcher._cancelling.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _start_adopted(procs: list, started_offset: float = -12.0, thread_id: str = THREAD) -> int:
    """生きている CLI 相当プロセスを active_runs 行つきで adopt させる。"""
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    procs.append(proc)
    _store().set_active_run(
        thread_id,
        proc.pid,
        time.time() + started_offset,
        agent="hermes",
        log_path="/tmp/test-adopted-visibility.log",
        cwd="/home/testuser",
    )
    adopted = ReplyDispatcher.adopt_persisted_runs(_store())
    assert any(row["thread_id"] == thread_id for row in adopted)
    return proc.pid


def test_adopted_run_appears_in_active_runs(_clean):
    pid = _start_adopted(_clean)

    runs = ReplyDispatcher.active_runs(tail_lines=0)

    assert len(runs) == 1
    run = runs[0]
    assert run["thread_id"] == THREAD
    assert run["pid"] == pid
    assert run["running"] is True
    assert run["finished_at"] is None
    assert run["elapsed_seconds"] >= 10.0
    assert run["log_path"] == "/tmp/test-adopted-visibility.log"


def test_adopted_run_visible_in_thread_run_status(_clean):
    pid = _start_adopted(_clean)

    status = ReplyDispatcher.run_status(THREAD, tail_lines=0)

    assert status is not None
    assert status["running"] is True
    assert status["pid"] == pid


def test_adopted_run_honours_since_filter(_clean):
    _start_adopted(_clean, started_offset=-600.0)
    now = time.time()

    assert ReplyDispatcher.active_runs(tail_lines=0, since=now - 60) == []
    assert len(ReplyDispatcher.active_runs(tail_lines=0, since=now - 1200)) == 1


def test_dead_adopted_run_disappears(_clean):
    pid = _start_adopted(_clean)
    os.kill(pid, 9)
    # テストでは pytest が親なので zombie のまま残る。実運用では init が reaper する。
    _clean[-1].wait(timeout=5)
    deadline = time.time() + 5.0
    while time.time() < deadline and ReplyDispatcher.active_runs(tail_lines=0):
        time.sleep(0.05)

    assert ReplyDispatcher.active_runs(tail_lines=0) == []
    assert ReplyDispatcher.run_status(THREAD, tail_lines=0) is None


def test_run_status_prefers_live_adopted_over_stale_finished(_clean):
    """再起動前の終了 run が _last_runs に復元されていても、走っている adopted run を優先する。"""
    _store().set_finished_run(
        THREAD, "hermes", 111, time.time() - 300, time.time() - 200, 0,
        "/tmp/old-finished.log", "/home/testuser",
    )
    ReplyDispatcher.attach_store(_store())  # 起動時と同じく _last_runs へ復元
    pid = _start_adopted(_clean)

    status = ReplyDispatcher.run_status(THREAD, tail_lines=0)

    assert status is not None
    assert status["running"] is True
    assert status["pid"] == pid
    assert status["log_path"] == "/tmp/test-adopted-visibility.log"


def test_runs_api_exposes_adopted_run(client, _clean):  # noqa: F811
    headers = _get_auth_headers(client)
    pid = _start_adopted(_clean)

    r = client.get("/api/v1/runs", headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["runs"][0]["thread_id"] == THREAD
    assert body["runs"][0]["running"] is True
    assert body["runs"][0]["pid"] == pid

    r2 = client.get(f"/api/v1/threads/{THREAD}/run", headers=headers)
    assert r2.status_code == 200
    assert r2.json()["running"] is True
