"""B158: stale な adopted 行を cancel が捨てた後も watcher が生き残り、
無関係な pid の終了が「完了通知(N1)」として記録される。

再起動で引き継いだ adopted run の pid が別人に再利用されていた場合（B80）、
cancel は cmdline を確認してシグナルを送らず、`_adopted` と `active_runs` 行を捨てる。
しかし boot 時に張られた `watch_adopted_run` のスレッドは `_pid_alive(pid)` を
待ち続け、その無関係なプロセスが後日終了した時に `record_adopted_exit()` を呼び、
agent="" の偽の終了 run を `finished_runs` / `finished_run_history` に書いていた
（実測: history に pid=855842 / agent="" / exit_code=None が1行、`/runs?finished_only` に乗る）。

修正: stale と判定して捨てる時に watcher 登録も外し、watcher 側は登録が消えたら
記録も on_exit（キュー pump）もせず終了する。正常終了（is_running が先に死亡を観測した
場合でも watcher が on_exit を呼ぶ経路）はそのまま維持する。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

TID = "hermes:b158-stale"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    _reset_memory()
    st = StateStore(str(tmp_path / "bridge_state.db"))
    yield st
    _reset_memory()


def _reset_memory() -> None:
    ReplyDispatcher._store = None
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
        ReplyDispatcher._created_runs.clear()


def _thread(sid: str = "b158-unique-token") -> ThreadSummary:
    return ThreadSummary(
        id=TID,
        agent="hermes",
        external_id=sid,
        title="t",
        snippet="s",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-13T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _adopt_store(store: StateStore, pid: int, started_at: float) -> None:
    store.set_active_run(
        TID,
        pid,
        started_at,
        agent="hermes",
        log_path="/tmp/agent-inbox-replies/b158.log",
        cwd="/tmp",
    )
    ReplyDispatcher.attach_store(store)
    adopted = ReplyDispatcher.adopt_persisted_runs(store)
    assert adopted and adopted[0]["thread_id"] == TID


def _history(store: StateStore):
    return [r for r in store.list_finished_run_history(limit=50) if r["thread_id"] == TID]


def test_cancelled_stale_adopted_pid_does_not_emit_phantom_finish(store):
    """別人の pid と判定して捨てた adopted の watcher は、その pid の終了を記録しない。"""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        _adopt_store(store, proc.pid, time.time() - 1.0)
        ReplyDispatcher.watch_adopted_run(TID, proc.pid)

        # sleep の cmdline は hermes でも external_id でもない → B80 の stale 分岐
        cancelled = ReplyDispatcher.cancel(_thread())
        assert cancelled is False
        assert ReplyDispatcher.adopted_pid(TID) is None
        # watcher 登録も外れている
        with ReplyDispatcher._lock:
            assert TID not in ReplyDispatcher._adopted_watchers

        proc.kill()
        proc.wait()
        # watcher のポーリング間隔(1s)を十分に越えて待つ
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if _history(store):
                break
            time.sleep(0.05)

        assert _history(store) == []
        assert store.list_finished_runs() == []
        assert TID not in ReplyDispatcher._last_runs
        assert store.list_active_runs() == []
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_legit_adopted_exit_still_records_and_runs_on_exit_callback(store):
    """正常な adopted run（is_running が先に死亡を観測）でも watcher は on_exit を1回呼ぶ。"""
    proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
    hits = []
    try:
        _adopt_store(store, proc.pid, time.time() - 2.0)
        ReplyDispatcher.watch_adopted_run(TID, proc.pid, on_exit=lambda: hits.append(1))

        proc.kill()
        proc.wait()
        # is_running() が watcher より先に終了を観測する（B101 の経路）
        end = time.time() + 3.0
        while time.time() < end and ReplyDispatcher.is_running(TID):
            time.sleep(0.05)
        assert ReplyDispatcher.is_running(TID) is False

        end = time.time() + 4.0
        while time.time() < end and not hits:
            time.sleep(0.05)
        assert hits == [1]

        rows = _history(store)
        assert len(rows) == 1
        assert rows[0]["pid"] == proc.pid
        assert rows[0]["agent"] == "hermes"
        with ReplyDispatcher._lock:
            assert TID not in ReplyDispatcher._adopted_watchers
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
