"""B155: cancel の「中断中」判定が pid を見ておらず、次の run の初回 cancel が SIGKILL になる。

B100 は `_cancelling_pid` を導入して reaper 側のクリアを pid 単位にしたが、
`cancel()` の `already = thread.id in cls._cancelling` はスレッド単位のままだった。
そのため「A を cancel → A のプロセスは終了したが reaper がまだクリア前 → is_running が
False を見て次の run B が dispatch された → B を最初に cancel」の窓では、
B の初回 cancel が SIGTERM ではなく SIGKILL になる（CLI の graceful shutdown を飛ばす）。

再現は test_cancel_grace_reset.py と同じく reaper のロック前 unlink で窓を確定させる。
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
        ReplyDispatcher._cancelling_pid.clear()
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
    sent = []
    real_killpg = os.killpg

    def spy(pgid, sig):
        sent.append((pgid, sig))
        return real_killpg(pgid, sig)

    monkeypatch.setattr(adapters.os, "killpg", spy)
    return sent


def _wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def test_next_run_cancel_before_old_reaper_clears_sends_sigterm(client, tmp_path, monkeypatch):
    """前の run の中断中フラグが残っていても、新しい run の初回 cancel は SIGTERM。

    B は SIGTERM を無視する偽エージェントにする。TERM で即死する偽エージェントだと
    送信直後に reaper が `_cancelling_pid` を消してしまい、
    「フラグは B の pid で記録されている」の確認がテスト側のレースになる
    （実測: このファイルを 30 往復で 1 回 KeyError。cancel 送信→旗設定の直後に
    reaper が先に完了するため）。B を生き残らせれば旗の確認は決定的になり、
    最後は escalation の SIGKILL で片付ける。
    """
    monkeypatch.setenv("HERMES_BIN", str(_fake_agent(tmp_path, 30)))
    entered, release = _hold_reaper_before_lock(monkeypatch)
    sent = _record_signals(monkeypatch)

    pid1 = ReplyDispatcher.dispatch(_thread(), "first")
    assert ReplyDispatcher.cancel(_thread()) is True
    assert entered.wait(10), "reaper never reached the pre-lock cleanup"
    # A は終了済みなので is_running は False（reaper はまだクリア前）
    assert ReplyDispatcher.is_running(TID) is False
    assert TID in ReplyDispatcher._cancelling
    assert ReplyDispatcher._cancelling_pid[TID] == pid1

    # 次の run B が dispatch される（実運用では /reply や /queue の pump）。
    # B は TERM を無視して生き残る（上の docstring 参照）。猶予は短くして後片付けする。
    ignore_term = tmp_path / "fake-hermes-ignore-term.sh"
    ignore_term.write_text("#!/usr/bin/env bash\ntrap '' TERM\nsleep 30\n", encoding="utf-8")
    ignore_term.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(ignore_term))
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.5)
    pid2 = ReplyDispatcher.dispatch(_thread(), "second")
    assert pid2 != pid1
    sent.clear()

    # B の最初の cancel は SIGTERM（graceful shutdown の機会を残す）
    assert ReplyDispatcher.cancel(_thread()) is True
    assert sent and sent[0][1] == signal.SIGTERM, (
        "first cancel of the next run must be SIGTERM, got %r" % (sent,)
    )
    # フラグは B の pid で記録されている（B が生きているので reaper は消さない）
    assert ReplyDispatcher._cancelling_pid[TID] == pid2
    release.set()
    # B は猶予後の escalation で死ぬ。念のためテストの後始末を待つ。
    assert _wait_until(lambda: not ReplyDispatcher.is_running(TID), timeout=5), (
        "TERM-ignoring next run should be killed after CANCEL_KILL_GRACE"
    )


def test_second_cancel_of_same_run_still_escalates_to_sigkill(client, tmp_path, monkeypatch):
    """同じ run への2回目 cancel は従来どおり即 SIGKILL（pid 一致の判定を保つ）。"""
    fake = tmp_path / "fake-hermes-ignore-term.sh"
    fake.write_text("#!/usr/bin/env bash\ntrap '' TERM\nsleep 30\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("HERMES_BIN", str(fake))
    sent = _record_signals(monkeypatch)
    pid = ReplyDispatcher.dispatch(_thread(), "first")
    assert ReplyDispatcher.cancel(_thread()) is True
    assert sent[-1][1] == signal.SIGTERM
    assert ReplyDispatcher._cancelling_pid[TID] == pid
    assert ReplyDispatcher.cancel(_thread()) is True
    assert sent[-1][1] == signal.SIGKILL
