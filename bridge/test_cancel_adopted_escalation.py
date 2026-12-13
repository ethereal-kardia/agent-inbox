"""B77: adopted run（bridge 再起動で引き継いだ run）の cancel が SIGTERM 無視で詰まる問題。

バグ（実測）: `cancel()` は spawn した run には `_schedule_kill_escalation()` で
猶予後 SIGKILL するが、再起動で引き継いだ(adopted) run の分岐は SIGTERM を1回送るだけで
escalation が無かった。TERM を無視する CLI（実測: 偽 hermes が `trap '' TERM`）では
cancel が True を返してもプロセスが生き続け、`is_running` が True のままなので
reply は 409（ThreadAlreadyRunningError）、キューも永久に流れなかった。
"""

import os
import signal
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agent_inbox_bridge.adapters import ReplyDispatcher, RunQueue, _pid_alive  # noqa: E402
from agent_inbox_bridge.models import ThreadSummary  # noqa: E402
from agent_inbox_bridge.state_store import StateStore  # noqa: E402

SID = "adopt77sid"


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_STATE_DB", str(tmp_path / "missing_hermes.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    ReplyDispatcher._store = None
    _clear()
    RunQueue.reset()
    yield
    _clear()
    RunQueue.reset()
    ReplyDispatcher._store = None


def _clear() -> None:
    ReplyDispatcher._adopted.clear()
    ReplyDispatcher._adopted_watchers.clear()
    ReplyDispatcher._adopted_on_exit.clear()
    ReplyDispatcher._cancelling.clear()
    with ReplyDispatcher._lock:
        ReplyDispatcher._runs.clear()
        ReplyDispatcher._last_runs.clear()
        ReplyDispatcher._active_procs.clear()
        ReplyDispatcher._policy_info.clear()


def _thread(sid: str = SID) -> ThreadSummary:
    return ThreadSummary(
        id=f"hermes:{sid}",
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


def _fake_cli(tmp_path, name: str, body: str) -> str:
    path = tmp_path / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


IGNORES_TERM = "trap '' TERM\nwhile :; do sleep 0.2; done\n"


def _adopt(tmp_path, thread: ThreadSummary, bin_path: str, sid: str = SID):
    """再起動後に adopt される状態（active_runs 行 + 生存プロセス）を作る。"""
    store = StateStore(str(tmp_path / "state.db"))
    ReplyDispatcher.attach_store(store)
    proc = subprocess.Popen([bin_path, "chat", "--resume", sid], start_new_session=True)
    time.sleep(0.3)
    store.set_active_run(
        thread.id,
        proc.pid,
        time.time(),
        agent=thread.agent,
        log_path=str(tmp_path / "x.log"),
        cwd="/tmp",
    )
    ReplyDispatcher.adopt_persisted_runs(store)
    assert ReplyDispatcher.adopted_pid(thread.id) == proc.pid
    return store, proc


def _wait_dead(proc, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            return True
        time.sleep(0.05)
    return proc.poll() is not None


def _kill(*procs):
    for proc in procs:
        try:
            if proc.poll() is None:
                # セッションリーダーだけ killpg（それ以外は pytest 自身のグループを撃ってしまう）
                if os.getsid(proc.pid) == proc.pid:
                    os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass


def test_adopted_run_ignoring_sigterm_is_escalated_to_sigkill(tmp_path, monkeypatch):
    """TERM 無視の adopted run も猶予後に SIGKILL され、スレッドが running から抜ける。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.8)
    thread = _thread()
    bin_path = _fake_cli(tmp_path, "hermes", IGNORES_TERM)
    _, proc = _adopt(tmp_path, thread, bin_path)
    try:
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait_dead(proc, timeout=5.0) is True, "adopted run survived SIGTERM forever"
        assert ReplyDispatcher.is_running(thread.id) is False
        assert ReplyDispatcher.adopted_pid(thread.id) is None
    finally:
        _kill(proc)


def test_adopted_run_that_honours_sigterm_is_not_killed_harder(tmp_path, monkeypatch, capsys):
    """TERM で終わる run は猶予を待たずに終了し、escalation は何もしない（誤爆なし）。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 1.5)
    thread = _thread()
    bin_path = _fake_cli(tmp_path, "hermes", "sleep 60\n")  # TERM で死ぬ既定動作
    _, proc = _adopt(tmp_path, thread, bin_path)
    try:
        t0 = time.time()
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait_dead(proc, timeout=3.0) is True
        assert time.time() - t0 < 1.5
        time.sleep(1.8)  # escalation の猶予を過ぎても何も起きない
        assert ReplyDispatcher.is_running(thread.id) is False
        assert "[cancel] skip pid" not in capsys.readouterr().out
    finally:
        _kill(proc)


def test_escalation_skips_pid_reused_by_unrelated_process(tmp_path, monkeypatch, capsys):
    """猶予後に同じ pid が無関係プロセスへ再利用されていたら SIGKILL しない（B75 と同契約）。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.4)
    bystander = subprocess.Popen(["/bin/sh", "-c", "sleep 60", SID])
    try:
        time.sleep(0.3)
        ReplyDispatcher._schedule_adopted_kill(_thread().id, bystander.pid, "hermes", SID)
        time.sleep(1.2)
        assert bystander.poll() is None, "pid reuse protection broke: unrelated process killed"
        assert f"skip pid {bystander.pid}" in capsys.readouterr().out
    finally:
        _kill(bystander)


def test_second_cancel_sigkills_adopted_run_without_waiting_grace(tmp_path, monkeypatch):
    """2回目の cancel は猶予を待たず即 SIGKILL（B71 の契約を adopted にも適用）。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 10.0)
    thread = _thread()
    bin_path = _fake_cli(tmp_path, "hermes", IGNORES_TERM)
    _, proc = _adopt(tmp_path, thread, bin_path)
    try:
        assert ReplyDispatcher.cancel(thread) is True
        assert proc.poll() is None
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait_dead(proc, timeout=3.0) is True
    finally:
        _kill(proc)


def test_thread_accepts_new_dispatch_after_adopted_escalation(tmp_path, monkeypatch):
    """escalation 後は reply の dispatch_now が 409 にならず次を受け付ける（詰まり解消）。"""
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 0.8)
    thread = _thread()
    new_bin = _fake_cli(tmp_path, "hermes-new", "sleep 30\n")
    old_bin = _fake_cli(tmp_path, "hermes", IGNORES_TERM)
    _, proc = _adopt(tmp_path, thread, old_bin)
    next_proc = None
    try:
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait_dead(proc, timeout=5.0) is True
        monkeypatch.setenv("HERMES_BIN", new_bin)
        pid = RunQueue.dispatch_now(thread, "next message")
        assert pid > 0
        next_proc = ReplyDispatcher._active_procs.get(thread.id)
        assert next_proc is not None
    finally:
        _kill(proc, next_proc)
