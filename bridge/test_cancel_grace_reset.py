"""B100: cancel の「中断中」フラグが置き換えられた次の run に漏れ、初回 cancel が即 SIGKILL になる。

バグ（実測）: `ReplyDispatcher._cancelling` はスレッド単位の dict で、どの run の
中断中なのかを持っていない。`_reap()` は「終了直後に同じスレッドへ次の run が
載った」分岐（B94）でこのフラグを消さないため、cancel → 次の reply という
普通の操作の後もそのスレッドは「cancel 2回目」と判定され続ける。

結果、次の run の *最初の* cancel が SIGTERM ではなく SIGKILL になり、
CLI は graceful shutdown（セッションDBのフラッシュ）を行う機会を失う。
B79 が守っている「shutdown 中の CLI に DB を触らせない」前提も崩れる。

再現は B94 と同じ手法（reaper のロック前処理 unlink で window を確定させる）。
"""

import os
import signal
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from main import app  # noqa: E402

from agent_inbox_bridge import adapters  # noqa: E402
from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

TID = "hermes:h1"


@pytest.fixture(scope="function")
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing_hermes.db"))
    monkeypatch.setenv("AGY_SUMMARIES_DB", str(tmp_path / "missing_agy.db"))
    monkeypatch.setenv("AGY_BRAIN_DIR", str(tmp_path / "missing_brain"))
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_SEARCH_DB", str(tmp_path / "search_index.db"))
    monkeypatch.setenv("OPENCODE_BIN", "")
    monkeypatch.setenv("OPENCODE_DB", str(tmp_path / "missing_opencode.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))

    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher.attach_store(_store())
    yield TestClient(app)
    RunQueue.reset()
    _clear_memory()
    ReplyDispatcher._store = None


def _clear_memory() -> None:
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()
        ReplyDispatcher._cancelling.clear()
        # B100: 中断中フラグは run の pid とセットで持つ
        getattr(ReplyDispatcher, "_cancelling_pid", {}).clear()
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()


def _store() -> StateStore:
    return StateStore(os.environ["AGENT_INBOX_STATE_DB"])


def _thread(thread_id: str = TID) -> ThreadSummary:
    return ThreadSummary(
        id=thread_id,
        agent="hermes",
        external_id=thread_id.split(":", 1)[1],
        title="t",
        snippet="s",
        status="idle",
        workspace=os.path.expanduser("~"),
        updated_at="2026-12-14T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _fake_agent(tmp_path, sleep_seconds: float):
    fake = tmp_path / "fake-hermes.sh"
    fake.write_text("#!/usr/bin/env bash\nsleep %s\n" % sleep_seconds, encoding="utf-8")
    fake.chmod(0o755)
    return fake


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def _history_pids(store: StateStore, thread_id: str = TID):
    return sorted(int(row["pid"]) for row in store.list_finished_run_history(thread_id=thread_id))


def _hold_reaper_before_lock(monkeypatch):
    """reaper のロック前処理（temp query file の unlink）で一度だけ止める。"""
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    real_unlink = os.unlink

    def slow_unlink(path, *args, **kwargs):
        if "agent_inbox_reply_" in str(path) and calls["n"] == 0:
            calls["n"] += 1
            entered.set()
            release.wait(timeout=15)
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(adapters.os, "unlink", slow_unlink)
    return entered, release


def _record_signals(monkeypatch):
    """cancel が実際に送ったシグナルを記録する（実シグナルも送る）。"""
    sent = []
    real_killpg = os.killpg

    def spy(pgid, sig):
        sent.append(sig)
        return real_killpg(pgid, sig)

    monkeypatch.setattr(adapters.os, "killpg", spy)
    return sent


def test_cancelled_run_replaced_by_new_run_clears_cancel_state(client, tmp_path, monkeypatch):
    """中断した run が新しい run に置き換わったら「中断中」は残らない。"""
    monkeypatch.setenv("HERMES_BIN", str(_fake_agent(tmp_path, 30)))
    entered, release = _hold_reaper_before_lock(monkeypatch)

    pid1 = ReplyDispatcher.dispatch(_thread(), "first")
    assert ReplyDispatcher.cancel(_thread()) is True
    assert TID in ReplyDispatcher._cancelling
    # プロセスは終了したが reaper はロック前で止まっている（実運用の window）
    assert entered.wait(10), "reaper never reached the pre-lock cleanup"
    assert ReplyDispatcher.is_running(TID) is False

    pid2 = ReplyDispatcher.dispatch(_thread(), "second")
    assert pid2 != pid1
    release.set()
    store = _store()
    # 置き換え分岐（B94）が実際に通ったことを履歴で確認してから、フラグを見る
    assert _wait_until(lambda: pid1 in _history_pids(store)), _history_pids(store)
    # 置き換え分岐を通った後、次の run は「中断中」ではない
    assert TID not in ReplyDispatcher._cancelling, (
        "cancel state leaked to the next run: %r" % (ReplyDispatcher._cancelling,)
    )


def test_next_run_cancel_sends_sigterm_not_sigkill(client, tmp_path, monkeypatch):
    """cancel 後の次の run は、最初の cancel で SIGTERM（graceful）を受ける。"""
    monkeypatch.setenv("HERMES_BIN", str(_fake_agent(tmp_path, 30)))
    entered, release = _hold_reaper_before_lock(monkeypatch)
    sent = _record_signals(monkeypatch)

    pid1 = ReplyDispatcher.dispatch(_thread(), "first")
    ReplyDispatcher.cancel(_thread())
    assert entered.wait(10)
    assert ReplyDispatcher.is_running(TID) is False
    ReplyDispatcher.dispatch(_thread(), "second")
    release.set()
    assert _wait_until(lambda: TID not in ReplyDispatcher._cancelling)

    sent.clear()
    ReplyDispatcher.cancel(_thread())
    assert sent == [signal.SIGTERM], (
        "first cancel of the next run must be SIGTERM, got %r" % (sent,)
    )
