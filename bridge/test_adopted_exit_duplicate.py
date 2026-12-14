"""adopted run の終了記録が二重になり、完了通知(N1)が重複する（B102）。

B101 で `is_running()` も adopted run の死亡を観測した時点で `record_adopted_exit()`
を通すようになった。つまり adopted run の終了記録には観測者が2つある:

  1. アプリの状態ポーリング（`GET /queue` の running・`/reply`・キュー pump → `is_running`）
  2. boot 時に張られる 1 秒間隔の watcher（`watch_adopted_run`）

冪等性は `_last_runs[thread_id]` が同じ pid を指していることだけを条件にしていたため、
両者の間（最大 1 秒）に同じスレッドで次の run が走って終わると `_last_runs` が
そちらに置き換わり、watcher が**同じ adopted run をもう一度**記録していた。

結果:
- `finished_run_history` に同じ run が2行（finished_at が違う）→
  `GET /runs?finished_only=true&since=` が同じ run を2件返し、Android は
  `thread_id@finished_at` で一意化するので**通知が2回**出る。
- `finished_runs`（スレッドごとの最新1行）が古い run で上書きされ、再起動後の
  `GET /threads/{id}/run` が「一つ前の run」を最新として返す。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunRecord, _proc_start_ticks  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

TID = "hermes:adopted-dup"
LOG_PATH = "/tmp/agent-inbox-replies/reply-run.log"
CWD = "/home/kirin/workspace/agent-inbox"
STARTED_AGO = 9.5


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
        ReplyDispatcher._adopted_exit_recorded.clear()
    ReplyDispatcher._store = None


def _wait_watcher_done(timeout: float = 4.0) -> None:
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


def _history_rows(store: StateStore):
    return [r for r in store.list_finished_run_history(limit=50) if r["thread_id"] == TID]


def _newer_run_record(pid: int = 424242) -> RunRecord:
    """同じスレッドで「あとから走って終わった」run を模す。"""
    rec = RunRecord(
        thread_id=TID,
        agent="hermes",
        pid=pid,
        started_at=time.time() - 0.5,
        log_path=LOG_PATH,
        cwd=CWD,
        proc=None,
    )
    rec.finished_at = time.time()
    rec.exit_code = 0
    return rec


def test_watcher_does_not_record_the_same_adopted_run_twice(store):
    """状態確認が先に記録した後、watcher が同じ run をもう一度記録しない。"""
    proc, started_at = _spawn_and_adopt(store)
    proc.kill()
    proc.wait()

    # 1人目の観測者（アプリの状態ポーリング相当）が先に終了を記録する
    assert ReplyDispatcher.is_running(TID) is False
    assert len(_history_rows(store)) == 1

    # その直後（watcher の 1 秒以内）に同じスレッドで次の run が走って終わる
    newer = _newer_run_record()
    with ReplyDispatcher._lock:
        ReplyDispatcher._last_runs[TID] = newer

    # 2人目の観測者（watcher）が同じ adopted run の終了を記録する
    ReplyDispatcher.record_adopted_exit(TID, proc.pid)

    rows = _history_rows(store)
    assert len(rows) == 1, f"同じ run が二重に記録された: {rows}"
    assert rows[0]["pid"] == proc.pid
    assert rows[0]["started_at"] == pytest.approx(started_at, abs=0.6)


def test_duplicate_record_does_not_emit_a_second_notification(store):
    """通知の差分APIが同じ run を2件返さない（N1 の重複通知防止）。"""
    proc, _ = _spawn_and_adopt(store)
    t0 = time.time()
    proc.kill()
    proc.wait()

    assert ReplyDispatcher.is_running(TID) is False
    with ReplyDispatcher._lock:
        ReplyDispatcher._last_runs[TID] = _newer_run_record()
    ReplyDispatcher.record_adopted_exit(TID, proc.pid)

    rows = [
        r for r in ReplyDispatcher.finished_runs(since=t0, tail_lines=0)
        if r["thread_id"] == TID and r["pid"] == proc.pid
    ]
    assert len(rows) == 1, f"同じ run が通知対象に2件出た: {rows}"


def test_duplicate_record_does_not_overwrite_the_newer_latest_run(store):
    """後から来た古い run の記録で、スレッドの最新 run 行を巻き戻さない。"""
    proc, _ = _spawn_and_adopt(store)
    proc.kill()
    proc.wait()

    assert ReplyDispatcher.is_running(TID) is False
    newer = _newer_run_record(pid=424243)
    store.set_finished_run(
        thread_id=TID,
        agent=newer.agent,
        pid=newer.pid,
        started_at=newer.started_at,
        finished_at=newer.finished_at,
        exit_code=0,
        log_path=newer.log_path,
        cwd=newer.cwd,
    )
    with ReplyDispatcher._lock:
        ReplyDispatcher._last_runs[TID] = newer

    ReplyDispatcher.record_adopted_exit(TID, proc.pid)

    latest = [r for r in store.list_finished_runs() if r["thread_id"] == TID]
    assert len(latest) == 1
    assert latest[0]["pid"] == newer.pid


def test_first_record_still_works_when_last_runs_is_empty(store):
    """従来動作の維持: _last_runs が空ならきちんと1件記録する。"""
    proc, started_at = _spawn_and_adopt(store)
    proc.kill()
    proc.wait()

    assert ReplyDispatcher.is_running(TID) is False
    rows = _history_rows(store)
    assert len(rows) == 1
    assert rows[0]["agent"] == "hermes"
