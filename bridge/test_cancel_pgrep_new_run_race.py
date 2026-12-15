"""B196: idle スレッドへの cancel が pgrep 実行中に始まった新しい run を殺す。

cancel の pgrep フォールバック（B75/B109）はスレッドロックの外で走る（B185）。
その間に同じスレッドへ /reply やキューから新しい run が dispatch されると、
この cancel は「以前の状態」（何も走っていない）に対する古い要求なのに、
pgrep -f <external_id> が新しい run の argv を拾い、SIGTERM を送ってしまう。
実測（修正前）: cancel が idle で lock を離れた直後に dispatch した run が
exit_code=-15 で終了し、cancelled=True が返った。

修正後は、シグナル送信直前に同じスレッドロックを取り、追跡中の生きた run が
居れば（＝この cancel の後に始まった run）何もせず False を返す。
追跡外の run を止める本来のフォールバックはそのまま動くことも固定する。
"""

import os
import subprocess
import sys
import threading
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_bridge import _get_auth_headers, client  # noqa: E402,F401

from agent_inbox_bridge import adapters as adapters_mod  # noqa: E402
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
        updated_at="2026-12-16T00:00:00+00:00",
        unread=False,
        starred=False,
        archived=False,
        labels=[],
        message_count=1,
        exec_policy="yolo",
    )


def _fake_cli(tmp_path, name: str = "hermes") -> str:
    """argv に自身のパスと引数（external_id / --resume）を残す偽 CLI。

    `exec` で置き換えると cmdline から名前と external_id が消えて
    pgrep / cmdline 検証に一致しなくなるため、シェルのままループする。
    """
    path = tmp_path / name
    path.write_text("#!/bin/sh\nwhile :; do sleep 0.2; done\n")
    path.chmod(0o755)
    return str(path)


def _kill(proc) -> None:
    try:
        proc.kill()
        proc.wait(timeout=3)
    except Exception:
        pass


def _wait(predicate, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_stale_cancel_does_not_kill_run_dispatched_during_pgrep(tmp_path, monkeypatch):
    """cancel の pgrep 中に始まった新しい run は殺されない（cancel は False）。"""
    sid = "cancelrace196a"
    thread = _thread(sid)
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 30.0)
    monkeypatch.setattr(ReplyDispatcher, "_schedule_adopted_kill", lambda *a, **k: None)
    monkeypatch.setattr(ReplyDispatcher, "_schedule_kill_escalation", lambda *a, **k: None)
    monkeypatch.setenv("AGENT_INBOX_STATE_DB", str(tmp_path / "bridge_state.db"))
    monkeypatch.setenv("AGENT_INBOX_REPLY_LOG_DIR", str(tmp_path / "logs"))
    fake = _fake_cli(tmp_path)
    monkeypatch.setenv("HERMES_BIN", fake)
    ReplyDispatcher.attach_store(StateStore())

    orig_run = subprocess.run
    in_pgrep = threading.Event()
    dispatched = threading.Event()
    seen_pgrep = []

    def wrapped_run(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, (list, tuple)) and cmd and cmd[0] == "pgrep":
            seen_pgrep.append(list(cmd))
            in_pgrep.set()
            # pgrep が走っている間に新しい run が dispatch される
            dispatched.wait(timeout=5.0)
        return orig_run(*args, **kwargs)

    monkeypatch.setattr(adapters_mod.subprocess, "run", wrapped_run)

    result = {}

    def do_cancel():
        result["cancelled"] = ReplyDispatcher.cancel(thread)

    cancel_thread = threading.Thread(target=do_cancel)
    cancel_thread.start()
    assert in_pgrep.wait(timeout=5.0), "cancel did not reach the pgrep fallback"
    pid = ReplyDispatcher.dispatch(thread, "hello after the stale cancel")
    try:
        time.sleep(0.3)
        dispatched.set()
        cancel_thread.join(timeout=10)
        assert not cancel_thread.is_alive(), "cancel hung"

        # 修正前: cancelled=True / 新 run が SIGTERM で死亡（exit_code=-15）
        assert result.get("cancelled") is False
        assert seen_pgrep, "pgrep fallback was not exercised"
        assert ReplyDispatcher._active_procs.get(thread.id) is not None
        assert _wait(lambda: os.kill(pid, 0) is None, timeout=2.0)
        assert ReplyDispatcher._adopted.get(thread.id) is None
        assert thread.id not in ReplyDispatcher._cancelling_pid
        rec = ReplyDispatcher._last_runs.get(thread.id)
        assert rec is None or rec.finished_at is None, "new run was terminated by stale cancel"
    finally:
        dispatched.set()
        cancel_thread.join(timeout=5)
        pid_holder = ReplyDispatcher._active_procs.get(thread.id)
        if pid_holder is not None:
            _kill(pid_holder)
        else:
            try:
                os.kill(pid, 9)
            except Exception:
                pass


def test_pgrep_cancel_still_kills_untracked_run_without_new_dispatch(tmp_path, monkeypatch):
    """新しい run が無ければ、追跡外 run への pgrep cancel は従来どおり止める。"""
    sid = "cancelrace196b"
    thread = _thread(sid)
    monkeypatch.setattr(ReplyDispatcher, "CANCEL_KILL_GRACE", 30.0)
    monkeypatch.setattr(ReplyDispatcher, "_schedule_adopted_kill", lambda *a, **k: None)
    fake = _fake_cli(tmp_path)
    untracked = subprocess.Popen(
        [fake, "chat", "--resume", sid], start_new_session=True
    )
    try:
        time.sleep(0.3)
        assert untracked.poll() is None
        assert ReplyDispatcher.cancel(thread) is True
        assert _wait(lambda: untracked.poll() is not None, timeout=3.0), (
            "untracked run was not terminated by pgrep fallback"
        )
        assert ReplyDispatcher._adopted.get(thread.id) == untracked.pid
    finally:
        _kill(untracked)
