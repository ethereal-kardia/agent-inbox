"""adopted run の終了記録が「観測順序」でメタデータを失う（N1/N2）。

再起動を跨いだ run（adopted）は watcher が 1 秒間隔で死亡を観測して
`record_adopted_exit()` で終了 run を記録する。しかし `is_running()` は
adopted pid の死亡を観測すると、`record_adopted_exit()` を通さずに
`_adopted` と `active_runs` 行を先に捨てていた。

そのため、アプリの実行中表示（`GET /queue` の `running`）や `/reply`・キュー pump
（どれも `is_running()` を通る）が watcher より先に終了を観測すると、
`record_adopted_exit()` は `active_runs` 行から agent / started_at / log_path / cwd を
復元できず、agent="" / started_at=観測時刻（実行時間 0 秒）/ log_path=推測値 の
完了記録になり、完了通知(N1)の中身が壊れる。

修正: `is_running()` が adopted run の死亡を観測した時点で、行を捨てる前に
`record_adopted_exit()` と同じ記録経路を通す（記録は (thread_id, pid) で冪等）。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, _proc_start_ticks  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

TID = "hermes:adopted-meta"
LOG_PATH = "/tmp/agent-inbox-replies/reply-run.log"
CWD = "/home/kirin/workspace/agent-inbox"
STARTED_AGO = 12.3


def _reset_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
        ReplyDispatcher._cancelling_pid.clear()
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
    ReplyDispatcher._store = None


def _wait_watcher_done(timeout: float = 4.0) -> None:
    """watcher スレッドが終了を観測し終えるまで待つ（他テストの store へ漏らさない）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with ReplyDispatcher._lock:
            if TID not in ReplyDispatcher._adopted_watchers:
                return
        time.sleep(0.05)


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    _reset_memory()
    st = StateStore(str(tmp_path / "bridge_state.db"))
    yield st
    _wait_watcher_done()
    _reset_memory()


def _spawn_and_adopt(store: StateStore):
    """再起動前に dispatch された run を再現し、boot 相当で adopt する。"""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    started_at = time.time() - STARTED_AGO
    store.set_active_run(
        TID,
        proc.pid,
        started_at,
        agent="hermes",
        log_path=LOG_PATH,
        cwd=CWD,
        start_ticks=_proc_start_ticks(proc.pid),
    )
    ReplyDispatcher.attach_store(store)
    adopted = ReplyDispatcher.adopt_persisted_runs(store)
    assert adopted and adopted[0]["thread_id"] == TID
    ReplyDispatcher.watch_adopted_run(TID, proc.pid)  # boot 時と同じ watcher
    return proc, started_at


def _finish_rows(store: StateStore):
    return [
        r for r in store.list_finished_run_history(limit=50) if r["thread_id"] == TID
    ]


def _wait_finished(store: StateStore, timeout: float = 5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = _finish_rows(store)
        if rows:
            return rows
        time.sleep(0.05)
    return []


def test_status_poll_before_watcher_keeps_metadata(store):
    """アプリの状態ポーリングが watcher より先に終了を観測してもメタデータを保つ。"""
    proc, started_at = _spawn_and_adopt(store)
    proc.kill()
    proc.wait()

    # GET /queue(running) / reply / pump が通る経路。watcher(1s) より先に観測する。
    assert ReplyDispatcher.is_running(TID) is False

    rows = _wait_finished(store)
    assert rows, "adopted run の終了が履歴に残らない"
    row = rows[0]
    assert row["agent"] == "hermes"
    assert row["started_at"] == pytest.approx(started_at, abs=0.6)
    assert row["finished_at"] - row["started_at"] == pytest.approx(STARTED_AGO, abs=1.0)
    assert row["log_path"] == LOG_PATH
    assert row["cwd"] == CWD


def test_status_poll_alone_records_the_exit(store):
    """watcher が張られていない adopted run でも、状態確認が終了記録を残す。"""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    started_at = time.time() - STARTED_AGO
    store.set_active_run(
        TID,
        proc.pid,
        started_at,
        agent="hermes",
        log_path=LOG_PATH,
        cwd=CWD,
        start_ticks=_proc_start_ticks(proc.pid),
    )
    ReplyDispatcher.attach_store(store)
    ReplyDispatcher.adopt_persisted_runs(store)
    # watcher は張らない（boot の adopt 直後〜 watcher 登録前の窓に相当）
    proc.kill()
    proc.wait()

    assert ReplyDispatcher.is_running(TID) is False
    rows = _finish_rows(store)
    assert len(rows) == 1
    assert rows[0]["agent"] == "hermes"
    assert rows[0]["started_at"] == pytest.approx(started_at, abs=0.6)


def test_repeated_status_polls_do_not_duplicate_history(store):
    """冪等性: 状態確認を連打しても履歴行は1行のまま。"""
    proc, started_at = _spawn_and_adopt(store)
    proc.kill()
    proc.wait()

    for _ in range(5):
        assert ReplyDispatcher.is_running(TID) is False
    rows = _finish_rows(store)
    assert len(rows) == 1
    assert rows[0]["started_at"] == pytest.approx(started_at, abs=0.6)


def test_alive_adopted_run_is_not_recorded_as_finished(store):
    """実行中の adopted run を誤って終了記録しない（従来動作の維持）。"""
    proc, _ = _spawn_and_adopt(store)
    try:
        assert ReplyDispatcher.is_running(TID) is True
        assert _finish_rows(store) == []
    finally:
        proc.kill()
        proc.wait()
