"""B169: pgrep フォールバックで止めた run が実行中扱いされず・終了記録も残らない。

B109 で cancel の pgrep フォールバックにも SIGTERM→SIGKILL escalation を張ったが、
SIGTERM を送った pid を `_adopted` / `_cancelling_pid` に登録していなかった。そのため
bridge が追跡を失った（in-memory の proc なし・active_runs 行なし）run を cancel すると:

  1. 猶予中も `is_running()` が False ＝ 同じセッションへ次の /reply が 202 で通り、
     まだ生きている CLI と二重に走る（B67/B71 が防いでいる事故そのもの）。
  2. 2回目の cancel も SIGTERM を送り直すだけで即 SIGKILL にならない（B155 の契約は
     「2回目は即 SIGKILL」）。
  3. プロセスが実際に死んでも watcher が居ないので終了記録が無く、
     `GET /runs?finished_only=true` に現れない（N1 の「中断」通知・実行カードが落ちる）。
"""

import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge.adapters import ReplyDispatcher  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_state():
    def _reset():
        ReplyDispatcher._store = None
        ReplyDispatcher._adopted.clear()
        ReplyDispatcher._adopted_watchers.clear()
        ReplyDispatcher._adopted_on_exit.clear()
        ReplyDispatcher._adopted_exit_recorded.clear()
        getattr(ReplyDispatcher, "_cancelling", {}).clear()
        getattr(ReplyDispatcher, "_cancelling_pid", {}).clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()

    _reset()
    yield
    _reset()


def _thread(sid: str) -> ThreadSummary:
    return ThreadSummary(
        id=f"hermes:{sid}",
        agent="hermes",
        external_id=sid,
        title="t",
        snippet="s",
        status="idle",
        workspace="/tmp",
        updated_at="2026-12-15T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _term_ignoring_cli(tmp_path, name: str = "hermes") -> str:
    path = tmp_path / name
    path.write_text("#!/bin/sh\ntrap '' TERM\nwhile :; do sleep 0.1; done\n")
    path.chmod(0o755)
    return str(path)


def _spawn_untracked(fake: str, sid: str) -> subprocess.Popen:
    proc = subprocess.Popen([fake, "chat", "--resume", sid], start_new_session=True)
    time.sleep(0.3)
    assert proc.poll() is None
    return proc


def _wait(predicate, timeout: float = 8.0, message: str = "condition") -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def _kill(*procs):
    for proc in procs:
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def test_pgrep_cancel_marks_running_and_watcher_records_interrupt(tmp_path, monkeypatch):
    """cancel 直後の猶予中は running 扱いで、死後に exit_code=-15 の終了記録が載る。"""
    sid = "pgreptrack169a"
    thread = _thread(sid)
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 30.0)
    monkeypatch.setattr(ReplyDispatcher, "_schedule_adopted_kill", lambda *a, **k: None)
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    store = StateStore()
    ReplyDispatcher.attach_store(store)

    fake = _term_ignoring_cli(tmp_path)
    agent = _spawn_untracked(fake, sid)
    try:
        assert ReplyDispatcher.cancel(thread) is True
        # まだ生きている（TERM を無視）＝ 追跡中として扱うべき
        assert agent.poll() is None
        assert ReplyDispatcher.is_running(thread.id) is True

        agent.kill()
        agent.wait(timeout=3)
        assert _wait(lambda: ReplyDispatcher.is_running(thread.id) is False), "run did not finish"
        assert _wait(lambda: thread.id in ReplyDispatcher._last_runs), "no finished record"
        rec = ReplyDispatcher._last_runs[thread.id]
        assert rec.exit_code == -15
        history = store.list_finished_run_history(limit=10)
        assert any(
            row["thread_id"] == thread.id and row["exit_code"] == -15 for row in history
        ), history
        # 終了後は中断中フラグが残らない
        assert thread.id not in ReplyDispatcher._cancelling_pid
        assert thread.id not in ReplyDispatcher._cancelling
        assert ReplyDispatcher._adopted.get(thread.id) is None
    finally:
        _kill(agent)


def test_second_cancel_on_pgrep_run_escalates_to_sigkill(tmp_path, monkeypatch):
    """追跡外 run でも 2 回目の cancel は即 SIGKILL（1回目は猶予を待つ）。"""
    sid = "pgreptrack169b"
    thread = _thread(sid)
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 30.0)
    monkeypatch.setattr(ReplyDispatcher, "_schedule_adopted_kill", lambda *a, **k: None)

    fake = _term_ignoring_cli(tmp_path)
    agent = _spawn_untracked(fake, sid)
    try:
        assert ReplyDispatcher.cancel(thread) is True
        time.sleep(0.2)
        assert agent.poll() is None
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait(lambda: agent.poll() is not None, timeout=3.0, message="SIGKILL not sent")
    finally:
        _kill(agent)
